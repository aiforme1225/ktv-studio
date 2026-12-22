"""字型度量（規格書 §8.2.1）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ ASS 的 Fontsize 不是「一個全形字多寬」，是「字元格多高」 ★★           ║
║                                                                          ║
║ 這個語意沿用 VSFilter —— Windows `CreateFont()` 的 height 參數指的是      ║
║ `tmHeight`，也就是 **OS/2 表的 usWinAscent ＋ usWinDescent**，不是 em 寬。║
║ libass 為了相容也照做。於是：                                             ║
║                                                                          ║
║   一個全形字的實際寬度 = Fontsize × unitsPerEm ÷ (usWinAscent+usWinDescent)║
║                                                                          ║
║ 思源黑體是 **0.6906**（字級 110 → 76px）、jf 粉圓 **0.8722**（→ 95.9px）、║
║ 芫荽 **0.7468**（→ 82.2px）—— **每個字型都不同**，不能寫死一個係數。      ║
║                                                                          ║
║ 2026-09-17 使用者回報「只有經典 KTV 對不上人聲」，真因就在這裡：clip 掃  ║
║ 描依「字寬＝字級」算座標，比實際寬了 45%，一路衝過整行右緣 —— 每唱到一個║
║ 字整行就一次全變色，看起來像字幕遠遠跑在歌聲前面。順帶也讓靠右對齊的行  ║
║ 因為行寬算太大而整條往左縮（使用者說的「字幕有點偏左」）。               ║
╚══════════════════════════════════════════════════════════════════════════╝

只有需要**自己算字座標**的地方（`\\clip` 掃描）才用得到這裡；一般的 `\\kf`
路徑是 libass 自己排版，不必知道這個比例。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

# 找不到字型檔時的比例。★寧可回 None 也不要猜★ —— 呼叫端會改走
# `\kf` 單層（描邊不跟著掃，功能降級但不會錯得離譜），見 builder._events。
UNKNOWN: float | None = None


@dataclass
class FontInfo:
    """一個字型檔裡我們需要的兩件事：它叫什麼、一個全形字多寬。"""
    families: list[str] = field(default_factory=list)   # 小寫，含 nameID 1 與 16
    em_ratio: float | None = None


def _read_tables(f, head: bytes) -> dict[bytes, tuple[int, int]]:
    """sfnt 的 table directory：{tag: (offset, length)}。"""
    (num_tables,) = struct.unpack(">H", head[4:6])
    if not 0 < num_tables < 512:          # woff2 等非 sfnt 格式會落在這裡
        return {}
    directory = f.read(num_tables * 16)
    out: dict[bytes, tuple[int, int]] = {}
    for i in range(num_tables):
        tag, _cs, off, ln = struct.unpack(">4sIII", directory[i * 16:i * 16 + 16])
        out[tag] = (off, ln)
    return out


def _families_from_name(tbl: bytes) -> list[str]:
    """從 name 表取字族名（小寫）。

    ★nameID 1（Family）要排在 16（Typographic Family）前面★（2026-09-09）
      `NotoSansTC-Black.otf` 兩者不同：1 是 `Noto Sans CJK TC Black`、
      16 是 `Noto Sans CJK TC`。ASS 的 Fontname 指定到「特粗」這個字重靠的
      就是 nameID 1；name table 的實體順序不保證，所以自己按 nameID 分組。
    """
    try:
        _fmt, count, str_off = struct.unpack(">HHH", tbl[:6])
    except struct.error:
        return []
    by_nid: dict[int, list[str]] = {1: [], 16: []}
    for i in range(count):
        rec = tbl[6 + i * 12:18 + i * 12]
        if len(rec) < 12:
            break
        pid, _eid, _lid, nid, ln, off = struct.unpack(">HHHHHH", rec)
        if nid not in (1, 16):
            continue
        raw = tbl[str_off + off:str_off + off + ln]
        try:
            name = raw.decode("utf-16-be" if pid == 3 else "latin-1").strip()
        except UnicodeDecodeError:
            continue
        if name and name.lower() not in by_nid[nid]:
            by_nid[nid].append(name.lower())
    return [*by_nid[1], *by_nid[16]]


def read_font_info(path: Path) -> FontInfo:
    """讀一支字型檔的字族名與全形字寬比例。解析不了就回空的 FontInfo。

    只讀 header ＋ table directory ＋ name／head／hhea 三張表，
    不會把 16 MB 的檔案整個載進來。
    """
    try:
        with path.open("rb") as f:
            head = f.read(12)
            if len(head) < 12:
                return FontInfo()
            if head[:4] == b"ttcf":              # TTC 字型集合：改指向第一個字型
                f.seek(12)
                (first,) = struct.unpack(">I", f.read(4))
                f.seek(first)
                head = f.read(12)
            tables = _read_tables(f, head)
            if not tables:
                return FontInfo()

            families: list[str] = []
            if b"name" in tables:
                off, ln = tables[b"name"]
                f.seek(off)
                families = _families_from_name(f.read(ln))

            ratio = None
            if b"head" in tables:
                f.seek(tables[b"head"][0] + 18)
                (upem,) = struct.unpack(">H", f.read(2))
                span = 0
                # ╔══════════════════════════════════════════════════════════╗
                # ║ ★★ 要讀 OS/2 的 usWinAscent／usWinDescent，不是 hhea ★★  ║
                # ║ （2026-09-17，使用者指著畫面說「上面快一個字」才抓到）    ║
                # ║                                                          ║
                # ║ VSFilter 走 Windows 的 `CreateFont()`，那個 height 是     ║
                # ║ `tmHeight` ＝ **usWinAscent ＋ usWinDescent**；libass 為  ║
                # ║ 了相容也照這個算。兩張表在思源系列剛好一樣（都 0.6906）， ║
                # ║ 所以拿思源測完全正確 —— 但 jf 粉圓差很多：                ║
                # ║   hhea 1.0000（字級 110 → 110px）                        ║
                # ║   OS/2 0.8722（字級 110 → **95.9px**）★這才是真的★       ║
                # ║ 用錯的話每個字寬多算 14px，一行十個字就飄掉一個字的距離。 ║
                # ╚══════════════════════════════════════════════════════════╝
                if b"OS/2" in tables:
                    f.seek(tables[b"OS/2"][0] + 74)
                    win_asc, win_desc = struct.unpack(">HH", f.read(4))
                    span = win_asc + win_desc
                if span <= 0 and b"hhea" in tables:   # 沒有 OS/2 表才退而求其次
                    f.seek(tables[b"hhea"][0] + 4)
                    asc, desc = struct.unpack(">hh", f.read(4))
                    span = asc - desc
                if upem > 0 and span > 0:
                    ratio = upem / span
            return FontInfo(families, ratio)
    except (OSError, struct.error, IndexError):
        return FontInfo()


_cache: tuple[float, dict[str, float], dict[str, Path]] | None = None


def _scan() -> tuple[dict[str, float], dict[str, Path]]:
    """{字族名（小寫）: 全形字寬比例} 與 {字族名: 字型檔}。依字型目錄的 mtime 快取。"""
    global _cache
    from app.core import config  # noqa: PLC0415 — 避免模組載入期的循環相依

    root = Path(config.path_of("fonts_dir"))
    if not root.is_dir():
        return {}, {}
    stamp = root.stat().st_mtime
    if _cache and _cache[0] == stamp:
        return _cache[1], _cache[2]

    out: dict[str, float] = {}
    paths: dict[str, Path] = {}
    for p in sorted(root.iterdir()):
        if p.suffix.lower() not in (".otf", ".ttf", ".ttc", ".otc"):
            continue
        info = read_font_info(p)
        if info.em_ratio is None:
            continue
        for fam in info.families:
            out.setdefault(fam, info.em_ratio)
            paths.setdefault(fam, p)
    _cache = (stamp, out, paths)
    return out, paths


def _table() -> dict[str, float]:
    return _scan()[0]


# ── 每個字元的實際寬度（2026-09-30）────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 半形字（空白、標點、英文）的寬度要讀字型，不能一律當半個全形字 ★★   ║
# ║                                                                          ║
# ║ 使用者用 PotPlayer 播成品指出「52 秒還沒唱『雖』，『雖』已經部分變色」。  ║
# ║ 用 libass 把那一幀畫出來量：「的話 雖然」中間那個空白，clip 掃描當成     ║
# ║ 0.5 個全形字（jf 粉圓 110 級 → 48px），字型裡實際只有 **28px**。於是掃過  ║
# ║ 空白之後的每一個字，掃光都**超前 20px**（約一個字的五分之一）—— 每一行、 ║
# ║ 每一個空白都累積一次，這就是「很多地方都還沒唱就變色」。對齊的時間是對  ║
# ║ 的（「雖」53.08 秒，正是人聲出聲的那一刻），錯在畫面座標。              ║
# ║                                                                          ║
# ║ 讀的是 hmtx（advance width）；cmap 查字的做法與 fontcheck 共用同一支，   ║
# ║ 不另寫一份解析器。字型裡沒有這個字（libass 會改用別的字型畫）就回 None， ║
# ║ 呼叫端退回舊的估法 —— 與 em_ratio「找不到就誠實回 None」同一個原則。     ║
# ╚══════════════════════════════════════════════════════════════════════════╝
@dataclass
class _Advances:
    upem: int
    n_hmetrics: int
    hmtx: bytes
    cmaps: list[bytes]
    memo: dict[str, float | None] = field(default_factory=dict)

    def em(self, ch: str) -> float | None:
        if ch in self.memo:
            return self.memo[ch]
        from app.core.fontcheck import _glyph_in_subtable  # noqa: PLC0415

        gid = next((g for sub in self.cmaps if (g := _glyph_in_subtable(sub, ord(ch)))), 0)
        val = None
        if gid and self.n_hmetrics:
            # 超過 numberOfHMetrics 的字形共用最後一個 advance（sfnt 規格）
            i = min(gid, self.n_hmetrics - 1)
            if (i + 1) * 4 <= len(self.hmtx):
                (adv,) = struct.unpack(">H", self.hmtx[i * 4:i * 4 + 2])
                val = adv / self.upem
        self.memo[ch] = val
        return val


_adv_cache: dict[Path, _Advances | None] = {}


def _load_advances(path: Path) -> _Advances | None:
    """讀 head／hhea／hmtx／cmap（Unicode 子表）。解析不了回 None。"""
    try:
        with path.open("rb") as f:
            head = f.read(12)
            if head[:4] == b"ttcf":
                f.seek(12)
                (first,) = struct.unpack(">I", f.read(4))
                f.seek(first)
                head = f.read(12)
            t = _read_tables(f, head)
            if not all(k in t for k in (b"head", b"hhea", b"hmtx", b"cmap")):
                return None
            f.seek(t[b"head"][0] + 18)
            (upem,) = struct.unpack(">H", f.read(2))
            f.seek(t[b"hhea"][0] + 34)
            (n_hm,) = struct.unpack(">H", f.read(2))
            f.seek(t[b"hmtx"][0])
            hmtx = f.read(t[b"hmtx"][1])
            f.seek(t[b"cmap"][0])
            cmap = f.read(t[b"cmap"][1])
        n = struct.unpack(">H", cmap[2:4])[0]
        subs = []
        for i in range(n):
            plat, enc, off = struct.unpack(">HHI", cmap[4 + i * 8:12 + i * 8])
            if (plat, enc) in ((3, 10), (0, 4), (0, 6), (3, 1), (0, 3)):
                subs.append(cmap[off:])
        # 完整 Unicode 的子表（format 12）放前面，BMP 的放後面
        subs.sort(key=lambda s: 0 if s[:2] == b"\x00\x0c" else 1)
        return _Advances(upem, n_hm, hmtx, subs) if upem and subs else None
    except (OSError, struct.error, IndexError):
        return None


def advance_em(font_family: str, ch: str) -> float | None:
    """這個字元在這個字族裡的前進寬度，以 em（unitsPerEm）為單位。

    乘上 `Fontsize × em_ratio` 就是像素。找不到字型或字型裡沒有這個字時
    回 `None`（呼叫端退回舊的估法）。
    """
    if not font_family or not ch:
        return None
    path = _scan()[1].get(font_family.strip().lower())
    if path is None:
        return None
    if path not in _adv_cache:
        _adv_cache[path] = _load_advances(path)
    adv = _adv_cache[path]
    return adv.em(ch) if adv else None


def em_ratio(font_family: str) -> float | None:
    """這個字族的「Fontsize → 全形字寬」比例；找不到字型檔時回 `None`。

    ★找不到就誠實回 None★ 字型不在 `字型/` 裡時，libass 會 fallback 到系統
      字型，而那支的 metrics 我們無從得知 —— 猜一個係數只會讓掃描位置錯得
      很隱晦。呼叫端改走 `\\kf` 單層，描邊不跟著掃，但位置一定是對的。
    """
    if not font_family:
        return UNKNOWN
    return _table().get(font_family.strip().lower(), UNKNOWN)
