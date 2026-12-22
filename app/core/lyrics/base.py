"""歌詞來源的共用基礎（規格書 §4.6）。

每個來源是一個獨立外掛，可在 `config.yaml` 逐一關閉。任一來源失敗
（HTTP 錯誤、解析失敗、被擋）**自動降級到下一個**，不拖垮主流程。

★本模組會被父行程 import，不得引入 torch★
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from functools import lru_cache
from typing import Any

from app.core.models import Line, LyricsDoc

# ── LRC 解析 ──────────────────────────────────────────────────────────────
# 行級標籤 [mm:ss.xx] 或 [mm:ss.xxx]；一行可能有多個（同一句重複出現時）
_LINE_TAG = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
# 增強型 LRC 的逐字標籤 <mm:ss.xx>
_WORD_TAG = re.compile(r"<(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?>")
# 中繼資料標籤 [ar:...] [ti:...] [al:...] [by:...] [offset:...]
_META_TAG = re.compile(r"^\[(ar|ti|al|by|offset|length|re|ve):(.*)\]$", re.I)


def _tag_to_ms(mm: str, ss: str, frac: str | None) -> int:
    """`[mm:ss.frac]` → 毫秒。

    ★小數位數決定倍率，不能一律當毫秒★
      `.5`  → 半秒   → 500 ms   （×100）
      `.88` → 0.88秒 → 880 ms   （×10）
      `.880`→ 0.88秒 → 880 ms   （×1）
    一律當毫秒的話 `[00:12.88]` 會變成 12.088 秒 —— 整首字幕提早 0.8 秒。
    """
    ms = int(mm) * 60_000 + int(ss) * 1_000
    if frac:
        ms += int(frac) * 10 ** (3 - len(frac[:3]))
    return ms


def ascii_header(value: str, fallback: str) -> str:
    """把 User-Agent 之類的 HTTP header 值壓成 ASCII。

    ★HTTP header 必須是 ASCII★ —— httpx 遇到中文會直接拋
    `UnicodeEncodeError: 'ascii' codec can't encode characters`，
    而且錯誤訊息完全看不出是 User-Agent 的問題。

    規格書 v1.8 以前的 `metadata.user_agent` 預設值是「KTV影片製作/1.2」，
    含中文 —— 照規格書設定的話任何線上歌詞查詢都會炸。這裡做防呆，
    設定檔的預設值也已改為純 ASCII。
    """
    try:
        value.encode("ascii")
        return value
    except (UnicodeEncodeError, AttributeError):
        return fallback


def to_lrc(doc: "LyricsDoc", *, word_level: bool = False) -> str:
    """把 `lyrics.json` 轉成 LRC 文字（`--extras lrc` 的輸出）。

    與 `parse_lrc` 對稱。輸出標準 LRC；`word_level=True` 時額外寫入增強型
    LRC 的逐字標籤 `<mm:ss.xx>`，那份可以完全跳過 S6 重新對齊。

    ★時間格式固定寫兩位小數★ LRC 的小數位是**百分秒**不是毫秒，
      `.5` 代表 500ms 而不是 5ms（§4.6）。寫死兩位就不會有歧義。
    """
    def stamp(ms: int) -> str:
        ms = max(int(ms), 0)
        return f"{ms // 60000:02d}:{ms % 60000 / 1000:05.2f}"

    out: list[str] = []
    if doc.song.title:
        out.append(f"[ti:{doc.song.title}]")
    if doc.song.artist:
        out.append(f"[ar:{doc.song.artist}]")
    if doc.song.album:
        out.append(f"[al:{doc.song.album}]")
    out.append("[by:KTV影片製作]")
    out.append("")

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ LRC 的行必須按時間遞增 ★★（2026-09-14 實測）                      ║
    # ║                                                                      ║
    # ║ 原本直接照 `doc.lines` 的順序輸出。實測〈我問天〉的成品 LRC 出現      ║
    # ║ **兩處時間戳倒退**：`[01:18.89]` 之後接 `[01:10.21]`（早了 8.7 秒）、 ║
    # ║ `[03:32.83]` 之後接 `[02:59.80]`（早了 33 秒）。播放器普遍假設 LRC   ║
    # ║ 是遞增的，遇到倒退會亂跳或整段不顯示。                               ║
    # ║                                                                      ║
    # ║ 成因在 S6：行的起訖跟著對齊後的字走（`line.start_ms =                ║
    # ║ line.words[0].start_ms`），而重複出現的歌詞（這首的「我問天」）      ║
    # ║ 會被 CTC 對到前面那次的位置，行序就亂了。**根因在那裡，S6 已另加     ║
    # ║ 偵測與警告**；這裡做的是確保輸出格式本身合法。                       ║
    # ║                                                                      ║
    # ║ ★這不違反「沒有時間戳就絕對不能排序」★ 那條鐵則講的是**沒有**時間戳 ║
    # ║ 的情況（純文字歌詞），這裡每一行都有時間戳。沒有計時的行維持原本的   ║
    # ║ 相對位置，不參與排序。                                               ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    printable = [l for l in doc.lines if l.text.strip()]
    timed = [l for l in printable if getattr(l, "has_timing", True)]
    if timed and any(b.start_ms < a.start_ms for a, b in zip(timed, timed[1:])):
        # 只在真的亂序時才重排 —— 正常情況下連排序都不做，行為完全不變
        printable = sorted(printable, key=lambda l: l.start_ms)

    for line in printable:
        text = line.text.strip()
        if word_level and line.words:
            body = "".join(f"<{stamp(w.start_ms)}>{w.text}" for w in line.words)
        else:
            body = text
        out.append(f"[{stamp(line.start_ms)}]{body}")
    return "\n".join(out) + "\n"


def parse_lrc(text: str) -> tuple[list[Line], bool, bool]:
    """解析 LRC。回傳 (行清單, 有行級時間戳, 有逐字時間戳)。

    同時支援：
      · 標準 LRC   `[00:12.88] 你問我愛你有多深`
      · 增強型 LRC `[00:12.88] <00:12.88>你<00:13.20>問…`（可完全跳過 S6）
      · 純文字     沒有任何標籤，完全依賴 S6 對齊
    """
    lines: list[Line] = []
    has_line, has_word = False, False

    for raw in text.splitlines():
        raw = raw.rstrip()
        if not raw or _META_TAG.match(raw.strip()):
            continue

        tags = list(_LINE_TAG.finditer(raw))
        body = _LINE_TAG.sub("", raw).strip()

        word_tags = list(_WORD_TAG.finditer(body))
        if word_tags:
            has_word = True
        content = _WORD_TAG.sub("", body).strip()
        if not content:
            continue  # 只有時間戳沒有文字（LRC 常見的空行標記）

        if tags:
            has_line = True
            # 同一句可能掛多個時間戳（副歌重複），每個都要展開成獨立一行
            for t in tags:
                lines.append(Line(index=0, text=content,
                                  start_ms=_tag_to_ms(t.group(1), t.group(2), t.group(3))))
        else:
            lines.append(Line(index=0, text=content))

    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ 沒有時間戳就絕對不能排序 ★★（2026-09-07 實測）                 ║
    # ║                                                                  ║
    # ║ 排序鍵是 (start_ms, text)。當來源其實是純文字（每行 start_ms 都   ║
    # ║ 是 0），第一鍵全部相等，**排序就退化成依歌詞文字的字典序** ——     ║
    # ║ 整首歌的行順序被打亂，而且完全不會報錯。                          ║
    # ║                                                                  ║
    # ║ 實測 LRCLIB 上《一路向北》的 `syncedLyrics` 欄位有值但內容沒有    ║
    # ║ 時間戳，於是成品第一句變成「你的崩潰在窗外零碎」（原本是第 6 句， ║
    # ║ 只因為它的字典序最小）。                                          ║
    # ╚══════════════════════════════════════════════════════════════════╝
    if has_line:
        lines.sort(key=lambda l: (l.start_ms, l.text))
    for i, l in enumerate(lines):
        l.index = i

    # 行的結束時間 = 下一行的開始。最後一行留給 S6 或 S8 依歌曲長度補。
    if has_line:
        for cur, nxt in zip(lines, lines[1:]):
            cur.end_ms = nxt.start_ms
    return lines, has_line, has_word


# 歌詞檔裡不是歌詞的行：作詞／作曲／編曲之類的製作名單。
_CREDIT_LINE = re.compile(
    "^\\s*(?:"
    "詞|词|曲|編曲|编曲|製作人|制作人|作詞|作词|作曲|錄音|录音|混音|"
    "母帶|母带|吉他|貝斯|贝斯|鼓|鍵盤|键盘|和聲|和声|製作|制作|統籌|统筹|"
    "出品|發行|发行|後期|后期|OP|SP|Producer|Composer|Lyricist|"
    "Arranger|Mixing|Mastering|Vocal"
    ")\\s*[:：]", re.IGNORECASE)

_LEADING_TAGS = re.compile(r"^\s*(?:\[[^\]]*\]\s*)+")

# ── 整行不是歌詞：段落標題、純符號（2026-10-17 使用者回報〈情深緣盡〉後全面檢查）──
# 網頁歌詞常有「【副歌】」「[Chorus]」「～間奏～」「♪～～～♪」這種行。手動貼上的歌詞原本
# 一行都不濾，這些會變成字幕、還被拿去對齊。只認「整行拿掉標點符號後，剩下的就是段落名稱
# （可帶編號 1／2／A／B）」或「整行只有標點符號」—— 句子裡提到副歌的照樣留著。
# ★不含歌手標記★ 只有「【男】」「(合)」的行交給 singer_marks 處理（它會刪掉並沿用到後面幾行）。
SECTION_NAMES = (
    "主歌", "副歌", "預副歌", "预副歌", "前奏", "間奏", "间奏", "尾奏", "橋段", "桥段",
    "導歌", "导歌", "過門", "过门", "尾聲", "尾声", "結尾", "结尾", "間奏音樂", "间奏音乐",
    "Intro", "Verse", "PreChorus", "Chorus", "Bridge", "Hook", "Outro", "Interlude",
    "Instrumental", "Refrain", "Music", "Solo",
)
_SECTION_LINE = re.compile(
    "^(?:" + "|".join(sorted(map(re.escape, SECTION_NAMES), key=len, reverse=True))
    + r")(?:\d{1,2}|[A-Da-d])?$", re.IGNORECASE)
_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)


def is_non_lyric_line(text: str) -> bool:
    """這一行不是要唱的歌詞（製作名單、段落標題、整行只有符號）。空字串回 False（留給呼叫端決定）。"""
    t = (text or "").strip()
    if not t:
        return False
    if _CREDIT_LINE.match(t):
        return True
    rest = _NON_WORD.sub("", t)          # 拿掉標點、符號、空白，剩下字母數字（含中文）
    return rest == "" or bool(_SECTION_LINE.match(rest))
_TITLE_DASH = re.compile(r"^.{1,40}\s-\s.{1,40}$")


_CJK_ONLY = re.compile("[^\u4e00-\u9fff0-9]+")
_LATIN_ONLY = re.compile("[^A-Za-z0-9]+")

# 純英文歌名至少要這麼長才准用子字串比對。
# ★門檻的由來★ 實測用「完全不存在的歌名ZZZ」查 LRCLIB，命中一首叫
#   「Zzz」的歌 —— 而 "zzz" 確實是 "完全不存在的歌名zzz" 的子字串。
#   三個字母以下的歌名幾乎能塞進任何字串裡，不能只靠 `in`。
_MIN_LATIN = 4


def title_matches(want: str, got: str) -> bool:
    """回傳的這首，是不是我們要的那首。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 只靠時長驗證擋不住「完全無關的歌」★★（2026-09-08 實測）           ║
    ║                                                                      ║
    ║ 關鍵字退路（`q=<歌名>`）會連**歌詞內文**一起搜，隨便命中一首時長      ║
    ║ 剛好落在 ±3 秒內的就過關了。後果是查不到的歌會拿到**完全錯誤的       ║
    ║ 歌詞**，而且整條管線都不會報錯 —— 又一次「有結果 ≠ 找到了」。        ║
    ║ 時長是必要條件，不是充分條件。                                        ║
    ║                                                                      ║
    ║ ★以中文為主判斷★ 我們手上的歌名常是「青花瓷 Blue and White          ║
    ║ Porcelain」這種中英並排，而歌詞庫多半只寫「青花瓷」。所以：          ║
    ║   · 兩邊都有中文 → 只比中文（英文部分是雜訊）                        ║
    ║   · 只有一邊有中文 → 判定不合（中文歌不會對到純英文標題）            ║
    ║   · 兩邊都沒有中文 → 比英數，但長度要夠（見 `_MIN_LATIN`）           ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    want, got = (want or "").strip(), (got or "").strip()
    if not want or not got:
        return True          # 有一邊沒有名字就無從判斷，交給時長驗證把關

    # ★比對前先把兩邊統一到同一種字形★（2026-09-20 實測）
    #   歌詞庫的華語條目大量是簡體，而我們手上的標題是繁體 ——
    #   `若月亮沒來` 與 `若月亮没来` 字面不同，會被判成不同的歌，
    #   於是搜尋明明回了 20 筆，整首歌還是「查無」。
    #   ★同一個繁簡問題要修三處★：查詢端補簡體候選、這裡的比對、
    #   以及寫入端的 `normalize_cjk` —— 漏掉任何一處，另外兩處都白做。
    zh_a = _CJK_ONLY.sub("", normalize_cjk(want))
    zh_b = _CJK_ONLY.sub("", normalize_cjk(got))
    if zh_a or zh_b:
        if not (zh_a and zh_b):
            return False     # 一邊有中文一邊沒有 —— 不可能是同一首
        return zh_a in zh_b or zh_b in zh_a

    la = _LATIN_ONLY.sub("", want).lower()
    lb = _LATIN_ONLY.sub("", got).lower()
    if min(len(la), len(lb)) < _MIN_LATIN:
        return la == lb      # 太短就只認完全相同
    return la in lb or lb in la


def strip_credit_lines(text: str) -> str:
    """去掉製作名單與「歌名 - 歌手」標題行。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 這幾行常常也帶時間戳，不濾掉就會直接變成字幕 ★★                   ║
    ║                                                                      ║
    ║ 實測 QQ 音樂回的 LRC，前三行分別是「歌名 - 歌手」「詞：某某」        ║
    ║ 「曲：某某」，而且都有 `[mm:ss]`。照排進去的話，觀眾會在前奏看到     ║
    ║ 一串工作人員名單在掃字。魔鏡那邊的純文字歌詞也是同樣的開頭。         ║
    ║                                                                      ║
    ║ 只認「XX：」這種冒號格式，不做模糊比對 —— 寧可漏掉幾行名單，        ║
    ║ 也不要誤刪真正的歌詞。                                                ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    out: list[str] = []
    for line in text.splitlines():
        body = _LEADING_TAGS.sub("", line)
        if not body.strip() or _CREDIT_LINE.match(body):
            continue
        out.append(line)
    if out and _TITLE_DASH.match(_LEADING_TAGS.sub("", out[0]).strip()):
        out = out[1:]
    return "\n".join(out)


def parse_plain(text: str) -> list[Line]:
    """純文字歌詞：一行一句，沒有時間資訊。"""
    out = [Line(index=i, text=s.strip())
           for i, s in enumerate(l for l in text.splitlines() if l.strip())]
    return out


# ── 繁簡正規化（§4.6.1）──────────────────────────────────────────────────
@lru_cache(maxsize=4)
def _converter(mode: str):
    import opencc  # noqa: PLC0415 — 延遲載入，沒用到歌詞功能就不需要它
    return opencc.OpenCC(mode)


def normalize_cjk(text: str, mode: str = "s2tw") -> str:
    """簡體 → 台灣正體。

    ★這不是防禦性設計，是必需品★
    實測 LRCLIB 同一首「月亮代表我的心」同時存在「邓丽君」與「鄧麗君」
    兩種寫法；網易雲幾乎全簡體；FireRedASR、SenseVoice 等模型也預設輸出簡體。
    不轉換，成品就會出現簡體字幕。

    ★不可以用 s2twp —— 那個 p 是 phrases，會把歌詞當技術文件翻★
    `s2twp` 除了字形轉換，還會做「大陸用語 → 台灣慣用語」的詞彙替換
    （軟件→軟體、內存→記憶體）。放在技術文件上是對的，放在歌詞上是災難：
    實測周杰倫〈七里香〉的「我的愛**溢出**就像雨水」被轉成「我的愛**溢位**」
    —— overflow 的台灣譯法。**它不報錯，只是靜靜地產出錯字幕**，
    而且錯在 S5，一路帶到 ASS 與成品。

    `s2tw` 兩者兼顧：不套術語，又仍是台灣標準字形（實測簡體「里面」
    照樣轉成「裡面」）。不可退回 `s2t` —— 那會給出港式的「裏面」。

    mode: s2tw（簡→繁＋台灣字形，預設）｜s2twp（另加台灣慣用詞，★勿用於歌詞★）｜off（不轉）
    """
    if mode == "off" or not text:
        return text
    try:
        return _converter(mode).convert(text)
    except Exception:
        return text  # 轉換失敗不該讓整個流程掛掉，寧可保留原文


class LyricsProvider(ABC):
    """歌詞來源外掛介面。"""

    id: str = ""
    display_name: str = ""
    requires_network: bool = True

    @abstractmethod
    def fetch(self, *, title: str, artist: str, album: str = "",
              duration_ms: int = 0, **kwargs: Any) -> LyricsDoc | None:
        """取得歌詞。找不到回 None（不是拋例外 —— 那是降級鏈的正常路徑）。"""
