# -*- coding: utf-8 -*-
"""這首歌的字，選的字型裡有沒有（規格書 §8.1，2026-10-09）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼匯入時檢查不夠 ★★（參考 karaoke-video-maker 的渲染前字形檢查）  ║
║                                                                          ║
║ `fontcheck` 在匯入字型時只驗**常用字**。但台語歌常用一些很多字型沒有的   ║
║ 字（𪜶、佇、毋、袂、𤆬…）—— 字型裡沒有時，libass 會**悄悄**換成系統裡    ║
║ 別的字型來畫：那個字的字體、粗細跟整行都不一樣，找不到任何字型時甚至變成 ║
║ 方框。畫面上沒有任何錯誤訊息，要等成品壓好才看得出來。                   ║
║                                                                          ║
║ 所以改成「拿這首歌實際要顯示的字」去問「實際選的那支字型」：歌詞看歌詞    ║
║ 字型、資訊卡每一行看它自己的字型、倒數符號看歌詞字型。                   ║
╚══════════════════════════════════════════════════════════════════════════╝

★只檢查得到 `字型/` 資料夾裡的字型★ 系統字型的檔案不在我們手上，查不到就
不報（不知道 ≠ 缺字，寧可不講也不要講錯）。檢查本身沿用 `fontcheck.check_cjk`
（cmap 查不到＝缺、有編號但零長度＝空白字形），不另寫一份解析器。
"""

from __future__ import annotations

from typing import Any

from app.core import fontcheck
from app.core.ass import metrics


def _font_path(family: str):
    """字族名 → `字型/` 裡的字型檔（大小寫不分）。找不到回 None。"""
    if not family:
        return None
    return metrics._scan()[1].get(family.strip().lower())


def _chars(text: str) -> str:
    """要顯示、需要字形的字（去掉空白與控制字元，不重複、保留出現順序）。"""
    seen: dict[str, None] = {}
    for ch in text or "":
        if ch.isspace() or ord(ch) < 0x20:
            continue
        seen.setdefault(ch, None)
    return "".join(seen)


def check(family: str, text: str) -> dict[str, Any] | None:
    """`family` 這支字型畫不畫得出 `text` 的每個字。

    回傳 {"font", "missing", "checked"}；`missing` 是畫不出來的字（缺字＋空白字形）。
    字型不在 `字型/` 資料夾（查不到檔案）回 None —— 不知道就不報。
    """
    path = _font_path(family)
    sample = _chars(text)
    if path is None or not sample:
        return None
    r = fontcheck.check_cjk(path, sample)
    return {"font": family, "missing": (r.get("missing") or "") + (r.get("blank") or ""),
            "checked": True}


def song_report(doc: Any, theme: Any) -> list[dict[str, Any]]:
    """這首歌每一處文字用的字型缺哪些字。只列出真的有缺的。

    回傳 [{"what": "歌詞", "font": 字型, "missing": "𪜶佇"}, ...]
    """
    from app.core.ass.overlays import resolve_symbols  # noqa: PLC0415

    lyric_text = "".join(getattr(ln, "text", "") or "" for ln in getattr(doc, "lines", []))
    lit, dim = resolve_symbols(getattr(theme, "countdown_symbols", "") or "")
    song = getattr(doc, "song", None)
    ic_base = getattr(theme, "infocard_font", "") or theme.font

    def row_font(key: str) -> str:
        return getattr(theme, f"infocard_{key}_font", "") or ic_base

    credits = "詞：曲：" + (getattr(song, "lyricist", "") or "") + (getattr(song, "composer", "") or "")
    items = [
        ("歌詞", theme.font, lyric_text),
        ("倒數提示燈", theme.font, lit + dim),
        ("資訊卡：歌名", row_font("title"), getattr(song, "title", "") or ""),
        ("資訊卡：歌手", row_font("artist"), getattr(song, "artist", "") or ""),
        ("資訊卡：詞曲", row_font("credits"), credits),
    ]
    out: list[dict[str, Any]] = []
    for what, family, text in items:
        r = check(family, text)
        if r and r["missing"]:
            out.append({"what": what, "font": family, "missing": r["missing"]})
    return out


def warning_text(report: list[dict[str, Any]]) -> list[str]:
    """給 job 警告用的句子（一處一句）。"""
    msgs = []
    for r in report:
        miss = r["missing"]
        # ★符號跟字分開講★（2026-10-17 使用者回報〈無你的日子〉）原本一律建議「換一個字型」——
        #   但缺的是 ⦅ ⦆ 這種從網頁複製時帶進來的符號時，真正的解法是把符號拿掉，換字型治標不治本。
        #   （警告要講真正的原因）
        syms = "".join(c for c in miss if not c.isalnum())
        chars = "".join(c for c in miss if c.isalnum())
        if chars:
            shown = "、".join(chars[:12]) + ("…" if len(chars) > 12 else "")
            msgs.append(f"{r['what']}有 {len(chars)} 個字在字型「{r['font']}」裡沒有：{shown}"
                        f"。畫面上會改用別的字型畫（字體看起來不一樣，找不到時變成方框），"
                        f"可到樣式設定頁換一個字型")
        if syms:
            shown = "、".join(syms[:12]) + ("…" if len(syms) > 12 else "")
            msgs.append(f"{r['what']}有 {len(syms)} 個符號字型「{r['font']}」畫不出來：{shown}"
                        f"（畫面上會變成方框）。這類符號多半是從網頁複製歌詞時帶進來的 —— "
                        f"到製作頁貼歌詞的地方按「🧹 去空白與標點」清掉後重做，或在字幕時間軸頁刪掉；"
                        f"真的要顯示才需要換字型")
    return msgs
