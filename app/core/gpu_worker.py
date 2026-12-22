"""GPU 階段的子行程隔離執行器（規格書 §9.1.2）。

核心概念：**每個 GPU 階段跑在獨立子行程，階段結束即行程結束。**

行程結束時作業系統與驅動會無條件回收該行程的全部 VRAM —— PyTorch 快取分配器
的整個 arena（含碎片）、CUDA context 本身的 300–600 MB、任何被隱藏參考卡住的
張量，全部歸還。這讓「顯存洩漏」在架構上不可能發生，而不是靠逐一堵漏。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 本模組會被父行程 import，因此絕對不能在模組頂層 import torch ★★        ║
║                                                                          ║
║ 父行程一旦建立 CUDA context，那 300–600 MB 就常駐到程式關閉為止，         ║
║ 隔離機制的全部價值當場歸零。torch 只准在 _child_main() 之後才出現。       ║
╚══════════════════════════════════════════════════════════════════════════╝

洩漏偵測用 `nvidia-smi --query-gpu`（device 層級），不用 torch。
注意與 `--query-compute-apps`（per-process）的差別：後者在 Windows WDDM
驅動模式下**不回報行程記憶體**，實測 35 個行程全部回 `[N/A]`。消費級
GeForce 卡在桌面環境一律是 WDDM，所以 per-process 查詢在本專案不可用
（規格書 §9.1.6）。
"""

from __future__ import annotations

import multiprocessing as mp
import os
import queue
import subprocess
import time
from typing import Any, Callable

# ── 階段註冊表 ────────────────────────────────────────────────────────────
# 「階段代號 → (模組路徑, 函式名)」。子行程才會真的 import 這些模組，
# 父行程只看得到字串，不會因此把 torch 拉進來。
STAGE_REGISTRY: dict[str, tuple[str, str]] = {
    "S3_separate": ("app.core.pipeline.s3_separate", "run"),
    # 主唱／和聲再分離（§4.4.3，2026-10-10）：把 S3 的人聲軌再拆成主唱與和聲。
    #   不是獨立階段 —— 由 S4（伴奏保留和聲）或 S6（用主唱對齊）在需要時呼叫，
    #   結果快取在工作區，兩邊共用同一份
    "S3_backing": ("app.core.pipeline.backing", "run"),
    # S5 只有 --lyrics-source asr 這條路要 GPU（另兩條在父行程直接跑），
    # 所以用一個獨立代號註冊，而不是把整個 S5_lyrics 拉進來
    "S5_asr": ("app.core.pipeline.s5_asr", "run"),
    "S6_align": ("app.core.pipeline.s6_align", "run"),
    # 合唱歌依聲音判斷聲部（§6.4.15）：S6 之後、兩個男女聲分離模型各跑一次。
    #   掛在 S6 底下（進度顯示在 S6），不另開一個階段
    "S6_voice": ("app.core.pipeline.voice_parts", "run"),
    # 字幕時間軸頁「對齊已打點的句子」（§6.4.18）：只對指定的幾句，不是整個 S6。
    #   ★一樣要隔離★ 它會載入 ctc 模型，放在網頁伺服器的行程裡就再也釋放不掉。
    "S6_taps": ("app.core.pipeline.s6_align", "run_taps"),
}

# 子行程啟動前要設定的環境變數。
# PYTORCH_CUDA_ALLOC_CONF 必須在 import torch 之前生效，之後再設無效（§9.1.3）。
CHILD_ENV: dict[str, str] = {
    "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
}


def device_env(device: str) -> dict[str, str]:
    """把「使用者選的運算裝置」翻成子行程的環境變數。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 強制 CPU 用 `CUDA_VISIBLE_DEVICES=""`，不要逐一傳 device 參數 ★★  ║
    ║                                                                      ║
    ║ 本專案有三套完全不同的模型堆疊：                                     ║
    ║   · S3 用 `audio-separator` —— 它的 `Separator()` **根本沒有 device  ║
    ║     參數**，自己偵測                                                 ║
    ║   · S5-C 用 `transformers`                                           ║
    ║   · S6 用 `ctc-forced-aligner`                                       ║
    ║ 要逐一改成「接受 device 參數」得動三個地方，而且第一個改不了。       ║
    ║                                                                      ║
    ║ 把 `CUDA_VISIBLE_DEVICES` 設成空字串，**torch 從一開始就看不到 GPU**,║
    ║ `torch.cuda.is_available()` 回 False，三套堆疊各自的自動偵測全都會   ║
    ║ 落到 CPU。一個環境變數換掉三處改動，而且不會漏。                     ║
    ║                                                                      ║
    ║ ★必須在子行程啟動時就設★ 與 PYTORCH_CUDA_ALLOC_CONF 同理 ——         ║
    ║   `import torch` 之後再設完全無效。                                  ║
    ║                                                                      ║
    ║ ★★ 值必須是 `-1`，不可以是空字串 ★★（2026-09-06 實測踩到）           ║
    ║   到處都寫「設成空字串即可停用 CUDA」，但在 **Windows 上把環境變數   ║
    ║   設成空字串等同於刪除它**（SetEnvironmentVariable 的語意）——       ║
    ║   於是 `CUDA_VISIBLE_DEVICES=""` 根本沒設到，GPU 照用。              ║
    ║                                                                      ║
    ║   即使在設得進去的平台上，空字串也只讓 `device_count()` 變 0，       ║
    ║   **`torch.cuda.is_available()` 仍然回 True** —— 而本專案三處都是    ║
    ║   `"cuda" if torch.cuda.is_available() else "cpu"`，照樣選 cuda。    ║
    ║                                                                      ║
    ║   實測對照：                                                         ║
    ║     CUDA_VISIBLE_DEVICES=""    is_available()=True   device_count=0  ║
    ║     CUDA_VISIBLE_DEVICES="-1"  is_available()=False  device_count=0  ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    # auto／cuda 都不動環境；cuda 是否真的可用由父行程事先檢查並給明確錯誤
    return {"CUDA_VISIBLE_DEVICES": "-1"} if device == "cpu" else {}


# ── device 層級 VRAM 查詢（父行程用，不碰 torch）────────────────────────
def _nvidia_smi_query(field: str) -> int | None:
    """查一個 device 層級欄位（MiB）。查不到或沒有 GPU 時回 None。"""
    try:
        out = subprocess.run(
            ["nvidia-smi", f"--query-gpu={field}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=True,
        ).stdout.strip().splitlines()
        return int(out[0].strip()) if out else None
    except Exception:
        return None


def device_free_mb(samples: int = 3) -> int | None:
    """目前可用 VRAM（MiB），取多次取樣的中位數。

    為什麼要取中位數：這是**裝置層級**數字，會把其他程式的用量算進來。
    瀏覽器（Web UI 就跑在裡面）的 VRAM 用量會隨分頁與渲染活動浮動數百 MB，
    單次取樣容易讀到瞬間尖峰，讓洩漏偵測誤判。實測曾因此量到 ±288 MB 的抖動。
    """
    vals = [v for v in (_nvidia_smi_query("memory.free") for _ in range(max(samples, 1)))
            if v is not None]
    if not vals:
        return None
    vals.sort()
    return vals[len(vals) // 2]


def device_used_mb() -> int | None:
    """目前已用 VRAM（MiB，全機器，含桌面與瀏覽器）。"""
    return _nvidia_smi_query("memory.used")


def vram_budget_mb(safety_margin_mb: int = 800) -> int | None:
    """本次 job 可用的 VRAM 預算（規格書 §9.1.1）。

    ★必須每次 job 開始前重算，不可啟動時量一次★
    瀏覽器開著 Web UI 會吃掉 300–800 MB —— 實測同一台機器在不同時點
    已用量從 998 MB 跳到 1932 MB，差了將近 1 GB。
    """
    free = device_free_mb()
    return None if free is None else max(free - safety_margin_mb, 0)


# ── 子行程進入點 ──────────────────────────────────────────────────────────
def _child_main(stage: str, payload: dict[str, Any], q: mp.Queue,
                extra_env: dict[str, str] | None = None,
                target: tuple[str, str] | None = None,
                fault_log: str | None = None) -> None:
    """子行程實際執行的函式。**torch 只在這裡以下才會被 import。**

    結果與進度都透過 Queue 回傳，不用 return —— Process 沒有回傳值管道，
    且用 Queue 可以在階段執行中就把進度推回父行程。

    `target` —— 父行程查好的 (模組, 函式)。由父行程解析，子行程不必再查一次
      STAGE_REGISTRY（spawn 出來的子行程看不到父行程執行期才加進去的項目）。
    `fault_log` —— ★C 層崩潰時，Python 這一側停在哪一行★（2026-10-11）
      faulthandler 會在 segfault／存取違規／堆積損毀時把**所有執行緒的
      Python 堆疊**寫進這個檔 —— 這是 `0xC0000374` 那類崩潰唯一拿得到的線索
      （try/except 攔不到、Queue 也來不及回報）。
    """
    if fault_log:
        import faulthandler  # noqa: PLC0415

        try:
            # ★檔案要一直開著★ faulthandler 只保存檔案描述子，物件被回收就寫不進去
            _child_main._fault_fp = open(fault_log, "w", encoding="utf-8")  # type: ignore[attr-defined]  # noqa: SIM115
            faulthandler.enable(file=_child_main._fault_fp, all_threads=True)  # type: ignore[attr-defined]
        except OSError:
            pass
    for k, v in CHILD_ENV.items():
        os.environ.setdefault(k, v)
    # ★裝置設定用 setdefault 不行，要直接覆寫★ 父行程可能已經有
    #   CUDA_VISIBLE_DEVICES（例如多卡機器），setdefault 會讓「強制 CPU」失效。
    for k, v in (extra_env or {}).items():
        os.environ[k] = v

    def report(percent: float, message: str = "") -> None:
        """讓階段實作回報進度。失敗不該影響主流程，所以吞掉例外。"""
        try:
            q.put({"type": "progress", "percent": percent, "message": message})
        except Exception:
            pass

    try:
        module_path, func_name = target or STAGE_REGISTRY[stage]
        module = __import__(module_path, fromlist=[func_name])
        result = getattr(module, func_name)(payload, report)

        # 階段結束、行程退出前，先做一次進程內釋放（§9.1.3）。
        # 嚴格說行程馬上就要死了、驅動會全部收回，但這一步能讓
        # 「單一子行程內連續處理多個 chunk」的情境共用同一套釋放邏輯，
        # 也讓峰值統計在回報前就穩定下來。
        import torch  # noqa: PLC0415 — 刻意延遲到此，不可移到模組頂層
        stats = {
            "peak_allocated_mb": round(torch.cuda.max_memory_allocated() / 1024**2)
            if torch.cuda.is_available() else 0,
        }
        q.put({"type": "done", "result": result, "stats": stats})

    except Exception as exc:  # noqa: BLE001 — 任何失敗都要回報給父行程，不能讓子行程默默死掉
        import traceback
        q.put({
            "type": "error",
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
        })


# ── 父行程 API ────────────────────────────────────────────────────────────
def _native_crash_msg(exit_code: int | None) -> str:
    """子行程沒回報就沒了 —— 把退出碼翻成看得懂的原因。

    原本一律回「子行程異常結束，無回報」，使用者與維護者都無從查起。
    退出碼是唯一的線索，一定要帶出來。
    """
    known = {
        -11: "區段錯誤（segfault，通常是 CUDA kernel 出錯）",
        -9: "被作業系統強制終止（多半是記憶體不足）",
        -6: "abort（函式庫的內部檢查失敗）",
        139: "區段錯誤（segfault）",
        137: "被作業系統強制終止（記憶體不足）",
        3221225477: "存取違規（Windows，等同 segfault）",
    }
    # ★退出碼 1 不是 C 層崩潰★（2026-10-11 實測）Windows 的 spawn 會在子行程裡
    #   重新匯入主程式；那一步失敗（例如程式碼有語法錯誤、缺套件）子行程就以 1
    #   結束，連 _child_main 都沒進去。錯誤堆疊印在主控台／日誌，不是「攔不到」。
    if exit_code == 1:
        return ("GPU 子行程還沒開始工作就結束了（退出碼 1）。這通常是子行程載入程式時"
                "出錯（語法錯誤、缺套件），詳細的錯誤堆疊在主控台或日誌輸出裡。")
    why = known.get(exit_code)
    return (f"GPU 子行程異常結束，退出碼 {exit_code}"
            + (f"：{why}" if why else "")
            + "。這是 C 層的崩潰，Python 攔不到，因此沒有錯誤堆疊。")


# ── C 層崩潰的現場保存（2026-10-11）────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 為什麼要存 ★★                                                         ║
# ║                                                                          ║
# ║ S6 偶發的 `0xC0000374`（堆積損毀）追了好幾週，§6.4.16 堵掉一個確定的成因  ║
# ║ 之後，交接檔的結論是「要再往下查得先能重現 —— 下次遇到時當場保留輸入，   ║
# ║ 比事後跑一百次有價值」。但崩潰發生在使用者做歌的時候，CPU 重試一成功，   ║
# ║ 那次的輸入、停在哪一行、做到哪裡，全都沒留下來。                         ║
# ║                                                                          ║
# ║ 所以由程式自己保存：logs/crash/<時間>_<階段>_<裝置>/                      ║
# ║   report.json   階段、退出碼、裝置、payload、崩潰前最後幾則進度訊息      ║
# ║   faulthandler.txt  崩潰當下 Python 停在哪一行（所有執行緒）             ║
# ║   inputs/       payload 指到的輸入檔複本（單檔 ≤ CRASH_COPY_MAX_MB）     ║
# ║                 —— 工作區之後可能被重跑覆寫，複本才保證能重現            ║
# ╚══════════════════════════════════════════════════════════════════════════╝
CRASH_KEEP = 10              # 最多留幾份，舊的自動清掉（只清 logs/crash 底下我們自己寫的）
CRASH_COPY_MAX_MB = 200      # 單一輸入檔超過這個大小就只記路徑不複製
CRASH_RECENT_MSGS = 30       # 保留崩潰前最後幾則進度訊息


def crash_root() -> "Path":
    """崩潰現場的根目錄。測試可用環境變數 KTV_CRASH_DIR 改到暫存資料夾。"""
    from pathlib import Path  # noqa: PLC0415

    env = os.environ.get("KTV_CRASH_DIR")
    if env:
        return Path(env)
    from app.core import config  # noqa: PLC0415 — 延遲 import，本模組頂層保持精簡

    return config.path_of("logs_dir") / "crash"


def _payload_files(payload: Any) -> list[str]:
    """從 payload 裡挑出「是存在的檔案」的字串值（遞迴）。"""
    from pathlib import Path  # noqa: PLC0415

    found: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif isinstance(v, str) and 2 < len(v) < 500:
            try:
                if Path(v).is_file():
                    found.append(v)
            except (OSError, ValueError):
                pass

    walk(payload)
    return list(dict.fromkeys(found))


def save_crash_report(stage: str, payload: dict[str, Any], exit_code: int | None,
                      device: str, recent: list[str], fault_log: str | None) -> str | None:
    """把一次 C 層崩潰的現場存到 logs/crash/。回傳資料夾路徑；存不了回 None。

    ★存不了絕不可以拋例外★ 這是診斷用的附加動作，不能因為它讓 CPU 重試跑不起來。
    """
    import json  # noqa: PLC0415
    import shutil  # noqa: PLC0415
    from datetime import datetime  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    try:
        root = crash_root()
        d = root / f"{datetime.now():%Y%m%d_%H%M%S}_{stage}_{device}"
        n = 2
        while d.exists():
            d = root / f"{datetime.now():%Y%m%d_%H%M%S}_{stage}_{device}_{n}"
            n += 1
        (d / "inputs").mkdir(parents=True)

        copied, too_big = [], []
        for src in _payload_files(payload):
            p = Path(src)
            if p.stat().st_size > CRASH_COPY_MAX_MB * 1024 * 1024:
                too_big.append(src)
                continue
            # 不同資料夾可能有同名檔，前面加序號避免互相覆蓋
            dst = d / "inputs" / f"{len(copied):02d}_{p.name}"
            shutil.copy2(p, dst)
            copied.append({"from": src, "to": f"inputs/{dst.name}"})

        fault = ""
        if fault_log and Path(fault_log).exists():
            fault = Path(fault_log).read_text(encoding="utf-8", errors="replace")
            (d / "faulthandler.txt").write_text(fault, encoding="utf-8")

        (d / "report.json").write_text(json.dumps({
            "stage": stage, "exit_code": exit_code,
            "exit_code_hex": f"0x{exit_code & 0xFFFFFFFF:08X}" if isinstance(exit_code, int) else None,
            "device": device, "explanation": _native_crash_msg(exit_code),
            "recent_progress": recent, "payload": payload,
            "copied_inputs": copied, "not_copied_too_big": too_big,
            "has_python_traceback": bool(fault.strip()),
        }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

        # 只留最近 CRASH_KEEP 份（依資料夾名排序 ＝ 依時間）
        old = sorted(x for x in root.iterdir() if x.is_dir())[:-CRASH_KEEP]
        for x in old:
            shutil.rmtree(x, ignore_errors=True)
        return str(d)
    except Exception:  # noqa: BLE001 — 見上方說明
        return None


def run_stage_isolated(
    stage: str,
    payload: dict[str, Any],
    timeout_s: int = 3600,
    on_progress: Callable[[float, str], None] | None = None,
    device: str = "auto",
    cancel: Any | None = None,
) -> dict[str, Any]:
    """在獨立子行程中執行一個 GPU 階段，回傳結果後行程即銷毀。

    回傳 dict：
      ok               執行成功與否
      result           階段的產出（失敗時為 None）
      error/traceback  失敗原因
      elapsed_s        耗時
      peak_allocated_mb    子行程內 PyTorch 配掉的張量峰值
      peak_device_used_mb  裝置層級的實際佔用峰值（含 CUDA context）
      leaked_mb        子行程結束後仍未歸還的 VRAM（正常應接近 0）

    為什麼用 mp.Process 而不是 mp.Pool：
      單一任務不需要 Pool 的排程；Process 能直接拿到 Queue（Pool 要繞
      Manager）、逾時能明確 terminate/kill，錯誤處理也單純得多。
      「一個階段一個行程、絕不重用」的意圖兩者一致。

    ★必須用 spawn 而非 fork★
      Windows 本來就只支援 spawn。而在 Linux 上 fork 會複製父行程的
      CUDA context，造成父子兩個行程同時持有顯存 —— 那等於完全失去隔離
      的意義。統一寫死 spawn，跨平台行為一致。
    """
    if stage not in STAGE_REGISTRY:
        raise KeyError(f"未註冊的 GPU 階段：{stage}（可用：{list(STAGE_REGISTRY)}）")

    import tempfile  # noqa: PLC0415

    ctx = mp.get_context("spawn")
    q: mp.Queue = ctx.Queue()
    # faulthandler 的輸出檔（見 _child_main）。正常結束時是空的，最後一律刪掉
    fd, fault_log = tempfile.mkstemp(prefix=f"ktv_fault_{stage}_", suffix=".txt")
    os.close(fd)
    recent: list[str] = []          # 崩潰前最後幾則進度訊息（存進崩潰現場）
    proc = ctx.Process(target=_child_main,
                       args=(stage, payload, q, device_env(device),
                             STAGE_REGISTRY[stage], fault_log), daemon=False)

    free_before = device_free_mb()
    peak_device_used = 0
    result_msg: dict[str, Any] | None = None

    t0 = time.perf_counter()
    proc.start()

    # 一邊等子行程、一邊排空 Queue 並取樣裝置 VRAM。
    # 不能先 join 再讀 Queue —— Queue 有緩衝上限，塞滿時子行程會卡在 put()
    # 而父行程卡在 join()，直接死結。
    deadline = t0 + timeout_s
    while True:
        if free_before is not None:
            free_now = device_free_mb()
            if free_now is not None:
                peak_device_used = max(peak_device_used, free_before - free_now)

        # ★取消檢查放在這裡最划算★ 這個迴圈本來就每 0.2 秒醒一次，
        #   而下面的收屍流程（terminate → kill → join）本來就寫好了 ——
        #   取消只是「提早跳出迴圈」，不需要另一套終止邏輯。
        if cancel is not None and cancel.is_set():
            result_msg = {"type": "cancelled"}
            break

        try:
            msg = q.get(timeout=0.2)
        except queue.Empty:
            msg = None

        if msg:
            if msg["type"] == "progress":
                recent.append(f"{msg['percent']:.1f}% {msg.get('message', '')}")
                del recent[:-CRASH_RECENT_MSGS]
                if on_progress:
                    on_progress(msg["percent"], msg.get("message", ""))
            else:  # done | error
                result_msg = msg
                break

        if not proc.is_alive() and msg is None:
            break  # 子行程死了且 Queue 已空 —— 通常是被 OOM killer 或 crash 帶走
        if time.perf_counter() > deadline:
            result_msg = {"type": "error", "error": f"逾時（{timeout_s}s）", "traceback": ""}
            break

    # 收屍：先禮貌 terminate，不理會就 kill。
    # 一定要 join，否則子行程變殭屍、VRAM 不會歸還。
    if proc.is_alive():
        proc.terminate()
        proc.join(timeout=10)
    if proc.is_alive():
        proc.kill()
        proc.join(timeout=5)
    proc.join()
    elapsed = time.perf_counter() - t0

    # 洩漏偵測（§9.1.6）：子行程已回收，free 應該回到基準值。
    # 驅動歸還顯存有短暫延遲，量測前給它一點時間。
    leaked_mb = None
    if free_before is not None:
        time.sleep(0.5)
        free_after = device_free_mb()
        if free_after is not None:
            leaked_mb = free_before - free_after

    ok = bool(result_msg and result_msg["type"] == "done")

    # ★取消要與錯誤分開回報★ 否則上層只看到「子行程異常結束，無回報」，
    #   會把使用者的主動取消寫成一筆失敗紀錄。
    was_cancelled = bool(result_msg and result_msg["type"] == "cancelled")

    # ★C 層崩潰 → 保存現場★ 判準與下面的 CPU 重試相同：沒回報就沒了、
    #   不是使用者取消。逾時（result_msg 有值）不算 —— 那是另一種問題。
    crash_dir = None
    if (not ok and not was_cancelled and result_msg is None
            and not (cancel is not None and cancel.is_set())):
        crash_dir = save_crash_report(stage, payload, proc.exitcode, device, recent, fault_log)
    # ★崩潰後檔案可能還被佔著一下子★（Windows 錯誤回報收尾時仍開著崩潰行程的
    #   檔案控制代碼）—— 刪不掉就等一下再試，真的不行就留在系統暫存資料夾
    for _ in range(20):
        try:
            os.unlink(fault_log)
            break
        except FileNotFoundError:
            break
        except OSError:
            time.sleep(0.1)

    # ── native crash 的退路：改用 CPU 重跑一次 ──────────────────────
    #   `result_msg is None` 代表子行程連錯誤都來不及回報就沒了 ——
    #   那是 C 層的崩潰（CUDA kernel 出錯、驅動狀態壞掉），Python 的
    #   try/except 攔不到，也沒有 traceback 可看。
    #
    #   ★這種崩潰無法在程式裡根除，但可以不讓它毀掉整首歌★
    #   實測《告白氣球》在連續跑過幾輪 GPU 子行程後偶發一次，重跑就好了。
    #   CPU 路徑沒有 CUDA 驅動可崩，是可靠的退路 —— 慢，但會有成品。
    #   只在「真的沒回報」時重試：逾時（會更慢）、使用者取消、
    #   子行程自己回報的 Python 例外（重跑也是一樣的結果）都不重試。
    if (not ok and not was_cancelled and result_msg is None
            and device != "cpu"
            and not (cancel is not None and cancel.is_set())):
        if on_progress:
            on_progress(0, f"GPU 子行程異常結束（退出碼 {proc.exitcode}），改用 CPU 重試")
        retry = run_stage_isolated(stage, payload, timeout_s=timeout_s,
                                   on_progress=on_progress, device="cpu",
                                   cancel=cancel)
        retry["retried_on_cpu"] = True
        retry["gpu_exit_code"] = proc.exitcode
        # GPU 那次的現場；CPU 那次若也崩，它自己的在 retry["crash_dir"]
        retry["gpu_crash_dir"] = crash_dir
        return retry
    return {
        "ok": ok,
        "cancelled": was_cancelled,
        "stage": stage,
        "result": result_msg.get("result") if ok else None,
        "error": None if ok else (
            "已取消" if was_cancelled
            else (result_msg or {}).get("error", _native_crash_msg(proc.exitcode))),
        "traceback": None if ok else (result_msg or {}).get("traceback", ""),
        "elapsed_s": round(elapsed, 1),
        "peak_allocated_mb": (result_msg or {}).get("stats", {}).get("peak_allocated_mb", 0) if ok else 0,
        "peak_device_used_mb": peak_device_used,
        "vram_free_before_mb": free_before,
        "leaked_mb": leaked_mb,
        "exit_code": proc.exitcode,
        "crash_dir": crash_dir,
    }
