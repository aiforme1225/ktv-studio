"""主題、倒數提示燈／資訊卡的使用者預設、字型清單與匯入（規格書 §7.3、§8.6）。

2026-10-11 自 app/web/main.py 原樣搬出（3700 行的單檔拆成五個 router），
函式本體一字未改。對 `app.web.main` 的屬性賦值會同步到這裡（見 main.py 的
_MainModule），所以既有測試的 monkeypatch 照樣攔得到。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from app.core import config
from app.core.fontcheck import check_cached
from app.core.jobstore import JobStore

router = APIRouter()


@router.get("/api/themes")
async def list_themes() -> dict[str, Any]:
    """內建主題清單。

    ★回傳完整欄位，不只是 id/display_name/font/fontsize★
      Step 1 的主題卡片只需要這幾個欄位，但 Step 2 樣式設定頁的樣式調整區
      （§7.3 區塊 A）要在切換主題或按「重設為主題預設值」時，把顏色、
      描邊、版面、聲部配色等完整預設值填回控制項——回傳整個 dataclass
      是單一事實來源，不必另外維護一份「精簡版」跟「完整版」。
    """
    from dataclasses import asdict

    from app.core.ass.themes import DEFAULT_THEME, THEMES, load_custom_themes
    custom = load_custom_themes()
    # ★`default` 一併帶下去★ 前端原本兩支 JS 各寫死一個 'classic'，
    #   改預設主題時很容易漏掉其中一支 —— 漏掉的那個要等使用者做完一首歌
    #   才會發現樣式不對。見 themes.DEFAULT_THEME。
    return {"default": DEFAULT_THEME,
            "themes": [{**asdict(v), "custom": False} for v in THEMES.values()]
                      + [{**asdict(v), "custom": True} for v in custom.values()]}


@router.post("/api/themes")
async def save_theme(payload: dict[str, Any]) -> dict[str, Any]:
    """把目前的樣式另存成自訂主題（§7.3 區塊 A「另存為自訂主題」）。

    Body：`{display_name, base_theme, overrides}` —— 以 `base_theme` 為底，
    疊上樣式設定頁目前的覆寫值，存成一個新的具名主題。

    ★id 由後端產生★ 讓前端自己編 id 遲早會撞名或塞進奇怪的字元
      （它要當 YAML 的鍵、也會寫進 job.json 的 `spec.theme`）。
    """
    from app.core.ass.themes import (  # noqa: PLC0415
        DEFAULT_THEME, THEMES, get_theme, load_custom_themes, save_custom_theme,
    )
    from dataclasses import replace  # noqa: PLC0415

    name = str(payload.get("display_name", "")).strip()
    if not name:
        raise HTTPException(400, "主題名稱不可為空")

    base_id = payload.get("base_theme") or DEFAULT_THEME
    if base_id not in {**THEMES, **load_custom_themes()}:
        raise HTTPException(400, f"找不到這個主題：{base_id}")

    try:
        # get_theme 會把 overrides（含巢狀的 colors／singers）正確合併成 Theme
        merged = get_theme(base_id, dict(payload.get("overrides") or {}))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"樣式參數不正確：{exc}") from exc

    # ★給了 id 就是「更新既有主題」，沒給才產生新的★（2026-09-14）
    #   前端的「💾 更新目前主題」會帶 id 回來，連同名稱一起覆寫 ——
    #   所以「只改名字不動樣式」也走這條路，不必另外做一個改名 API。
    theme_id = payload.get("id") or _new_theme_id(name)

    # ★內建主題不可覆寫★ 與 `remove_theme()` 的規則對稱。
    #   前端雖然會停用按鈕，但 API 是公開的，擋在這裡才算數 ——
    #   放行的話會在 自訂主題.yaml 生出一個 id=classic 的項目，
    #   把內建主題整個遮掉，而且刪不得（刪除那邊擋內建 id）。
    if theme_id in THEMES:
        raise HTTPException(
            400, f"「{THEMES[theme_id].display_name}」是內建主題，不能覆寫。"
                 f"請用「另存為自訂主題」存成新的一個")

    # 更新時 id 必須真的存在 —— 否則等於用一個外部指定的 id 新建主題，
    # 那會繞過 `_new_theme_id()` 的命名規則（它保證 id 是安全的 ASCII）。
    if payload.get("id") and payload["id"] not in load_custom_themes():
        raise HTTPException(404, f"找不到這個自訂主題：{payload['id']}")

    save_custom_theme(replace(merged, id=theme_id, display_name=name))
    return {"ok": True, "id": theme_id, "display_name": name}


def _new_theme_id(name: str) -> str:
    """由名稱產生一個不會撞到既有主題的 id。

    ★只留 ASCII 英數★ id 會變成 YAML 的鍵、也會寫進 `job.json` 的
      `spec.theme`；中文名稱（常見）轉不出東西時就退回時間戳。
    """
    import re  # noqa: PLC0415
    from datetime import datetime  # noqa: PLC0415

    from app.core.ass.themes import THEMES, load_custom_themes  # noqa: PLC0415

    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    base = f"custom_{slug}" if slug else f"custom_{datetime.now():%Y%m%d_%H%M%S}"
    taken = {**THEMES, **load_custom_themes()}
    if base not in taken:
        return base
    for n in range(2, 100):
        if f"{base}_{n}" not in taken:
            return f"{base}_{n}"
    return f"custom_{datetime.now():%Y%m%d_%H%M%S}"


# ── 使用者預設（倒數提示燈、前奏資訊卡）（§7.3，2026-09-18）────────────
# ★這是「跨主題、跨歌曲」的一層★ 覆寫關係見 themes.get_theme()：
#     主題自己的值 → 這份預設 → 這首歌的 theme_overrides
# ★`/api/themes` 回的是主題**原本**的值，不含這一層★ 前端要自己合併，
#   否則面板顯示的會跟實際渲染出來的不一樣。
#
# ★型別要在這一層擋下來★ 這些值會被 `dataclasses.replace()` 直接塞進
#   Theme，型別錯了要等產生 ASS 時才炸，而那時錯誤訊息已經離現場很遠 ——
#   使用者看到的會是「重壓失敗」而不是「你剛才那個欄位填錯了」。

def _reject_unknown(payload: dict[str, Any], fields: tuple[str, ...],
                    what: str) -> None:
    unknown = sorted(set(payload) - set(fields))
    if unknown:
        raise HTTPException(400, f"不是{what}的欄位：{'、'.join(unknown)}")
    if not payload:
        raise HTTPException(400, "沒有要存的欄位")


def _need_int(payload: dict[str, Any], keys: tuple[str, ...]) -> None:
    # ★`bool` 要另外擋★ 在 Python 裡 `isinstance(True, int)` 是 True，
    #   JSON 的 `true` 會一路過關，最後變成 `\pos(1,840)`。
    for k in keys:
        if k in payload and (isinstance(payload[k], bool)
                             or not isinstance(payload[k], int)):
            raise HTTPException(400, f"{k} 必須是整數")


def _need_num(payload: dict[str, Any], keys: tuple[str, ...]) -> None:
    for k in keys:
        if k in payload and (isinstance(payload[k], bool)
                             or not isinstance(payload[k], (int, float))):
            raise HTTPException(400, f"{k} 必須是數字")


def _need_bool(payload: dict[str, Any], keys: tuple[str, ...]) -> None:
    for k in keys:
        if k in payload and not isinstance(payload[k], bool):
            raise HTTPException(400, f"{k} 必須是 true 或 false")


def _need_str(payload: dict[str, Any], keys: tuple[str, ...]) -> None:
    for k in keys:
        if k in payload and not isinstance(payload[k], str):
            raise HTTPException(400, f"{k} 必須是字串")


def _need_color(payload: dict[str, Any], keys: tuple[str, ...], *,
                allow_empty: bool) -> None:
    """顏色會交給 `hex_to_ass()`，格式不對是產生 ASS 時才炸 —— 提前擋。

    `allow_empty`：資訊卡每行的顏色留空代表「沿用上一層」，是合法值。
    """
    for k in keys:
        if k not in payload:
            continue
        v = payload[k]
        if not isinstance(v, str):
            raise HTTPException(400, f"{k} 必須是字串")
        if not v and allow_empty:
            continue
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", v):
            raise HTTPException(400, f"{k} 要是 #RRGGBB 格式，例如 #FFD700")


def _need_range(payload: dict[str, Any], key: str, lo: float, hi: float,
                note: str = "") -> None:
    if key in payload and not lo <= payload[key] <= hi:
        raise HTTPException(400, f"{key} 只能是 {lo}–{hi}{note}")


def _need_choice(payload: dict[str, Any], key: str,
                 allowed: tuple[str, ...]) -> None:
    if key in payload and payload[key] not in allowed:
        raise HTTPException(400, f"{key} 只能是 {'／'.join(allowed)}")


@router.get("/api/countdown-preset")
async def get_countdown_preset() -> dict[str, Any]:
    """目前的倒數預設。沒存過就回 `{"preset": null}`（＝完全照主題）。"""
    from app.core.ass.themes import load_countdown_preset  # noqa: PLC0415
    preset = load_countdown_preset()
    return {"preset": preset or None}


@router.put("/api/countdown-preset")
async def put_countdown_preset(payload: dict[str, Any]) -> dict[str, Any]:
    """把目前的倒數設定存成預設，之後所有歌、所有主題都套用。"""
    from app.core.ass.themes import (  # noqa: PLC0415
        COUNTDOWN_PRESET_FIELDS, save_countdown_preset)

    _reject_unknown(payload, COUNTDOWN_PRESET_FIELDS, "倒數設定")
    _need_int(payload, ("countdown_fontsize", "countdown_align", "countdown_x",
                        "countdown_y", "countdown_beats",
                        "countdown_dx", "countdown_dy"))
    _need_range(payload, "countdown_align", 1, 9, "（\\an 的九宮格）")
    _need_range(payload, "countdown_x", 0, 1920)
    _need_range(payload, "countdown_y", 0, 1080)
    _need_range(payload, "countdown_dx", -960, 960, "（水平位移）")
    _need_range(payload, "countdown_dy", -540, 540, "（垂直位移）")
    _need_choice(payload, "countdown_anchor", ("line", "fixed"))
    _need_bool(payload, ("countdown_with_line",))
    # ★空字串是合法的★ 它代表「沿用歌詞的已唱色」（見 Theme.countdown_color）
    _need_color(payload, ("countdown_color",), allow_empty=True)
    _need_str(payload, ("countdown_symbols",))
    sym = payload.get("countdown_symbols")
    if sym and len(sym) > 2:
        raise HTTPException(400, "倒數符號最多兩個字元（亮、暗各一），例如「★☆」")

    save_countdown_preset(payload)
    return {"ok": True, "preset": payload}


@router.delete("/api/countdown-preset")
async def remove_countdown_preset() -> dict[str, Any]:
    """刪掉倒數預設 ＝ 回復成主題自己的值。"""
    from app.core.ass.themes import clear_countdown_preset  # noqa: PLC0415
    return {"ok": True, "existed": clear_countdown_preset()}


# 資訊卡的欄位分組。★這幾組要與 themes.INFOCARD_PRESET_FIELDS 對得起來★
# 漏掉一個欄位的症狀是「存得進去、但型別亂填也不會被擋」，要等重壓才發現。
_IC_LINES = ("title", "artist", "credits")
_IC_INT = (("infocard_fontsize", "infocard_align", "infocard_x", "infocard_y",
            "infocard_lead_in_ms", "infocard_max_ms", "infocard_fade_ms",
            "infocard_letter_spacing")
           + tuple(f"infocard_{k}_{s}" for k in _IC_LINES
                   for s in ("fontsize", "dx", "dy")))
# ★第一個一定要是 infocard_color★ 下面用 `_IC_COLOR[1:]` 取「允許留空」的那幾個。
#   `infocard_outline_color`（2026-10-05）空字串＝沿用歌詞的描邊色，所以歸在後面。
_IC_COLOR = (("infocard_color", "infocard_outline_color")
             + tuple(f"infocard_{k}_color" for k in _IC_LINES))
_IC_FONT = ("infocard_font",) + tuple(f"infocard_{k}_font" for k in _IC_LINES)
_IC_NUM = ("infocard_line_gap", "infocard_outline")
_IC_BOOL = ("infocard_manual_pos", "infocard_show_credits", "infocard_always")


@router.get("/api/infocard-preset")
async def get_infocard_preset() -> dict[str, Any]:
    """目前的資訊卡預設。沒存過就回 `{"preset": null}`（＝完全照主題）。"""
    from app.core.ass.themes import load_infocard_preset  # noqa: PLC0415
    return {"preset": load_infocard_preset() or None}


@router.put("/api/infocard-preset")
async def put_infocard_preset(payload: dict[str, Any]) -> dict[str, Any]:
    """把目前的資訊卡設定存成預設，之後所有歌、所有主題都套用。"""
    from app.core.ass.themes import (  # noqa: PLC0415
        INFOCARD_PRESET_FIELDS, save_infocard_preset)

    _reject_unknown(payload, INFOCARD_PRESET_FIELDS, "資訊卡設定")
    _need_int(payload, _IC_INT)
    _need_num(payload, _IC_NUM)
    _need_bool(payload, _IC_BOOL)
    _need_str(payload, _IC_FONT)
    # ★每行的顏色允許留空★ 空字串＝沿用資訊卡的整體顏色，是合法設定；
    #   卡片層級的 infocard_color 則一定要有值（它是最後一層退路）。
    _need_color(payload, ("infocard_color",), allow_empty=False)
    _need_color(payload, _IC_COLOR[1:], allow_empty=True)
    _need_choice(payload, "infocard_pos", ("top", "middle", "bottom", "top_left", "top_right"))
    _need_range(payload, "infocard_align", 1, 9, "（\\an 的九宮格）")
    _need_range(payload, "infocard_x", 0, 1920)
    _need_range(payload, "infocard_y", 0, 1080)
    _need_range(payload, "infocard_line_gap", 0.5, 4, "（行高倍率）")
    # -1 ＝ 沿用主歌詞的描邊，所以下限是 -1 而不是 0
    _need_range(payload, "infocard_outline", -1, 20)
    # 範圍與面板上的滑桿一致（editor.html 的 #icSpacing）
    _need_range(payload, "infocard_letter_spacing", -20, 60, "（字距）")
    # ★「最長顯示」的上限不能是 20 秒★（2026-09-19）實測〈可惜沒如果〉官方 MV
    #   前奏 3 分 34 秒，資訊卡卻只顯示內建的 6 秒就收掉，之後兩分半畫面上
    #   沒有任何提示。後端本來就是 min(前奏可用長度, 這個值)，設得比前奏長
    #   就等於「顯示到倒數開始前」—— 擋在 20 秒等於讓長前奏的片永遠設不到。
    #   出現時機與淡入淡出維持 20 秒：那兩個再大就沒有意義了。
    _need_range(payload, "infocard_max_ms", 0, 600_000, " 毫秒")
    for k in ("infocard_lead_in_ms", "infocard_fade_ms"):
        _need_range(payload, k, 0, 20_000, " 毫秒")
    for k in _IC_LINES:
        _need_range(payload, f"infocard_{k}_fontsize", 0, 400)
        _need_range(payload, f"infocard_{k}_dx", -960, 960, "（水平位移）")
        _need_range(payload, f"infocard_{k}_dy", -540, 540, "（垂直位移）")

    save_infocard_preset(payload)
    return {"ok": True, "preset": payload}


@router.delete("/api/infocard-preset")
async def remove_infocard_preset() -> dict[str, Any]:
    """刪掉資訊卡預設 ＝ 回復成主題自己的值。"""
    from app.core.ass.themes import clear_infocard_preset  # noqa: PLC0415
    return {"ok": True, "existed": clear_infocard_preset()}


@router.get("/api/themes/{theme_id}/usage")
async def theme_usage(theme_id: str) -> dict[str, Any]:
    """有哪些工作區正在用這個主題。

    ★刪除前要講清楚會影響誰★（2026-09-14）刪掉主題之後，正在用它的歌會被
      退回 `classic`，下次重壓就變成另一種樣式 —— 而確認框原本只說「已經壓好
      的影片不受影響」，沒說**還沒壓的**有幾首會跟著變。

    只在刪除對話框開啟前呼叫一次，不放進 `GET /api/themes`：那個端點每次開頁
    都會打，為了一個平常用不到的數字去掃全部 job.json 不划算。
    """
    rows = []
    for s in JobStore.list_all(config.path_of("workspace_dir")):
        if s.job.spec.theme != theme_id:
            continue
        meta_path = Path(s.job.work_dir) / "meta.json"
        meta = (json.loads(meta_path.read_text(encoding="utf-8"))
                if meta_path.exists() else {})
        rows.append({"song_id": s.job.song_id,
                     "title": meta.get("title") or s.job.song_id,
                     "artist": meta.get("artist", "")})
    return {"theme_id": theme_id, "count": len(rows), "songs": rows}


THEME_NAME_MAX = 30        # 與樣式設定頁名稱欄的 maxlength 相同


@router.patch("/api/themes/{theme_id}")
async def rename_theme(theme_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """自訂主題改名（2026-10-12）。Body：`{display_name}`。只改名稱、樣式不動、id 不變。

    ★名稱不可與其他主題重複★（不分大小寫、前後空白不算）製作頁與樣式設定頁的
      主題卡片只印名稱，兩張同名的卡片分不出哪張是哪張。
    """
    from app.core.ass.themes import THEMES, load_custom_themes, rename_custom_theme  # noqa: PLC0415

    if theme_id in THEMES:
        raise HTTPException(400, "內建主題不能改名 —— 可以先「另存為自訂主題」再改")
    name = str((payload or {}).get("display_name", "")).strip()
    if not name:
        raise HTTPException(400, "主題名稱不可為空")
    if len(name) > THEME_NAME_MAX:
        raise HTTPException(400, f"主題名稱最多 {THEME_NAME_MAX} 個字")
    custom = load_custom_themes()
    if theme_id not in custom:
        raise HTTPException(404, f"找不到自訂主題：{theme_id}")
    clash = next((t.display_name for tid, t in {**THEMES, **custom}.items()
                  if tid != theme_id and t.display_name.strip().casefold() == name.casefold()), None)
    if clash:
        raise HTTPException(409, f"已經有叫「{clash}」的主題了，換個名字吧")
    rename_custom_theme(theme_id, name)
    return {"ok": True, "id": theme_id, "display_name": name}


@router.delete("/api/themes/{theme_id}")
async def remove_theme(theme_id: str) -> dict[str, Any]:
    """刪除自訂主題。★內建主題刪不得★"""
    from app.core.ass.themes import THEMES, delete_custom_theme  # noqa: PLC0415

    if theme_id in THEMES:
        raise HTTPException(400, "內建主題不能刪除")
    if not delete_custom_theme(theme_id):
        raise HTTPException(404, f"找不到自訂主題：{theme_id}")
    return {"ok": True, "id": theme_id}


# ── 字型（JASSUB 用）──────────────────────────────────────────────────────
FONT_EXT = {".otf", ".ttf", ".ttc", ".otc", ".woff2"}

# 字型選單的顯示名。★鍵是字型檔內部宣告的 Family 名★（不是檔名）——
# 使用者看得懂的是「思源黑體」，不是「Noto Sans CJK TC」；
# 沒列到的字型就原樣顯示它的英文字族名。
FONT_LABELS = {
    "Noto Sans CJK TC": "思源黑體（黑體）",
    "Noto Sans CJK TC Black": "思源黑體 特粗",
    "Noto Serif CJK TC": "思源宋體（明體）",
    "jf-openhuninn-2.1": "jf open 粉圓（圓體）",
    "Iansui": "芫荽（手寫）",
    # ── 2026-09-24 新增：可愛／手繪／中國風／科技 各兩款（見 字型/授權說明.md）──
    # ★鍵是 nameID 1★ 霞鶩文楷的 nameID 1 是「LXGW WenKai TC Medium」
    #   （16 才是不帶字重的「LXGW WenKai TC」），寫錯鍵選單就只會顯示英文名。
    "JasonHandwriting3": "清松手寫體3 呆萌（可愛）",
    "Xiaolai": "小賴字體（可愛）",
    "JasonHandwriting2": "清松手寫體2 秀氣（手繪）",
    "LXGW Marker Gothic": "霞鶩漫黑（手繪・麥克筆）",
    "LXGW WenKai TC Medium": "霞鶩文楷 TC（中國風・楷書）",
    "JasonHandwriting5p": "清松手寫體5 行楷（中國風）",
    "Cubic 11": "俐方體11號（科技・點陣）",
    "GenSekiGothic2 TW B": "源石黑體（科技・工業風）",
}

# ╔══════════════════════════════════════════════════════════════════════╗
# ║ ★字型選單依風格分組★（2026-09-25 使用者要求「風格一樣的排在一起」） ║
# ║                                                                      ║
# ║ 原本選單是照**檔名**排序的（`files = sorted(...)`），於是「清松手寫體 ║
# ║ 3 呆萌（可愛）」與「小賴字體（可愛）」一個在中間、一個在最後，       ║
# ║ 想比較同一種風格要上下來回找。                                       ║
# ║                                                                      ║
# ║ ★分組與順序只在這裡定義一次★ 前端照 `font_groups` 的順序畫 `<optgroup>`║
# ║   —— 兩邊各寫一份清單，加新字型時遲早只改到一邊。                    ║
# ║ ★沒列到的字型一律歸「匯入的字型」★ 使用者自己匯入的字型我們不知道   ║
# ║   它的風格，硬猜不如老實放在最後一組。                               ║
# ╚══════════════════════════════════════════════════════════════════════╝
FONT_GROUPS = [
    ("basic", "基本字型（黑體・明體・圓體）"),
    ("cute", "可愛"),
    ("hand", "手繪・手寫"),
    ("chinese", "中國風"),
    ("tech", "科技"),
    ("imported", "匯入的字型"),
]
# 鍵同 FONT_LABELS（nameID 1）。組內照這裡列的先後排。
FONT_GROUP_OF = {
    "Noto Sans CJK TC": "basic",
    "Noto Sans CJK TC Black": "basic",
    "Noto Serif CJK TC": "basic",
    "jf-openhuninn-2.1": "basic",
    "JasonHandwriting3": "cute",
    "Xiaolai": "cute",
    "Iansui": "hand",
    "JasonHandwriting2": "hand",
    "LXGW Marker Gothic": "hand",
    "LXGW WenKai TC Medium": "chinese",
    "JasonHandwriting5p": "chinese",
    "Cubic 11": "tech",
    "GenSekiGothic2 TW B": "tech",
}


def _font_sort_key(family: str, label: str) -> tuple[int, int, str]:
    """字型選單的排序鍵：先依組別，組內依 FONT_GROUP_OF 的先後，匯入的依名稱。"""
    order = [g for g, _label in FONT_GROUPS]
    group = FONT_GROUP_OF.get(family, "imported")
    curated = list(FONT_GROUP_OF)
    pos = curated.index(family) if family in curated else len(curated)
    return (order.index(group), pos, label.casefold())

# 後備字型的優先序（由高到低）。挑最中性、字符覆蓋率最高的，
# 不要讓比對失敗的字幕退成手寫體或特粗體。
_FALLBACK_PREFER = ["Noto Sans CJK TC", "Noto Serif CJK TC"]


def _family_of(stem: str) -> str:
    """由**檔名**推字族名：`NotoSansTC-Bold` → `noto sans tc`。

    ★這只是別名，不是字型的真名★ 真名要從檔案裡讀（`_real_families`）。
      保留它是因為本專案的 ASS `Style:` 行寫的正是這個檔名風格的名字，
      要讓 JASSUB 的按需載入能被觸發（見 `list_fonts`）。
    """
    import re
    base = stem.split("-")[0]                       # 去掉 -Bold / -Regular
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base)   # NotoSans → Noto Sans
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
    return spaced.lower()


def _real_families(path: Path) -> list[str]:
    """讀出字型檔**內部宣告的**字族名（小寫）。解析不了就回空清單。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ libass 認的是字型檔裡的名字，不是檔名 ★★（2026-09-06 實測）        ║
    ║                                                                      ║
    ║ 本專案的 `NotoSansTC-Bold.otf`，檔案內部宣告的 Family 是              ║
    ║ **`Noto Sans CJK TC`** —— 不是檔名推出來的 `Noto Sans TC`。          ║
    ║                                                                      ║
    ║ 後果是 Web 預覽**完全沒有字幕**：libass 找不到 `Noto Sans TC`，      ║
    ║ 退回內建的 LiberationSans，而它沒有任何 CJK 字符，於是每一個中文字   ║
    ║ 都渲染失敗（console 會刷一整排                                       ║
    ║ `failed to find any fallback with glyph 0x6709`，0x6709 就是「有」）。║
    ║ **畫面上一片空白，而且不會拋任何錯誤。**                              ║
    ║                                                                      ║
    ║ 成品之所以看得到字幕，是 ffmpeg 走 fontconfig，那一層會做模糊匹配 —— ║
    ║ 所以「成品有字幕」不能用來證明字型設定是對的。                        ║
    ╚══════════════════════════════════════════════════════════════════════╝

    只讀 header ＋ table directory ＋ name 表，不會把 16 MB 的檔案整個載進來。
    """
    import struct  # noqa: PLC0415

    try:
        with path.open("rb") as f:
            head = f.read(12)
            if len(head) < 12:
                return []
            if head[:4] == b"ttcf":              # TTC 字型集合：改指向第一個字型
                f.seek(12)
                (first,) = struct.unpack(">I", f.read(4))
                f.seek(first)
                head = f.read(12)
            (num_tables,) = struct.unpack(">H", head[4:6])
            if not 0 < num_tables < 512:          # woff2 等非 sfnt 格式會落在這裡
                return []
            directory = f.read(num_tables * 16)
            name_off = name_len = 0
            for i in range(num_tables):
                tag, _cs, off, ln = struct.unpack(">4sIII", directory[i * 16:i * 16 + 16])
                if tag == b"name":
                    name_off, name_len = off, ln
                    break
            if not name_len:
                return []
            f.seek(name_off)
            tbl = f.read(name_len)

        _fmt, count, str_off = struct.unpack(">HHH", tbl[:6])
        # ★nameID 1（Family）要排在 16（Typographic Family）前面★（2026-09-09）
        #   `NotoSansTC-Black.otf` 兩者不同：1 是 `Noto Sans CJK TC Black`、
        #   16 是 `Noto Sans CJK TC`。ASS 的 Fontname 要指定到「特粗」這個
        #   字重，靠的就是 nameID 1 那個完整名字；name table 的實體順序
        #   不保證，所以這裡自己按 nameID 分組再合併，不要依賴檔案順序。
        by_nid: dict[int, list[str]] = {1: [], 16: []}
        for i in range(count):
            rec = tbl[6 + i * 12:18 + i * 12]
            if len(rec) < 12:
                break
            pid, _eid, _lid, nid, ln, off = struct.unpack(">HHHHHH", rec)
            if nid not in (1, 16):
                continue
            raw = tbl[str_off + off:str_off + off + ln]
            try:
                txt = raw.decode("utf-16-be") if pid in (0, 3) else raw.decode("latin-1")
            except UnicodeDecodeError:
                continue
            # ★只收 ASCII★ 同一支字型常常同時放中文名（「思源黑體」），
            #   而 ASS 與 libass 這一路用的都是英文名。
            txt = txt.strip()
            if txt and txt.isascii() and txt not in by_nid[nid]:
                by_nid[nid].append(txt)

        # ★保留原始大小寫★ 字型選單要顯示「Noto Sans CJK TC」而不是全小寫；
        #   查表用的鍵由呼叫端自己 .lower()。
        out: list[str] = []
        for txt in by_nid[1] + by_nid[16]:
            if txt.lower() not in {o.lower() for o in out}:
                out.append(txt)
        return out
    except (OSError, struct.error, IndexError):
        return []


@router.get("/api/fonts")
async def list_fonts() -> dict[str, Any]:
    """回傳 JASSUB 需要的 `availableFonts` 對照表與後備字型。

    ★鍵要同時放「字型真名」與「檔名別名」★（2026-09-06 實測後改）

    JASSUB 是這樣用這張表的（`jassub-worker.js` 的 `findAvailableFonts`）：
      1. 掃過 ASS 的每個 `Style:` 行，拿 `Fontname` 去查這張表 → 有才載入
      2. 另外把 `fallbackFont` 這個鍵也載入一份，當作找不到字型時的退路

    而 libass 在**載入之後**，是用字型檔內部宣告的名字去比對 `Fontname`。
    本專案兩邊剛好不一樣（`Noto Sans TC` vs `Noto Sans CJK TC`），所以：

      · 只放檔名別名 → 字型載入得了，但 libass 比對不到 → 退回無 CJK 的
        內建字型，**中文全部渲染失敗、畫面一片空白**
      · 只放真名     → ASS 的 Fontname 查不到 → 根本不會去載入

    兩個鍵都放，並讓 `fallbackFont` 指向**真名**，兩段才會接起來。
    """
    d = config.path_of("fonts_dir")
    files = sorted(p for p in d.iterdir() if p.suffix.lower() in FONT_EXT) if d.exists() else []

    fonts: dict[str, str] = {}
    by_file: dict[str, str] = {}          # 樣式設定頁字型選單：檔名 → 送給 ASS 的 family
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 同一個 family 的多個字重必須各自列出來 ★★（2026-09-09 使用者回報）║
    # ║                                                                      ║
    # ║ 症狀：樣式設定頁的「粗體」勾與不勾**看不出任何差別**。                ║
    # ║                                                                      ║
    # ║ 原因不在 ASS（Bold 欄位有正確寫 -1／0），而在字型載入這一層：         ║
    # ║ `NotoSansTC-Bold.otf` 與 `NotoSansTC-Regular.otf` 兩支檔案，內部      ║
    # ║ 宣告的 Family **都是** `Noto Sans CJK TC`，`_family_of()` 推出來的    ║
    # ║ 檔名別名**也都是** `noto sans tc` —— 兩個鍵都被排序在前的 Bold 佔走， ║
    # ║ `setdefault` 讓 Regular **完全沒有任何鍵指向它、永遠不會被載入**。    ║
    # ║ libass 手上只有粗體那一支字重，Bold=0 自然也只能畫出粗的。            ║
    # ║                                                                      ║
    # ║ JASSUB 的 `availableFonts` 是「一個 family 對一支檔案」的字典，       ║
    # ║ 塞不下多字重；解法是另外回報 `families`，讓前端在建立 renderer 後     ║
    # ║ 用 `jassub.addFont(url)` 把該 family 的其餘字重補進 libass。          ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    # ★第一輪只註冊 nameID 1（字型自己的正式名稱）★（2026-09-09）
    #   `NotoSansTC-Black.otf` 的 nameID 16 也叫 `Noto Sans CJK TC`，而檔名
    #   排序 Black 在 Bold 前面 —— 若一輪跑完，`noto sans cjk tc` 這個鍵會被
    #   **特粗**那支搶走，一般字幕就會莫名其妙變成特粗，還白白多載 17 MB。
    #   分兩輪：正式名稱優先，其餘別名只填補還空著的鍵。
    aliases: list[tuple[str, str]] = []
    families: dict[str, dict[str, Any]] = {}
    real_first: str | None = None
    for f in files:
        url = f"/api/fonts/{f.name}"
        real = _real_families(f)                      # 原始大小寫，nameID 1 在前
        if real:
            fonts.setdefault(real[0].lower(), url)
        aliases += [(fam.lower(), url) for fam in real[1:]]
        aliases.append((_family_of(f.stem), url))     # 檔名別名，觸發按需載入
        # ★每支檔案再給一個唯一鍵★ 上面兩種鍵都可能撞名（同 family 的不同
        #   字重），唯一鍵保證任何一支檔案都「查得到、載得動」。
        fonts.setdefault(f.stem.lower(), url)
        # ★分組用 nameID 1★ 「Noto Sans CJK TC Black」與「Noto Sans CJK TC」
        #   是**不同的 family**：libass 的字重只有粗／不粗兩檔，特粗要靠
        #   完整字族名才選得到，所以它本來就該是選單上獨立的一項。
        fam_key = real[0] if real else _family_of(f.stem)
        by_file[f.name] = fam_key
        ent = families.setdefault(fam_key, {"label": FONT_LABELS.get(fam_key, fam_key),
                                            # 選單分組用（見 FONT_GROUPS）
                                            "group": FONT_GROUP_OF.get(fam_key, "imported"),
                                            "files": [], "urls": []})
        ent["files"].append(f.name)
        ent["urls"].append(url)
        # ★中文可用性只驗這個 family 的第一支★（2026-09-22）
        #   同一個 family 的各個字重出自同一套字符集，缺字狀況一致；
        #   九支字型全掃一遍是 0.2 秒，而 check_cached 會依
        #   (路徑, mtime, 大小) 快取，開頁時不會重算。
        if "cjk" not in ent:
            ent["cjk"] = check_cached(f)
        if real and real_first is None:
            real_first = real[0]

    # 第二輪：typographic family 與檔名別名，只填補還空著的鍵。
    # ★極端字重排最後★ `Noto Sans TC` 這個檔名別名同時對得上 Black／Bold／
    #   Regular 三支，讓它落到「特粗」上會使舊工作區（`theme_overrides.font`
    #   還存著舊名稱）的字幕整個變超粗。一般字重優先。
    extreme = ("black", "heavy", "extrabold", "extralight", "thin")
    aliases.sort(key=lambda kv: any(w in kv[1].lower() for w in extreme))
    for key, url in aliases:
        fonts.setdefault(key, url)

    # ★fallbackFont 必須是「真名」★ 它決定 libass 找不到字型時退到哪裡；
    #   指向別名的話，退過去仍然是比對不到的那個名字。
    #
    # ★不可以用「排序後的第一支」★（2026-09-09，加入新字型後才發現）
    #   檔案是照檔名排序的，加進芫荽（`Iansui-*`）之後第一支就變成它 ——
    #   於是任何比對不到的字型都會退成**手寫體**。後備字型要挑最中性、
    #   字符覆蓋率最高的那一支，也就是思源黑體。
    fallback = next((f for f in (_FALLBACK_PREFER + list(fonts))
                     if f.lower() in fonts), real_first)
    # ★選單照風格排，不照檔名排★（2026-09-25）dict 的插入順序就是前端
    #   `Object.entries()` 走訪的順序，所以在這裡排好就夠了。
    families = dict(sorted(families.items(),
                           key=lambda kv: _font_sort_key(kv[0], kv[1]["label"])))
    return {"availableFonts": fonts,
            "fallbackFont": fallback.lower() if fallback else None,
            "files": [p.name for p in files],
            "by_file": by_file,
            # {family 真名: {label, group, files[], urls[]}} —— 樣式設定頁用它列選單，
            # 並把同 family 的所有字重都餵進 libass（粗體才會生效）
            "families": families,
            # 選單的分組標題與先後（前端畫成 <optgroup>）
            "font_groups": [{"id": g, "label": label} for g, label in FONT_GROUPS]}


@router.get("/api/fonts/{name}")
async def get_font(name: str) -> FileResponse:
    d = config.path_of("fonts_dir")
    # ★只比對檔名，不接路徑★ 同 workspace_of 的理由：name 來自 URL
    p = next((f for f in d.iterdir() if f.name == name), None) if d.exists() else None
    if p is None or p.suffix.lower() not in FONT_EXT:
        raise HTTPException(404, f"找不到字型：{name}")
    return FileResponse(p, media_type="font/otf")


FONT_MAX_BYTES = 60 * 1024 * 1024        # 單檔上限：CJK 字型常常 20–40 MB


@router.post("/api/fonts")
async def upload_font(request: Request, filename: str) -> dict[str, Any]:
    """匯入字型檔，存進 `字型/`（§7.3 樣式設定頁）。

    ★不走 multipart★ 專案沒有 `python-multipart`，為了收一個檔案加一個相依
    不划算 —— 前端把位元組丟進 body、檔名走 query，同樣的資訊少一個相依。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 副檔名對，不代表內容是字型 ★★                                      ║
    ║                                                                      ║
    ║ 真正的驗證是「解析得出字族名」—— 解不出來就不是字型，或是壞檔。      ║
    ║ 而且那個名字本來就非讀不可：libass 認的是**字型檔內部宣告的名字**，   ║
    ║ 不是檔名（見 `_real_families` 的方框）。先讀出來，使用者才知道這支    ║
    ║ 字型在選單裡會叫什麼。                                                ║
    ║                                                                      ║
    ║ ★先寫暫存再 os.replace★ 直接寫目的檔的話，中途失敗會在 `字型/` 留下  ║
    ║ 一個壞檔，而它下次就會被字型清單掃到。                                ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    name = Path(filename).name              # ★只取檔名，不接路徑★
    ext = Path(name).suffix.lower()
    if not name or name.startswith("."):
        raise HTTPException(400, "檔名不合法")
    if ext not in FONT_EXT:
        raise HTTPException(
            400, f"只收字型檔（{'、'.join(sorted(FONT_EXT))}），收到的是 "
                 f"{ext or '沒有副檔名的檔案'}")

    data = await request.body()
    if not data:
        raise HTTPException(400, "檔案是空的")
    if len(data) > FONT_MAX_BYTES:
        raise HTTPException(
            413, f"字型檔太大（{len(data) / 1024 / 1024:.1f} MB，"
                 f"上限 {FONT_MAX_BYTES // 1024 // 1024} MB）")

    d = config.path_of("fonts_dir")
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{name}.uploading"
    try:
        tmp.write_bytes(data)
        families = _real_families(tmp)
        if not families:
            raise HTTPException(
                400, "這個檔案解析不出字型名稱 —— 可能不是有效的字型檔，"
                     "或檔案已損壞")
        dest = d / name
        replaced = dest.exists()
        os.replace(tmp, dest)               # 同一個磁碟，原子性替換
    finally:
        tmp.unlink(missing_ok=True)

    # ★匯入當下就要講清楚這支字型能不能用★（2026-09-22 使用者實測後補）
    #   `natumemozi.ttf` 取樣 132 個中文常用字有 11 個畫不出來 ——
    #   而 libass 遇到這種字是**默默留白**，不講的話使用者會等到影片
    #   壓完才發現歌詞缺字，那時已經花掉好幾分鐘的運算。
    return {"ok": True, "name": name, "families": families,
            "replaced": replaced, "size": len(data),
            "cjk": check_cached(dest)}
