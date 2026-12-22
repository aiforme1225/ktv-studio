# -*- coding: utf-8 -*-
"""合唱歌的聲部標記：照歌詞裡的「男：」「(女)」「合：」自動標聲部（規格書 §6.4.14）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要有這一支 ★★（2026-10-01 使用者要求，「情況一」）                 ║
║                                                                              ║
║ 對唱歌的歌詞常常已經寫明誰唱哪一句。原本這些標記會**原樣變成字幕**、也會    ║
║ 被當成歌詞拿去對齊，而聲部只能到時間軸頁一行一行手動標。                    ║
║                                                                              ║
║ 從 LRCLIB 抓真實的對唱歌詞看過，寫法有三種，而且**常常混在同一首裡**：       ║
║   行首冒號   「男：風起的日子」「男女: 那难过无声」（〈選擇〉〈珊瑚海〉）     ║
║   行首括號   「(女)往事不要再提」「(合)我願意」（〈當愛已成往事〉〈你最珍貴〉）║
║   ★行中換人★「(女)為何你不懂 (男)別說我不懂」                               ║
║              「男: 转身离开 分手说不出来 女: 你有话说不出来」               ║
║              —— 這種一行兩個聲部，只能用**字級**聲部表示（見 `SingerPart`）。║
║   另有用歌手名字的：「譚：」「關：」「合：」（〈明天你是否依然愛我〉）——       ║
║   名字分不出男女，**只移除、不標聲部**，交給使用者或之後的聲音判斷。        ║
║                                                                              ║
║ ★標記一直有效到下一個標記★ 實際歌詞幾乎都只在換人的那一行寫標記，後面幾行  ║
║   沿用（「男: 海平面远方开始阴霾／悲伤要怎么平静纯白／…」）。               ║
║                                                                              ║
║ ★只有合唱歌才標★（使用者要求「獨唱歌不用」）判準是**至少兩種不同的標記**    ║
║   （男＋女、女＋合、譚＋關＋合…）。只有一種標記的分不出其他句是誰唱的 ——   ║
║   標記照樣從字幕移除（它不是歌詞），但不標聲部，交給使用者。                  ║
║                                                                              ║
║ ★寧可漏認，不可誤刪歌詞★ 括號裡的未知文字一律當歌詞 —— 實測〈你最珍貴〉的   ║
║   「(我不撤退)」「(你知道我愛流淚)」是和聲，不是標記。歌手名字只認「冒號」   ║
║   這種寫法，而且要出現兩次以上、歌詞裡另有男／女／合的標記（或名字就是      ║
║   這首歌的歌手）。                                                           ║
╚══════════════════════════════════════════════════════════════════════════════╝

★這一支只做文字處理★ 不載入任何模型、不碰網路，S5 與製作頁的即時提醒共用。
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from app.core.models import DEFAULT_SINGERS, LyricsDoc, SingerPart

# ── 認得的聲部標記 ──────────────────────────────────────────────────────────
# ★長的要排前面★ 交替式由左到右比對，「男女」要在「男」之前，否則「男女:」
#   會被吃成「男」加上一個「女:」。（建表時依長度排序，這裡的順序無所謂）
_CJK_LABELS: dict[str, str] = {
    # 「獨唱」（2026-10-17 全面檢查時補上）：「女獨唱：」也是常見寫法
    **dict.fromkeys(("男", "男生", "男聲", "男声", "男唱", "男主唱", "男歌手", "男獨唱", "男独唱"), "M"),
    **dict.fromkeys(("女", "女生", "女聲", "女声", "女唱", "女主唱", "女歌手", "女獨唱", "女独唱"), "F"),
    # 合唱。「女男」是〈珊瑚海〉實際出現的寫法
    **dict.fromkeys(("合", "合唱", "齊", "齐", "齊唱", "齐唱", "男女", "女男",
                     "男女合", "男女合唱", "男女齊唱", "男女齐唱",
                     "男+女", "男＋女", "女+男", "女＋男", "男/女", "男／女"), "MF"),
}
# ★英文標記只認「行首」與「括號」★ 句中的「all:」「both:」可能真的是歌詞
_LATIN_LABELS: dict[str, str] = {
    **dict.fromkeys(("M", "Male", "MALE", "Man", "Boy"), "M"),
    **dict.fromkeys(("F", "Female", "FEMALE", "Woman", "Girl"), "F"),
    **dict.fromkeys(("Both", "BOTH", "All", "ALL", "Duet", "DUET", "Together"), "MF"),
}
KNOWN_LABELS: dict[str, str] = {**_CJK_LABELS, **_LATIN_LABELS}

# 段落名稱 —— 不是歌手，不能被當成「名字標記」（它們出現兩次以上很正常）
_SECTIONS = frozenset((
    "主歌", "副歌", "前奏", "間奏", "间奏", "尾奏", "橋段", "桥段", "導歌", "导歌",
    "獨白", "独白", "旁白", "念白", "口白", "說唱", "说唱", "和聲", "和声", "伴唱",
    "Verse", "Chorus", "Bridge", "Hook", "Intro", "Outro", "Rap", "RAP", "Pre-Chorus"))
# 「他說：」「我問：」這種是歌詞裡的引述，不是歌手名字
_SPEECH_TAIL = "說说道問问曰講讲喊唱叫"

# ★括號要認得各種長相★（2026-10-16 使用者回報〈情深緣盡〉）網頁上的歌詞常用少見的括號，
#   例如「⦅女⦆」（U+2985／2986，white parentheses）—— 原本只認 （(【[〔<《，這種沒被當成標記，
#   整個「⦅女⦆」留在字幕裡，而字幕字型沒有這兩個字形，畫面上變成兩個方框。
#   括號裡一定要是已知的標記（男／女／合…）才算，所以多認幾種括號不會誤吃歌詞裡的引號。
#   「＊女＊」（前後同一個星號）也算（2026-10-17 全面檢查時補上）
_OPEN, _CLOSE = "（(【\\[〔<《⦅｟〖［〈「『｛{＊*", "）)】\\]〕>》⦆｠〗］〉」』｝}＊*"
_COLON = "[：:﹕]"
# 句中冒號式標記前面要是「行首、空白或標點」—— 擋掉「我和男：」這種緊貼著字的
_BEFORE = "(?:^|(?<=[\\s，,。！!？?、；;]))"

MIN_DISTINCT = 2       # 至少要有幾種不同的標記才算「合唱歌」、才標聲部
NAME_MIN_COUNT = 2     # 名字標記至少要出現幾次
NAME_MAX_LEN = 4       # 名字標記最長幾個字（「譚」「胡夏」「郁可唯」）


def _alt(labels) -> str:
    return "|".join(re.escape(x) for x in sorted(labels, key=len, reverse=True))


_BRACKET = re.compile(
    f"[{_OPEN}]\\s*(?P<lab>{_alt(KNOWN_LABELS)})\\s*[{_CLOSE}](?:\\s*{_COLON})?")
_CJK_COLON = re.compile(f"{_BEFORE}(?P<lab>{_alt(_CJK_LABELS)})\\s*{_COLON}")
_LATIN_COLON = re.compile(f"^(?P<lab>{_alt(_LATIN_LABELS)})\\s*{_COLON}")
# 候選的名字標記：冒號前面 1–4 個不含空白與標點的字
_NAME_CAND = re.compile(
    f"(?:^|(?<=\\s))(?P<lab>[^\\s：:﹕{_OPEN}{_CLOSE}，,。.!！?？、；;]{{1,{NAME_MAX_LEN}}})\\s*{_COLON}")
_ARTIST_SPLIT = re.compile(r"\s*(?:[/／、,，&＆+＋×]|\bfeat\.?|\bft\.?|\bwith\b|\s[xX]\s)\s*",
                           re.IGNORECASE)


@dataclass
class _Hit:
    start: int
    end: int
    key: str            # "M"／"F"／"MF"，或 "@名字"


@dataclass
class LinePlan:
    """一行處理完的樣子。`parts` 是 (文字, 標記鍵)，標記鍵 None ＝ 還沒出現過標記。"""
    text: str
    parts: list[tuple[str, str | None]] = field(default_factory=list)
    marker_only: bool = False       # 整行只有標記（段落開頭的「【男】」）—— 要刪掉


def _artist_names(artist: str) -> list[str]:
    from app.core.lyrics.base import normalize_cjk  # noqa: PLC0415

    names = []
    for piece in _ARTIST_SPLIT.split(normalize_cjk(artist or "")):
        piece = re.sub(r"[（(].*?[）)]", "", piece).strip()
        if len(piece) >= 1:
            names.append(piece)
    return names


def _is_artist(label: str, names: list[str]) -> bool:
    """「譚」對到「譚詠麟」、「胡夏」對到「胡夏」。英文不分大小寫、至少兩個字母。"""
    lab = label.lower()
    for n in names:
        n = n.lower()
        if lab == n or (n.startswith(lab) and (len(lab) >= 2 or not lab.isascii())):
            return True
    return False


def discover_names(texts: list[str], artist: str = "") -> set[str]:
    """這首歌用了哪些「歌手名字」當標記（只認冒號寫法）。

    ★條件★ 出現兩次以上、不是段落名稱、不是「他說：」這種引述；而且歌詞裡
      另外有男／女／合的標記，或這個名字就是這首歌的歌手。少了這道條件，
      任何一首歌裡重複兩次的「某某：」都會被當成名字刪掉。
    """
    names = _artist_names(artist)
    cand: Counter[str] = Counter()
    has_known = False
    for t in texts:
        if _BRACKET.search(t) or _CJK_COLON.search(t) or _LATIN_COLON.search(t):
            has_known = True
        for m in _NAME_CAND.finditer(t):
            lab = m.group("lab")
            if lab in KNOWN_LABELS or lab in _SECTIONS or lab[-1] in _SPEECH_TAIL:
                continue
            cand[lab] += 1
    out = set()
    for lab, n in cand.items():
        if n < NAME_MIN_COUNT:
            continue
        if lab.isascii():
            # 英文名字一定要對得到歌手 —— 「Rap:」「Yeah:」之類太常見了
            if _is_artist(lab, names):
                out.add(lab)
        elif has_known or _is_artist(lab, names):
            out.add(lab)
    return out


def _hits(text: str, names: set[str]) -> list[_Hit]:
    found: list[_Hit] = []
    for rx in (_BRACKET, _CJK_COLON, _LATIN_COLON):
        for m in rx.finditer(text):
            found.append(_Hit(m.start(), m.end(), KNOWN_LABELS[m.group("lab")]))
    if names:
        rx = re.compile(f"(?:^|(?<=\\s))(?P<lab>{_alt(names)})\\s*{_COLON}")
        for m in rx.finditer(text):
            found.append(_Hit(m.start(), m.end(), "@" + m.group("lab")))
    # 重疊的只留先出現的（「(男)：」會同時被括號式與冒號式抓到）
    found.sort(key=lambda h: (h.start, -h.end))
    out: list[_Hit] = []
    for h in found:
        if out and h.start < out[-1].end:
            continue
        out.append(h)
    return out


def plan(texts: list[str], artist: str = "") -> tuple[list[LinePlan], dict[str, Any]]:
    """逐行拆出標記。回傳 (每一行的處理結果, 統計)。純函式，不改任何東西。"""
    names = discover_names(texts, artist)
    cur: str | None = None
    plans: list[LinePlan] = []
    keys: Counter[str] = Counter()
    for text in texts:
        hits = _hits(text, names)
        if not hits:
            plans.append(LinePlan(text=text, parts=[(text, cur)]))
            continue
        for h in hits:
            keys[h.key] += 1
        # ★把標記換成 \0 再找分段★ 判斷兩段之間原本有沒有空白時，要排除標記
        #   本身（「(女)為何你不懂 (男)別說我不懂」中間那個空白要留著當斷句線索，
        #   「再美的人(合)也會憔悴」中間沒有空白就不能憑空多一個）
        masked = list(text)
        for h in hits:
            masked[h.start:h.end] = "\0" * (h.end - h.start)
        masked_s = "".join(masked)
        pieces: list[tuple[int, int, str | None]] = []
        pos, key = 0, cur
        for h in hits:
            pieces.append((pos, h.start, key))
            key, pos = h.key, h.end
        pieces.append((pos, len(text), key))
        cur = key
        parts: list[tuple[str, str | None]] = []
        clean, prev_end = "", None
        for a, b, k in pieces:
            seg = text[a:b].strip()
            if not seg:
                continue
            a2 = a + (len(text[a:b]) - len(text[a:b].lstrip()))
            if clean:
                gap = masked_s[prev_end:a2]
                clean += " " if any(c.isspace() for c in gap) else ""
            parts.append((seg, k))
            clean += seg
            prev_end = a2 + len(seg)
        plans.append(LinePlan(text=clean, parts=parts, marker_only=not clean))
    distinct = set(keys)
    stats = {
        "markers": sum(keys.values()),
        "labels": sorted(distinct, key=label_order),
        "names": sorted(names),
        "duet": len(distinct) >= MIN_DISTINCT,
    }
    return plans, stats


def label_order(key: str) -> tuple[int, str]:
    return ({"M": 0, "F": 1, "MF": 2}.get(key, 3), key)


def label_text(key: str) -> str:
    """給人看的標記名稱：M→男、F→女、MF→合、@譚→譚。"""
    return {"M": "男", "F": "女", "MF": "合"}.get(key, key.lstrip("@"))


def summary(text: str, artist: str = "") -> dict[str, Any]:
    """製作頁即時提醒用：這份歌詞裡有沒有聲部標記、有哪幾種。"""
    texts = [l.strip() for l in (text or "").splitlines() if l.strip()]
    # 製作頁貼上的可能是 LRC —— 把行首的時間標籤拿掉再看
    texts = [t for t in (re.sub(r"^(?:\[[^\]]*\]\s*)+", "", t).strip() for t in texts) if t]
    _, st = plan(texts, artist)
    # ★標記的原文也一起回★ 製作頁「🧹 去空白與標點」會清掉括號與冒號 ——
    #   不保護的話「男：」變成「男」黏在歌詞前面，標記就認不出來了。
    #   判準只在這裡一份，前端只照這份清單保護，不自己另抄一套規則。
    names = set(st["names"])
    raw = sorted({t[h.start:h.end] for t in texts for h in _hits(t, names)},
                 key=len, reverse=True)
    return {"markers": st["markers"], "labels": [label_text(k) for k in st["labels"]],
            "duet": st["duet"], "raw": raw}


def apply(doc: LyricsDoc, artist: str = "") -> dict[str, Any]:
    """S5 用：把標記從歌詞移除、照標記設定聲部（就地修改 doc）。回傳統計。

    · 合唱歌（至少兩種標記）：整行同一個聲部 → `line.singer`；一行裡換人 →
      `line.singer` 取第一段，並記下 `line.singer_parts` 讓 S6 產生逐字之後
      把每個字的聲部補上（見 `apply_parts_to_words`）。
    · 只有一種標記：只移除標記、不標聲部。
    · 名字標記（譚：）：只移除，那幾句的聲部留空。
    """
    plans, st = plan([l.text for l in doc.lines], artist)
    if not st["markers"]:
        return {**st, "applied": False, "removed_lines": 0, "lines": {}}

    def sid(key: str | None) -> str | None:
        return key if st["duet"] and key in ("M", "F", "MF") else None

    kept, removed = [], 0
    counts: Counter[str] = Counter()
    for line, p in zip(doc.lines, plans):
        if p.marker_only:
            removed += 1
            continue
        line.text = p.text
        singers = [sid(k) for _, k in p.parts]
        line.singer = singers[0] if singers else None
        line.singer_parts = []
        if len(set(singers)) > 1:
            line.singer_parts = [SingerPart(text=t, singer=s)
                                 for (t, _), s in zip(p.parts, singers)]
            counts["mixed"] += 1
        elif line.singer:
            counts[line.singer] += 1
        kept.append(line)
    for i, line in enumerate(kept):
        line.index = i
    doc.lines = kept
    if st["duet"] and not doc.singers:
        doc.singers = list(DEFAULT_SINGERS)
    return {**st, "applied": st["duet"], "removed_lines": removed, "lines": dict(counts)}


def apply_parts_to_words(line) -> bool:
    """一行裡換人的，照 `singer_parts` 把每個字的聲部補上。成功回 True。

    S6 產生逐字之後呼叫。★用文字比對而不是存位置★ 使用者在時間軸頁改過這
    一行的字時，段落文字就對不上了 —— 對不上就整行不動（回 False），不會把
    聲部套到錯的字上。
    """
    parts = getattr(line, "singer_parts", None) or []
    if not parts or not line.words:
        return False
    ranges, pos = [], 0
    for p in parts:
        k = line.text.find(p.text, pos)
        if k < 0:
            return False
        ranges.append((k + len(p.text), p.singer))
        pos = k + len(p.text)
    starts, pos = [], 0
    for w in line.words:
        k = line.text.find(w.text, pos)
        if k < 0:
            return False
        starts.append(k)
        pos = k + len(w.text)
    for w, k in zip(line.words, starts):
        w.singer = next((s for end, s in ranges if k < end), ranges[-1][1])
    return True


def fill_word_singers(lines) -> int:
    """S6 產生逐字之後：把行級聲部補到每個字上。回傳「一行換人」補成功的行數。

    ★整行同一個聲部的，字級也要補★ 時間軸頁的約定是「行級與字級一起設」
      （editor.js 的 applySingerToLines）—— 它的 syncLineSingers 看到字級全空，
      會把行級也清成空的：使用者在別處標一個字，S5 自動標好的整首就不見了。
    ★字級已經有值的不動★ 那是使用者標的（或上面「一行換人」剛補好的）。
    """
    n = 0
    for line in lines:
        if apply_parts_to_words(line):
            n += 1
        elif line.singer:
            for w in line.words:
                if w.singer is None:
                    w.singer = line.singer
    return n
