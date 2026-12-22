"""本機檔案相關：開資料夾、原生檔案對話框、伺服器端檔案瀏覽、讀歌詞檔、台語判斷、硬碟儀表板與清理（規格書 §7.2、§9.4）。

2026-10-11 自 app/web/main.py 原樣搬出（3700 行的單檔拆成五個 router），
函式本體一字未改。對 `app.web.main` 的屬性賦值會同步到這裡（見 main.py 的
_MainModule），所以既有測試的 monkeypatch 照樣攔得到。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from app.core import config, model_registry
from app.core.jobstore import JobStore
from app.core.lyrics.manual import SIDECAR_EXT, find_sidecar, read_lyrics_text
from app.core.pipeline.s8_render import BG_FOOTAGE_DIR
from app.core.pipeline.s1_ingest import MEDIA_EXT
from app.web import models_mgr
from app.web.worker import worker, workspace_of
from app.web.routes.jobs import _delete_targets, _outputs_of

router = APIRouter()
ROOT = config.ROOT


# ── 檔案瀏覽（伺服器端）─────────────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 為什麼要有伺服器端的檔案瀏覽器 ★★（2026-09-05）                       ║
# ║                                                                          ║
# ║ 規格書 §7.2 寫「拖放區 ＋ 檔案選擇 ＋ 資料夾選擇」，但**瀏覽器的 file    ║
# ║ input 與拖放事件都給不出絕對路徑**（安全限制，只給檔名與內容）。而       ║
# ║ 後端的 `Pipeline` 要的是路徑。                                           ║
# ║                                                                          ║
# ║ 唯一不上傳檔案的作法，就是讓使用者在**伺服器的檔案系統**上瀏覽 ——        ║
# ║ 而伺服器就是他自己的電腦。上傳一整個資料夾的影片（動輒好幾 GB）只為了    ║
# ║ 讓後端讀得到路徑，對本機工具是荒謬的。                                   ║
# ║                                                                          ║
# ║ 這個端點會列出本機檔案系統 —— 這正是 `serve()` 只綁 127.0.0.1 的理由。   ║
# ╚══════════════════════════════════════════════════════════════════════════╝
# ── 硬碟儀表板與清理（§9.4）────────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 分類的依據是「刪了會怎樣」，不是檔案大小 ★★                          ║
# ║                                                                          ║
# ║ 使用者看儀表板只想知道一件事：**哪些可以刪、刪了要付什麼代價**。         ║
# ║ 所以每一類都直接標出後果，而不是列一堆檔名讓人自己判斷。                 ║
# ║   · instrumental.flac  重壓的音軌來源，刪了要重跑 3–5 分鐘人聲分離        ║
# ║   · vocals.flac        只有 S6 對齊用得到，波形已另存 waveform.json      ║
# ║   · preview.mp4        只給 Web UI 預覽，缺了會自動重生                  ║
# ║   · source.*           yt-dlp 來源刪了要重下載，本機檔案則本來就還在      ║
# ║   · 其他               lyrics/waveform/job/meta/ass —— 全部必留          ║
# ╚══════════════════════════════════════════════════════════════════════════╝
_TEMP_NAMES = {"vocals.flac", "preview.mp4"}
# 主唱／和聲兩軌（§4.4.3）與 vocals.flac 同一類：從人聲軌拆出來的，刪了要用時再拆
_VOCAL_NAMES = {"vocals.flac", "vocals_lead.flac", "vocals_backing.flac"}
# S3 的原始伴奏（§4.4.3）與 instrumental.flac 同一類：刪了要重跑人聲分離
_HEAVY_NAMES = {"instrumental.flac", "instrumental.s3.flac"}


def _classify(f: Path) -> str:
    # 樣式設定頁點背景卡片時做的背景預覽底片（2026-10-05）：與 preview.mp4 同一類，
    # 刪了只是下次點那張卡要再等幾秒
    if f.parent.name == BG_FOOTAGE_DIR:
        return "preview"
    if f.name in _VOCAL_NAMES:
        return "vocals"
    if f.name in _TEMP_NAMES:
        return "preview"
    if f.name in _HEAVY_NAMES:
        return "instrumental"
    if f.stem == "source":
        return "source"
    if f.suffix.lower() == ".wav":       # 中途暫存，正常流程不該留下
        return "preview"
    return "other"


def _registered_repos() -> set[str]:
    """`models_registry.yaml` 裡登錄的所有 HuggingFace repo。

    ★設定頁的兩個模型數字必須用同一份來源★ 磁碟統計（`/api/disk`）與模型
      管理區（`/api/models`）各自算各自的，就會出現「AI 模型 28.1 GB」對上
      「本專案登錄的模型已佔用 18.1 GB」這種對不起來的畫面。
    """
    # ★含使用者從設定頁新增的模型★（2026-09-24）否則新增的 ASR 下載後，
    #   會被磁碟統計歸到「其他工具留下的」那一堆
    return model_registry.all_repos()


def _dir_bytes(root: Path) -> tuple[int, int]:
    """回傳 (總位元組, 檔案數)。目錄不存在回 (0, 0)。"""
    total = n = 0
    if root.exists():
        for f in root.rglob("*"):
            if f.is_file():
                total += f.stat().st_size
                n += 1
    return total, n


# ★同步函式（def）★（2026-10-22 /simplify）裡面沒有 await，卻要走遍工作區每一個檔案——寫成 async def 會卡住
#   整個事件迴圈，製作中的 WebSocket 進度推送跟著停。def 由 FastAPI 丟到執行緒池（同 /api/system/checks）
@router.get("/api/disk")
def disk_usage() -> dict[str, Any]:
    """硬碟使用狀況（§9.4 的儀表板）。"""
    import shutil  # noqa: PLC0415

    ws_root = config.path_of("workspace_dir")
    out_root = Path(config.path_of("output_dir")).resolve()
    buckets = {k: 0 for k in ("instrumental", "vocals", "preview", "source", "other")}
    songs = 0
    # 壓到「預設輸出區以外」的成品（§7.3 的輸出資料夾是每首各自指定的）。
    # 順便在這個迴圈裡收集 —— 工作區只掃一次，也共用同一條
    # 「底線開頭的不是工作區」規則。
    elsewhere: list[Path] = []
    if ws_root.exists():
        for d in ws_root.iterdir():
            if not d.is_dir() or d.name.startswith("_"):
                continue
            songs += 1
            for f in d.rglob("*"):
                if f.is_file():
                    buckets[_classify(f)] += f.stat().st_size
            st = JobStore.load(d)
            elsewhere += [f for f in _outputs_of(st.job if st else None)
                          if out_root not in f.parents]

    # ★模型有兩個家，兩邊都要算★ 只算 AI模型/ 的話，儀表板會說「AI 模型
    #   1.6 GB」，可是模型管理區列出來的總和是 12.4 GB —— 差的 10.8 GB
    #   全在 HuggingFace 快取裡（辨識與對齊模型刻意放那裡，見 models_mgr.py）。
    #   兩個數字對不起來，使用者只會覺得其中一個在騙人。
    models_local, _ = _dir_bytes(config.path_of("models_dir"))
    hf_bytes = hf_known = 0
    hf_path = None
    try:
        from huggingface_hub import constants, scan_cache_dir  # noqa: PLC0415

        cache = scan_cache_dir()
        hf_bytes = cache.size_on_disk
        hf_path = str(constants.HF_HUB_CACHE)
        # ★HF 快取要再拆一層：本專案登錄的 vs 其他工具留下的★（2026-09-17）
        #   使用者回報這一頁的「AI 模型 28.1 GB」與模型區的「本專案登錄的模型
        #   已佔用 18.1 GB」對不起來。兩個數字都沒錯，算的範圍不同 ——
        #   差的 10 GB 是快取裡不在本專案登錄清單內的 repo（早期試用過、
        #   或別的專案留下的）。不拆開的話，使用者只會覺得其中一個在騙人。
        known = _registered_repos()
        hf_known = sum(r.size_on_disk for r in cache.repos if r.repo_id in known)
    except Exception:  # noqa: BLE001 — 沒有快取目錄就當 0
        pass
    out_bytes, out_files = _dir_bytes(out_root)
    # ★自訂輸出資料夾**只加那幾支成品檔，絕不掃整個資料夾**★（2026-09-17）
    #   使用者的輸出資料夾是隨手挑的（這次是 `D:/Downloads/555`），
    #   完全可能就選在 `Downloads` 本身 —— 整個 rglob 下去，幾萬個跟本工具
    #   無關的檔案會被算成「輸出成品」，數字灌水，設定頁還要等它掃完。
    #   只加 `_outputs_of()` 認得的那幾支，數字才是「這個工具產出的東西」。
    for f in dict.fromkeys(elsewhere):        # 去重，順序不重要但保持穩定
        try:
            out_bytes += f.stat().st_size
            out_files += 1
        except OSError:                       # 統計期間被刪掉
            continue
    logs_bytes, _ = _dir_bytes(config.path_of("logs_dir"))

    try:
        du = shutil.disk_usage(str(ws_root if ws_root.exists() else Path.cwd()))
        drive = {"total": du.total, "free": du.free,
                 "root": str(Path(ws_root).resolve().anchor)}
    except OSError:
        drive = None

    return {
        "workspace": {"buckets": buckets, "songs": songs,
                      "total": sum(buckets.values()), "path": str(ws_root)},
        # `hf_known` ＋ `local` 就是模型管理區那個「本專案登錄的模型已佔用」，
        # 兩個區塊的數字要能互相對得上（見上方 hf_known 的說明）。
        "models": {"total": models_local + hf_bytes,
                   "local": models_local, "hf_cache": hf_bytes,
                   "hf_known": hf_known, "hf_other": max(hf_bytes - hf_known, 0),
                   "path": str(config.path_of("models_dir")), "hf_path": hf_path},
        # `path` 是預設輸出區；`elsewhere` 是壓到別的資料夾去的成品支數 ——
        # 沒有它，使用者打開 `輸出/` 只看到三個檔案，卻被告知「五個檔案」。
        "outputs": {"total": out_bytes, "files": out_files,
                    "path": str(out_root), "elsewhere": len(set(elsewhere))},
        "logs": {"total": logs_bytes},
        "drive": drive,
        "reclaimable": {
            # 「可安全刪除」＝ 刪了不影響任何既有功能，需要時能重生
            "temp": buckets["vocals"] + buckets["preview"],
            # 進階：連重壓的音軌與原始來源一起刪，代價是重跑 AI／重下載
            "all_intermediate": (buckets["vocals"] + buckets["preview"]
                                 + buckets["instrumental"] + buckets["source"]),
        },
    }


def _cleanup_targets(scope: str) -> list[Path]:
    """算出某個清理範圍會刪到哪些檔案。★只回傳工作區與 logs 底下的檔案★

    成品目錄一律不在範圍內 —— 那是不可重生的東西，清理鈕不該碰得到它。
    """
    if scope not in ("temp", "logs", "all_intermediate"):
        raise HTTPException(400, f"未知的清理範圍：{scope}")

    out: list[Path] = []
    if scope == "logs":
        days = int((config.load().get("retention", {}) or {}).get("log_retention_days", 30))
        cutoff = time.time() - days * 86400
        root = config.path_of("logs_dir")
        for f in root.rglob("*") if root.exists() else []:
            # ★failures.jsonl 是一直往後追加的單一檔案★ 整支刪掉會連今天的
            #   紀錄一起沒了，所以按 mtime 判斷的只針對「其他」日誌檔。
            if f.is_file() and f.name != "failures.jsonl" and f.stat().st_mtime < cutoff:
                out.append(f)
        return out

    keep = {"instrumental", "source"} if scope == "temp" else set()
    ws_root = config.path_of("workspace_dir")
    for d in ws_root.iterdir() if ws_root.exists() else []:
        # ★底線開頭的不是工作區★ `_下載暫存` 放的是**還沒開始處理的輸入**，
        #   不是中間產物 —— 誤刪等於刪掉使用者排隊要做的素材。
        #   （/api/disk 的統計也用同一條規則，兩邊要一致。）
        if not d.is_dir() or d.name.startswith("_"):
            continue
        for f in d.rglob("*"):
            if not f.is_file():
                continue
            kind = _classify(f)
            if kind == "other" or kind in keep:
                continue
            out.append(f)
    return out


@router.get("/api/disk/cleanup-preview")
async def cleanup_preview(scope: str = "temp") -> dict[str, Any]:
    """清理前先列出會刪什麼（沿用工作區刪除的同一套「先看後刪」原則）。"""
    files = _cleanup_targets(scope)
    files.sort(key=lambda f: f.stat().st_size, reverse=True)
    return {
        "scope": scope,
        "count": len(files),
        "bytes": sum(f.stat().st_size for f in files),
        "files": [{"name": f"{f.parent.name}/{f.name}", "bytes": f.stat().st_size}
                  for f in files[:100]],
    }


@router.post("/api/disk/cleanup")
async def cleanup_run(payload: dict[str, Any]) -> dict[str, Any]:
    """執行清理。★正在製作中的那首完全跳過★

    跑到一半的工作區裡有 ffmpeg／GPU 子行程開著的檔案，抽掉只會讓它以
    奇怪的方式失敗 —— 跟刪工作區是同一條規則。
    """
    scope = str(payload.get("scope") or "temp")
    running = worker.current_song_id()
    # workspace_of() 找不到會回 None（例如工作區剛被刪掉），不能直接 .resolve()
    _wd = workspace_of(running) if running else None
    running_dir = _wd.resolve() if _wd else None
    freed = 0
    removed = 0
    skipped: list[str] = []
    failed: list[str] = []
    for f in _cleanup_targets(scope):
        # ★製作中那一首的檔案完全不碰★ 跑到一半的工作區裡有 ffmpeg／GPU
        #   子行程開著的檔案，抽掉只會讓它以奇怪的方式失敗。
        #   比對整個工作區目錄而不是 parent.name —— 巢狀檔案的父目錄
        #   不是 song_id，只比名字會漏掉它們。
        if running_dir is not None and running_dir in f.resolve().parents:
            if running not in skipped:
                skipped.append(running)
            continue
        try:
            size = f.stat().st_size
            # ★這裡刻意不走資源回收桶★ 磁碟清理的目的就是把空間拿回來，
            #   進了回收桶等於什麼都沒清 —— 那是自相矛盾的功能。
            #   判準見 app/core/trash.py 的模組說明。
            f.unlink()
            freed += size
            removed += 1
        except OSError as exc:
            # ★刪不掉不能靜靜跳過★ 檔案被佔用時使用者會看到「清了 0 MB」
            #   卻不知道為什麼；逐筆回報才查得下去。
            failed.append(f"{f.parent.name}/{f.name}：{exc.strerror or exc}")
    return {"ok": True, "scope": scope, "removed": removed,
            "freed": freed, "skipped": skipped, "failed": failed}


def _focus_explorer(folder_name: str, timeout_s: float = 2.5) -> bool:
    """把剛開的檔案總管視窗提到最前面。回傳有沒有成功。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ Windows 不讓「背景程序」搶前景焦點 ★★（2026-09-14 使用者回報）    ║
    ║                                                                      ║
    ║ 症狀：在製作頁按 📁，檔案總管確實開了，但**不會跳到最前面** ——      ║
    ║ 只在工作列閃爍，要自己點一下才看得到。                               ║
    ║                                                                      ║
    ║ 成因不是程式壞掉，是系統的防護：前景視窗是瀏覽器，而執行              ║
    ║ `os.startfile()` 的是我們的 Python 伺服器（背景程序）。Windows 只在  ║
    ║ 以下情況才准一個程序設定前景視窗：它自己就是前景程序、它是被前景     ║
    ║ 程序啟動的、使用者剛剛有輸入、或目前沒有前景視窗。我們一條都不符。   ║
    ║                                                                      ║
    ║ 標準繞法：先用 `AttachThreadInput` 把自己的執行緒附到**目前前景      ║
    ║ 執行緒**上 —— 兩個執行緒共用輸入狀態後，我們就「算是」前景的一部分， ║
    ║ `SetForegroundWindow` 才會被接受。用完必須解除附加，否則兩邊的輸入   ║
    ║ 佇列會一直綁在一起。                                                 ║
    ║                                                                      ║
    ║ ★失敗不算錯★ 視窗本來就已經開了，提不到前面只是少一點方便；          ║
    ║   這個函式一律吞掉例外，不讓它影響 API 的回應。                       ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        found: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum(hwnd, _lparam):  # noqa: ANN001, ANN202
            if not u32.IsWindowVisible(hwnd):
                return True
            # ★認類別名不能只認標題★ CabinetWClass 才是檔案總管的視窗；
            #   標題相同的其他視窗（例如同名的編輯器分頁）不該被搶過來。
            cls = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(hwnd, cls, 64)
            if cls.value != "CabinetWClass":
                return True
            n = u32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(hwnd, buf, n + 1)
            # ★標題不是純資料夾名★（2026-09-14 實測）Windows 11 會加後綴：
            #   「周杰倫_Jay_Chou_七里香_Orange_Jasmine - 檔案總管」
            #   所以精確比對永遠找不到。用「開頭相符」涵蓋兩種寫法，
            #   又不會把「某資料夾名的子字串」誤認成同一個視窗。
            title = buf.value
            if title == folder_name or title.startswith(folder_name + " - "):
                found.append(hwnd)
                return False          # 找到就停止列舉
            return True

        # explorer 開視窗要一點時間，輪詢到逾時為止
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and not found:
            u32.EnumWindows(_enum, 0)
            if found:
                break
            time.sleep(0.08)
        if not found:
            return False

        hwnd = found[0]
        fg = u32.GetForegroundWindow()
        tid_fg = u32.GetWindowThreadProcessId(fg, None) if fg else 0
        tid_me = k32.GetCurrentThreadId()
        attached = bool(tid_fg) and bool(u32.AttachThreadInput(tid_me, tid_fg, True))
        try:
            u32.ShowWindow(hwnd, 9)          # SW_RESTORE：最小化的話先還原
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                u32.AttachThreadInput(tid_me, tid_fg, False)
        return True
    except Exception:  # noqa: BLE001 — 提不到前面不是錯，視窗已經開了
        return False


@router.post("/api/reveal")
def reveal(payload: dict[str, Any]) -> dict[str, Any]:
    """在檔案總管裡開啟工作區或成品所在資料夾（§7.4 的 📁）。

    ★路徑不可以由前端指定★ 只收 song_id ＋ 要開哪一個，實際路徑一律
      在後端算出來並驗證落在允許的根目錄底下 —— 否則這支端點等於
      「叫本機開啟任意路徑」。

    ★這是同步函式（`def` 不是 `async def`）★ 開完之後要輪詢等檔案總管的
      視窗出現（見 `_focus_explorer`），寫成 async 會卡住整個事件迴圈。
      FastAPI 會把同步 handler 丟到執行緒池 —— 與 `/api/pick` 同一個理由。
    """
    song_id = str(payload.get("song_id") or "")
    what = str(payload.get("what") or "output")

    # ★`*_root` 不吃 song_id —— 路徑完全由後端決定★（2026-09-18）
    #   製作頁那兩顆資料夾鈕在還沒做過任何一首時也要能按。這裡刻意
    #   **不接受前端傳來的資料夾**（輸出資料夾是 `#outDir` 輸入框的暫存值，
    #   收下它這支端點就等於「叫本機開啟任意路徑」）—— 一律開設定裡的根目錄。
    #   要開「壓到別的資料夾那一首」的成品，前端改帶那首的 song_id 進來。
    roots = {"output_root": "output_dir", "workspace_root": "workspace_dir"}
    select: Path | None = None          # 開了資料夾之後要選取的檔案
    if what in roots:
        root = Path(config.path_of(roots[what]))
        root.mkdir(parents=True, exist_ok=True)         # 還沒做過歌時它可能不存在
        target = root
    else:
        wd, _inner, outputs = _delete_targets(song_id)  # 內含 song_id 的安全驗證
        target = wd
        if what == "output":
            if not outputs:
                raise HTTPException(404, "這首還沒有成品檔")
            target = outputs[0].parent
            # ★選取這首的成品檔★（2026-10-13 使用者要求）輸出資料夾裡一堆 mkv，
            #   只開資料夾還得自己找；outputs[0] 是成品本身（_outputs_of 排在第一個）
            select = outputs[0]

    if sys.platform != "win32":
        raise HTTPException(501, "只有 Windows 支援直接開啟資料夾")
    try:
        if select is not None:
            _explorer_select(select)
        else:
            os.startfile(str(target))  # noqa: S606 — 路徑已驗證在允許的根目錄底下
    except OSError as exc:
        raise HTTPException(500, f"開啟失敗：{exc}") from exc
    # 開起來了還不夠 —— 背景程序開的視窗不會自己跳到前面（見 _focus_explorer）。
    #   /select 開的視窗標題一樣是資料夾名，同一支找得到
    return {"ok": True, "path": str(target), "selected": str(select) if select else None,
            "focused": _focus_later(target.name)}


def _focus_later(folder_name: str) -> str:
    """在背景把檔案總管視窗提到前面，★不讓 API 等它★（2026-10-20 使用者回報「按下去要等一下」）。

    `_focus_explorer` 要輪詢等視窗出現（最多 2.5 秒），原本 API 等它做完才回應 —— 網頁上的按鈕就一直
    處在「處理中」。視窗開不開、提不提得到前面都不影響回應內容，所以丟到背景執行緒，馬上回「background」。
    """
    import threading  # noqa: PLC0415

    threading.Thread(target=_focus_explorer, args=(folder_name,), daemon=True, name="focus-explorer").start()
    return "background"


def _explorer_select(path: Path) -> None:
    """開啟檔案所在的資料夾，並在檔案總管裡選取（反白）那個檔案。

    ★命令列要整串交給 explorer 自己解析★ `explorer /select,"D:\\路徑\\檔名.mkv"`：
      引號只包路徑、不能包住 `/select,`。用 subprocess 的串列寫法時 Python 會把
      整個 `/select,D:\\...` 包進一對引號（路徑有空白就會），explorer 認不得，
      只會開「文件」資料夾 —— 所以這裡傳一整串字串。路徑來自 _outputs_of
      （已驗證在允許的根目錄底下），Windows 的路徑本來就不能含 `"`。
    ★explorer 的結束代碼不可信★ 成功開了視窗也常回 1，所以不檢查回傳值、不等它結束。

    ★先用 shell 的 SHOpenFolderAndSelectItems★（2026-10-20 使用者回報「按下去要等一下才打開」）
      它請「已經在跑的檔案總管」開，不另外啟動一個 explorer.exe 行程。實測（scripts/measure_reveal_speed.py）：
        資料夾還沒開　explorer /select 到視窗出現 519–569 ms；這個 372–511 ms（剩下的是檔案總管自己畫視窗）
        資料夾已經開著　explorer /select 會★再開一個新視窗★（按幾次就幾個）；這個 7 ms 直接在原視窗選到檔案
      要在呼叫的執行緒初始化 COM（FastAPI 的執行緒池），失敗就退回 explorer /select。
    """
    import subprocess  # noqa: PLC0415

    if sys.platform == "win32":
        try:
            import ctypes  # noqa: PLC0415
            from ctypes import wintypes  # noqa: PLC0415

            s32, ole = ctypes.windll.shell32, ctypes.windll.ole32
            s32.ILCreateFromPathW.restype = ctypes.c_void_p
            s32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
            s32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD]
            s32.ILFree.argtypes = [ctypes.c_void_p]
            # COINIT_APARTMENTTHREADED。★成功（S_OK／S_FALSE）才配對 CoUninitialize★（2026-10-22 code-review）
            #   這是 FastAPI 執行緒池的執行緒、會被別的請求重用 —— 不還原的話它一直是 STA，
            #   之後要 MTA 的程式在同一條執行緒上會拿到 RPC_E_CHANGED_MODE
            hr = ole.CoInitializeEx(None, 2)
            try:
                pidl = s32.ILCreateFromPathW(str(path))
                if pidl:
                    try:
                        if s32.SHOpenFolderAndSelectItems(pidl, 0, None, 0) == 0:
                            return
                    finally:
                        s32.ILFree(pidl)
            finally:
                if hr in (0, 1):
                    ole.CoUninitialize()
        except Exception:  # noqa: BLE001 — 任何一步不行都退回 explorer /select
            pass
    subprocess.Popen(f'explorer /select,"{path}"')  # noqa: S602,S607


def _model_dir_of(key: str) -> Path | None:
    """某個模型在磁碟上的目錄。找不到、沒有下載來源、或還沒下載時回 None。

    ★key 只拿去比對，絕不接到路徑上★ 與 `models_mgr.delete_stale_dir()`
      同一個原則：名稱來自前端，直接串進路徑等於開放任意目錄。這裡改成
      在 `models_registry.yaml`（模型的單一事實來源，與 `/api/models` 讀的
      是同一份）裡找，找不到就是找不到。
    """
    hit = model_registry.find(key)          # 內建 ＋ 使用者新增的，同一份清單
    if hit is None:
        return None
    kind, m = hit
    if models_mgr.is_file_model(kind, m):
        # 分離模型全放在同一個資料夾（§9.1.7）
        d = config.path_of("models_dir") / models_mgr.SEPARATION_DIR_NAME
        return d if d.is_dir() else None
    if m.get("repo"):
        # ASR 與對齊模型刻意走 HuggingFace 快取，不放進 AI模型/
        _installed, _size, where = models_mgr.hf_repo_info(m["repo"])
        return Path(where) if where else None
    return None          # WhisperX／MFA 這類沒有 repo 的


@router.post("/api/models/reveal")
def reveal_model(payload: dict[str, Any]) -> dict[str, Any]:
    """在檔案總管開啟某個模型（或殘留目錄）所在的資料夾。

    Body：`{key}` 指模型登錄檔裡的 id；`{stale}` 指殘留目錄的名稱。

    ★與 `/api/reveal` 同一套規矩★ 路徑一律在後端算、前端只給識別碼；
      而且是同步函式（`def`）—— 開完要輪詢等檔案總管的視窗出現，
      寫成 `async def` 會卡住整個事件迴圈。
    """
    key = str(payload.get("key") or "")
    stale = str(payload.get("stale") or "")
    hf = str(payload.get("hf") or "")

    if hf:
        # HuggingFace 快取裡那些「不在本專案登錄清單內」的模型。
        # ★一樣不碰前端給的字串★ `hf_repo_info()` 是在 `scan_cache_dir()`
        #   掃出來的 repo 清單裡比對，比不到就回 None。
        _installed, _size, where = models_mgr.hf_repo_info(hf)
        if not where:
            raise HTTPException(404, f"HuggingFace 快取裡找不到：{hf}")
        target = Path(where)
    elif stale:
        # ★只認 stale_dirs() 自己列出來的★ 與 delete_stale_dir() 相同的比對法
        row = next((r for r in models_mgr.stale_dirs() if r["name"] == stale), None)
        if row is None:
            raise HTTPException(404, f"找不到這個殘留目錄：{stale}")
        target = Path(row["path"])
    elif key:
        target = _model_dir_of(key)
        if target is None:
            raise HTTPException(404, "這個模型沒有本機目錄（可能尚未下載，或本來就沒有下載來源）")
    else:
        raise HTTPException(400, "要給 key、stale 或 hf")

    if not target.is_dir():
        raise HTTPException(404, f"資料夾不存在：{target}")
    if sys.platform != "win32":
        raise HTTPException(501, "只有 Windows 支援直接開啟資料夾")
    try:
        os.startfile(str(target))  # noqa: S606 — 路徑由登錄檔算出，不是前端給的
    except OSError as exc:
        raise HTTPException(500, f"開啟失敗：{exc}") from exc
    return {"ok": True, "path": str(target),
            "focused": _focus_later(target.name)}


@router.get("/api/browse")
async def browse(path: str = "") -> dict[str, Any]:
    """列出目錄內容。`path` 空字串時回傳磁碟機／家目錄等起點。"""
    import string

    def roots() -> list[dict[str, str]]:
        out = [{"name": "家目錄", "path": str(Path.home())},
               {"name": "專案資料夾", "path": str(ROOT)}]
        if sys.platform == "win32":
            out += [{"name": f"{d}:\\", "path": f"{d}:/"}
                    for d in string.ascii_uppercase
                    if Path(f"{d}:/").exists()]
        return out

    if not path:
        return {"path": "", "parent": None, "roots": roots(), "dirs": [], "files": []}

    p0 = Path(path)
    # ★也要接受「單一檔案的路徑」★ 使用者貼一支檔案的完整路徑是很自然的
    #   操作。回 400 的話前端只能自己硬湊一筆，於是**同名歌詞檔就偵測不到**，
    #   明明配得起來卻顯示「缺歌詞檔」。改為列出它所在的資料夾，並用
    #   `selected` 指出是哪一支。
    selected: str | None = None
    if p0.is_file():
        selected = p0.as_posix()
        d = p0.parent
    else:
        d = p0
    if not d.is_dir():
        raise HTTPException(400, f"找不到這個路徑：{path}")

    dirs: list[dict[str, str]] = []
    files: list[dict[str, Any]] = []
    try:
        for entry in sorted(d.iterdir(), key=lambda x: x.name.lower()):
            try:
                if entry.is_dir():
                    if not entry.name.startswith((".", "$")):
                        dirs.append({"name": entry.name, "path": entry.as_posix()})
                elif entry.suffix.lower() in MEDIA_EXT:
                    side = find_sidecar(entry)
                    files.append({"name": entry.name, "path": entry.as_posix(),
                                  "size_mb": round(entry.stat().st_size / 1024**2, 1),
                                  "lyrics": side.name if side else None})
            except OSError:
                continue          # 權限不足的項目略過，不要讓整個列表失敗
    except PermissionError as exc:
        raise HTTPException(403, f"沒有權限讀取：{path}") from exc

    return {"path": d.as_posix(), "parent": str(d.parent.as_posix()) if d.parent != d else None,
            "roots": roots(), "dirs": dirs, "files": files, "selected": selected}


@router.get("/api/pick")
def pick_native(kind: str = "files", initial: str = "",
                filetype: str = "media") -> dict[str, Any]:
    """叫出 **Windows 原生**的檔案／資料夾選擇對話框（見 `native_dialog.py`）。

    `kind` = file｜files｜dir，`filetype` = media｜background｜lyrics｜any。

    ★這是同步函式（`def` 不是 `async def`）★ FastAPI 會把同步 handler 丟到
      執行緒池，所以「等使用者選檔」不會卡住整個事件迴圈 —— 期間其他請求
      與 WebSocket 進度推送照常運作。寫成 async 的話整台伺服器會停住。
    """
    import subprocess  # noqa: PLC0415

    if kind not in ("file", "files", "dir"):
        raise HTTPException(400, "kind 只能是 file、files 或 dir")
    try:
        r = subprocess.run(
            [sys.executable, "-m", "app.web.native_dialog", kind, initial, filetype],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            # 對話框開著時使用者可能去忙別的；給足時間但不能無限等，
            # 否則忘了關的話那條執行緒就永遠回不來
            timeout=600)
    except subprocess.TimeoutExpired:
        raise HTTPException(408, "選擇對話框逾時（10 分鐘沒有動作）") from None

    out = (r.stdout or "").strip().splitlines()
    for line in reversed(out):          # 取最後一行，避開任何雜訊輸出
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if data.get("error"):
            raise HTTPException(500, f"無法開啟選擇對話框：{data['error']}")
        return {"paths": data.get("paths", [])}
    raise HTTPException(500, f"選擇對話框沒有回傳結果：{(r.stderr or '')[-300:]}")


# 讀歌詞檔內容的上限。一首歌的歌詞撐死幾 KB，這個值只是用來擋住
# 「選到一支幾百 MB 的檔」——那多半是選錯了，而不是真的要讀進來。
LYRICS_PREVIEW_MAX_BYTES = 512 * 1024


@router.get("/api/lyrics-file")
def read_lyrics_file(path: str) -> dict[str, Any]:
    """讀一份歌詞檔的**原始文字**，給製作頁的「貼上框」帶內容用（§7.2）。

    ★為什麼需要這支★（2026-09-18 使用者要求）
      原本選完歌詞檔只會顯示檔名，使用者看不到裡面到底是什麼 ——
      而歌詞檔常常有多餘的空行、標題行、或根本選錯檔。把內容帶進貼上框
      之後，送出前就能確認與修改。

    ★路徑由前端傳，但只認歌詞副檔名★
      這與「★路徑一律由後端決定★」看似衝突，實際不是同一回事：那條規則
      針對的是**後端自己去開資料夾／刪檔**那類動作。這裡讀的是使用者**剛剛
      自己用原生對話框選的**那份檔，路徑本來就只能由前端帶回來。
      仍然只放行 `.lrc`／`.srt`／`.txt`（`SIDECAR_EXT`），免得這支端點變成
      「讀本機任意檔案」的通道 —— 例如 `.env`。

    編碼偵測與 CLI 共用 `read_lyrics_text()`，不在這裡另寫一份。
    """
    p = Path(path)
    if p.suffix.lower() not in SIDECAR_EXT:
        raise HTTPException(
            400, f"只支援 {'／'.join(SIDECAR_EXT)}，這份是「{p.suffix or '沒有副檔名'}」")
    if not p.is_file():
        raise HTTPException(404, f"找不到歌詞檔：{p.name}")
    size = p.stat().st_size
    if size > LYRICS_PREVIEW_MAX_BYTES:
        raise HTTPException(
            400, f"這份檔案有 {size / 1024 / 1024:.1f} MB，不像是歌詞檔（上限 512 KB）")
    try:
        text = read_lyrics_text(p)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"name": p.name, "path": str(p), "text": text}


@router.post("/api/lyrics/lang-guess")
async def lyrics_lang_guess(payload: dict[str, Any]) -> dict[str, Any]:
    """製作頁「這份歌詞看起來是台語」的提醒（2026-09-29）。

    ★判準只寫在後端一份★（`lang_guess.taigi_markers`）—— S5 跑完後的警告
      用的是同一支，前端不另抄一份規則，兩邊才不會一個說是、一個說不是。
    只回抓到的記號（空清單＝不像台語），不回傳、也不保存歌詞本身。
    """
    from app.core.lyrics.lang_guess import taigi_markers, yue_markers  # noqa: PLC0415
    from app.core.lyrics.repeat_marks import repeat_markers  # noqa: PLC0415
    from app.core.lyrics.singer_marks import summary as singer_summary  # noqa: PLC0415

    text = str(payload.get("text") or "")[:LYRICS_PREVIEW_MAX_BYTES]
    # ★重複標記也在這裡一起問★（2026-09-30）同一份貼上的歌詞、同一個時機，
    #   沒必要多打一支 API；判準同樣只在後端一份（S5 的警告用同一支）
    # ★聲部標記也是★（2026-10-01，§6.4.14）`artist` 是選定那首歌的歌手 ——
    #   用來認「譚：」這種名字標記；沒給也沒關係（男／女／合照樣認得）
    artist = str(payload.get("artist") or "")[:200]
    # ★貼上的當下就檢查字型畫不畫得出來★（2026-10-17 使用者回報〈情深緣盡〉後全面檢查）
    #   原本要做完、S7 之後才有缺字警告，使用者往往看到方框才發現。`theme` 是製作頁選的主題；
    #   判斷與 S7 的警告同一支（glyphcheck.check），聲部標記會從字幕拿掉，不算在內。
    glyphs = ""
    theme_id = str(payload.get("theme") or "")
    if theme_id and text.strip():
        try:
            from app.core import glyphcheck  # noqa: PLC0415
            from app.core.ass.themes import get_theme  # noqa: PLC0415
            from app.core.lyrics.singer_marks import plan as singer_plan  # noqa: PLC0415
            plans, _st = singer_plan(text.splitlines(), artist=artist)
            shown = "\n".join(p.text for p in plans if p is not None) or text
            r = glyphcheck.check(get_theme(theme_id, {}).font, shown)
            glyphs = (r or {}).get("missing", "")
        except Exception:  # noqa: BLE001 — 提醒用的檢查，失敗就不提醒，不能擋住貼歌詞
            glyphs = ""
    # 粵語（2026-10-11）：只抓得到寫口語字的歌，見 lang_guess.yue_markers
    return {"taigi": taigi_markers(text), "yue": yue_markers(text),
            "repeat": repeat_markers(text),
            "singer": singer_summary(text, artist), "glyphs": glyphs}
