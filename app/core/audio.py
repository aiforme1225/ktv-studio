"""音訊工具（規格書 §4.7）。

★不需要 GPU、不引入 torch★ —— 父行程與 GPU 子行程都可以用。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
from app.core.fsutil import atomic_write_text

# 波形取樣密度：每秒 50 個峰值點（20 ms 一格）。
# 5 分鐘歌曲約 15,000 點，JSON 約 50–200 KB —— 比 vocals.flac 小三個數量級。
DEFAULT_POINTS_PER_SECOND = 50


def extract_waveform(audio_path: Path, out_path: Path,
                     points_per_second: int = DEFAULT_POINTS_PER_SECOND) -> dict[str, Any]:
    """從音檔抽出波形峰值，寫成 `waveform.json`。

    ★為什麼一定要另存這個檔★（§4.10）
      Web UI 的字幕時間軸頁要靠人聲波形，讓使用者一眼看出每個字實際唱在哪。
      但 `vocals.flac`（約 18 MB）會在 S9 被刪除 —— 若不另存波形，批次跑完
      隔天回來微調，波形區會是一片空白，等於失去最重要的校對手段。

    取「每格的絕對值最大值」而非平均：平均會把短促的重音抹平，
    而那正是使用者要對齊的視覺特徵。
    """
    import numpy as np  # noqa: PLC0415
    import soundfile as sf  # noqa: PLC0415

    with sf.SoundFile(str(audio_path)) as f:
        sr = f.samplerate
        frames_per_point = max(int(sr / points_per_second), 1)
        peaks: list[float] = []
        # 分塊讀取 —— 5 分鐘 44.1kHz 立體聲全載入約 100 MB，沒必要
        while True:
            block = f.read(frames_per_point * 512, dtype="float32", always_2d=True)
            if block.shape[0] == 0:
                break
            mono = block.mean(axis=1)
            n = len(mono) // frames_per_point
            if n:
                trimmed = mono[: n * frames_per_point].reshape(n, frames_per_point)
                peaks.extend(np.abs(trimmed).max(axis=1).tolist())
            rest = mono[n * frames_per_point:]
            if len(rest):
                peaks.append(float(np.abs(rest).max()))
        duration_ms = int(f.frames / sr * 1000)

    # 正規化到 0–1，讓前端不必知道原始振幅範圍就能直接畫
    top = max(peaks) if peaks else 1.0
    if top > 0:
        peaks = [round(p / top, 4) for p in peaks]

    data = {
        "schema_version": 1,
        "sample_rate": points_per_second,   # 每秒幾個點，不是音訊取樣率
        "duration_ms": duration_ms,
        "peaks": peaks,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_path, json.dumps(data, ensure_ascii=False, separators=(",", ":")))   # 換名撞上佔用會重試（fsutil）

    return {
        "path": str(out_path),
        "points": len(peaks),
        "duration_ms": duration_ms,
        "size_kb": round(out_path.stat().st_size / 1024, 1),
    }


def load_audio_16k_mono(audio_path: Path):
    """讀音檔成 16 kHz 單聲道 torch tensor。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼不用 torchaudio.load() / ctc_forced_aligner.load_audio() ★★  ║
    ║                                                                      ║
    ║ 這些函式把「路徑字串」交給 C++ 層開檔，而 PyTorch 的 C++ fopen 在      ║
    ║ Windows 上是窄字元的 —— **完全無法處理非 ASCII 路徑**，會拋           ║
    ║   RuntimeError: open file failed because of errno 42 on fopen:       ║
    ║   Illegal byte sequence                                              ║
    ║                                                                      ║
    ║ 本專案的路徑從根目錄起就是中文（開發機的專案資料夾整條都是中文），      ║
    ║ 改資料夾名不是選項（規格書 §2.3 指定 `AI模型`）。                     ║
    ║ 正解是**在 Python 層讀檔**，只把 tensor 交給模型。                    ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    import numpy as np  # noqa: PLC0415
    import soundfile as sf  # noqa: PLC0415
    import torch  # noqa: PLC0415

    data, sr = sf.read(str(audio_path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    wav = torch.from_numpy(np.ascontiguousarray(mono))
    if sr != 16000:
        import torchaudio  # noqa: PLC0415
        wav = torchaudio.functional.resample(wav, sr, 16000)
    return wav


def torch_load_unicode_safe(path: Path, *, jit: bool = False, map_location="cpu"):
    """載入 .pt/.jit，繞過 C++ 的窄字元開檔。

    `torch.load()` 與 `torch.jit.load()` 都接受 file object —— 用 Python 開檔
    就完全避開路徑編碼問題（原因見 `load_audio_16k_mono` 的說明）。
    """
    import torch  # noqa: PLC0415

    with open(path, "rb") as fh:
        return (torch.jit.load(fh, map_location=map_location) if jit
                else torch.load(fh, map_location=map_location))


def peaks_to_segments(peaks: list[float], points_per_second: int,
                      threshold: float = 0.06, min_gap_ms: int = 400,
                      min_seg_ms: int = 300) -> list[tuple[int, int]]:
    """用能量門檻粗切有聲區間。**這不是 VAD，是 VAD 不可用時的降級方案。**

    Silero VAD 是針對語音訓練的，準確得多；但它要下載模型且吃 torch。
    這個純能量版本零依賴，用來在沒有模型時仍能提供大致的間奏偵測，
    也方便對照驗證 VAD 的輸出是否合理。
    """
    ms_per_point = 1000 / points_per_second
    segs: list[tuple[int, int]] = []
    start: int | None = None
    silence = 0
    gap_points = max(int(min_gap_ms / ms_per_point), 1)

    for i, p in enumerate(peaks):
        if p >= threshold:
            if start is None:
                start = i
            silence = 0
        elif start is not None:
            silence += 1
            if silence >= gap_points:
                end = i - silence
                if (end - start) * ms_per_point >= min_seg_ms:
                    segs.append((int(start * ms_per_point), int(end * ms_per_point)))
                start, silence = None, 0

    if start is not None:
        end = len(peaks)
        if (end - start) * ms_per_point >= min_seg_ms:
            segs.append((int(start * ms_per_point), int(end * ms_per_point)))
    return segs
