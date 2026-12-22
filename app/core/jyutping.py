# -*- coding: utf-8 -*-
"""粵語漢字 → 粵拼（Jyutping），供 S6 對齊使用（2026-10-11，研究紀錄 §6.4.22）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 與台語同一個問題、同一個解法 ★★                                         ║
║                                                                              ║
║ `ctc-forced-aligner` 把文字交給 uroman 轉成羅馬拼音，而 uroman 對漢字        ║
║ **一律讀國語音**（不看語言碼，§6.4.5 實測）。粵語歌送進去的音素是錯的：      ║
║                                                                              ║
║     我哋喺度等你   歌手唱 ngo dei hai dou dang nei                           ║
║                    uroman 給 wo di xi du deng ni      ← 音素對不上            ║
║                                                                              ║
║ 做法與台羅相同：同一份 emissions 多解碼一次粵拼版本，取分數高的            ║
║ （`ctc_aligner._run_aligner` 的 alt_text）。對齊模型與權重完全不動。         ║
║                                                                              ║
║ ★★ 實測結果與台語相反（2026-10-11，研究紀錄 §6.4.22）★★                     ║
║ MIR-MLPop 粵語 10 首：依分數選 → 9 首選中國語拼音、1 首選中粵拼，起點 MAE  ║
║ 80 → 79ms（那 1 首 75 → 61ms）；★強制一律粵拼反而 80 → 208ms★（有一首整  ║
║ 首錯位）。推測是 MMS 訓練時粵語文字本來就是用 uroman 轉成國語拼音，模型學到 ║
║ 的就是「粵語聲音 ↔ 國語拼音字母」。所以保留「兩種都試、取分數高的」，     ║
║ ★不可以改成強制粵拼★。                                                     ║
║                                                                              ║
║ ★用 ToJyutping★（CanCLID，BSD-2，0.3 MB，零相依）。它會依詞判斷多音字       ║
║   （「行」在「銀行」唸 hong、在「行路」唸 haang）。pycantonese 要 42 MB      ║
║   且帶 Rust 擴充，這裡只需要逐字讀音，不值得。                               ║
╚══════════════════════════════════════════════════════════════════════════════╝

★契約與 `tailo.romanize_line` 相同★ 回傳與 `s6_align.tokenize(text)` 等長的清單；
  對不起來（有字查不到讀音、長度不符、出現詞彙表外的字元）就回 None，
  呼叫端退回 uroman —— 粵語歌也常夾國語句或英文，那些行退回 uroman 才是對的。
"""
from __future__ import annotations

import re
from functools import lru_cache

from app.core.pipeline.s6_align import _PUNCT, is_cjk, tokenize

# 對齊模型的詞彙表（見 tailo.py）：26 個小寫字母＋撇號
_MODEL_ALPHABET = set("abcdefghijklmnopqrstuvwxyz'")
_TONE = re.compile(r"[1-6]$")


@lru_cache(maxsize=1)
def _lib():
    """ToJyutping 模組；沒裝回 None（呼叫端退回 uroman ＝ 改版前的行為）。"""
    try:
        import ToJyutping  # noqa: PLC0415
    except ImportError:
        return None
    return ToJyutping


def available() -> bool:
    """ToJyutping 裝了沒。設定頁與降級訊息用得到。"""
    return _lib() is not None


def strip_tone(syl: str) -> str:
    """ngo5 → ngo。聲調數字不在對齊模型的詞彙表裡。"""
    return _TONE.sub("", syl.strip().lower())


def _per_char(text: str) -> list[str | None] | None:
    """逐字元的粵拼（非漢字為 None）。長度與 text 相同；套件失敗回 None。"""
    lib = _lib()
    if lib is None:
        return None
    try:
        pairs = lib.get_jyutping_list(text)
    except Exception:  # noqa: BLE001 — 套件內部錯誤不能讓 S6 失敗
        return None
    # ★逐字元回傳★ get_jyutping_list 對每個字元都給一項（空白給 None）。
    #   長度對不上代表它合併或拆開了什麼 —— 不猜，直接放棄。
    if len(pairs) != len(text) or any(p[0] != c for p, c in zip(pairs, text)):
        return None
    return [p[1] for p in pairs]


def romanize_line(text: str) -> list[str] | None:
    """把一行粵語歌詞轉成「與 `tokenize(text)` 等長」的羅馬化清單。

    非漢字 token（英文單字、數字）原樣保留 —— uroman 對英文幾乎是原樣輸出，
    兩條路結果相同（與台羅同一套規則）。
    """
    if not text or not any(is_cjk(c) for c in text):
        return None                       # 整行沒有漢字，走粵拼沒有意義
    per = _per_char(text)
    if per is None:
        return None
    out: list[str] = []
    buf = ""
    for pos, ch in enumerate(text):
        if ch in _PUNCT:
            if buf:
                out.append(buf); buf = ""
        elif is_cjk(ch):
            if buf:
                out.append(buf); buf = ""
            syl = per[pos]
            if not syl:
                return None               # 這個字查不到粵語讀音
            # 多音字套件會給「jat1/jat6」這種候選？實測 get_jyutping_list 只給一個；
            # 保險起見取第一個
            out.append(strip_tone(str(syl).split("/")[0].split(" ")[0]))
        else:
            buf += ch
    if buf:
        out.append(buf)
    # ★長度必須與 tokenize() 完全相同★（安全網，見 tailo.romanize_line）
    if len(out) != len(tokenize(text)):
        return None
    if any(c not in _MODEL_ALPHABET for w in out for c in w.lower()):
        return None
    return out
