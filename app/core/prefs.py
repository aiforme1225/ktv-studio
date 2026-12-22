"""使用者偏好（設定頁的開關，§7.5）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼不寫進 config.yaml ★★（2026-09-19）                              ║
║                                                                          ║
║ `config.yaml` 是**使用者手改的檔**，裡面有大量說明為什麼的註解 ——        ║
║ 程式用 yaml.safe_dump 寫回去會把註解全部洗掉。那些註解是這個專案最貴的   ║
║ 東西之一（每一條都對應一次實測或一個踩過的坑）。                         ║
║                                                                          ║
║ 所以偏好走自己的檔，與 `主題/*預設.yaml` 同一套做法：白名單過濾、        ║
║ mtime 快取、原子寫入。壞掉或手改亂了就回預設，不讓製作流程掛掉。         ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

from app.core import config

PREFS_FILE = "使用者偏好.yaml"

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 單首與批次分開設定 ★★（2026-09-19 使用者要求）                        ║
# ║                                                                          ║
# ║ 兩種情境要的東西相反：                                                   ║
# ║   單首 —— 做完本來就要進樣式設定頁調，第一次壓出來的成品幾乎一定會被     ║
# ║           下一次重壓取代（實測長片省 67.6 秒），所以預設停在預覽。       ║
# ║   批次 —— 丟十首進去的人不會一首一首調。全部停在預覽的話，他得按十次     ║
# ║           「產生成品」，反而更煩，所以預設一路做到成品。                 ║
# ║                                                                          ║
# ║ ★判定批次看的是「展開之後的首數」★ 一個資料夾也是一個 input，但會展開   ║
# ║ 成很多首 —— 用 inputs 的長度判斷會把整個資料夾當成單首（見 main.py）。   ║
# ║                                                                          ║
# ║ ★這是 Web UI 的偏好，不是 JobSpec 的預設★ `JobSpec.stop_at_preview`      ║
# ║ 仍然是 False —— CLI 是給自動化用的，不該被一個看不見的偏好檔左右，       ║
# ║ 要停在預覽就明講 `--stop-at-preview`。                                   ║
# ╚══════════════════════════════════════════════════════════════════════════╝
DEFAULTS: dict[str, Any] = {
    "single_stop_at_preview": True,    # 單首：做到能預覽就停
    "batch_stop_at_preview": False,    # 批次：一路做到成品
    # 製作頁「輸出設定」的音軌順序（2026-09-24）：記住上次選的。
    #   播放環境通常是固定的（家裡的點歌機只認第一條軌、或一律用 PotPlayer），
    #   每做一首就要重選一次只是在考驗記性。與上面兩個開關同一個原則：
    #   ★這是建立新工作時的預設，建好的工作各自帶著自己的值★
    "track_order": "instrumental_first",
    # 線上影片的預設下載畫質（2026-10-08 使用者要求）：設定頁設、製作頁的
    #   「下載畫質」選單以它為初始值（那裡改的只算這一次，不回寫這裡）。
    #   ★內建 1080 ＝ 改版前的實際效果★ 見 download.py 的方框；值同 download.QUALITIES
    "download_quality": "1080",
    # 字幕時間軸頁的自訂快捷鍵（2026-09-24）：{動作代號: 組合鍵}。
    #   ★只存「改過的」★ 沒出現在這裡的動作用前端的內建鍵 —— 內建鍵日後
    #   調整時，沒改過的人會自動跟上，不會被一份舊快照釘住。
    #   組合鍵格式見 _COMBO；空字串＝使用者刻意「不指定」這個動作。
    "timeline_shortcuts": {},
    # 時間軸頁「推一格」的步距（毫秒）：一般按鍵用 fine，按住 Shift 用 coarse。
    #   ★與 web/shortcuts.js 的 DEFAULT_STEPS 一致★
    "timeline_step_fine_ms": 10,
    "timeline_step_coarse_ms": 100,
    # ── 鍵盤打點（2026-10-02，§6.4.18）──────────────────────────────────
    # ★延遲補償存在這台電腦★ 它量的是「這台電腦＋這副耳機＋這個人」：人的
    #   反應時間加上聲音輸出延遲（藍牙耳機 150–300ms，見 common.js 的
    #   nudgeTrack）。換耳機要重新校準，換一台電腦也是 —— 所以不放進每首歌。
    #   ★記下來的時間會先扣掉這個值★ 按下去的那一刻其實已經比歌聲晚了。
    "tap_latency_ms": 0,
    # 有沒有跑過自動校準（沒有的話打點面板會提醒先校準一次）
    "tap_latency_calibrated": False,
    # 上次用的打點方式（line＝逐句、word＝逐字）與聽的音軌（original／vocals）。
    #   ★預設聽原始音軌★（使用者指定）純人聲是選項，不是預設。
    "tap_mode": "line",
    "tap_track": "original",
    # ── 歌詞爬蟲來源（2026-10-19，GitHub 公開版）─────────────────────────
    # QQ 音樂、魔鏡歌詞網是爬蟲：對方的服務條款通常不允許自動化存取（§4.6）。
    #   ★預設關★ 公開給大家用，不能預設替每個人去爬別人的網站；使用者在設定頁讀過說明、
    #   自己打開才用。LRCLIB（免金鑰、開放 API）不受這個開關影響。
    #   ★這台電腦的偏好★ 不進 git，作者自己的兩台電腦各打開一次。
    "lyrics_scrapers": False,
}

# 延遲補償的合法範圍（毫秒）。★與 web/tapper.js 的 LATENCY_LIMITS 一致★
#   上限 800：藍牙耳機最差約 300ms，加上反應時間也很少超過 600ms；
#   再大多半是校準時沒跟上拍子，存進去只會讓每個點都早得離譜。
TAP_LATENCY_MIN, TAP_LATENCY_MAX = 0, 800
TAP_MODES = ("line", "word")
TAP_TRACKS = ("original", "vocals")

# 步距的合法範圍（與 web/shortcuts.js 的 STEP_LIMITS 一致）
_STEP_MIN, _STEP_MAX = 1, 5000

# 音軌順序的合法值（與 JobSpec.track_order 的 Literal 一致）
TRACK_ORDERS = ("instrumental_first", "original_first")

# ── 快捷鍵的格式檢查 ──────────────────────────────────────────────────────
# 組合鍵：修飾鍵依固定順序（Ctrl、Alt、Shift、Meta）＋ 一個 KeyboardEvent.code。
#   例：`BracketLeft`、`Alt+BracketLeft`、`Ctrl+KeyZ`、`Shift+ArrowLeft`。
# ★用 code 不用 key★ key 會隨輸入法與 Shift 變（Shift+[ 的 key 是「{」，
#   注音輸入法下按 P 的 key 可能是「ㄣ」），code 是實體按鍵位置，穩定。
_ACTION = re.compile(r"^[a-z][A-Za-z0-9_]{0,40}$")
_COMBO = re.compile(r"^(Ctrl\+)?(Alt\+)?(Shift\+)?(Meta\+)?[A-Za-z0-9]{1,24}$")
# 上限只是防手改或惡意請求塞爆檔案；實際動作不到二十個
_MAX_SHORTCUTS = 64

_INVALID = object()      # _clean() 的「不合法」哨兵（None 可能是合法值，不能拿來當）


def _clean(key: str, value: Any) -> Any:
    """檢查並清理一個偏好值。不合法回 `_INVALID`（呼叫端當作沒設）。

    ★布林以外的偏好各有自己的判準★ 原本一律用「型別相符」，對布林夠用；
      但音軌順序是字串列舉（型別對了值不一定對），快捷鍵是 dict（要逐項驗）。
    """
    default = DEFAULTS[key]
    if key == "track_order":
        return value if value in TRACK_ORDERS else _INVALID
    if key == "download_quality":
        from app.core.pipeline.download import QUALITIES  # noqa: PLC0415
        return value if value in QUALITIES else _INVALID
    if key == "timeline_shortcuts":
        if not isinstance(value, dict):
            return _INVALID
        # ★逐項過濾而不是整包拒收★ 手改時打錯一個鍵，不該讓其他十幾個
        #   設定一起消失 —— 壞的那一項退回內建鍵就好。
        out: dict[str, str] = {}
        for k, v in list(value.items())[:_MAX_SHORTCUTS]:
            if (isinstance(k, str) and _ACTION.match(k)
                    and isinstance(v, str) and (v == "" or _COMBO.match(v))):
                out[k] = v
        return out
    if key in ("timeline_step_fine_ms", "timeline_step_coarse_ms"):
        # ★bool 是 int 的子類別★ True 會被當成 1ms 收下，要先排除
        if isinstance(value, bool) or not isinstance(value, int):
            return _INVALID
        return value if _STEP_MIN <= value <= _STEP_MAX else _INVALID
    if key == "tap_latency_ms":
        if isinstance(value, bool) or not isinstance(value, int):
            return _INVALID
        return value if TAP_LATENCY_MIN <= value <= TAP_LATENCY_MAX else _INVALID
    if key == "tap_mode":
        return value if value in TAP_MODES else _INVALID
    if key == "tap_track":
        return value if value in TAP_TRACKS else _INVALID
    # 布林：isinstance(True, int) 也成立，所以一定要比對 bool 本身
    return value if isinstance(value, type(default)) else _INVALID

# 2026-09-19 當天短暫存在過的單一開關，讀到就當成「單首」的設定。
# ★不留著不行★ 那天使用者已經在設定頁按過，直接忽略等於把他的選擇清掉。
_LEGACY_KEY = "stop_at_preview"

_cache: tuple[float, dict[str, Any]] | None = None


def path() -> Path:
    return config.ROOT / PREFS_FILE


def load() -> dict[str, Any]:
    """讀偏好。檔案不存在、壞掉、或手改成怪東西時一律回預設。"""
    global _cache  # noqa: PLW0603
    # ★一律回深拷貝★ timeline_shortcuts 是 dict —— 淺拷貝的話呼叫端改了
    #   回傳值，就等於直接改到 DEFAULTS 或快取本身。
    p = path()
    if not p.exists():
        _cache = None
        return copy.deepcopy(DEFAULTS)
    mtime = p.stat().st_mtime
    if _cache and _cache[0] == mtime:
        return copy.deepcopy(_cache[1])

    import yaml  # noqa: PLC0415
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 — 手改壞了不該讓整個製作流程掛掉
        return copy.deepcopy(DEFAULTS)
    if not isinstance(raw, dict):      # 整份被改成清單或純量時也當沒設
        raw = {}
    out = copy.deepcopy(DEFAULTS)
    # 舊的單一開關 → 單首的設定（新鍵存在時以新鍵為準）
    if isinstance(raw.get(_LEGACY_KEY), bool):
        out["single_stop_at_preview"] = raw[_LEGACY_KEY]
    for k in DEFAULTS:
        if k not in raw:
            continue
        # ★不合法就當沒設★ 手改的檔什麼都可能出現（例如 "true" 字串）
        v = _clean(k, raw[k])
        if v is not _INVALID:
            out[k] = v
    _cache = (mtime, copy.deepcopy(out))
    return out


def save(values: dict[str, Any]) -> dict[str, Any]:
    """存偏好（只收白名單內、型別正確的欄位）。回傳存檔後的完整偏好。"""
    global _cache  # noqa: PLW0603
    import yaml  # noqa: PLC0415

    merged = load()
    for k in DEFAULTS:
        if k in values:
            v = _clean(k, values[k])
            if v is not _INVALID:
                merged[k] = v

    p = path()
    header = (
        "# KTV 影片製作 —— 使用者偏好（設定頁寫進來的）\n"
        "# 這是**這台電腦**的偏好，不進 git（見 .gitignore）。\n"
        "# 想回到內建行為，把這個檔刪掉即可。\n\n")
    tmp = p.with_suffix(".yaml.tmp")
    tmp.write_text(
        header + yaml.safe_dump(merged, allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    tmp.replace(p)          # 原子寫入：避免讀到寫到一半的檔
    _cache = None
    return merged
