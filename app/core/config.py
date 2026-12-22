"""設定載入（規格書 §10）。

分層：`config.yaml`（可入庫的共用設定）＋ `config.local.yaml`（機器專屬覆寫，
不入庫）。後者存在時以深層合併方式覆蓋前者（§9.5）。

★本模組會被父行程 import，不得引入 torch★
"""

from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent.parent

# 專案內附的工具（沒有 winget 的電腦用 scripts/fetch_ffmpeg.py／fetch_ytdlp.py 下載到這裡，2026-10-19）
TOOLS_BIN = ROOT / "tools" / "bin"


def add_tools_to_path() -> bool:
    """有 `tools/bin/` 就把它放到 PATH 最前面；回傳這次有沒有加。

    ★放在這個模組、匯入就執行★ 程式裡有 34 處直接呼叫 `["ffmpeg", …]`／`["ffprobe", …]`，
    幾乎每個模組都會先匯入 config —— 在這裡改 PATH，全部不用改；GPU 子行程繼承父行程的環境變數，
    也一起生效。★放最前面★ 系統上若有一份舊的、沒有 libass 的 ffmpeg，用專案這份。
    資料夾不存在（開發機、用 winget 裝的電腦）就什麼都不做。
    環境檢查的「下載」按鈕裝好後會再呼叫一次（伺服器不用重開）。
    """
    import os  # noqa: PLC0415

    if not TOOLS_BIN.is_dir():
        return False
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if str(TOOLS_BIN) in parts:
        return False
    os.environ["PATH"] = os.pathsep.join([str(TOOLS_BIN), *parts])
    return True


add_tools_to_path()

# 內建預設值。config.yaml 缺項時用這裡補，確保程式在沒有設定檔時也能跑。
DEFAULTS: dict[str, Any] = {
    "paths": {
        "models_dir": "AI模型", "workspace_dir": "專案工作區",
        "output_dir": "輸出", "fonts_dir": "字型",
        "themes_dir": "主題", "logs_dir": "logs",
    },
    "profiles": {
        "speed": {
            "separator": "htdemucs.yaml",
            "asr": "whisper_large_v3_turbo", "aligner": "whisperx",
        },
        "balanced": {
            "separator": "vocals_mel_band_roformer.ckpt",
            "asr": "whisper_large_v3_turbo", "aligner": "ctc_forced_aligner",
        },
        "flagship": {
            "separator": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
            "asr": "firered_asr", "aligner": "mfa",
        },
    },
    # 台語強制覆寫，不分檔位（§6.3）——
    # 其他模型的台語辨識率不堪用，讓使用者在極速檔誤用只會製造大量錯字
    "language_overrides": {"nan": {"asr": "breeze_asr_26"}},
    "hardware": {
        "vram_safety_margin_mb": 800,
        "isolate_gpu_stages": True,
        "subprocess_timeout_s": 3600,
    },
    "retention": {
        "keep_instrumental": True, "keep_vocals": False,
        # ★keep_preview 預設改為 True★ 壓制後會順便產出 preview.mp4
        #（同一個 ffmpeg 指令的第二個輸出），S9 若刪掉它，樣式設定／字幕時間軸頁一進去就要
        # 重生，等於白做。要省空間可關 preview.auto_generate，兩者一起改。
        "keep_source": True, "keep_preview": True,
        "log_retention_days": 30,
    },
    # 預覽底片（§4.3.4）。給 Web UI 的 <video> 播，JASSUB 在其上疊字幕。
    "preview": {"auto_generate": True},
    "loudness": {"max_gain_db": 12.0},
    # 純音訊來源的視覺化背景（§4.3.2）。像素量一律以 1080p 為基準，
    # 實際使用時依輸出高度等比縮放 —— 理由同 §4.3.1 的 blur_sigma。
    # 完整欄位與預設值見 app/core/pipeline/s2_visual.py 的 DEFAULTS。
    "visual": {
        "fps": 25,
        "cover_blur_sigma": 40.0,
        "cover_brightness": -0.18,
        "cover_art_ratio": 2 / 3,
        "cover_corner_radius": 24.0,
        "cover_shadow": True,
        "vignette": False,
        "breathe_period_s": 12.0,
        "breathe_amount": 0.04,
    },
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


@lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    """載入設定。`config.local.yaml` 覆蓋 `config.yaml` 覆蓋內建預設。"""
    cfg = copy.deepcopy(DEFAULTS)
    for name in ("config.yaml", "config.local.yaml"):
        p = ROOT / name
        if p.exists():
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            cfg = _deep_merge(cfg, data)
    return cfg


def path_of(key: str) -> Path:
    """取得設定中的路徑。相對路徑一律相對於專案根目錄（§9.5 雙機可攜）。"""
    raw = load()["paths"][key]
    p = Path(raw)
    return p if p.is_absolute() else ROOT / p


def resolve_models(profile: str, language: str, spec_overrides: dict[str, str | None]) -> dict[str, str]:
    """依檔位與語系決定三類模型，使用者的顯式覆寫優先。

    順序：使用者指定 > 語系強制覆寫 > 檔位預設
    台語一律強制 Breeze-ASR-26，即使使用者選了極速檔（§6.3）。
    """
    cfg = load()
    chosen = dict(cfg["profiles"][profile])
    for k, v in cfg.get("language_overrides", {}).get(language, {}).items():
        chosen[k] = v
    for key, override in (("separator", spec_overrides.get("separator_model")),
                          ("asr", spec_overrides.get("asr_model")),
                          ("aligner", spec_overrides.get("aligner_model"))):
        if override:
            chosen[key] = override
    return chosen
