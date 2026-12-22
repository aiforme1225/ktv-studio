"""手動提供的歌詞（規格書 §4.6 B）。

支援貼上純文字，或匯入 `.lrc` / `.srt` / `.txt`。
"""

from __future__ import annotations

import re
from pathlib import Path

from app.core.lyrics.base import (_NON_WORD, _TITLE_DASH, LyricsProvider, is_non_lyric_line,
                                   normalize_cjk, parse_lrc, parse_plain)
from app.core.models import DEFAULT_SINGERS, Line, LyricsDoc, LyricsSource

# ★同名歌詞檔的副檔名優先序★（批次配對用）
#
# .lrc 排第一不是因為常見，是因為**它有行級時間戳**——§6.4 說那是 S6 逐字
# 對齊品質的最大槓桿。同一首歌實測：有行級錨點時 S6 走「行級錨定」，
# 模型只需在 3–6 秒的窗口裡找 8 個字；純文字只能「整首對齊」，要在 5 分鐘
# 裡找 300 個字，中間對錯一個就連鎖歪掉。
# .srt 同樣有時間軸，.txt 完全沒有。
SIDECAR_EXT = (".lrc", ".srt", ".txt")


def read_lyrics_text(p: Path) -> str:
    """讀歌詞檔，自己試出文字編碼。

    ★歌詞檔的編碼很雜★ UTF-8 帶不帶 BOM、Big5（cp950）、GBK 都遇得到 ——
    使用者手邊的 .txt 常常是從網頁複製再用記事本存的，編碼由不得我們挑。

    ★抽成共用函式，不要在 Web 端另寫一份★（2026-09-18）
      製作頁的「選歌詞檔之後把內容帶進貼上框」也要讀同一批檔案，
      各寫一份的話，遲早出現「CLI 讀得開、網頁讀不開」這種分岔。
    """
    if not p.exists():
        raise FileNotFoundError(f"找不到歌詞檔：{p}")
    for enc in ("utf-8-sig", "utf-8", "cp950", "gbk"):
        try:
            return p.read_text(encoding=enc)
        except (UnicodeDecodeError, LookupError):
            continue
    raise ValueError(f"無法判斷「{p.name}」的文字編碼（試過 UTF-8／Big5／GBK）")


def find_sidecar(media: Path) -> Path | None:
    """找與媒體檔**同名同資料夾**的歌詞檔。找不到回 None。

    這是批次模式配歌詞的方式：`某首歌.mp4` 配 `某首歌.lrc`。
    `--lyrics-file` 只能指定一個檔，整批共用同一份歌詞是錯的。

    比對不分大小寫，且同時接受 `歌.mp4` → `歌.lrc` 與 `歌.mp4.lrc`
    兩種命名（後者是某些下載工具的習慣）。
    """
    media = Path(media)
    folder, stem = media.parent, media.stem
    if not folder.exists():
        return None
    candidates = {p.name.lower(): p for p in folder.iterdir() if p.is_file()}
    for ext in SIDECAR_EXT:
        for name in (f"{stem}{ext}", f"{media.name}{ext}"):
            hit = candidates.get(name.lower())
            if hit:
                return hit
    return None


# SRT：`00:00:12,880 --> 00:00:19,150`
_SRT_TIME = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")


def _srt_ms(h: str, m: str, s: str, ms: str) -> int:
    return int(h) * 3_600_000 + int(m) * 60_000 + int(s) * 1_000 + int(ms.ljust(3, "0"))


def parse_srt(text: str) -> list[Line]:
    """解析 SRT，時間軸作為行級錨點。"""
    lines: list[Line] = []
    blocks = re.split(r"\n\s*\n", text.strip())
    for block in blocks:
        rows = [r for r in block.splitlines() if r.strip()]
        if len(rows) < 2:
            continue
        m = next((_SRT_TIME.search(r) for r in rows if _SRT_TIME.search(r)), None)
        if not m:
            continue
        # 序號行與時間行之後的都是內容；多行內容併成一句
        body = " ".join(r.strip() for r in rows
                        if not _SRT_TIME.search(r) and not r.strip().isdigit())
        if not body:
            continue
        lines.append(Line(
            index=len(lines), text=body,
            start_ms=_srt_ms(*m.group(1, 2, 3, 4)),
            end_ms=_srt_ms(*m.group(5, 6, 7, 8)),
        ))
    return lines


class ManualProvider(LyricsProvider):
    id = "manual"
    display_name = "手動提供（貼上或匯入 .lrc/.srt/.txt）"
    requires_network = False

    def __init__(self, *, opencc_mode: str = "s2tw"):
        self.opencc_mode = opencc_mode

    def fetch(self, *, title: str = "", artist: str = "", album: str = "",
              duration_ms: int = 0, source_path: str | None = None,
              raw_text: str | None = None, **kwargs) -> LyricsDoc | None:
        if raw_text is None and source_path is None:
            return None

        if raw_text is not None:
            text, suffix = raw_text, ".txt"
        else:
            p = Path(source_path)
            text = read_lyrics_text(p)      # 編碼偵測見該函式
            suffix = p.suffix.lower()

        has_line = has_word = False
        if suffix == ".srt":
            lines = parse_srt(text)
            has_line = bool(lines)
            matched_by = "srt"
        elif suffix == ".lrc" or "[" in text[:200]:
            lines, has_line, has_word = parse_lrc(text)
            matched_by = "lrc"
        else:
            lines = parse_plain(text)
            matched_by = "plain"

        # ★手動歌詞也要濾掉「不是歌詞的行」★（2026-10-17）製作名單（作詞：…）、段落標題
        #   （【副歌】、[Chorus]、～間奏～）、整行只有符號（♪～～♪）。線上來源原本就有濾製作名單
        #   （strip_credit_lines），手動貼上的一行都沒濾，會變成字幕還被拿去對齊。
        #   ★只濾有文字的行★ 空的那幾行（LRC 的空白時間戳、段落之間的空行）照舊交給下游。
        #   ★整行只有符號的（♪～～♪、…）也留給 S5★ S5 的 drop_blank_lines 用 S6 同一把尺清掉，
        #   還會記下「拿掉幾行」；在這裡先吃掉的話，那個數字就少算了。
        lines = [ln for ln in lines
                 if not (is_non_lyric_line(ln.text) and _NON_WORD.sub("", ln.text))]
        # 第一行是「歌名 - 歌手」標題（從網頁整頁複製時常帶進來）：★要含這首的歌名才拿掉★ ——
        #   比線上來源保守，免得剛好有「 - 」的第一句歌詞被誤刪
        first = next((ln for ln in lines if ln.text.strip()), None)
        if (first is not None and title.strip() and title.strip() in first.text
                and _TITLE_DASH.match(first.text.strip())):
            lines = [ln for ln in lines if ln is not first]
        if not lines:
            return None
        # 拿掉行之後重新編號：這裡是行的源頭（還沒有任何東西用 line.index 指向它們）
        for i, ln in enumerate(lines):
            ln.index = i

        applied = self.opencc_mode != "off"
        if applied:
            for l in lines:
                l.text = normalize_cjk(l.text, self.opencc_mode)

        if has_line and lines[-1].end_ms == 0:
            lines[-1].end_ms = duration_ms or (lines[-1].start_ms + 5000)

        doc = LyricsDoc(
            source=LyricsSource(
                type=self.id, matched_by=matched_by, opencc_applied=applied,
                had_line_anchors=has_line, had_word_anchors=has_word),
            duration_ms=duration_ms,
            singers=list(DEFAULT_SINGERS),
            lines=lines,
        )
        doc.song.title, doc.song.artist, doc.song.album = title, artist, album
        return doc
