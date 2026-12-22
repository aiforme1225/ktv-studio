"""人聲分離模型的下載進入點（獨立可執行模組）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要獨立成子行程，而不是在 Web 行程裡直接下載 ★★                      ║
║                                                                              ║
║ `audio_separator.separator.Separator` 一 import 就把 **torch** 拉進來。       ║
║ Web 伺服器是常駐行程 —— 為了下載一個檔案而永久吞下 1–2 GB RSS、還可能         ║
║ 建立一個 CUDA context，完全不划算，也違反本專案「跟 GPU 沾邊的事一律          ║
║ 隔離在子行程」的既有原則（見 `app/core/gpu_worker.py` 的說明）。              ║
║                                                                              ║
║ ASR 與對齊模型不走這裡 —— 它們用 `huggingface_hub.snapshot_download`，        ║
║ 那個只需要 huggingface_hub、不碰 torch，所以直接在 Web 行程的執行緒裡跑，     ║
║ 還能順便用 tqdm 掛出真實進度。詳見 `app/web/models_mgr.py`。                  ║
╚══════════════════════════════════════════════════════════════════════════════╝

用法：
    python -m app.core.model_fetch <model_filename>

例：
    python -m app.core.model_fetch vocals_mel_band_roformer.ckpt
"""

from __future__ import annotations

import sys
from pathlib import Path

from app.core import config


def fetch(model_filename: str) -> Path:
    """把指定的分離模型下載到 `AI模型/人聲分離/`，回傳該目錄。

    ★沿用 audio-separator 自己的下載器★ 它知道每一款模型的實際來源、
      副檔案（`.yaml` 設定、Demucs 的 `.th` 權重）與雜湊驗證 ——
      我們自己維護一份 URL 清單只會過期。
    """
    from app.core.ort_quiet import separator_class  # noqa: PLC0415 — 會拉進 torch

    Separator = separator_class()  # noqa: N806 — 沒有 N 卡時不印一整排 CUDA 載入失敗

    model_dir = config.path_of("models_dir") / "人聲分離"
    model_dir.mkdir(parents=True, exist_ok=True)

    # output_dir 這裡用不到（不做分離），但建構子要求要有；給模型目錄即可。
    sep = Separator(output_dir=str(model_dir),
                    model_file_dir=str(model_dir),
                    log_level=40)
    sep.download_model_files(model_filename)
    return model_dir


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("用法：python -m app.core.model_fetch <model_filename>", file=sys.stderr)
        return 2
    try:
        d = fetch(argv[1])
    except Exception as exc:  # noqa: BLE001 — 這是行程邊界，錯誤要原樣帶回給父行程
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"OK {d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
