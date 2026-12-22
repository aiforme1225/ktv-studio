"""S4｜電平回貼（規格書 §4.5）。

**問題**：人聲分離移除了人聲能量，伴奏的感知響度必然低於原曲。不處理的話，
播放器切換音軌時會有明顯的音量落差與爆跳感 —— 而「切軌音量無落差」正是
本專案的核心賣點之一。

**做法**：EBU R128 **LUFS 響度匹配**，不是峰值正規化。
峰值正規化只看最大振幅，與人耳感知的響度無關；移除人聲後峰值可能幾乎不變，
但感知響度掉了 3–5 LU。必須用 LUFS。

不使用 GPU，在父行程直接執行即可。
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.core import ffmpeg

TRUE_PEAK_FLOOR_DB = -1.0  # 峰值天花板的「下限」，不是固定值 —— 詳見 resolve_true_peak()
# ★ffmpeg loudnorm 的 TP 參數合法範圍是 [-9, 0]，不接受正值★
# 傳 +0.55 會直接報 "Value 0.550000 for parameter 'TP' out of range [-9 - 0]"
# 並中止整個 filtergraph。所以再怎麼跟隨原軌，天花板也只能到 0.0 dBTP。
TRUE_PEAK_HARD_CAP_DB = 0.0

# loudnorm 之後的 aresample 會產生取樣間過衝，把峰值再推高一點點。
# 實測目標 0.00 dBTP、重採樣回 44.1 kHz 後量到 +0.05 dBTP。
# 預留這點餘裕讓成品落在 0 以下；代價只有約 0.1 LU 的響度，
# 相對 ±0.5 LU 的容許值綽綽有餘。
RESAMPLE_HEADROOM_DB = 0.2
MAX_GAIN_DB = 12.0     # 超過此增益視為分離異常，放棄回貼
LRA_MIN, LRA_MAX = 1.0, 50.0   # ffmpeg loudnorm 的 LRA 合法範圍
IDEMPOTENT_TOLERANCE_LU = 0.5  # 已在此範圍內就視為回貼過，不再處理


def resolve_true_peak(orig_tp: float) -> float:
    """決定伴奏的真實峰值天花板。**跟隨原始音軌，不寫死 -1.0 dBTP。**

    ★為什麼不能寫死★（2026-09-04 實測發現）
      規格書 §4.5 原本同時要求「I = 原軌響度」與「TP = -1.0 dBTP」。
      這兩個約束在現代母帶上會互相打架：實測這首原曲的真實峰值是
      **+0.55 dBTP**（響度戰爭母帶，本身就削到滿）。要「跟削爆的母帶
      一樣響」又「比它低 1.5 dB」，數學上不可能 —— 限幅器把增益吃掉
      1.27 LU，切軌時聽得出來（1 LU 即為可察覺門檻）。

      本專案的核心賣點是「切軌無落差」，所以響度匹配優先於峰值餘裕。
      伴奏的峰值上限跟隨原軌：原軌能接受多熱，伴奏就能多熱 —— 反正
      使用者本來就在聽那個原軌。

    注意：MP4 輸出走 AAC 有損編碼，可能產生額外的取樣間過衝。S8 封裝
    MP4 時應另行檢查，必要時對該路徑做較嚴格的限幅（見 §4.9.2）。
    """
    ceiling = min(max(orig_tp, TRUE_PEAK_FLOOR_DB), TRUE_PEAK_HARD_CAP_DB)
    return round(ceiling - RESAMPLE_HEADROOM_DB, 2)


def probe_sample_rate(path: Path, stream: str = "a:0") -> int:
    """取得音訊取樣率。用於在 loudnorm 之後把取樣率轉回來源值。"""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream,
         "-show_entries", "stream=sample_rate", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    ).stdout.strip().splitlines()
    return int(out[0]) if out and out[0].isdigit() else 44100


def measure(path: Path, stream: str | None = None, *,
            report: Callable[[float], None] | None = None,
            cancel: Any | None = None) -> dict[str, float]:
    """用 loudnorm 的第一趟量測取得 EBU R128 數據。

    ★JSON 是印在 stderr★，不是 stdout —— 直接讀 stdout 會拿到空字串。

    ★量測不是瞬間的事★ 它要把整首歌掃過一遍，5 分鐘的歌約 5 秒；而 S4
      總共要掃四次（原軌、伴奏、套用、驗證）。沒有 `report` 的話畫面上
      就是二十幾秒不動的 10%（2026-09-15 使用者回報「按了好像沒反應」）。
    """
    cmd = ["ffmpeg", "-hide_banner", "-i", str(path)]
    if stream:
        cmd += ["-map", stream]
    cmd += ["-af", "loudnorm=print_format=json", "-f", "null", "-"]

    _, stderr = ffmpeg.run(cmd, total_s=ffmpeg.probe_duration(path),
                           report=report, cancel=cancel)
    m = re.search(r"\{[^{}]*\"input_i\".*?\}", stderr, re.S)
    if not m:
        raise RuntimeError(f"loudnorm 量測失敗：{path.name}\n{stderr[-800:]}")

    raw = json.loads(m.group(0))
    return {
        "i": float(raw["input_i"]),
        "tp": float(raw["input_tp"]),
        "lra": float(raw["input_lra"]),
        "thresh": float(raw["input_thresh"]),
    }


# 取代被佔用的檔案要重試 —— 實作搬到 app/core/fsutil.py，全專案共用一份（2026-10-22 /simplify）；
#   保留這個名稱給 runner 的重壓路徑
from app.core.fsutil import replace_with_retry as _replace_with_retry  # noqa: E402


def run(work_dir: Path, max_gain_db: float = MAX_GAIN_DB, *,
        on_progress: Callable[[float, str], None] | None = None,
        cancel: Any | None = None) -> dict[str, Any]:
    """把 `instrumental.flac` 的響度校正到與原始音軌一致。

    ★輸出先寫暫存檔，成功後原子性取代 instrumental.flac★
    全文只有一個伴奏檔名，S4 之後它就代表「已完成電平回貼」的版本。
    若同時留正規化前後兩份，S8 重壓時讀錯就是沒回貼的伴奏 —— 切軌會有
    音量落差，而這種錯誤很難察覺（§4.5）。
    """
    work_dir = Path(work_dir)
    source = next((p for p in work_dir.glob("source.*") if p.suffix != ".wav"), None)
    if source is None:
        source = work_dir / "source.wav"
    inst = work_dir / "instrumental.flac"
    if not inst.exists():
        raise FileNotFoundError(f"找不到伴奏檔：{inst}（S3 是否已完成？）")

    # ★進度分成四段，因為實際就是四趟完整掃描★ 原軌、伴奏、套用、驗證，
    #   每趟都要把整首歌讀過一遍。把每一趟自己的 0–100 映射到整體的一段，
    #   使用者才看得到它一直在動，而不是一個不會變的數字。
    def _seg(lo: float, hi: float, msg: str):
        if on_progress is None:
            return None
        on_progress(lo, msg)
        return lambda pct: on_progress(lo + (hi - lo) * pct / 100.0, msg)

    orig = measure(source, stream="0:a:0",
                   report=_seg(2, 25, "量測原始音軌"), cancel=cancel)
    before = measure(inst, report=_seg(25, 48, "量測伴奏"), cancel=cancel)

    # 目標增益 = 兩軌 integrated loudness 的差。
    # loudnorm 不會直接告訴你增益，要自己算。
    gain_db = orig["i"] - before["i"]
    tp_target = resolve_true_peak(orig["tp"])

    result: dict[str, Any] = {
        "original": orig,
        "instrumental_before": before,
        "target_gain_db": round(gain_db, 2),
        "true_peak_target_db": tp_target,
        "linear": True,
        "skipped": False,
        "skip_reason": None,
    }

    # ★冪等性保護★（2026-09-04 實測發現）
    # S4 就地取代 instrumental.flac，若不小心跑第二次會把增益疊加兩次。
    # job.json 的狀態機正常情況下會擋住，但續跑、手動重跑、或狀態檔損毀
    # 時就會漏掉。這裡用「當前響度是否已接近目標」自我檢查，比依賴外部
    # 狀態可靠 —— 因為它驗的是檔案的實際內容。
    if abs(gain_db) <= IDEMPOTENT_TOLERANCE_LU:
        result["skipped"] = True
        result["skip_reason"] = (
            f"伴奏響度已在目標 ±{IDEMPOTENT_TOLERANCE_LU} LU 內"
            f"（差 {gain_db:+.2f} LU），研判先前已完成回貼，不重複處理")
        result["instrumental_after"] = before
        result["residual_lu"] = round(before["i"] - orig["i"], 2)
        (work_dir / "loudness.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    # 例外處理：增益過大代表分離結果異常（例如整軌幾乎靜音）。
    # 硬拉上去只會把底噪一起放大成災難。
    if abs(gain_db) > max_gain_db:
        result["skipped"] = True
        result["skip_reason"] = (
            f"目標增益 {gain_db:+.2f} dB 超過上限 ±{max_gain_db} dB，"
            f"研判分離結果異常，放棄回貼以免放大底噪")
        (work_dir / "loudness.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    lra = min(max(orig["lra"], LRA_MIN), LRA_MAX)
    tmp = work_dir / "instrumental.norm.tmp.flac"

    # ★linear=true★ 用線性增益而非動態壓縮。
    # 動態壓縮會改變伴奏音色，聽起來就不是同一首歌了。
    # ★loudnorm 會把輸出重採樣到 192 kHz，而且不會轉回來★（2026-09-04 實測）
    #   它內部以 192 kHz 運作以提高 true-peak 偵測精度，這是設計使然。
    #   若不接 aresample 轉回去，44.1 kHz 的來源會變成 192 kHz —— 資料量
    #   膨脹 4.35 倍（實測 instrumental.flac 從應有的 23 MB 變成 100 MB），
    #   而且沒有任何資訊增益。這也違反 §4.4「取樣率沿用來源」的規定，
    #   並會讓 S8 封裝時伴奏軌與原始音軌取樣率不一致。
    src_rate = probe_sample_rate(inst)
    base_filt = (
        f"loudnorm=I={orig['i']:.2f}:TP={tp_target:.2f}:LRA={lra:.2f}"
        f":measured_I={before['i']:.2f}:measured_TP={before['tp']:.2f}"
        f":measured_LRA={before['lra']:.2f}:measured_thresh={before['thresh']:.2f}"
        f":linear=true:print_format=summary"
    )
    result["sample_rate"] = src_rate

    inst_dur = ffmpeg.probe_duration(inst)

    def _apply(resampler_opts: str,
               report: Callable[[float], None] | None = None) -> tuple[int, str]:
        return ffmpeg.run(
            # -sample_fmt s32 → FLAC 存成 24-bit（§4.4）。分離與增益會產生非整數值，
            # 24 位元足以避免重新量化雜訊，又不像 32-bit 那樣白白多佔空間。
            ["ffmpeg", "-hide_banner", "-y", "-i", str(inst),
             "-af", f"{base_filt},aresample={src_rate}{resampler_opts}",
             "-sample_fmt", "s32", "-c:a", "flac", str(tmp)],
            total_s=inst_dur, report=report, cancel=cancel, cleanup=[tmp],
        )

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ precision 必須留在 soxr 的預設值，不可以指定 28 ★★（2026-09-15）  ║
    # ║                                                                      ║
    # ║ 原本寫 `resampler=soxr:precision=28`。在 ffmpeg 7.0.2 上，「loudnorm ║
    # ║ 串 soxr」這條 chain 收尾時會觸發 ffmpeg 自己的 assertion：           ║
    # ║     Assertion best_input >= 0 failed at ffmpeg_filter.c:1923         ║
    # ║ 子行程直接掛掉，整首歌卡在 S4（使用者回報〈江南（KTV）〉）。         ║
    # ║                                                                      ║
    # ║ ★觸發條件與長度有關，但沒有簡單規則★ 441000 取樣正常、441001 崩；   ║
    # ║   44101 正常但 132301 崩 —— 跟 soxr 內部緩衝邊界有關，不是「哪種歌   ║
    # ║   會中」而是抽到就中。所以這不是那一首的問題，是每一首都可能中。     ║
    # ║                                                                      ║
    # ║ ★品質代價實測為零★ precision 28 與 20 的輸出差值峰值 **-96.6 dB**， ║
    # ║   剛好在 16-bit 量化雜訊底之下，而分離出來的素材本身就是 16-bit。    ║
    # ║   對照組：改用 ffmpeg 內建 resampler（swr）的差值是 **-50.9 dB**，   ║
    # ║   高了 45 dB。**所以要降的是 precision，不是換掉 soxr。**           ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    rc, err = _apply(":resampler=soxr", report=_seg(48, 85, "套用電平回貼"))
    result["resampler"] = "soxr"

    if rc != 0 or not tmp.exists():
        # ★soxr 再崩就退回內建重採樣器，不要讓整首歌卡死★
        #   上面那個 assertion 的觸發條件並不明朗，沒有理由相信 precision=20
        #   就一定安全。重採樣品質差一點（實測 -50.9 dB，仍遠低於可聽閾值），
        #   遠比「整首歌停在 S4、使用者只看到一串 ffmpeg 亂碼」好。
        #   ★退路走成了要留下警告★ 音色有沒有被動過，使用者有權知道。
        tmp.unlink(missing_ok=True)
        rc2, err2 = _apply("", report=_seg(48, 85, "套用電平回貼（改用內建重採樣器）"))
        if rc2 != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"loudnorm 套用失敗：\n{err[-800:]}")
        err = err2
        result["resampler"] = "swr"
        result.setdefault("warnings", []).append(
            "soxr 重採樣失敗，已改用 ffmpeg 內建重採樣器完成電平回貼 —— "
            "伴奏仍然可用，差異約 -51 dB，遠低於可聽閾值")

    # ffmpeg 在無法做線性正規化時會自動退回動態壓縮，只印一行警告。
    # 那會改變音色，必須記錄下來讓使用者知道。
    if "dynamic" in err.lower() and "linear" in err.lower():
        result["linear"] = False
        result.setdefault("warnings", []).append(
            "ffmpeg 判定無法線性正規化，已退回動態壓縮 —— 伴奏音色可能與原曲略有差異")

    _replace_with_retry(tmp, inst)

    # 回頭量一次，確認真的貼到目標值（這也是 Step 3 用耳朵驗證前的客觀證據）
    after = measure(inst, report=_seg(85, 99, "驗證回貼結果"), cancel=cancel)
    result["instrumental_after"] = after
    result["residual_lu"] = round(after["i"] - orig["i"], 2)

    (work_dir / "loudness.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
