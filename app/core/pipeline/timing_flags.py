"""時間可疑的字：用聲音本身檢查對齊結果（2026-10-10，規格書 §6.4.20；
參考 karaoke-gen 的 `auto_approval/timing_check.py`）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼不能只看信心度 ★★                                                  ║
║                                                                              ║
║ 2026-09-29 用人工標注量過：以「起點錯 >200ms」當壞字，信心度 < 0.30 只抓得到 ║
║ **兩成**（召回 20.2%、精確 11.8%）—— 八成的壞字模型自認有把握（§6.4.10）。 ║
║ 時間軸頁的紅框靠的就是它，等於大部分該看的字都沒標出來。                    ║
║                                                                              ║
║ karaoke-gen 的做法是不問模型、直接問聲音：                                  ║
║   · 字的開頭落在主唱沒聲音的地方                                            ║
║   · 整個字幾乎都是沒聲音的                                                  ║
║   · **連續好幾個字長度一模一樣** —— 程式平均分配時間的痕跡（模型沒聽到，     ║
║     只好均分），不是真的對到聲音                                            ║
║   · 字的開頭附近找不到任何起音                                              ║
║ ★門檻是他們用自己的資料調的，對我們不一定成立★ 所以每一個訊號都要先用      ║
║   MIR-MLPop 的人工標注量過（scripts/measure_timing_flags.py），量出有用的    ║
║   才拿來標字（見 FLAGS_ENABLED）。                                           ║
╚══════════════════════════════════════════════════════════════════════════════╝

只讀：輸入字的時間與人聲音軌，輸出每個字的訊號。不改任何時間。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

# ── 分析參數（照 karaoke-gen 的 v0，再用我們的基準檢驗）──────────────────
FRAME_MS = 20            # 每格 20ms 的音量
FLOOR_PCTL = 20          # 噪音底：max(第 20 百分位 × 3, 峰值 × 0.02)
START_WIN_MS = (-30, 60)  # 檢查起點附近這一小段有沒有聲音
START_ACTIVE_MIN = 0.3   # 這段有聲音的比例低於它 ＝ 起點落在沒聲音的地方
WORD_ACTIVE_MIN = 0.5    # 整個字有聲音的比例低於它 ＝「死字」
EQDUR_EPS_MS = 5         # 長度差在這之內算「一樣長」
EQDUR_MIN_RUN = 3        # 連續幾個一樣長才算平均分配的痕跡
ONSET_MAX_DIST_MS = 150  # 起點離最近的起音超過這麼遠 ＝ 可疑
ONSET_FPS = 100          # 起音包絡每秒格數（與 s6_align.ONSET_FPS 相同）


def activity(vocals: Path) -> tuple[Any, int] | None:
    """人聲每 20ms 一格「有沒有聲音」。回傳 (布林陣列, 每秒格數)；讀不到回 None。"""
    try:
        import librosa  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        y, sr = librosa.load(str(vocals), sr=16000, mono=True)
    except Exception:  # noqa: BLE001 — 讀不到就不檢查，不影響對齊
        return None
    hop = sr * FRAME_MS // 1000
    n = len(y) // hop
    if n < 10:
        return None
    rms = np.sqrt(np.mean(y[: n * hop].reshape(n, hop) ** 2, axis=1))
    floor = max(float(np.percentile(rms, FLOOR_PCTL)) * 3, float(rms.max()) * 0.02)
    return rms > floor, 1000 // FRAME_MS


def onset_peaks(flux: list[float] | None, fps: int = ONSET_FPS) -> list[int]:
    """起音包絡的局部極大值（毫秒）。★只認真正的峰★（與 snap_onsets 同一個教訓：
    取窗口內最大值會把每個字都說成「附近有起音」）。"""
    if not flux:
        return []
    import statistics  # noqa: PLC0415

    med = statistics.median(flux) or 1e-9
    out = []
    for i in range(1, len(flux) - 1):
        if flux[i] > flux[i - 1] and flux[i] >= flux[i + 1] and flux[i] > med * 1.5:
            out.append(i * 1000 // fps)
    return out


def _frac(act, fps: int, a_ms: int, b_ms: int) -> float:
    i, j = max(0, a_ms * fps // 1000), max(0, b_ms * fps // 1000)
    j = max(j, i + 1)
    seg = act[i:j]
    return float(seg.mean()) if len(seg) else 0.0


def equal_runs(durs: list[int]) -> list[bool]:
    """每個字是不是落在「連續 ≥3 個字一樣長」的串裡。"""
    flag = [False] * len(durs)
    i = 0
    while i < len(durs):
        j = i
        while j + 1 < len(durs) and abs(durs[j + 1] - durs[i]) <= EQDUR_EPS_MS:
            j += 1
        if j - i + 1 >= EQDUR_MIN_RUN:
            for k in range(i, j + 1):
                flag[k] = True
        i = j + 1
    return flag


def word_signals(lines: list, act_fps: tuple[Any, int] | None,
                 peaks: list[int]) -> list[list[dict[str, bool]]]:
    """逐行逐字的四個訊號。`lines` 是 Line 物件或 dict（基準快照）都可以。"""
    import bisect  # noqa: PLC0415

    def g(o, k):
        return o.get(k) if isinstance(o, dict) else getattr(o, k)

    out = []
    for line in lines:
        words = g(line, "words") or []
        eq = equal_runs([g(w, "end_ms") - g(w, "start_ms") for w in words])
        row = []
        for k, w in enumerate(words):
            s, e = g(w, "start_ms"), g(w, "end_ms")
            sig = {"equal_run": eq[k], "start_silent": False, "dead": False,
                   "far_onset": False}
            if act_fps is not None:
                act, fps = act_fps
                sig["start_silent"] = _frac(act, fps, s + START_WIN_MS[0],
                                            s + START_WIN_MS[1]) < START_ACTIVE_MIN
                sig["dead"] = _frac(act, fps, s, e) < WORD_ACTIVE_MIN
            if peaks:
                i = bisect.bisect_left(peaks, s)
                near = min((abs(peaks[x] - s) for x in (i - 1, i) if 0 <= x < len(peaks)),
                           default=10 ** 9)
                sig["far_onset"] = near > ONSET_MAX_DIST_MS
            row.append(sig)
        out.append(row)
    return out
