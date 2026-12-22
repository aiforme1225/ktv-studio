# -*- coding: utf-8 -*-
"""國語歌詞 → 拼音（navi0105 對齊器用，§6.4.11）。

★原本是 navi0105 與 STARS 共用★ 字怎麼念是對齊的輸入，兩份實作一漂移，同一首
  歌換個對齊器就等於換了一份歌詞。STARS 已於 2026-10-02 移除，獨立成模組的
  理由（讀音規則只有一份）仍然成立，日後再加國語對齊器時直接共用。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 先轉簡體再查拼音 ★★（2026-09-30 實測）                                   ║
║                                                                              ║
║ pypinyin 靠**詞組辭典**判斷多音字，而辭典以簡體為主。繁體直接查會錯：        ║
║     還給你  繁 hai gei ni   → 簡 huan gei ni                                 ║
║     睡覺    繁 shui jue     → 簡 shui jiao                                   ║
║     音樂    繁 yin le       → 簡 yin yue                                     ║
║     銀行    繁 yin xing     → 簡 yin hang                                    ║
║ MIR-MLPop 國語 30 首（10,676 字）有 38 個字的讀音因此不同。                  ║
║ 模型是聽聲音判斷類別的：唱 yue 卻叫它找 le，那個字就對不準。                 ║
║                                                                              ║
║ ★轉簡體只為了查拼音★ 送進模型的是拼音，歌詞本身（顯示用的繁體）不受影響。   ║
║ ★字數必須不變★ 轉換後長度對不上就退回原文 —— 下游是按索引對回每個字的。      ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=1)
def _t2s():
    from opencc import OpenCC  # noqa: PLC0415 — opencc-python-reimplemented

    return OpenCC("t2s")


def _for_lookup(han: str) -> str:
    try:
        s = _t2s().convert(han)
    except Exception:  # noqa: BLE001 — 轉不了就用原文，最多是多音字判斷差一點
        return han
    return s if len(s) == len(han) else han


def syllables(han: str) -> list[str]:
    """一串漢字 → 每個字一個不帶聲調的拼音（ü 寫成 v，與 navi0105 的類別表一致）。

    ★整串一起查★ 逐字查只能拿到預設讀音（「長大」與「很長」的長都一樣）。
    查不到的字給 "bad"（navi0105 的類別表裡，非漢字就是這一類）。
    """
    from pypinyin import Style, lazy_pinyin  # noqa: PLC0415

    def bad(s):
        return ["bad"] * len(s)

    out = lazy_pinyin(_for_lookup(han), style=Style.NORMAL, errors=bad)
    if len(out) != len(han):             # 對不上就逐字（不讓索引錯位）
        out = [lazy_pinyin(_for_lookup(c), style=Style.NORMAL, errors=bad)[0] for c in han]
    return out

