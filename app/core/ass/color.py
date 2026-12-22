"""ASS 顏色格式轉換（規格書 §8.1）。

★ASS 用 `&HAABBGGRR` —— BGR 順序，且含 Alpha★
與 Web 慣用的 `#RRGGBB` **順序相反**，是實作時最常搞錯的地方之一。
規格書明訂本轉換「須寫成獨立工具函數並附單元測試」。

Alpha 語意也與直覺相反：`00` = 完全不透明、`FF` = 完全透明。
"""

from __future__ import annotations

import re

_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
def hex_to_ass(hex_color: str, alpha: int = 0) -> str:
    """`#RRGGBB` → `&HAABBGGRR`。

    >>> hex_to_ass("#FFD700")      # 金色
    '&H0000D7FF'
    >>> hex_to_ass("#FFFFFF", 128) # 半透明白
    '&H80FFFFFF'

    alpha: 0 = 不透明、255 = 全透明（ASS 的定義，與 CSS 相反）
    """
    m = _HEX.match(hex_color.strip())
    if not m:
        raise ValueError(f"不是合法的 HEX 顏色：{hex_color!r}（預期 #RRGGBB）")
    rr, gg, bb = m.group(1)[0:2], m.group(1)[2:4], m.group(1)[4:6]
    a = max(0, min(int(alpha), 255))
    return f"&H{a:02X}{bb.upper()}{gg.upper()}{rr.upper()}"


def inline_color(tag: int, hex_color: str) -> str:
    """產生 inline override，例如 `{\\1c&H00FFD700&}`。

    tag: 1=已唱色(Primary) 2=未唱色(Secondary) 3=描邊 4=陰影
    ★單字級聲部覆蓋時三個顏色都要下★（§8.5）——
    只改 `\\1c`／`\\3c` 會讓該字的未唱狀態仍是上一個聲部的顏色。
    """
    ass = hex_to_ass(hex_color)
    return f"\\{tag}c{ass}&"
