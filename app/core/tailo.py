# -*- coding: utf-8 -*-
"""台語漢字 → 台羅羅馬字，供 S6 對齊使用（規格書 §6.4.5）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼需要這個 ★★（2026-09-27）                                          ║
║                                                                              ║
║ `ctc-forced-aligner` 把文字交給 **uroman** 轉成羅馬拼音再對齊，而 uroman     ║
║ 對漢字**一律讀國語音**。實測連傳 `nan`（閩南語）語言碼結果一模一樣 ——        ║
║ 它根本不看語言碼：                                                           ║
║                                                                              ║
║     為著理想   歌手唱 uī-tio̍h lí-sióng                                      ║
║                模型被要求去找 wei zhe li xiang     ← 音素完全不同             ║
║                                                                              ║
║ 所以台語歌不是「模型不夠好」，是**題目就出錯了**。實測〈堅持〉低信心度        ║
║ 43.6%，而同樣的管線在國語歌上只有 8–25%。                                    ║
║                                                                              ║
║ ★這不是換模型★ `ctc_forced_aligner` 與 MMS 權重完全不動，只換餵進去的文字。  ║
║   對齊模型的詞彙表是 26 個小寫英文字母 ＋ 撇號（實測），台羅去掉聲調符號後    ║
║   剛好落在裡面。                                                             ║
╚══════════════════════════════════════════════════════════════════════════════╝

★一個漢字必須對到一個音節★ 這是整件事能成立的前提 —— S6 的對齊單元是
  `s6_align.tokenize()` 切出來的字，羅馬化的結果必須與它**逐項對齊**，
  否則時間會整行錯位。`taibun` 的 `Converter(output_tokens=True)` 與
  `Tokeniser()` 輸出是對齊的，把每個詞的羅馬化用連字號切開就是一字一音節。

★對不起來就整行放棄，不硬湊★ 回傳 None 讓呼叫端退回原本的 uroman 路徑。
  台語歌常見國台語混唱（實測〈若是月亮還沒來〉主歌是國語、副歌才是台語），
  「這一行轉不出台羅」通常正確地代表「這一行本來就不是台語」。
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from app.core.pipeline.s6_align import _PUNCT, is_cjk, tokenize

# 對齊模型的詞彙表（實測 `MahmoudAshraf/mms-300m-1130-forced-aligner` 共 31 個
# token：26 個小寫英文字母 ＋ 撇號 ＋ 4 個特殊 token）。超出的字元不可送進去。
_MODEL_ALPHABET = set("abcdefghijklmnopqrstuvwxyz'")

# 台羅的音節分隔符。`--` 是輕聲記號（例如 a-peh--ah），切開時一併吃掉。
_SYLLABLE_SEP = re.compile(r"-+")
_NON_SPACE = re.compile(r"\S+")

# ── 歌詞常見的異體字 ──────────────────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 只收「同一個詞的不同寫法」，不收語意替換 ★★                           ║
# ║                                                                          ║
# ║ 實測三首台語歌 77 行，taibun 只有 6 個字不認得：                          ║
# ║   妳×11　擱×5　很×4　嘸×2　呀×2　渥×1                                    ║
# ║ 其中五個是字形變體（`妳`就是`你`、`擱`就是`閣`），補一張表就能救回。      ║
# ║                                                                          ║
# ║ ★`很` 刻意不收★ 它是**國語詞**（台語說「真」「足」）。硬換成「真」會在    ║
# ║   國台語混唱的歌上出錯 —— 那一行本來就該退回 uroman，失敗才是正確結果。   ║
# ║   實測〈若是月亮還沒來〉主歌是國語、副歌才是台語，`很` 出現在國語句裡。   ║
# ║                                                                          ║
# ║ ★一律 1 對 1★ 換完長度必須不變，否則字元位置與 token 的對應會整段錯開。   ║
# ╚══════════════════════════════════════════════════════════════════════════╝
_VARIANTS = {
    "妳": "你",    # 女性第二人稱，台語同音 lí
    "擱": "閣",    # koh（再、又）
    "嘸": "無",    # bô
    "呀": "啊",    # 語尾助詞 ah
    "渥": "沃",    # ak
    # ── 歌詞的借音字（2026-09-27 跑〈袂晒講的秘密〉補上）──────────────
    #   台語歌詞常用同音字代替標準用字，taibun 的辭典收的是標準用字。
    "晒": "使",    # 袂晒講 ＝ 袂使講 bē-sái kóng（這首出現 6 次，佔全曲 18%）
    "咁": "甘",    # 嘸咁 ＝ 毋甘 m̄-kam
    #   ★咁 的歧義在去聲調後自動消失★ 它也可能是「敢」（kám，疑問助詞），
    #   但 甘=kam、敢=kám，**去掉聲調符號後都是 kam** —— 實測確認，無風險。
    "吃": "食",    # 吃苦 ＝ 食苦 tsia̍h-khóo（台語沒有「吃」這個動詞）
}


def _apply_variants(text: str) -> str:
    """把異體字換成 taibun 認得的寫法。★長度不變★（見 _VARIANTS 的說明）"""
    return "".join(_VARIANTS.get(c, c) for c in text)


@lru_cache(maxsize=1)
def _taibun():
    """延遲載入 —— 只有台語歌會用到，不該讓其他語言付出 import 成本。

    沒裝就回 (None, None)，呼叫端一律退回 uroman（見 romanize_line）。
    """
    try:
        from taibun import Converter, Tokeniser  # noqa: PLC0415
    except ImportError:
        return None, None
    # ★output_tokens=True 是關鍵★ 它讓輸出與 Tokeniser 的切詞逐項對齊，
    #   我們才有辦法把音節配回漢字。整句字串輸出做不到這件事。
    return Converter(system="Tailo", output_tokens=True), Tokeniser()


def strip_tone(s: str) -> str:
    """去掉台羅的聲調符號，留下對齊模型吃得下的純 ASCII。

    ★用 NFD 拆解而不是查表★ 台羅的聲調是組合用附加符號（Unicode 類別 Mn），
      拆解後直接濾掉就好；自己維護一張對照表只會漏掉沒想到的組合
      （例如 `ŋ̍` 的成節記號、`o͘` 的右上點）。
    """
    d = unicodedata.normalize("NFD", s)
    return unicodedata.normalize("NFC", "".join(
        c for c in d if unicodedata.category(c) != "Mn")).lower()


def _split_syllables(rom: str) -> list[str]:
    return [s for s in _SYLLABLE_SEP.split(str(rom)) if s]


def _word_level(chunk: str) -> list[str | None] | None:
    """詞級轉換：整段丟給 taibun，保留詞的脈絡與變調。"""
    conv, tok = _taibun()
    try:
        han = tok.tokenise(chunk)
        rom = conv.get(chunk)
    except Exception:  # noqa: BLE001 — 辭典查詢失敗不該讓整首歌掛掉
        return None
    # ★先驗切詞有沒有吃掉東西★ 少了這一步，後面的位置對應會整段錯開
    if not isinstance(rom, list) or "".join(han) != chunk or len(han) != len(rom):
        return None

    out: list[str | None] = []
    for h, r in zip(han, rom):
        if not any(is_cjk(c) for c in h):
            out.extend([None] * len(h))       # 英文／數字原樣，交給呼叫端
            continue
        syls = _split_syllables(r)
        if len(syls) != len(h):
            return None
        out.extend(syls)
    return out if len(out) == len(chunk) else None


def _char_level(chunk: str) -> list[str | None] | None:
    """逐字轉換：詞級對不起來時的退路。

    ★會失去詞的脈絡與變調★ 但實測能把覆蓋率從 65% 拉到 79%（三首台語歌
      77 行）。而變調本來就只是近似 —— taibun 自己的說明也寫著「難以完整
      編碼所有變調規則」。有個大致正確的音，遠勝於整行退回國語拼音。
    """
    conv, _ = _taibun()
    out: list[str | None] = []
    for ch in chunk:
        if not is_cjk(ch):
            out.append(None)
            continue
        try:
            r = conv.get(ch)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(r, list) or len(r) != 1:
            return None
        syls = _split_syllables(r[0])
        if len(syls) != 1:
            return None
        out.append(syls[0])
    return out


def _chunk_syllables(chunk: str) -> list[str | None] | None:
    """把一段**不含空白**的文字轉成「每個字元一個音節」。對不起來回 None。

    非漢字（英文、數字）位置放 None，由呼叫端決定怎麼處理。
    """
    if _taibun()[0] is None:
        return None
    chunk = _apply_variants(chunk)
    return _word_level(chunk) or _char_level(chunk)


def _syllables_by_char(text: str) -> list[str | None] | None:
    """與 text 等長的清單：漢字位置放台羅音節，其餘放 None。"""
    # ★逐段處理，不整行丟給 Tokeniser★ 它不保留空白 —— 實測 80 行台語歌詞裡
    #   有 15 行因此對不起來，而那些行的共同點只是「句與句之間有空格」。
    out: list[str | None] = [None] * len(text)
    for m in _NON_SPACE.finditer(text):
        syls = _chunk_syllables(m.group())
        if syls is None:
            return None
        out[m.start():m.end()] = syls
    return out


def romanize_line(text: str) -> list[str] | None:
    """把一行台語歌詞轉成「與 `tokenize(text)` 等長」的羅馬化清單。

    回傳 None 代表這一行不該走台羅（轉不出來、或根本不是台語），
    呼叫端退回 uroman。

    非漢字 token（英文單字、數字）**原樣保留** —— 對齊模型的詞彙表本來就
    收得下英文字母，而 uroman 對英文幾乎是原樣輸出，兩條路結果相同。
    """
    if not text or not any(is_cjk(c) for c in text):
        return None                       # 整行沒有漢字，走台羅沒有意義
    per_char = _syllables_by_char(text)
    if per_char is None:
        return None

    # ★重跑一次 tokenize 的切法，但把字元位置帶著走★
    #   不能直接用 tokenize() 的輸出去回頭找位置 —— 重複出現的字會找錯。
    out: list[str] = []
    buf = ""
    for pos, ch in enumerate(text):
        if ch in _PUNCT:
            if buf:
                out.append(buf); buf = ""
        elif is_cjk(ch):
            if buf:
                out.append(buf); buf = ""
            syl = per_char[pos]
            if syl is None:
                return None               # 這個漢字沒有台語讀音
            out.append(strip_tone(syl))
        else:
            buf += ch
    if buf:
        out.append(buf)

    # ★長度必須與 tokenize() 完全相同★ 這是整個機制的安全網：
    #   對齊單元錯一個，整行的時間就會錯位，而且不會有任何錯誤訊息。
    if len(out) != len(tokenize(text)):
        return None
    # 詞彙表外的字元（沒被辭典認得而留下的漢字、全形符號）一律放棄整行
    if any(c not in _MODEL_ALPHABET and c != "-" for w in out for c in w.lower()):
        return None
    return out


def available() -> bool:
    """taibun 裝了沒。設定頁與降級訊息用得到。"""
    return _taibun()[0] is not None
