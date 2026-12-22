# -*- coding: utf-8 -*-
"""世界風景照輪播背景（2026-10-11 使用者要求，規格書 §4.3.2.3）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 六組、彼此不重複，每組夠撐一首歌不重播 ★★                                ║
║                                                                              ║
║ 依地區分六組（亞洲／歐洲／美洲／非洲／大洋洲＋台灣），每張停 10 秒、換圖時   ║
║ 淡入淡出 1 秒、同時緩慢縮放。每組至少 60 張（10 分鐘），一般 KTV 歌（3–6 分鐘）║
║ 從頭到尾                                                                     ║
║ 不會出現同一張；超過 10 分鐘的歌才會從第一張再輪一次。                        ║
║                                                                              ║
║ ★每首歌從不同的一張開始★ 起點由工作區名稱算出（同一首歌每次重壓都一樣），     ║
║   接連做好幾首同一組的歌，不會每首都從同一張圖開場。                          ║
╚══════════════════════════════════════════════════════════════════════════════╝

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 授權：只收公有領域與 CC0 ★★（使用者會把成品公開放上 YouTube）            ║
║                                                                              ║
║ 照片全部來自 Wikimedia Commons，以 Commons 的結構化資料（授權＝CC0、或版權    ║
║ 狀態＝公有領域）與檔案頁的授權欄位雙重確認，並排除標了「肖像權／商標」等      ║
║ 使用限制的檔案。CC BY、CC BY-SA 一律不收 —— 前者要在每支影片標示作者，後者    ║
║ 有「相同方式分享」的條件，都不適合放進公開的影片。來源清單在                ║
║ `背景/風景清單.yaml`（進版控），照片本身不進 git，用                         ║
║ `scripts/fetch_scenery.py` 下載並以 sha256 驗證（比照字型的做法）。          ║
╚══════════════════════════════════════════════════════════════════════════════╝

★畫質★ 一律下載 3840 寬（4K）；原圖不到 3840 的用原圖（篩選時已要求 ≥ 2560 寬，即 2K 以上）。
"""
from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core import config

SCENERY_DIR = config.ROOT / "背景" / "風景"
MANIFEST = config.ROOT / "背景" / "風景清單.yaml"

# 各組的順序與名稱（bg_styles 的樣式 id 是 scenery_<key>）
# ★台灣是第六組★（2026-10-19 使用者要求，§4.3.2.3）：做法與五大洲完全相同（CC0／公有領域、≥ 2560 寬、
#   ≥ 60 張、以拍攝座標核對在台灣）。亞洲那組本來就沒有台灣的照片，六組之間仍然互不重複。
REGIONS: dict[str, str] = {
    "asia": "亞洲", "europe": "歐洲", "americas": "美洲", "africa": "非洲", "oceania": "大洋洲",
    "taiwan": "台灣",
}
SLIDE_S = 10.0          # 每張停留秒數（使用者定案）
FADE_S = 1.0            # 換圖的淡入淡出
# ★緩慢縮放（Ken Burns），不是平移★（2026-10-11 使用者回報「一格一格慢慢移動，很像 lag」）
#   第一版用 crop 平移：每格只移 0.56 px，crop 只能整數像素（YUV 還是 2 px 一跳），畫面就變成
#   停幾格、跳一下。改用 perspective 濾鏡（雙線性內插，次像素）做中心縮放，單數張放大、雙數張
#   縮小。量測（無損輸出、相鄰兩格差異的變異係數）：crop 平移 1.60 → 縮放 0.03。
ZOOM = 0.10             # 每張在 10 秒裡放大（或縮小）10%
DIM = 0.88              # 稍微壓暗，讓字幕在亮的天空上也看得清楚


@lru_cache(maxsize=4)
def _load(mtime: float) -> dict[str, list[dict[str, Any]]]:
    import yaml  # noqa: PLC0415

    data = yaml.safe_load(MANIFEST.read_text(encoding="utf-8")) or {}
    return {k: list(data.get("photos", {}).get(k) or []) for k in REGIONS}


def manifest() -> dict[str, list[dict[str, Any]]]:
    """{region: [{file, title, source, license, artist, sha256, ...}]}；沒有清單回空的。"""
    try:
        return _load(MANIFEST.stat().st_mtime)
    except OSError:
        return {k: [] for k in REGIONS}


def photo_path(region: str, entry: dict[str, Any]) -> Path:
    return SCENERY_DIR / region / entry["file"]


def available(region: str) -> list[Path]:
    """這一組已下載的照片（依清單順序）。沒下載的略過 —— 不能因為少幾張就壓不出來。"""
    return [p for e in manifest().get(region, []) if (p := photo_path(region, e)).exists()]


def missing(region: str) -> int:
    return sum(1 for e in manifest().get(region, []) if not photo_path(region, e).exists())


def needed(duration_s: float) -> int:
    """這首歌要幾張（最後一張多留一次淡出的時間）。"""
    return max(1, math.ceil(max(duration_s, 0.1) / SLIDE_S))


def start_index(seed: str, n: int) -> int:
    """這首歌從第幾張開始。★用 md5 不用 hash()★ hash 每次執行都不同（隨機化），
    同一首歌重壓會換開場圖；md5 是固定的。"""
    if n <= 0:
        return 0
    return int(hashlib.md5(seed.encode("utf-8")).hexdigest()[:8], 16) % n


def pick(region: str, duration_s: float, seed: str) -> list[Path]:
    """這首歌依序要用的照片：從 start_index 開始連續取，不夠才繞回第一張。

    ★連續取而不是隨機抽★ 連續取保證「張數 ≤ 這組總數」時一張都不會重複；
    隨機抽要另外去重，而且同一首重壓會換一批圖。
    """
    photos = available(region)
    if not photos:
        return []
    k = start_index(seed, len(photos))
    return [photos[(k + i) % len(photos)] for i in range(needed(duration_s))]


def region_of(style: str) -> str | None:
    """`scenery_asia` → `asia`；不是風景輪播回 None。"""
    if style.startswith("scenery_") and style[8:] in REGIONS:
        return style[8:]
    return None
