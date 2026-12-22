"""S3｜人聲分離（規格書 §4.4）。

★本模組只在 GPU 子行程中被 import★（見 `app/core/gpu_worker.py`）。
父行程不得直接呼叫 `run()`，否則會在父行程建立 CUDA context，
破壞整個隔離機制。正確用法：

    from app.core.gpu_worker import run_stage_isolated
    res = run_stage_isolated("S3_separate", payload)

產出兩個檔（§4.1）：
  vocals.flac        純人聲，僅供 S6 對齊用，不進成品
  instrumental.flac  乾淨伴奏，成為成品的 Track 1

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 線上人聲分離（`remote:<provider id>`）也走這裡 ★★（2026-09-29 接上）      ║
║                                                                              ║
║ 在這之前，設定頁新增的人聲分離線上 API 會出現在製作頁的選單上，但 S3 從來    ║
║ 沒有處理 `remote:` 前綴 —— 它被原樣當成 audio-separator 的模型檔名，跑到     ║
║ 一半才失敗。`CustomHttpSeparator` 寫好了卻沒有任何地方呼叫。                 ║
║                                                                              ║
║ 與 S5（`resolve_asr`）／S6（`resolve_aligner`）同一套規則：                  ║
║   · 可用才放行（已啟用、設定合法、金鑰也在），不可用就**當場**退回檔位的    ║
║     本機模型並明講 —— 不能讓人等上傳逾時才發現                               ║
║   · 音訊送出去這件事一定要留痕跡（§6.6 鐵則 5），寫進 job 的警告             ║
║ ★仍在 GPU 子行程裡跑★ 它用不到 GPU，但子行程給了取消（terminate）與逾時，  ║
║   而上傳整首歌＋等對方分離＋下載兩軌動輒數分鐘，這兩樣都需要。             ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

# 非人聲 stem 的名稱（小寫比對用）。Demucs 4 軌模型會吐這三個，
# 必須相加才得到伴奏；Roformer 2 軌模型只吐 other，直接就是伴奏。
# ★guitar／piano／no vocals 是 2026-09-24 設定頁開放「新增分離模型」時補的★
#   htdemucs_6s 會輸出 guitar 與 piano，有些 Roformer 把伴奏叫「No Vocals」。
#   不認得的分軌會被歸成 unknown、不進伴奏 —— 成品的伴奏就少掉吉他與鋼琴，
#   而且完全不報錯。★與 app/core/model_registry.py 的 NON_VOCAL_STEMS 一致★
#   （設定頁只讓使用者加「分軌全都認得」的模型，兩邊要一起改）。
NON_VOCAL_STEMS = ("bass", "drums", "other", "instrumental", "guitar", "piano", "no vocals")
VOCAL_STEMS = ("vocals", "vocal")

# tqdm 的進度行長這樣：`  4%|▎         | 1/28 [00:01<00:51,  1.92s/it]`
_TQDM_PCT_RE = re.compile(r"(\d{1,3})%\|")

# 線上 provider 的代號前綴（與 S5 的 asr.REMOTE_PREFIX、S6 的寫法一致）
REMOTE_PREFIX = "remote:"
# 外部服務回傳的音軌與原曲長度差多少秒以上要警告。分離不會改變長度，
# 差到一秒以上多半是對方截短了（試用版只處理前 N 秒、逾時後回傳半成品）——
# 伴奏會在歌唱到一半時斷掉，而這在做完之前完全看不出來。
DURATION_TOLERANCE_S = 1.0
MB = 1024 * 1024


class _TqdmTap(io.TextIOBase):
    """把 audio-separator 的 tqdm 進度接成本專案的 `report()`。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 最耗時的階段不能整段沒有回饋 ★★（2026-09-14）                     ║
    ║                                                                      ║
    ║ `sep.separate()` 是一次阻塞到底的呼叫，所以 S3 的進度原本只有         ║
    ║ 「20% 分離中」→（70 秒空白）→「85% 整理 stem」。實測 5 分鐘的歌要跑  ║
    ║ 70 秒，這 70 秒裡畫面完全不動，看起來像當掉。                        ║
    ║                                                                      ║
    ║ 而它內部的 tqdm 明明**逐塊**印著進度（28 個分塊），只是直接寫到      ║
    ║ stderr —— 既沒接上進度回報，又把一大串亂碼似的進度條噴進 CLI 畫面。  ║
    ║ 攔下來轉成 report()，兩個問題一起解決。                              ║
    ║                                                                      ║
    ║ ★非進度行一定要原樣轉發★ 這裡攔的是 stderr，真正的錯誤訊息也走這條  ║
    ║ 路。為了少看幾行進度條而把例外訊息吞掉，是拿診斷能力換版面。         ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """

    def __init__(self, report: Callable[[float, str], None],
                 origin: Any, lo: float, hi: float) -> None:
        self._report = report
        self._origin = origin          # 原本的 stderr，非進度行照樣寫回去
        self._lo, self._hi = lo, hi
        self._last = -1                # 上次回報的百分比，用來節流

    def write(self, s: str) -> int:
        if not s:
            return 0
        m = _TQDM_PCT_RE.search(s)
        if m is None:
            # 不是進度條，原樣轉發（錯誤訊息、模型載入提示都走這裡）
            try:
                self._origin.write(s)
            except Exception:  # noqa: BLE001 — 轉發失敗不能拖垮分離本身
                pass
            return len(s)
        pct = min(100, max(0, int(m.group(1))))
        # ★節流★ tqdm 每更新一次就 write 一次，同一個百分比會來很多趟；
        #   不濾掉的話 CLI 會被洗版，Web UI 也會被同樣的訊息灌爆。
        if pct != self._last:
            self._last = pct
            self._report(self._lo + (self._hi - self._lo) * pct / 100,
                         f"分離中 {pct}%")
        return len(s)

    def flush(self) -> None:
        try:
            self._origin.flush()
        except Exception:  # noqa: BLE001
            pass


def _classify(path: Path) -> str:
    """從 audio-separator 的輸出檔名判斷這是哪個 stem。

    檔名長相：`source_(Vocals)_htdemucs.flac`、`source_(other)_vocals_mel_band_roformer.flac`
    大小寫不一致（Demucs 用 Title Case、Roformer 用小寫），所以一律轉小寫比對。
    """
    name = path.stem.lower()
    for tag in VOCAL_STEMS:
        if f"({tag})" in name:
            return "vocals"
    for tag in NON_VOCAL_STEMS:
        if f"({tag})" in name:
            return tag
    return "unknown"


def _merge_instrumental(parts: list[Path], out_path: Path) -> None:
    """把非人聲 stem 相加成伴奏（規格書 §4.4.1）。

    ★normalize=0 不可省★
      amix 預設會把輸出除以輸入數量（三軌就是衰減成 1/3），伴奏會明顯變小聲。
      雖然 S4 的電平回貼會把它拉回來，但那等於平白多放大約 9.5 dB，
      連底噪一起放大。分離模型的各軌本來就是原訊號的加性分解，
      **直接相加才是數學上正確的重建**。
    """
    if len(parts) == 1:
        shutil.copy2(parts[0], out_path)
        return

    inputs: list[str] = []
    for p in parts:
        inputs += ["-i", str(p)]
    labels = "".join(f"[{i}:a]" for i in range(len(parts)))
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *inputs,
         "-filter_complex", f"{labels}amix=inputs={len(parts)}:normalize=0[a]",
         "-map", "[a]", "-c:a", "flac", str(out_path)],
        check=True,
    )


def _keep_pristine(out_dir: Path) -> None:
    """另存一份還沒做電平回貼的原始伴奏 instrumental.s3.flac（§4.4.3）。

    ★S4 會就地調整 instrumental.flac 的音量★ 之後要把和聲（原曲音量）加回去，
      比例就對不上了 —— 所以分離完當下先留一份。「伴奏保留和聲」切幾次，
      S4 都從這份重新開始，結果只取決於開關，不會把增益疊兩次。
    ★代價是多一個伴奏大小的檔（約 25–40 MB）★ 換來的是切換和聲不必重跑人聲分離。
    """
    src = out_dir / "instrumental.flac"
    dst = out_dir / "instrumental.s3.flac"
    tmp = dst.with_name(dst.name + ".part")
    shutil.copy2(src, tmp)
    tmp.replace(dst)


def resolve_separator(model_id: str, fallback: str | None) -> tuple[str, str | None]:
    """決定實際要用哪個分離模型。回傳 (模型代號, 降級說明或 None)。

    ★線上的要「可用」才放行★ `registry.usable()` 已經檢查「啟用了、設定
      合法、金鑰也在」。不可用就退回 `fallback`（檔位的本機預設）並講明，
      與 S6 的 `resolve_aligner()` 同一個原則：使用者選線上服務是在表達
      「用那個」，拿不到就換一個能跑的，但一定要告知。
    """
    if not model_id.startswith(REMOTE_PREFIX):
        return model_id, None
    from app.core.providers import registry  # noqa: PLC0415 — 很輕，不拉 torch

    pid = model_id[len(REMOTE_PREFIX):]
    if any(p.id == pid for p in registry.usable("separation")):
        return model_id, None
    why = (f"線上人聲分離 {pid} 目前不可用（沒啟用、設定不完整，或 .env 裡"
           f"沒有對應的金鑰）")
    if not fallback or fallback.startswith(REMOTE_PREFIX):
        raise RuntimeError(f"{why}，而且沒有可以退回的本機模型")
    return fallback, f"{why}，已自動改用本機模型 {fallback}"


def _duration_s(path: Path) -> float | None:
    """ffprobe 量長度。量不到回 None（不擋流程，只是少一道檢查）。查詢在 ffmpeg.format_duration_s。"""
    from app.core.ffmpeg import format_duration_s  # noqa: PLC0415

    return format_duration_s(path, timeout=60)


def _to_flac(src: Path, dst: Path, label: str) -> None:
    """外部服務回傳的音軌一律轉成 FLAC 放到定位。

    ★就算對方回的已經是 FLAC 也要重轉一次★ 這一步同時是驗證：下載回來的
      若是錯誤頁（HTML）、半截檔案，ffmpeg 會在這裡失敗，而不是讓 S4／S6
      拿到一個壞檔再各自報出看不懂的錯。FLAC 無損，重轉不影響音質。
    ★先寫暫存檔再換名★ 轉到一半失敗不能留下一支半截的 vocals.flac ——
      續跑時會被當成 S3 的有效產物。
    """
    tmp = dst.with_name(dst.name + ".part")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src),
                        "-c:a", "flac", "-f", "flac", str(tmp)],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        tail = (r.stderr or "").strip().splitlines()[-1:] or ["（沒有錯誤訊息）"]
        raise RuntimeError(f"外部服務回傳的{label}不是可讀的音檔（{tail[0][:200]}）")
    tmp.replace(dst)


def _run_remote(model: str, input_wav: Path, out_dir: Path,
                report: Callable[[float, str], None]) -> dict[str, Any]:
    """線上人聲分離：上傳 → 對方分離 → 下載兩軌 → 轉成 FLAC 放到定位。"""
    from app.core.providers import registry  # noqa: PLC0415
    from app.core.providers.remote.custom_http import (  # noqa: PLC0415
        CustomHttpSeparator)

    pid = model[len(REMOTE_PREFIX):]
    prov = registry.find(pid)
    if prov is None:                    # resolve_separator 已經擋過，這是雙保險
        raise RuntimeError(f"找不到線上人聲分離設定：{pid}")

    tmp_dir = out_dir / "_stems"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True)
    size = input_wav.stat().st_size
    got = CustomHttpSeparator(prov).separate(input_wav, tmp_dir, report)

    report(96, "轉成 FLAC")
    src_dur = _duration_s(input_wav)
    off: list[str] = []
    for stem, label in (("vocals", "人聲"), ("instrumental", "伴奏")):
        dst = out_dir / f"{stem}.flac"
        _to_flac(got[stem], dst, label)
        d = _duration_s(dst)
        if src_dur and d and abs(d - src_dur) > DURATION_TOLERANCE_S:
            off.append(f"{label} {d:.1f} 秒")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    _keep_pristine(out_dir)
    report(100, "完成")

    return {
        "vocals": str(out_dir / "vocals.flac"),
        "instrumental": str(out_dir / "instrumental.flac"),
        "model": model,
        "stem_count": 2,
        "merged_instrumental": False,
        "separator_downgraded": None,
        # ★音訊送出去這件事一定要留痕跡★（§6.6 鐵則 5，與 S5 的 asr_uploaded 同一格式）
        "separator_uploaded": (
            f"這首的人聲分離是送到外部服務「{prov.display_name}」完成的"
            f"（原始音軌 {size / MB:.1f} MB 已上傳至 {prov.endpoint}）"),
        "duration_mismatch": (
            f"外部服務回傳的音軌長度與原曲（{src_dur:.1f} 秒）不符：{'、'.join(off)}"
            f" —— 伴奏可能在歌曲中途就斷掉，請先看過預覽再出片"
            if off else None),
    }


def run(payload: dict[str, Any], report: Callable[[float, str], None]) -> dict[str, Any]:
    """執行人聲分離。

    payload:
      input_wav       來源音檔（S1 已抽出的音軌）
      out_dir         工作區目錄
      model           audio-separator 的模型檔名（例：htdemucs.yaml），
                      或線上服務 `remote:<provider id>`
      model_dir       模型存放目錄
      fallback_model  線上服務不可用時退回的本機模型（檔位預設）
    """
    input_wav = Path(payload["input_wav"])
    out_dir = Path(payload["out_dir"])
    model_dir = Path(payload["model_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)

    model, downgraded = resolve_separator(payload["model"], payload.get("fallback_model"))
    if downgraded:
        report(2, downgraded)
    if model.startswith(REMOTE_PREFIX):
        return _run_remote(model, input_wav, out_dir, report)

    report(5, f"載入模型 {model}")
    from app.core.ort_quiet import separator_class  # noqa: PLC0415 — 會拉進 torch

    Separator = separator_class()  # noqa: N806 — 沒有 N 卡時不印一整排 CUDA 載入失敗

    tmp_dir = out_dir / "_stems"
    tmp_dir.mkdir(exist_ok=True)

    sep = Separator(
        output_dir=str(tmp_dir),
        model_file_dir=str(model_dir),
        output_format="FLAC",
        log_level=40,
    )
    sep.load_model(model_filename=model)

    report(20, "分離中")
    # 20–85% 這段交給 tqdm 的實際進度填滿，見 _TqdmTap 的說明。
    # ★一定要用 try/finally 還原★ 這裡換掉的是行程層級的 stderr，
    #   分離若中途拋例外而沒還原，後面所有階段的錯誤訊息都會流進一個
    #   已經沒人看的物件裡。
    _stderr, _stdout = sys.stderr, sys.stdout
    sys.stderr = _TqdmTap(report, _stderr, 20, 85)
    sys.stdout = _TqdmTap(report, _stdout, 20, 85)
    try:
        outputs = [tmp_dir / Path(p).name for p in sep.separate(str(input_wav))]
    finally:
        sys.stderr, sys.stdout = _stderr, _stdout

    report(85, "整理 stem")
    buckets: dict[str, list[Path]] = {}
    for p in outputs:
        buckets.setdefault(_classify(p), []).append(p)

    if "vocals" not in buckets:
        raise RuntimeError(f"模型 {model} 沒有輸出人聲軌，實際產出：{[p.name for p in outputs]}")

    vocals_out = out_dir / "vocals.flac"
    shutil.move(str(buckets["vocals"][0]), vocals_out)

    # 非人聲軌：Roformer 只有 other（直接就是伴奏），Demucs 有 bass+drums+other（要相加）
    non_vocal = [p for tag, ps in buckets.items() if tag in NON_VOCAL_STEMS for p in ps]
    if not non_vocal:
        raise RuntimeError(f"模型 {model} 沒有輸出可用的伴奏軌，實際產出：{[p.name for p in outputs]}")

    instrumental_out = out_dir / "instrumental.flac"
    merged = len(non_vocal) > 1
    report(90, f"合併 {len(non_vocal)} 軌為伴奏" if merged else "取出伴奏軌")
    _merge_instrumental(sorted(non_vocal), instrumental_out)
    _keep_pristine(out_dir)

    shutil.rmtree(tmp_dir, ignore_errors=True)
    report(100, "完成")

    return {
        "vocals": str(vocals_out),
        "instrumental": str(instrumental_out),
        "model": model,
        "stem_count": len(outputs),
        "merged_instrumental": merged,
        "separator_downgraded": downgraded,
    }
