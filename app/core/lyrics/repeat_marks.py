# -*- coding: utf-8 -*-
"""歌詞裡的「重複」標記（×2、（重複副歌）、Repeat…）—— 提醒要展開成完整歌詞。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要提醒 ★★（2026-09-30，規格書 §6.4.13）                            ║
║                                                                              ║
║ 網路歌詞常用「×2」「（重複副歌）」代替把副歌再寫一次。對齊器只照文字對：    ║
║   · 標記本身會被當成歌詞送去對齊，畫面上還會出現「我愛你 ×2」這種字          ║
║   · 省略掉的那一段在文字裡不存在 —— 等於「少寫一段重複」，實測會讓附近      ║
║     1–6 行錯 11–65 秒（`scripts/measure_repeat_mismatch.py`）                ║
║ ★只提醒、不自動展開★ 「×2」是重複哪幾行、從哪裡開始，只有使用者知道；      ║
║   猜錯的話畫面上會多出一段根本沒唱的歌詞，比錯位更難察覺。                   ║
╚══════════════════════════════════════════════════════════════════════════════╝

★判準只在這裡一份★ 製作頁的即時提醒（`/api/lyrics/lang-guess`）與 S5 之後的
  警告（runner）都呼叫 `repeat_markers()`，兩邊不會一個說有、一個說沒有。

★不可以誤判真正的歌詞★ 「不斷重複的夢」「重複的愛」本身就含「重複」兩個字。
  所以只認三種寫法：括號裡的、整行只有標記的、行尾的「×2」。
"""
from __future__ import annotations

import re

_OPEN, _CLOSE = r"(（\[【〔<＜「『", r")）\]】〕>＞」』"
_WORD = r"(?:重複|重覆|重复|反覆|反复|repeat)"

# ① 行尾的倍數：「我愛你 ×2」「(x2)」「（×３）」「*2」—— 前面必須是行首、空白或括號，
#   免得把英文單字裡的 x 當成標記
_MULT = re.compile(rf"(?:^|[\s{_OPEN}])[×xX＊*]\s*[2-9２-９]\s*[{_CLOSE}]?\s*$")
# 括號裡寫成「2x」「２次」的
_MULT_REV = re.compile(rf"[{_OPEN}]\s*[2-9２-９]\s*(?:[xX×]|次|遍)\s*[{_CLOSE}]")
# ② 括號裡提到重複：「（重複副歌）」「[Repeat]」「【副歌重複】」
_BRACKET = re.compile(rf"[{_OPEN}][^{_CLOSE}]{{0,12}}{_WORD}[^{_CLOSE}]{{0,12}}[{_CLOSE}]", re.I)
# ③ 整行只有標記：「重複副歌」「※副歌重複」「Repeat Chorus」「repeat x2」
_WHOLE = re.compile(
    rf"^(?:副歌)?(?:重複|重覆|重复|反覆|反复)(?:副歌|一次|兩次|二次|三次|前段|上段|以上|全段|全部)?$"
    r"|^repeat(?:\s*chorus|\s*[x×]?\s*[2-9])?$", re.I)
_LEAD = re.compile(r"^[\s※＊*#＃·•・:：\-－—]+|[\s※＊*#＃·•・:：\-－—]+$")


def repeat_markers(text: str, limit: int = 5) -> list[str]:
    """找出歌詞裡的重複標記，回傳那幾行（去頭尾空白，最多 `limit` 行、不重複）。

    空清單＝沒有標記。
    """
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        bare = _LEAD.sub("", line)
        if (_MULT.search(line) or _MULT_REV.search(line) or _BRACKET.search(line)
                or _WHOLE.match(bare)):
            if line not in out:
                out.append(line)
            if len(out) >= limit:
                break
    return out
