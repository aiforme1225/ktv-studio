"""純音訊來源的背景樣式清單（規格書 §4.3.2.1，2026-10-04 起 13 款；10-11 加世界風景照 5 款、10-19 加台灣風景 1 款，§4.3.2.3）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 樣式名單只在這裡定義一次 ★★                                          ║
║                                                                          ║
║ models（預設值）、S2（認不認得這個值）、S8（怎麼畫）、CLI（說明文字）、   ║
║ Web（製作頁與樣式設定頁的縮圖卡）全都讀這一份。前端不寫死任何樣式 id，   ║
║ 由 GET /api/backgrounds 取得 —— 多一款樣式不必改兩邊、也不會一邊漏掉。   ║
║                                                                          ║
║ 這支模組刻意**不 import 任何影像處理**：models 與 CLI 只要名單，不該為了  ║
║ 它把 PIL／numpy 拉進來。實際怎麼畫在 app/core/backgrounds.py。            ║
╚══════════════════════════════════════════════════════════════════════════╝

★舊值相容★ 2026-10-04 之前只有 `motion`（呼吸微動態）與 `static`（靜態），
  兩個 id 都保留、畫法完全不變：`motion` ＝「呼吸（輕）」、`static` ＝「封面模糊」。
  舊工作區的 job.json 一個字都不必改。

欄位：
  id          存進 JobSpec.background 的值（也是 CLI --background 的值）
  label       畫面上的名稱
  kind        static／dynamic（縮圖卡分兩排）
  cover_base  背景本身是不是取自封面（模糊封面、封面配色）。★關掉「顯示專輯封面」
              時這類背景改用內建預設背景★（2026-10-04 使用者定案：勾掉就完全看不到
              封面相關的圖案），所以卡片上的「取自封面」只在有勾選時顯示
  desc        一句話說明（縮圖卡的 title）
  extra_s     4 分鐘的歌比「封面模糊」多花幾秒壓制（2026-10-04 實測，1080p
              含燒字幕；「封面模糊」本身約 50 秒）
"""

from __future__ import annotations

import re
from typing import Any

STYLES: list[dict[str, Any]] = [
    # ── 動態 ──
    {"id": "breathe", "label": "呼吸（明顯）", "kind": "dynamic", "cover_base": True,
     "desc": "整個畫面緩慢放大縮小，8 秒一次、幅度 10% —— 一眼看得出在動", "extra_s": 5},
    {"id": "motion", "label": "呼吸（輕）", "kind": "dynamic", "cover_base": True,
     "desc": "同上但很輕：12 秒一次、幅度 4%（2026-10-04 之前的「呼吸微動態」）",
     "extra_s": 5},
    # 背景推移、星空閃爍：2026-10-12 改用 perspective 次像素平移（原本 crop 一格一格跳），
    #   S8 實跑 4:15 的歌比封面模糊多 57／32 秒（改版前 0／−5，scripts/measure_bg_smoothness.py）。
    #   使用者看過數字後定案：要順、接受多花的時間
    {"id": "drift", "label": "背景推移", "kind": "dynamic", "cover_base": True,
     "desc": "模糊的背景緩緩平移，封面卡輕輕上下浮動", "extra_s": 55},
    {"id": "vinyl", "label": "黑膠唱片", "kind": "dynamic", "cover_base": True,
     "desc": "旋轉的黑膠唱片，封面當唱片標籤（不顯示封面時改為素色標籤）",
     "extra_s": 25},
    {"id": "spectrum", "label": "音樂頻譜", "kind": "dynamic", "cover_base": True,
     "desc": "柱狀頻譜跟著音樂跳，放在封面卡後面", "extra_s": 35},
    {"id": "flow", "label": "流動漸層", "kind": "dynamic", "cover_base": True,
     "desc": "取封面的顏色做成緩慢流動的漸層（灰暗的封面效果較不明顯）",
     "extra_s": 25},
    {"id": "bokeh", "label": "散景光點", "kind": "dynamic", "cover_base": True,
     "desc": "柔和的光點在模糊背景上緩緩飄浮", "extra_s": 30},
    {"id": "starfield", "label": "星空閃爍", "kind": "dynamic", "cover_base": False,
     "desc": "深藍夜空，星星忽明忽暗", "extra_s": 30},
    {"id": "neon", "label": "霓虹格線", "kind": "dynamic", "cover_base": False,
     "desc": "復古霓虹風：紫色夕陽與往前捲動的格線地板", "extra_s": 0},
    # ── 世界風景照輪播（2026-10-11，app/core/scenery.py）──
    #   六組依地區分（五大洲＋台灣）、彼此不重複；每張 10 秒、淡入淡出＋緩慢縮放，每組至少 60 張（10 分鐘）。
    #   照片全為公有領域／CC0（使用者會公開放上 YouTube）。★背景配色不套★（照片維持原色）
#   extra_s：4:15 的歌 1080p 實測與「呼吸（明顯）」同級（v3.88 改縮放後同一輪 86–98 秒 vs 87 秒，
#   scripts/measure_scenery_render.py）
    {"id": "scenery_asia", "label": "世界風景：亞洲", "kind": "dynamic", "cover_base": False,
     "scenery": "asia", "desc": "亞洲風景照輪播，每張 10 秒、緩慢縮放（公有領域／CC0 照片）",
     "extra_s": 10},
    {"id": "scenery_europe", "label": "世界風景：歐洲", "kind": "dynamic", "cover_base": False,
     "scenery": "europe", "desc": "歐洲風景照輪播，每張 10 秒、緩慢縮放（公有領域／CC0 照片）",
     "extra_s": 10},
    {"id": "scenery_americas", "label": "世界風景：美洲", "kind": "dynamic", "cover_base": False,
     "scenery": "americas", "desc": "美洲風景照輪播，每張 10 秒、緩慢縮放（公有領域／CC0 照片）",
     "extra_s": 10},
    {"id": "scenery_africa", "label": "世界風景：非洲", "kind": "dynamic", "cover_base": False,
     "scenery": "africa", "desc": "非洲風景照輪播，每張 10 秒、緩慢縮放（公有領域／CC0 照片）",
     "extra_s": 10},
    {"id": "scenery_oceania", "label": "世界風景：大洋洲", "kind": "dynamic", "cover_base": False,
     "scenery": "oceania", "desc": "大洋洲風景照輪播，每張 10 秒、緩慢縮放（公有領域／CC0 照片）",
     "extra_s": 10},
    # 台灣（2026-10-19 使用者要求）：第六組，做法同上；亞洲那組沒有台灣的照片，六組互不重複
    {"id": "scenery_taiwan", "label": "台灣風景", "kind": "dynamic", "cover_base": False,
     "scenery": "taiwan", "desc": "台灣風景照輪播，每張 10 秒、緩慢縮放（公有領域／CC0 照片）",
     "extra_s": 10},
    # ── 靜態 ──
    {"id": "static", "label": "封面模糊", "kind": "static", "cover_base": True,
     "desc": "模糊壓暗的封面當底（2026-10-04 之前的「靜態」）", "extra_s": 0},
    {"id": "palette", "label": "封面配色漸層", "kind": "static", "cover_base": True,
     "desc": "取封面的主要顏色做成斜向漸層", "extra_s": 0},
    {"id": "sunset", "label": "霓虹夕陽", "kind": "static", "cover_base": False,
     "desc": "復古霓虹風的靜態版：紫色天空、條紋夕陽、格線地板", "extra_s": 0},
    {"id": "stars", "label": "星空", "kind": "static", "cover_base": False,
     "desc": "深藍夜空與星點", "extra_s": 0},
]

# ★新做的歌預設「呼吸（明顯）」★（2026-10-04 使用者回報「呼吸微動態沒有動態的感覺」，
#   定案保留兩種強度、預設用明顯的）。舊工作區存的是 motion，照舊是輕的。
DEFAULT_STYLE = "breathe"

# ── 背景配色（2026-10-04 使用者要求：「這些背景都是紅紫色系，請提供調色盤」）──
#
# JobSpec.bg_colors 是 None（自動：取自封面的用封面的顏色，其他用內建配色）或
# 2–3 個 "#rrggbb"（漸層的色 1→色 3）。給了顏色就**每一款都照它畫**：程式產生的
# 畫面（預設背景、漸層、夜空、霓虹、散景、頻譜、唱片標籤）用這組顏色重畫，取自
# 封面的模糊背景則依明暗染成這組漸層（保留封面的光影，換掉它的顏色）。
#
# 預設配色組只是「一次填好三個顏色」的捷徑，存進 job.json 的仍是顏色本身 ——
# 之後改了預設組的定義，已經做好的歌不會跟著變。
PALETTES: list[dict[str, Any]] = [
    {"id": "night", "label": "夜空藍紫", "colors": ["#3b2a8f", "#2f7fd0", "#b03a8c"]},
    {"id": "sunset", "label": "日落橘粉", "colors": ["#ff7a45", "#e8456b", "#6a2c91"]},
    {"id": "ocean", "label": "海洋藍綠", "colors": ["#0b4f8a", "#13a0b8", "#2bd1a8"]},
    {"id": "forest", "label": "森林綠", "colors": ["#1f4d2b", "#4f9a3a", "#c2d96b"]},
    {"id": "sakura", "label": "櫻花粉", "colors": ["#f4a3c0", "#c96fa8", "#6b4fa0"]},
    {"id": "gold", "label": "金色暖陽", "colors": ["#f6c453", "#e07b39", "#7a3b1e"]},
    {"id": "mono", "label": "冷灰黑白", "colors": ["#1b1f27", "#6b7280", "#d6d9e0"]},
    {"id": "neon", "label": "霓虹青粉", "colors": ["#00d4ff", "#7b2ff7", "#ff2fb0"]},
]

_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


def normalize_colors(value: Any) -> list[str] | None:
    """把各種寫法整理成 ["#rrggbb", …]（2–3 個）；None／空 ＝ 自動。不合格拋 ValueError。

    接受：清單、逗號分隔的字串（CLI）、預設配色組的 id（CLI 的 --bg-colors sunset）。
    """
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, str):
        pal = next((p for p in PALETTES if p["id"] == value.strip()), None)
        if pal:
            return list(pal["colors"])
        value = [v for v in value.split(",") if v.strip()]
    out = []
    for v in value:
        m = _HEX.match(str(v).strip())
        if not m:
            raise ValueError(f"顏色要寫成 #rrggbb，收到：{v!r}")
        out.append("#" + m.group(1).lower())
    if not 2 <= len(out) <= 3:
        raise ValueError(f"背景配色要 2 或 3 個顏色，收到 {len(out)} 個")
    return out


def colors_rgb(colors: list[str] | None) -> list[tuple[int, int, int]] | None:
    """["#rrggbb", …] → [(r, g, b), …]；None 原樣回傳。"""
    if not colors:
        return None
    return [tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in colors]  # type: ignore[misc]


_BY_ID = {s["id"]: s for s in STYLES}
STYLE_IDS: tuple[str, ...] = tuple(_BY_ID)


def is_style(value: Any) -> bool:
    """是不是內建的背景樣式（不是的話，就是使用者自訂的圖片／影片路徑）。"""
    return isinstance(value, str) and value in _BY_ID


def style_of(style_id: str) -> dict[str, Any]:
    """樣式的完整定義。不認得的 id 拋 KeyError —— 呼叫端應先用 is_style 判斷。"""
    return _BY_ID[style_id]
