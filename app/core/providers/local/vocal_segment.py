"""人聲軌切段（規格書 §6.3.2）。

★給「不吐時間戳的 ASR」共用★

Whisper 的 `generate(return_segments=True)` 直接給出行級時間戳，但另外兩款
不會 —— FireRedASR-AED 與 Qwen3-ASR 都只回文字，不斷行也（FireRed）不標點。
它們的「行」邊界必須由我們自己切，**一段就是一行**，段落起訖即該行的
粗略時間。

品質不因此變差：§6.4 說行級錨點是對齊品質的最大槓桿，而錨點仍然存在
（來自切段），S6 本來就會把行內每個字重新定位。

──────────────────────────────────────────────────────────────────────────
★這裡的參數全是實測校準的，不要憑感覺改★（2026-09-06）

切法沿用 §4.7 實測驗證過的能量法 ——「S3 分離後的乾淨人聲軌上有能量就
等於有人在唱」，不需要語音 VAD 那層判斷（Silero VAD 對歌唱漏檢一半以上，
見 `s6_align.detect_vocal_segments`）。

**但單靠能量法切不開副歌**：實測一首 5 分 03 秒的華語歌切出 22 段，其中
兩段是 **59.0 秒與 44.5 秒** —— 整段副歌黏成一串，辨識出來是一行沒有斷點
的長文字，完全不能當字幕。

試過遞迴縮小 min_gap（700→400→250→150ms）**無效**，最長仍是 26.7 秒：
副歌連唱時能量**從未降到門檻以下**，歌手用連貫的長音，「找靜音區間」
這個方法在這裡沒有解。

改用**能量谷**：不找靜音，找「相對最安靜的一瞬間」。換氣時能量會有明顯
的局部低谷，即使沒低到絕對門檻。實測：

    上限 10s / 目標 7s  → 36 段  中位 6.4s  最長  9.3s  超限 0
    上限 12s / 目標 8s  → 34 段  中位 6.5s  最長 11.2s  超限 0   ← 採用
    上限 15s / 目標10s  → 31 段  中位 7.9s  最長 13.1s  超限 0

（同一首歌 Whisper 切出 41 行、長度中位數 5.6 秒 —— 34 段與之相當。）
──────────────────────────────────────────────────────────────────────────
"""

from __future__ import annotations

SAMPLE_RATE = 16000
PEAKS_PER_SECOND = 50     # 每 20ms 一格，與 waveform.json 同一套取樣

# 能量法的門檻，與 `s6_align.detect_vocal_segments` 及 alignment.vad_threshold 一致
VAD_THRESHOLD = 0.06
VAD_MIN_GAP_MS = 700
VAD_MIN_SEG_MS = 400

MAX_SEG_S = 12.0          # 單段上限；超過就在能量谷切開
TARGET_SEG_S = 8.0        # 細切時的目標段長
VALLEY_SEARCH_S = 3.0     # 在理想切點前後這個範圍內找能量谷

# ★找谷底前要先平滑★（2026-09-06 端到端實測後修正）
#   第一版直接取搜尋窗內單格（20ms）最低值，結果切點落在**字與字之間的
#   微小縫隙**而不是換氣處，把詞從中間劈開：
#
#     …我們還可以愛嗎雖然牽著手已ǀ情感到複雜…   （「已經」被切成「已」「情」）
#     …我們還可以愛嗎還能說些什麼ǀ話表達…       （「什麼話」被切開）
#
#   兩邊各自辨識，被劈開的那個字兩邊都錯。換氣是 100–300ms 的**區間**，
#   單格最低值抓不到它。先做移動平均再找最低點，谷底就會落在真正的換氣上。
VALLEY_SMOOTH_MS = 200    # 移動平均窗寬，取換氣時長的下緣

MERGE_BELOW_S = 1.5       # 短於此的段落併入前一段（併完不得超過 MAX_SEG_S）
DROP_BELOW_S = 1.0        # 孤立且短於此、辨識結果又只有一兩個字 → 視為雜訊丟棄


def peaks_of(waveform):
    """把波形轉成每 20ms 一格的正規化峰值。與 `waveform.json` 同一套算法。

    這裡自己算而不讀 `waveform.json`：那個檔是對**原曲**抽的，
    我們要的是**人聲軌**的能量分布。
    """
    import numpy as np  # noqa: PLC0415

    fpp = SAMPLE_RATE // PEAKS_PER_SECOND
    n = len(waveform) // fpp
    if n == 0:
        return np.zeros(0, dtype="float32")
    peaks = np.abs(waveform[: n * fpp].reshape(n, fpp)).max(axis=1)
    top = peaks.max()
    return peaks / top if top > 0 else peaks


def segment(peaks, *, max_seg_s: float = MAX_SEG_S,
            target_seg_s: float = TARGET_SEG_S) -> list[tuple[int, int]]:
    """完整切段流程，回傳 [(start_ms, end_ms), ...]。

    三步：能量法找有聲區 → 超長者在能量谷細切 → 過短者併入鄰居。
    每一步的理由見模組檔頭的實測紀錄。

    `max_seg_s` / `target_seg_s` 可覆寫 —— 不同 ASR 的長度耐受度不同
    （FireRedASR-AED 超過 60 秒開始幻覺、200 秒直接報錯；Qwen3-ASR 實測
    整首 303 秒都吃得下）。但**段長同時決定字幕的行長度**，所以即使模型
    吃得下也不該無限放大。
    """
    from app.core.audio import peaks_to_segments  # noqa: PLC0415

    raw = peaks_to_segments(peaks.tolist(), PEAKS_PER_SECOND,
                            threshold=VAD_THRESHOLD, min_gap_ms=VAD_MIN_GAP_MS,
                            min_seg_ms=VAD_MIN_SEG_MS)

    split: list[tuple[int, int]] = []
    for s, e in raw:
        if (e - s) / 1000 <= max_seg_s:
            split.append((s, e))
        else:
            split.extend(split_at_valleys(s, e, peaks, target_seg_s))

    merged: list[tuple[int, int]] = []
    for s, e in split:
        if (merged and (e - s) / 1000 < MERGE_BELOW_S
                and (e - merged[-1][0]) / 1000 <= max_seg_s):
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return merged


def split_at_valleys(start_ms: int, end_ms: int, peaks,
                     target_seg_s: float = TARGET_SEG_S) -> list[tuple[int, int]]:
    """把一個超長段落在能量谷處切成約 `target_seg_s` 秒的小段。

    先算要切成幾份，再對每個「理想切點」在前後 VALLEY_SEARCH_S 秒內
    找能量最低的那一格 —— 那就是歌手換氣的位置。

    ★切點不需要精準★ S6 的逐字對齊會把行內每個字重新定位，S5 的行邊界
    只是給對齊器的錨點。只要不切在字的正中間即可。
    """
    import numpy as np  # noqa: PLC0415

    n = max(round((end_ms - start_ms) / 1000 / target_seg_s), 1)
    if n == 1:
        return [(start_ms, end_ms)]

    # 先平滑：換氣是 100–300ms 的區間，單格 20ms 的最低值會落在字間縫隙
    w = max(int(VALLEY_SMOOTH_MS / 1000 * PEAKS_PER_SECOND), 1)
    smooth = np.convolve(peaks, np.ones(w) / w, mode="same")

    step_ms = (end_ms - start_ms) / n
    lo, hi = int(start_ms / 1000 * PEAKS_PER_SECOND), int(end_ms / 1000 * PEAKS_PER_SECOND)
    cuts = [start_ms]
    for i in range(1, n):
        centre_ms = start_ms + step_ms * i
        a = max(int((centre_ms - VALLEY_SEARCH_S * 1000) / 1000 * PEAKS_PER_SECOND), lo + 1)
        b = min(int((centre_ms + VALLEY_SEARCH_S * 1000) / 1000 * PEAKS_PER_SECOND), hi - 1)
        if b <= a:
            cuts.append(int(centre_ms))     # 找不到搜尋窗就照理想切點切
            continue
        cuts.append(int((a + int(np.argmin(smooth[a:b]))) / PEAKS_PER_SECOND * 1000))
    cuts.append(end_ms)
    return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1)]
