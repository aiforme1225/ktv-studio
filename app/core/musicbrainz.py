"""MusicBrainz ＋ Cover Art Archive 共用客戶端（規格書 §4.2 第 4 層、§4.3.3 第 2 層）。

★本模組會被父行程 import，不得引入 torch★

為什麼獨立成一個模組而不是寫在 S2 裡：規格書 §4.3.3 要求「封面查詢與
§4.2 的詞曲查詢**共用同一個 client 與同一次 recording 查詢**，不重複發
請求」。目前只有 S2（封面）在用，但 S1 的詞曲補完之後會接進來，介面先
留好，才不會到時候各寫一份、各發一次請求。

──────────────────────────────────────────────────────────────────────────
★規格書 §4.3.3 的「一次請求同時取回封面 URL 與 work relations」做不到★
  MusicBrainz 的 search API（`/ws/2/recording?query=`）不支援 `work-rels`
  這類 `inc` 參數 —— 詞曲關係只能用 `/ws/2/recording/{mbid}?inc=work-rels`
  依 ID 再查一次。所以真正能做到的是「共用同一次**搜尋**結果」：
  `lookup_recording()` 把 recording_id 一併回傳，日後 S1 拿它直接做
  by-id 查詢，不必重跑搜尋。已回填規格書。
──────────────────────────────────────────────────────────────────────────

合規：MusicBrainz 官方允許程式化存取，但要求
  1. 具識別性的 User-Agent（含聯絡方式），否則會被擋
  2. **每秒至多一次請求** —— 本模組以行程層級的節流器強制遵守
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

MB_API = "https://musicbrainz.org/ws/2"
CAA_API = "https://coverartarchive.org"

# MusicBrainz 的請求頻率規範是「每秒 1 次」。抓 1.1 秒留一點餘裕，
# 免得因為時鐘精度差個幾毫秒就被回 503。
RATE_LIMIT_S = 1.1

# 封面尺寸。CAA 提供 250/500/1200 三種縮圖：
#   500 對 1080p 的正方形封面（720x720）來說偏小但放大後仍可接受，
#   1200 才夠 1080p 銳利、也夠 4K 不糊。體積差距（約 100KB vs 400KB）
#   在本地流程裡無關緊要，直接取大的。
COVER_SIZE = 1200

_rate_lock = threading.Lock()
_last_request_at = 0.0


def _throttle() -> None:
    """強制 MusicBrainz 的每秒一次規範。批次跑 50 首時這道保護才是必要的。"""
    global _last_request_at
    with _rate_lock:
        wait = RATE_LIMIT_S - (time.monotonic() - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


@dataclass
class RecordingMatch:
    """一次 recording 搜尋的結果。

    `recording_id` 是給 §4.2 詞曲查詢用的把手 —— 拿它做 by-id 查詢就不必
    再搜尋一次（見模組開頭的說明）。
    """
    recording_id: str
    release_id: str = ""
    title: str = ""
    artist: str = ""
    score: int = 0
    duration_ms: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


def _pick_best(recordings: list[dict], duration_ms: int) -> dict | None:
    """從搜尋結果挑最佳候選。

    ★時長是比 MusicBrainz 自己的 score 更可靠的判準★
      同名歌曲、翻唱、Live 版在 MB 上大量存在，score 只看字串相似度，
      分不出「同一首歌的不同錄音」。時長對得上才是同一個錄音。

    沒有時長資訊（S1 一定有，但防呆）就退回用 score。
    """
    if not recordings:
        return None
    if not duration_ms:
        return max(recordings, key=lambda r: r.get("score", 0))

    def key(r: dict) -> tuple[int, int]:
        length = r.get("length") or 0
        # 差距 3 秒內視為同一個錄音（與 LRCLIB 的 duration_tolerance_s 一致）
        within = 0 if length and abs(length - duration_ms) <= 3000 else 1
        return (within, abs(length - duration_ms) if length else 10**9)

    best = min(recordings, key=key)
    # 全部都對不上時長就不要硬湊 —— 寧可讓降級鏈走到下一層
    if best.get("length") and abs(best["length"] - duration_ms) > 15_000:
        return None
    return best


def _first_release_id(recording: dict) -> str:
    """取第一個 release 的 MBID。CAA 的封面是掛在 release 上，不是 recording。"""
    for rel in recording.get("releases") or []:
        if rel.get("id"):
            return rel["id"]
    return ""


def lookup_recording(*, title: str, artist: str, duration_ms: int = 0,
                     user_agent: str, timeout_s: float = 5.0) -> RecordingMatch | None:
    """搜尋錄音。找不到回 None（降級鏈的正常路徑，不拋例外）。"""
    if not title:
        return None

    import httpx  # noqa: PLC0415 — 延遲載入，離線流程不該為了它付 import 成本

    # Lucene 查詢字串。引號包起來避免歌名裡的空白被拆成多個 term；
    # 內部的引號要跳脫，否則整個 query 會語法錯誤（例如歌名含 " 的曲子）。
    def q(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')

    query = f'recording:"{q(title)}"'
    if artist:
        query += f' AND artist:"{q(artist)}"'

    _throttle()
    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=True,
                          headers={"User-Agent": user_agent}) as client:
            r = client.get(f"{MB_API}/recording",
                           params={"query": query, "fmt": "json", "limit": 8})
            if r.status_code != 200:
                return None
            data = r.json()
    except Exception:  # noqa: BLE001 — 網路層任何問題都只是「這一層沒中」
        return None

    best = _pick_best(data.get("recordings") or [], duration_ms)
    if best is None:
        return None

    credits = best.get("artist-credit") or []
    return RecordingMatch(
        recording_id=best.get("id", ""),
        release_id=_first_release_id(best),
        title=best.get("title", ""),
        artist=(credits[0].get("name", "") if credits else ""),
        score=best.get("score", 0),
        duration_ms=best.get("length") or 0,
        raw=best,
    )


def fetch_cover(release_id: str, *, user_agent: str,
                timeout_s: float = 10.0, size: int = COVER_SIZE) -> bytes | None:
    """從 Cover Art Archive 取封面圖的位元組。取不到回 None。

    CAA 會 302 轉址到實際的圖檔（archive.org），所以 follow_redirects 必開。
    沒有封面時回 404，那是正常路徑不是錯誤。

    下載逾時比查詢寬鬆（圖檔有幾百 KB，5 秒可能不夠）。
    """
    if not release_id:
        return None

    import httpx  # noqa: PLC0415

    _throttle()
    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=True,
                          headers={"User-Agent": user_agent}) as client:
            r = client.get(f"{CAA_API}/release/{release_id}/front-{size}")
            if r.status_code != 200 or not r.content:
                return None
            # 確認真的拿到圖 —— CAA 掛掉時可能回 HTML 錯誤頁但狀態碼 200
            if not r.headers.get("content-type", "").startswith("image/"):
                return None
            return r.content
    except Exception:  # noqa: BLE001
        return None
