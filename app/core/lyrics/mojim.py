"""魔鏡歌詞網（mojigeci.com）歌詞來源。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 規格書寫的 mojim.com 已經死了，這裡用的是另一個網域 ★★                ║
║（2026-09-08 實測）                                                       ║
║                                                                          ║
║ `mojim.com` 的權威 DNS 回 **192.168.1.2** —— 一個不可路由的私有位址。    ║
║ 用 DoH 向 Cloudflare 與 Google 查都一樣，所以不是本地網路的問題；        ║
║ `mojim.com.tw` 則是 NXDOMAIN。使用者找到仍在運作的 `mojigeci.com`，      ║
║ 站名同樣是「魔鏡歌詞網」，且是**伺服器端渲染**（HTML 裡就有歌詞）。      ║
║                                                                          ║
║ 另一個候選 `mojimlyrics.com` 也還活著，但它的搜尋結果不是伺服器端        ║
║ 渲染的（任何查詢都回同一批熱門歌曲），歌詞要再打一次 XHR ——             ║
║ 沒有可用的搜尋就無法從歌名找到 id，所以沒有採用。                        ║
╚══════════════════════════════════════════════════════════════════════════╝

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 這個來源沒有時長可以驗證，所以歌手比對必須嚴格 ★★                     ║
║                                                                          ║
║ 它的網址是 `/lyrics/<歌名>` —— **只有歌名**。同名歌曲、翻唱在歌詞網      ║
║ 到處都是，而我們拿不到時長去交叉驗證（LRCLIB 與 QQ 音樂都有）。          ║
║ 唯一的防線是頁面 `<title>` 裡的歌手名，所以寧可錯過也不要配錯 ——        ║
║ 配錯的整首字幕都會歪掉，而且使用者不會馬上發現。                          ║
╚══════════════════════════════════════════════════════════════════════════╝

合規：與規格書 §4.6 列的爬蟲來源同一類（服務條款通常禁止自動化存取），
使用者已知悉並接受，故做成**可獨立開關**的外掛。對方改版就會失效 ——
失效時回 None 自動降級到下一個來源，不讓整條管線失敗。
"""

from __future__ import annotations

import html as html_mod
import re
import time
import urllib.parse
from typing import Any

import httpx

from app.core.lyrics.base import (
    LyricsProvider,
    ascii_header,
    normalize_cjk,
    parse_plain,
    strip_credit_lines,
)
from app.core.models import DEFAULT_SINGERS, LyricsDoc, LyricsSource, SongInfo

BASE = "https://mojigeci.com"

UA_FALLBACK = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 歌詞行就長這樣：<div class="original-text …">一行歌詞</div>
_LINE = re.compile(r'class="original-text[^"]*"[^>]*>([^<]*)</div>')
# 頁面標題長這樣：「<歌名> <歌手> 歌詞 - 魔鏡歌詞網」
_TITLE = re.compile(r"<title>(.*?)</title>", re.S)
_TITLE_SHAPE = re.compile(r"^(?P<title>.+?)\s+(?P<artist>.+?)\s+歌詞\s*[-－]\s*魔鏡")
# 比對歌手時只留中文與英數，其餘（空白、括號、標點）一律忽略
_KEEP = re.compile(r"[^一-鿿A-Za-z0-9]+")


class MojimProvider(LyricsProvider):
    id = "mojim"
    display_name = "魔鏡歌詞網（無時間軸，需注意服務條款）"

    def __init__(self, *, user_agent: str = "", timeout_s: float = 12.0,
                 opencc_mode: str = "s2tw", request_interval_s: float = 1.0):
        # ★這裡不用專案的 UA★ 一般網站會依 UA 擋掉非瀏覽器的請求。
        self.user_agent = ascii_header(user_agent or UA_FALLBACK, UA_FALLBACK)
        self.timeout_s = timeout_s
        self.opencc_mode = opencc_mode
        self.request_interval_s = request_interval_s

    # ── 對外 ──────────────────────────────────────────────────────────
    def fetch(self, *, title: str, artist: str, album: str = "",
              duration_ms: int = 0, **kwargs: Any) -> LyricsDoc | None:
        headers = {"User-Agent": self.user_agent,
                   "Accept-Language": "zh-TW,zh;q=0.9"}
        tried = 0
        with httpx.Client(timeout=self.timeout_s, headers=headers,
                          follow_redirects=True) as client:
            for cand in self._title_variants(title):
                if tried and self.request_interval_s:
                    time.sleep(self.request_interval_s)   # 對同一站點節流
                tried += 1
                page = self._get(client, cand)
                if page is None:
                    continue
                page_title, page_artist, lines = page
                if not lines:
                    continue
                if not self._artist_matches(artist, page_artist):
                    continue          # 見檔頭：沒有時長可驗，歌手不合就放棄
                return self._to_doc(page_title, page_artist, lines,
                                    tried, duration_ms)
        return None

    # ── 內部 ──────────────────────────────────────────────────────────
    @staticmethod
    def _title_variants(title: str) -> list[str]:
        """歌名的候選寫法。

        沿用 `lrclib._variants` 的教訓：華語 MV 的標題常是「中文 English」
        並排，而歌詞網收錄的多半只有中文那一種。
        """
        title = (title or "").strip()
        if not title:
            return []
        out = [title]
        zh = " ".join(re.findall(r"[一-鿿0-9]+", title)).strip()
        if zh and zh not in out:
            out.append(zh)
        # 去掉括號補充（例如「某某歌 (Live)」）
        bare = re.sub(r"[（(\[].*?[）)\]]", "", title).strip()
        if bare and bare not in out:
            out.append(bare)
        return out

    def _get(self, client: httpx.Client,
             title: str) -> tuple[str, str, list[str]] | None:
        """抓一頁並解析。回傳 (歌名, 歌手, 歌詞行) 或 None。"""
        url = f"{BASE}/lyrics/{urllib.parse.quote(title)}"
        try:
            r = client.get(url)
        except httpx.HTTPError:
            return None
        if r.status_code != 200:
            return None            # 404 是正常路徑（沒收錄這首），不是錯誤

        m = _TITLE.search(r.text)
        raw_title = html_mod.unescape(m.group(1).strip()) if m else ""
        shape = _TITLE_SHAPE.match(raw_title)
        page_title = shape.group("title").strip() if shape else title
        page_artist = shape.group("artist").strip() if shape else ""

        lines = [html_mod.unescape(x).strip() for x in _LINE.findall(r.text)]
        return page_title, page_artist, [x for x in lines if x]

    @staticmethod
    def _artist_matches(want: str, got: str) -> bool:
        """歌手是否吻合。★寧可錯過，不要配錯★（見檔頭）

        比對前把空白與標點去掉，並且只看中文與英數 —— 我們手上的歌手名
        常是「周杰倫 Jay Chou」這種中英並排，而歌詞網只寫「周杰倫」。
        任一方是另一方的子字串就算數；我們沒有歌手資訊時才放行。
        """
        a = _KEEP.sub("", want or "").lower()
        b = _KEEP.sub("", got or "").lower()
        if not a:
            return True            # 我們自己都不知道歌手，沒有立場拒絕
        if not b:
            return False           # 對方沒標歌手 → 無從驗證 → 不採用
        return a in b or b in a

    def _to_doc(self, page_title: str, page_artist: str, lines: list[str],
                considered: int, duration_ms: int) -> LyricsDoc | None:
        text = strip_credit_lines("\n".join(lines))
        parsed = parse_plain(text)
        if not parsed:
            return None            # 找不到回 None，不拋例外（Provider 的契約）

        # ★所有文字進 lyrics.json 前一律過 OpenCC★（§4.6.1）
        #   這個站已經是繁體，但仍要過一次 —— 收錄來源不一定統一。
        applied = self.opencc_mode != "off"
        if applied:
            for l in parsed:
                l.text = normalize_cjk(l.text, self.opencc_mode)

        return LyricsDoc(
            song=SongInfo(
                title=normalize_cjk(page_title, self.opencc_mode),
                artist=normalize_cjk(page_artist, self.opencc_mode),
            ),
            source=LyricsSource(
                type=self.id, matched_by="page(plain)",
                opencc_applied=applied,
                # ★這個來源沒有時間戳★ S6 只能整首對齊，逐字準度會低一截
                had_line_anchors=False, had_word_anchors=False,
                candidates_considered=considered,
            ),
            duration_ms=duration_ms,
            singers=list(DEFAULT_SINGERS),
            lines=parsed,
        )
