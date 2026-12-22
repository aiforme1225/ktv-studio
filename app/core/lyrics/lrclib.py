"""LRCLIB 歌詞來源（規格書 §4.6 A 第 1 順位）。

為什麼是首選：**免費、免金鑰、無流量限制、明確開放第三方使用**，
約 300 萬筆，且可整包下載 SQLite 離線資料庫。合規且穩定，
不像爬蟲來源會因網站改版失效。

API 文件：https://lrclib.net/docs
"""

from __future__ import annotations

import re
import time

import httpx

from app.core.lyrics.base import (
    title_matches,
    LyricsProvider,
    ascii_header,
    normalize_cjk,
    parse_lrc,
    parse_plain,
)
from app.core.models import (
    DEFAULT_SINGERS,
    Line,
    LyricsDoc,
    LyricsSource,
    SongInfo,
)

API = "https://lrclib.net/api"
UA_FALLBACK = "ktv-studio/1.0 (https://github.com/aiforme1225/ktv-studio)"


class LrclibProvider(LyricsProvider):
    id = "lrclib"
    display_name = "LRCLIB（免費、免金鑰、合規）"

    def __init__(self, *, user_agent: str, timeout_s: float = 8.0,
                 duration_tolerance_s: float = 3.0, opencc_mode: str = "s2tw"):
        # HTTP header 必須 ASCII，含中文的設定值會讓 httpx 直接拋例外
        self.user_agent = ascii_header(user_agent, UA_FALLBACK)
        self.timeout_s = timeout_s
        self.duration_tolerance_s = duration_tolerance_s
        self.opencc_mode = opencc_mode

    # ── 對外 ──────────────────────────────────────────────────────────
    def fetch(self, *, title: str, artist: str, album: str = "",
              duration_ms: int = 0, **kwargs) -> LyricsDoc | None:
        headers = {"User-Agent": self.user_agent}
        duration_s = duration_ms / 1000 if duration_ms else 0

        with httpx.Client(timeout=self.timeout_s, headers=headers,
                          follow_redirects=True) as client:
            # 先試精確查詢（artist + title + duration），命中率最高且不需篩選
            hit = self._get_exact(client, title, artist, album, duration_s)
            considered = 1 if hit else 0

            # 沒中就模糊搜尋，再用時長驗證挑最佳候選
            if hit is None:
                results = self._search(client, title, artist, duration_s)
                considered = len(results)
                hit = self._pick_best(results, duration_s, title)

        if hit is None:
            return None
        return self._to_doc(hit, considered, duration_ms)

    # ── 內部 ──────────────────────────────────────────────────────────
    def _get_exact(self, client: httpx.Client, title: str, artist: str,
                   album: str, duration_s: float) -> dict | None:
        params = {"track_name": title, "artist_name": artist}
        if album:
            params["album_name"] = album
        if duration_s:
            params["duration"] = int(round(duration_s))
        try:
            r = client.get(f"{API}/get", params=params)
        except httpx.HTTPError:
            return None
        if r.status_code != 200:
            return None  # 404 TrackNotFound 是正常路徑，不是錯誤
        data = r.json()
        return data if (data.get("syncedLyrics") or data.get("plainLyrics")) else None

    @staticmethod
    def _variants(text: str) -> list[str]:
        """把「中文 English」拆成查詢候選：原字串 → 純中文 → 純英文。

        ╔══════════════════════════════════════════════════════════════════╗
        ║ ★★ 中英混排的字串在歌詞庫裡查不到 ★★（2026-09-07 實測）           ║
        ║                                                                  ║
        ║ 華語 MV 的標題與頻道名幾乎都是「中文 English」並排，但歌詞庫的    ║
        ║ 條目只會有其中一種寫法。實測《一路向北》：                        ║
        ║                                                                  ║
        ║   一路向北 All the Way North ＋ 任何歌手 →  0 筆                  ║
        ║   一路向北 ＋ 周杰倫 Jay Chou            →  1 筆（時長還對不上）  ║
        ║   一路向北 ＋ 周杰倫                     → 20 筆，10 筆時長吻合   ║
        ║                                                                  ║
        ║ 兩邊都要拆，而且要交叉組合才保險。                                ║
        ╚══════════════════════════════════════════════════════════════════╝
        """
        text = (text or "").strip()
        if not text:
            return []
        zh = " ".join(re.findall(r"[\u4e00-\u9fff0-9]+", text)).strip()
        en = re.sub(r"[\u4e00-\u9fff]+", " ", text)
        en = re.sub(r"\s{2,}", " ", en).strip()
        # 去重且保留順序；只留與原字串不同的才算「變體」
        out = [text]
        for v in (zh, en):
            if v and v not in out:
                out.append(v)

        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★ 繁體查不到的歌，換成簡體就有 ★★（2026-09-20 實測）        ║
        # ║                                                              ║
        # ║ LRCLIB 的華語條目大量是簡體，而台灣使用者的影片標題是繁體：  ║
        # ║     '若月亮沒來' →  0 筆                                     ║
        # ║     '若月亮没来' → 20 筆（首筆時長 173.8s，與影片差 0.1s）   ║
        # ║                                                              ║
        # ║ ★`normalize_cjk()` 一直都在，只是裝在另一半路徑上★ —— 它     ║
        # ║ 負責把「查到的歌詞」轉成台灣正體（s2tw），而查詢端從來沒做   ║
        # ║ 反向轉換。同一個工具只裝在一半的路徑上，另一半就一直是洞。   ║
        # ║                                                              ║
        # ║ 用 `tw2s` 而不是 `t2s`：來源是台灣字形（臺／裡／著），        ║
        # ║ `tw2s` 才會一併處理台灣慣用字。轉換失敗會回原文，不會中斷。  ║
        # ╚══════════════════════════════════════════════════════════════╝
        for v in list(out):
            simp = normalize_cjk(v, "tw2s")
            if simp and simp != v and simp not in out:
                out.append(simp)
        return out

    def _search(self, client: httpx.Client, title: str, artist: str,
                duration_s: float = 0) -> list[dict]:
        # 依序嘗試：(歌名, 歌手) 的各種中英組合 → 最後退成純關鍵字。
        # ★組合順序＝可信度順序★ 原字串在前，拆出來的變體在後。
        attempts: list[dict | None] = []
        for t in self._variants(title):
            for a in (self._variants(artist) if artist else [""]):
                attempts.append({"track_name": t, "artist_name": a} if a
                                else {"track_name": t})
        attempts += [{"q": t} for t in self._variants(title)]

        # 收集所有組合的結果 —— 時長驗證在 `_pick_best`，這裡不先篩掉
        pool: list[dict] = []
        for params in attempts:
            if params is None:
                continue
            # ★暫時性錯誤要重試★ 實測連續查詢會偶發 503（LRCLIB 的節流）。
            #   靜靜跳過的話，被跳掉的正好可能是唯一命中的那個組合，
            #   而使用者看到的是「查不到歌詞」—— 分不出是真的沒有還是被擋。
            r = None
            for attempt in (0, 1):
                try:
                    r = client.get(f"{API}/search", params=params)
                except httpx.HTTPError:
                    r = None
                if r is not None and r.status_code < 500:
                    break
                if attempt == 0:
                    time.sleep(0.6)
            if r is None or r.status_code != 200:
                continue
            data = r.json()
            if not (isinstance(data, list) and data):
                continue
            pool.extend(data)
            # ★「有結果」不等於「找到了」★（2026-09-07 實測）
            #   舊版是第一個有結果的組合就 return。實測《一路向北》的第一個
            #   組合剛好命中一筆 294.24 秒的版本，而影片是 299 秒 —— 差 4.76
            #   秒被時長驗證刷掉，於是整首歌被判定成「查不到歌詞」，但
            #   `artist=周杰倫` 那組其實有 20 筆、其中一筆只差 1 秒。
            #   所以要**試到時長吻合為止**，不是拿到東西就收工。
            # ★提早結束的條件必須跟 `_pick_best` 用同一套標準★
            #   只看時長的話，伴唱版（時長一樣但沒歌詞）會讓我們在還沒試完
            #   所有組合時就收工 —— 見 `_has_lyrics` 的說明。
            if duration_s and any(
                    self._has_lyrics(x)
                    and abs((x.get("duration") or 0) - duration_s)
                    <= self.duration_tolerance_s
                    for x in data):
                return pool
            if not duration_s and any(self._has_lyrics(x) for x in data):
                return pool
        return pool

    @staticmethod
    def _has_lyrics(r: dict) -> bool:
        """這筆結果到底有沒有歌詞可用。

        ╔══════════════════════════════════════════════════════════════════╗
        ║ ★★ 伴唱版的時長跟原曲一模一樣，但它沒有歌詞 ★★（2026-09-07 實測）║
        ║                                                                  ║
        ║ 《軌跡》實測：`track_name=軌跡 + artist_name=周杰倫` 回三筆       ║
        ║ 327 秒的《軌跡 (KALA)》—— 與影片的 325.3 秒只差 1.7 秒，時長      ║
        ║ 驗證完全通過，但三筆都是 `instrumental=True`、歌詞欄位全是 null。 ║
        ║                                                                  ║
        ║ 後果：`_search` 看到「有筆時長吻合」就提早收工，而 `_pick_best`   ║
        ║ 把沒歌詞的濾掉之後**一筆不剩** → 整首判定成查不到歌詞。           ║
        ║ 真正可用的那兩筆（有完整逐行時間戳）在後面的 `q=軌跡` 組合裡，    ║
        ║ **那條路從來沒被跑到**。                                          ║
        ║                                                                  ║
        ║ 這是「『有結果』不等於『找到了』」的同一個坑又深了一層 ——         ║
        ║ 這次是**「時長吻合」不等於「可用」**。提早結束的條件必須用         ║
        ║ 跟最終挑選一樣的標準，否則它擋掉的正好是還沒試過的好路。          ║
        ╚══════════════════════════════════════════════════════════════════╝
        """
        if r.get("instrumental"):
            return False
        return bool(r.get("syncedLyrics") or r.get("plainLyrics"))

    def _pick_best(self, results: list[dict], duration_s: float,
                   want_title: str = "") -> dict | None:
        """從候選中挑最佳。

        ★時長驗證是防誤匹配的關鍵★（§4.6）
        同名歌曲、翻唱版、Live 版在歌詞庫裡到處都是。時長對不上就是
        另一個錄音版本，硬套上去整首字幕都會偏掉。
        """
        usable = [r for r in results if self._has_lyrics(r)]
        # ★歌名也要對得上★ 時長是必要條件不是充分條件 —— 見
        #   `base.title_matches` 的說明（實測會拿回完全無關的英文歌）。
        if want_title:
            named = [r for r in usable
                     if title_matches(want_title, r.get("trackName") or "")]
            if named:
                usable = named
            else:
                return None
        if not usable:
            return None

        if duration_s:
            within = [r for r in usable
                      if abs((r.get("duration") or 0) - duration_s) <= self.duration_tolerance_s]
            if not within:
                return None  # 全部對不上時長 → 視為誤匹配，換下一個來源
            usable = within

        # 有逐行時間戳的優先 —— 那是 S6 對齊品質的最大槓桿（§6.4）
        usable.sort(key=lambda r: (
            0 if self._really_synced(r.get("syncedLyrics")) else 1,
            abs((r.get("duration") or 0) - duration_s) if duration_s else 0,
        ))
        return usable[0]

    # 一行 LRC 時間戳，例如 `[01:23.45]`。用來辨別「真的有時間戳」。
    _TIMESTAMP = re.compile(r"^\s*\[\d{1,2}:\d{2}", re.MULTILINE)

    @classmethod
    def _really_synced(cls, text: str | None) -> bool:
        """`syncedLyrics` 欄位有值 ≠ 真的有時間戳。

        ★實測 LRCLIB 會在該欄位放純文字★（2026-09-07）《一路向北》時長吻合
        的 10 個版本裡，有 7 個的 `syncedLyrics` 是沒有任何 `[mm:ss]` 的
        純文字。只看欄位有沒有值的話：
          · `_pick_best` 會把它們當成「有逐行時間戳」而優先挑中
          · `_to_doc` 會拿去餵 `parse_lrc`，解出來每行都是 0 ms
        後者更糟 —— 見 `base.parse_lrc` 的排序說明。
        """
        return bool(text) and bool(cls._TIMESTAMP.search(text))

    def _to_doc(self, hit: dict, considered: int, duration_ms: int) -> LyricsDoc:
        synced = hit.get("syncedLyrics")
        if not self._really_synced(synced):
            synced = None          # 假的 synced 一律當純文字處理
        if synced:
            lines, has_line, has_word = parse_lrc(synced)
            matched_by = "syncedLyrics"
        else:
            lines = parse_plain(hit.get("plainLyrics") or "")
            has_line = has_word = False
            matched_by = "plainLyrics"

        # ★所有文字進 lyrics.json 前一律過 OpenCC★（§4.6.1）
        applied = self.opencc_mode != "off"
        if applied:
            for l in lines:
                l.text = normalize_cjk(l.text, self.opencc_mode)

        song = SongInfo(
            title=normalize_cjk(hit.get("trackName") or "", self.opencc_mode),
            artist=normalize_cjk(hit.get("artistName") or "", self.opencc_mode),
            album=normalize_cjk(hit.get("albumName") or "", self.opencc_mode),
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
            duration_ms=duration_ms or int((hit.get("duration") or 0) * 1000),
            singers=list(DEFAULT_SINGERS),
            lines=lines,
        )
