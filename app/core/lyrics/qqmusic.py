"""QQ 音樂歌詞來源（規格書 §4.6 的爬蟲來源之一）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼是 QQ 音樂，不是規格書原本寫的魔鏡／KKBOX ★★（2026-09-08 實測）  ║
║                                                                          ║
║ 規格書 §4.6 的降級鏈列的是「魔鏡／KKBOX／網易雲」。實際去量之後：        ║
║                                                                          ║
║   魔鏡    `mojim.com` 的權威 DNS 回 **192.168.1.2** —— 一個不可路由的    ║
║           私有位址（用 DoH 向 Cloudflare 與 Google 查都一樣，所以不是    ║
║           本地網路的問題）；`mojim.com.tw` 是 NXDOMAIN。**站台已死**。   ║
║   KKBOX   搜尋頁 HTTP 200 但 HTML 裡**一個歌曲連結都沒有** —— 是         ║
║           JavaScript SPA，要爬就得掛無頭瀏覽器。當成管線裡的來源         ║
║           太重也太脆。                                                   ║
║   網易雲  API 可用，但**周杰倫的正版曲目早已下架**，搜到的全是翻唱；     ║
║           而且「還可以愛嗎」配對到完全不同的歌（落凡尘，308s 落在        ║
║           容差內）—— 又是一次「時長吻合 ≠ 正確」。                       ║
║   QQ音樂  聽見下雨的聲音 41 個時間戳、青花瓷 44 個、一路向北 35 個，     ║
║           **而且是真正的逐行 LRC**。                                     ║
║                                                                          ║
║ 合規：與魔鏡／KKBOX 同一類（服務條款通常禁止自動化存取）。使用者已在     ║
║ §4.6 知悉並接受，故同樣做成**可獨立開關**的外掛，預設排在 LRCLIB 之後、  ║
║ AI 聽寫之前。對方改版就會失效 —— 這是這類來源的固有性質，失效時自動      ║
║ 降級到下一個來源，不讓整條管線失敗。                                     ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import base64
import json
import re
import time
from typing import Any

import httpx

from app.core.lyrics.base import (
    LyricsProvider,
    title_matches,
    strip_credit_lines,
    ascii_header,
    normalize_cjk,
    parse_lrc,
    parse_plain,
)
from app.core.models import (
    DEFAULT_SINGERS,
    LyricsDoc,
    LyricsSource,
    SongInfo,
)

SEARCH_API = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
LYRIC_API = "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg"

# ★Referer 是必要的★ 少了它歌詞端點會回錯誤而不是歌詞。
REFERER = "https://y.qq.com/"

UA_FALLBACK = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

class QqMusicProvider(LyricsProvider):
    id = "qqmusic"
    display_name = "QQ 音樂（華語覆蓋率高，需注意服務條款）"

    def __init__(self, *, user_agent: str = "", timeout_s: float = 10.0,
                 duration_tolerance_s: float = 3.0, opencc_mode: str = "s2tw",
                 request_interval_s: float = 1.0, max_candidates: int = 12):
        # ★這裡不用專案的 UA★ 對方會依 UA 擋掉非瀏覽器的請求。
        #   （其他來源用專案 UA 是為了讓對方能聯絡到我們；這一家會擋。）
        self.user_agent = ascii_header(user_agent or UA_FALLBACK, UA_FALLBACK)
        self.timeout_s = timeout_s
        self.duration_tolerance_s = duration_tolerance_s
        self.opencc_mode = opencc_mode
        self.request_interval_s = request_interval_s
        self.max_candidates = max_candidates

    # ── 對外 ──────────────────────────────────────────────────────────
    def fetch(self, *, title: str, artist: str, album: str = "",
              duration_ms: int = 0, **kwargs: Any) -> LyricsDoc | None:
        headers = {"User-Agent": self.user_agent, "Referer": REFERER,
                   "Accept-Language": "zh-TW,zh;q=0.9"}
        duration_s = duration_ms / 1000 if duration_ms else 0

        with httpx.Client(timeout=self.timeout_s, headers=headers,
                          follow_redirects=True) as client:
            results = self._search(client, title, artist, duration_s)
            hit = self._pick_best(results, duration_s, title)
            if hit is None:
                return None
            lrc = self._lyric(client, hit.get("songmid") or "")

        if not lrc:
            return None
        return self._to_doc(hit, lrc, len(results), duration_ms)

    # ── 內部 ──────────────────────────────────────────────────────────
    def _variants(self, title: str, artist: str) -> list[str]:
        """查詢字串的候選，由具體到寬鬆。

        沿用 `lrclib._variants` 的教訓：華語 MV 的標題常是「中文 English」
        並排，而歌詞庫只會有其中一種寫法，所以中英要拆開再交叉組合。
        """
        def zh_en(text: str) -> list[str]:
            text = (text or "").strip()
            if not text:
                return []
            zh = " ".join(re.findall(r"[一-鿿0-9]+", text)).strip()
            out = [text]
            if zh and zh not in out:
                out.append(zh)
            return out

        titles, artists = zh_en(title), zh_en(artist)
        queries: list[str] = []
        for t in titles:
            for a in artists:
                queries.append(f"{t} {a}")
            queries.append(t)
        # 去重且保留順序
        return list(dict.fromkeys(q for q in queries if q.strip()))

    def _search(self, client: httpx.Client, title: str, artist: str,
                duration_s: float) -> list[dict]:
        """依序試各種查詢字串，收集候選。

        ★試到「時長吻合而且真的有歌詞」為止★ 不是拿到東西就收工 ——
        `lrclib` 就是在這裡踩過坑（伴唱版時長一樣但沒有歌詞，害它提早
        結束、擋掉了後面唯一正確的組合）。這裡只能驗時長（有沒有歌詞
        要再打一次 API 才知道），所以驗證留給 `_pick_best` ＋ `fetch`。
        """
        pool: list[dict] = []
        seen: set[str] = set()
        for i, q in enumerate(self._variants(title, artist)):
            if i and self.request_interval_s:
                time.sleep(self.request_interval_s)   # 對同一站點節流
            try:
                r = client.get(SEARCH_API, params={
                    "w": q, "format": "json", "p": 1,
                    "n": self.max_candidates, "cr": 1, "t": 0})
            except httpx.HTTPError:
                continue
            if r.status_code != 200:
                continue
            try:
                songs = r.json()["data"]["song"]["list"]
            except (ValueError, KeyError, TypeError):
                continue
            for s in songs:
                mid = s.get("songmid")
                if mid and mid not in seen:
                    seen.add(mid)
                    pool.append(s)
            if duration_s and any(
                    abs((s.get("interval") or 0) - duration_s)
                    <= self.duration_tolerance_s for s in songs):
                break
        return pool

    def _pick_best(self, results: list[dict], duration_s: float,
                   want_title: str = "") -> dict | None:
        """時長驗證是防誤匹配的關鍵（§4.6）。

        ★時長對不上就寧可放棄★ 同名歌曲、翻唱、Live 版到處都是。
        實測網易雲那邊「還可以愛嗎」配到了完全不同的歌，就是因為只看
        名稱相近＋時長落在容差內。這裡不放寬容差 —— 配錯的整首字幕
        都會歪掉，而且使用者不會馬上發現。
        """
        if not results:
            return None
        # ★歌名也要對得上★ 見 `base.title_matches`：只驗時長會拿回無關的歌
        if want_title:
            results = [s for s in results
                       if title_matches(want_title, s.get("songname") or "")]
            if not results:
                return None
        if not duration_s:
            return results[0]
        within = [s for s in results
                  if abs((s.get("interval") or 0) - duration_s)
                  <= self.duration_tolerance_s]
        if not within:
            return None
        within.sort(key=lambda s: abs((s.get("interval") or 0) - duration_s))
        return within[0]

    def _lyric(self, client: httpx.Client, songmid: str) -> str:
        """取回並解碼歌詞。回傳空字串代表沒有。"""
        if not songmid:
            return ""
        if self.request_interval_s:
            time.sleep(self.request_interval_s)
        try:
            r = client.get(LYRIC_API, params={
                "songmid": songmid, "format": "json", "nobase64": 0,
                "g_tk": 5381})
        except httpx.HTTPError:
            return ""
        if r.status_code != 200:
            return ""
        # 回應有時包在 jsonp 外殼裡，取最外層的大括號
        text = r.text
        try:
            data = json.loads(text[text.index("{"):text.rindex("}") + 1])
        except (ValueError, json.JSONDecodeError):
            return ""
        raw = data.get("lyric") or ""
        if not raw:
            return ""
        try:
            return base64.b64decode(raw).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 — 解不開就當沒有，交給下一個來源
            return ""

    def _to_doc(self, hit: dict, lrc: str, considered: int,
                duration_ms: int) -> LyricsDoc | None:
        lrc = strip_credit_lines(lrc)
        if re.search(r"^\s*\[\d{1,2}:\d{2}", lrc, re.MULTILINE):
            lines, has_line, has_word = parse_lrc(lrc)
            matched_by = "lyric(lrc)"
        else:
            lines = parse_plain(lrc)
            has_line = has_word = False
            matched_by = "lyric(plain)"
        if not lines:
            # ★找不到回 None，不拋例外★（LyricsProvider 的契約）
            #   拋例外的話整條降級鏈會斷掉，AI 聽寫那條退路就走不到了。
            return None

        # ★所有文字進 lyrics.json 前一律過 OpenCC★（§4.6.1）
        #   QQ 音樂回的是簡體，這一步是必需品不是選配。
        applied = self.opencc_mode != "off"
        if applied:
            for l in lines:
                l.text = normalize_cjk(l.text, self.opencc_mode)

        singers = "／".join(s.get("name", "") for s in (hit.get("singer") or []))
        song = SongInfo(
            title=normalize_cjk(hit.get("songname") or "", self.opencc_mode),
            artist=normalize_cjk(singers, self.opencc_mode),
            album=normalize_cjk((hit.get("albumname") or ""), self.opencc_mode),
        )

        # 最後一行沒有結束時間（沒有「下一行」可參考），用歌曲長度補
        if has_line and lines and lines[-1].end_ms == 0:
            lines[-1].end_ms = duration_ms or (lines[-1].start_ms + 5000)

        return LyricsDoc(
            song=song,
            source=LyricsSource(
                type=self.id, matched_by=matched_by,
                opencc_applied=applied,
                had_line_anchors=has_line, had_word_anchors=has_word,
                candidates_considered=considered,
            ),
            duration_ms=duration_ms or int((hit.get("interval") or 0) * 1000),
            singers=list(DEFAULT_SINGERS),
            lines=lines,
        )
