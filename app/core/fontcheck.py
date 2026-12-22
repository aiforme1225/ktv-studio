# -*- coding: utf-8 -*-
"""字型可用性檢查：這支字型能不能拿來做中文 KTV（規格書 §8.1）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼需要這個東西 ★★（2026-09-22 使用者匯入 natumemozi.ttf 後）      ║
║                                                                          ║
║ 「字型看起來能用、實際不能用」在這個專案已經遇到兩種形態，共通點是       ║
║ **畫面上沒有任何錯誤訊息**：                                             ║
║                                                                          ║
║   ① GPOS／GDEF 缺陷（`ChenYuluoyan-2.0-Thin`）—— 所有字疊在同一點       ║
║   ② 零長度字形（`natumemozi`）—— 該字直接留白                           ║
║                                                                          ║
║ 第二種特別陰險：cmap **查得到**非零的 glyph id，光驗 cmap 會得到         ║
║ 「什麼都不缺」的假結論。要看 loca —— `loca[i] == loca[i+1]` 就代表這個   ║
║ glyph 在 glyf 裡佔 0 個 byte，也就是沒有任何輪廓。                       ║
║                                                                          ║
║ 使用者不該等到影片壓完才發現歌詞漏字，所以匯入當下就要講。               ║
╚══════════════════════════════════════════════════════════════════════════╝

★只讀需要的表★ 字型檔 16–25 MB，整個 `read_bytes()` 再乘上清單裡的九支
就是 200 MB 的無謂 IO。這裡用 seek 只取 cmap／head／maxp／loca，
**刻意不碰 glyf**（最大的那個表，我們只需要它的長度資訊，而那在 loca 裡）。

★OTF（CFF 輪廓）只驗得到 cmap★ 它沒有 glyf／loca，零長度那一關檢查不了。
本專案內建的 Noto 系列是這種，但它們是官方中文字型、不是風險來源；
使用者匯入的手寫字型幾乎都是 TTF，正好是檢查得到的那一種。
"""

from __future__ import annotations

import struct
from pathlib import Path

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ 取樣字集：中文歌詞的高頻字 ＋ 中文特有字                                 ║
# ║                                                                          ║
# ║ ★「你／妳／她／嗎／吧／呢」這類字一定要在裡面★ 日文字型收的是 JIS       ║
# ║   漢字集，缺的正是這些 —— 而它們在華語歌詞裡幾乎每首都出現。            ║
# ║   只取「愛」「心」「天」這種中日共通字，會讓日文字型全部過關。          ║
# ╚══════════════════════════════════════════════════════════════════════════╝
# ★改這個字集時只能放中日韓漢字★ 混進標點、假名或拉丁字母的話，
#   每一支中文字型都會被判成「缺字」，這個提示就失去意義了。
SAMPLE = (
    "你妳我他她它們的了是不在有個人這那就要會說想愛心中天地上下來去對好"
    "還沒過多少可以為什麼嗎吧呢啊哦喔嘿唱歌聽見看著走回頭放棄難經已也許"
    "風雨花月夜日時光年生死情淚笑哭夢真假和與但卻因所以如果只有再一次等"
    "待記得忘記開始結束永遠曾經現在未來從前面裡外左右身體眼睛手腳話問答"
)


def _tables(f, data_head: bytes) -> dict[bytes, tuple[int, int]]:
    """回傳 {tag: (offset, length)}。只讀 table directory，不讀內容。"""
    num = struct.unpack(">H", data_head[4:6])[0]
    f.seek(12)
    raw = f.read(num * 16)
    out: dict[bytes, tuple[int, int]] = {}
    for i in range(num):
        tag, _, off, ln = struct.unpack(">4sIII", raw[i * 16:i * 16 + 16])
        out[tag] = (off, ln)
    return out


def _read(f, off: int, ln: int) -> bytes:
    f.seek(off)
    return f.read(ln)


def _glyph_in_subtable(sub: bytes, code: int) -> int:
    """在單一 cmap 子表裡查 code 的 glyph id，查不到回 0。"""
    if len(sub) < 4:
        return 0
    fmt = struct.unpack(">H", sub[0:2])[0]

    if fmt == 4:
        if code > 0xFFFF:
            return 0
        seg_x2 = struct.unpack(">H", sub[6:8])[0]
        seg = seg_x2 // 2
        end_at, start_at = 14, 14 + seg_x2 + 2
        delta_at = start_at + seg_x2
        range_at = delta_at + seg_x2
        for i in range(seg):
            end = struct.unpack(">H", sub[end_at + i * 2:end_at + i * 2 + 2])[0]
            if code > end:
                continue
            start = struct.unpack(">H", sub[start_at + i * 2:start_at + i * 2 + 2])[0]
            if code < start:
                return 0
            delta = struct.unpack(">h", sub[delta_at + i * 2:delta_at + i * 2 + 2])[0]
            ro = struct.unpack(">H", sub[range_at + i * 2:range_at + i * 2 + 2])[0]
            if ro == 0:
                return (code + delta) & 0xFFFF
            addr = range_at + i * 2 + ro + (code - start) * 2
            if addr + 2 > len(sub):
                return 0
            g = struct.unpack(">H", sub[addr:addr + 2])[0]
            return 0 if g == 0 else (g + delta) & 0xFFFF
        return 0

    if fmt == 12:
        n = struct.unpack(">I", sub[12:16])[0]
        lo, hi = 0, n - 1
        while lo <= hi:                      # groups 依 startCharCode 排序
            mid = (lo + hi) // 2
            p = 16 + mid * 12
            if p + 12 > len(sub):
                return 0
            s, e, sg = struct.unpack(">III", sub[p:p + 12])
            if code < s:
                hi = mid - 1
            elif code > e:
                lo = mid + 1
            else:
                return sg + (code - s)
        return 0

    return 0


def check_cjk(path: Path, sample: str = SAMPLE) -> dict:
    """檢查一支字型對中文取樣字集的實際可用程度。

    回傳：
        {"sampled": 取樣字數,
         "missing": "cmap 查不到的字",
         "blank":   "有 glyph 編號但沒有輪廓的字",
         "unusable": missing + blank 的字數,
         "checked_outlines": 有沒有驗到「零長度」那一關（OTF 驗不到）}

    ★解析不了就當成「沒問題」★ 這是一個提醒用的檢查，不是守門員。
      字型格式五花八門（ttc、CFF2、可變字型…），為了一個提示功能
      把匯入擋下來是本末倒置。
    """
    base = {"sampled": len(sample), "missing": "", "blank": "",
            "unusable": 0, "checked_outlines": False}
    try:
        with path.open("rb") as f:
            head4 = f.read(12)
            if len(head4) < 12:
                return base
            if head4[:4] == b"ttcf":          # TrueType Collection：略過
                return base
            t = _tables(f, head4)
            if b"cmap" not in t:
                return base

            # ── cmap：只取 Unicode 子表 ────────────────────────────────
            co, cl = t[b"cmap"]
            cmap = _read(f, co, cl)
            n = struct.unpack(">H", cmap[2:4])[0]
            subs: list[bytes] = []
            for i in range(n):
                p = 4 + i * 8
                plat, enc, off = struct.unpack(">HHI", cmap[p:p + 8])
                if plat == 0 or (plat == 3 and enc in (1, 10)):
                    subs.append(cmap[off:])
            if not subs:
                return base

            # ── loca：TrueType 才有；OTF 走 CFF，這一關驗不到 ──────────
            loca: list[int] | None = None
            if all(k in t for k in (b"head", b"maxp", b"loca", b"glyf")):
                hd = _read(f, *t[b"head"])
                mx = _read(f, *t[b"maxp"])
                idx_fmt = struct.unpack(">h", hd[50:52])[0]
                ng = struct.unpack(">H", mx[4:6])[0]
                lo_raw = _read(f, *t[b"loca"])
                if idx_fmt == 0 and len(lo_raw) >= (ng + 1) * 2:
                    loca = [struct.unpack(">H", lo_raw[i * 2:i * 2 + 2])[0] * 2
                            for i in range(ng + 1)]
                elif idx_fmt != 0 and len(lo_raw) >= (ng + 1) * 4:
                    loca = [struct.unpack(">I", lo_raw[i * 4:i * 4 + 4])[0]
                            for i in range(ng + 1)]

            missing, blank = [], []
            for ch in sample:
                gid = 0
                for s in subs:
                    gid = _glyph_in_subtable(s, ord(ch))
                    if gid:
                        break
                if not gid:
                    missing.append(ch)
                elif loca and gid + 1 < len(loca) and loca[gid] == loca[gid + 1]:
                    blank.append(ch)

            return {"sampled": len(sample),
                    "missing": "".join(missing),
                    "blank": "".join(blank),
                    "unusable": len(missing) + len(blank),
                    "checked_outlines": loca is not None}
    except Exception:
        # 讀壞了不該讓字型清單整個掛掉 —— 回報「沒問題」，交給實際渲染
        return base


# ── 快取：字型檔不常變，(路徑, mtime, 大小) 相同就沿用 ────────────────
#   `/api/fonts` 每次開頁都會被呼叫，九支字型重算一遍是白花的 IO。
_CACHE: dict[tuple[str, int, int], dict] = {}


def check_cached(path: Path) -> dict:
    try:
        st = path.stat()
        key = (str(path), int(st.st_mtime), st.st_size)
    except OSError:
        return check_cjk(path)
    if key not in _CACHE:
        _CACHE[key] = check_cjk(path)
    return _CACHE[key]
