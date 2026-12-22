"""S7｜ASS 字幕生成（規格書 §4.8、§8）。

不使用 GPU，在父行程直接執行。

★此階段必須是純函數★
相同的 `lyrics.json` ＋ 相同的樣式設定 → 產生完全相同的 `.ass`。
這是「預覽即所見」與「重壓免重跑 AI」的技術前提。
"""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from app.core.ass.builder import BuildOptions, build_ass
from app.core.ass.overlays import beat_interval_ms
from app.core.ass.wrap import WrapConfig
from app.core.models import LyricsDoc
from app.core.pipeline.s6_align import DEFAULT_MIN_GAP_MS, gaps_from_lines


# ── 拍點網格（2026-10-09）──────────────────────────────────────────────
# 存在工作區的 beats.json：S7 只在伴奏換了才重算（整首 beat_track 要幾秒），
#   樣式設定頁的即時預覽直接讀它 —— 不讀的話預覽一律用固定 1 秒一拍，
#   跟成品的倒數節奏對不上（改版前就是這樣）。
BEATS_FILE = "beats.json"


def _beat_source(work_dir: Path) -> Path | None:
    # 伴奏的節拍比人聲清楚，優先用它
    for cand in ("instrumental.flac", "source.wav"):
        p = Path(work_dir) / cand
        if p.exists():
            return p
    return None


def cached_beat_grid(work_dir: Path) -> tuple[float | None, list[int] | None]:
    """讀快取的 (BPM, 每一拍的毫秒)。沒有、或來源換過了就回 (None, None)，不重算。"""
    src = _beat_source(work_dir)
    f = Path(work_dir) / BEATS_FILE
    if src is None or not f.exists():
        return None, None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        st = src.stat()
        if data.get("source") != src.name or data.get("size") != st.st_size \
                or abs(float(data.get("mtime", 0)) - st.st_mtime) > 1:
            return None, None
        return data.get("bpm"), [int(b) for b in data.get("beats_ms") or []] or None
    except Exception:  # noqa: BLE001 — 快取壞了就當沒有
        return None, None


def detect_beat_grid(work_dir: Path) -> tuple[float | None, list[int] | None]:
    """偵測整首的拍點（有快取就用快取）。失敗回 (None, None)，呼叫端退回等距。"""
    bpm, grid = cached_beat_grid(work_dir)
    if grid:
        return bpm, grid
    src = _beat_source(work_dir)
    if src is None:
        return None, None
    try:
        import librosa  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        # 22.05k 單聲道對節拍分析夠用，比原取樣率快得多
        y, sr = librosa.load(str(src), sr=22050, mono=True)
        tempo, frames = librosa.beat.beat_track(y=y, sr=sr, units="frames")
        times = librosa.frames_to_time(frames, sr=sr)
        bpm = float(np.atleast_1d(tempo)[0])
        if not (30 <= bpm <= 240) or len(times) < 8:
            return None, None
        grid = [int(round(t * 1000)) for t in times]
        st = src.stat()
        tmp = Path(work_dir) / (BEATS_FILE + ".tmp")
        tmp.write_text(json.dumps({"source": src.name, "size": st.st_size, "mtime": st.st_mtime,
                                   "bpm": round(bpm, 2), "beats_ms": grid}), encoding="utf-8")
        tmp.replace(Path(work_dir) / BEATS_FILE)
        return bpm, grid
    except Exception:  # noqa: BLE001 — 偵測是加分項，任何失敗都不能擋住字幕
        return None, None


def _wrap_config(cfg: dict) -> WrapConfig:
    sub_cfg = cfg.get("subtitle", {}).get("wrap", {})
    return WrapConfig(
        max_cjk_chars=sub_cfg.get("max_cjk_chars", 20),
        max_latin_chars=sub_cfg.get("max_latin_chars", 40),
        max_lines=sub_cfg.get("max_lines", 2),
        min_fscx=sub_cfg.get("min_fscx", 80),
        min_fontsize_ratio=sub_cfg.get("min_fontsize_ratio", 0.70),
        no_punct_at_line_start=sub_cfg.get("no_punct_at_line_start", True),
        # ★使用者在 config.yaml 明確指定字數時就照他的★ 否則交給
        #   `wrap.fit_to_fontsize()` 依實際字級自動算（見該函式說明）。
        auto_width="max_cjk_chars" not in sub_cfg,
    )


def frame_grid(work_dir: Path) -> tuple[float, float] | None:
    """成品畫面的格率與第一格的時間：`(fps, start_ms)`。取不到回 None。

    給描邊跟著掃的 clip 掃描「一格畫面一段」用（見 builder 的 `_frame_steps`）。
    None 時字幕照舊用固定 40ms 一段 —— 功能降級，但不會出錯。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 有影片的來源不可以讀 visual.json 的 fps ★★（2026-09-24）          ║
    ║                                                                      ║
    ║ visual.json 對「有影片的來源」也會寫一個 fps（背景合成的預設 25），  ║
    ║ 但那支影片的成品是照原片的格率壓的（S8 不設 -r）——〈知否知否〉原片 ║
    ║ 是 29.97fps，visual.json 卻寫 25。拿它來切，掃描會比現在更頓。       ║
    ║ 所以：                                                                ║
    ║   · 純音訊來源 → 成品畫面就是 S2 合成的背景，用 visual.json 的 fps   ║
    ║     （與 s8_render 取的是同一個值）                                  ║
    ║   · 有影片的來源 → 探測原片（與 s8_render.probe_video 同樣排除內嵌    ║
    ║     封面那條假的視訊串流）                                            ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    from app.core.pipeline import s2_visual  # noqa: PLC0415 — 避免模組載入時的循環

    work_dir = Path(work_dir)
    visual = s2_visual.load(work_dir)
    if visual and visual.get("kind") != "video_source":
        fps = visual.get("fps") or s2_visual.opts_of(None)["fps"]
        return (float(fps), 0.0)
    source = next((p for p in work_dir.glob("source.*") if p.suffix != ".wav"), None)
    if source is None:
        return None
    return _probe_grid(str(source), source.stat().st_mtime_ns)


@lru_cache(maxsize=64)
def _probe_grid(path: str, _mtime_ns: int) -> tuple[float, float] | None:
    """探測原片第一條真正視訊串流的格率與起始時間。

    ★要快取★ 即時預覽每次調樣式都會重生 ASS，而 ffprobe 一次要幾十毫秒。
    以（路徑, 修改時間）為鍵：來源換了（重新下載）就重新探測。
    """
    from app.core.ffmpeg import first_video_stream  # noqa: PLC0415  （排除內嵌封面的判準在那裡）

    try:
        s = first_video_stream(path, "r_frame_rate,start_time", check=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if not s:
        return None                         # 純音訊（或只有內嵌封面）
    try:
        fps = float(Fraction(s.get("r_frame_rate") or "0"))
    except (ValueError, ZeroDivisionError):
        return None
    if not 5 <= fps <= 240:                 # 探到離譜的值就不要用，退回固定 40ms
        return None
    try:
        start_ms = float(s.get("start_time") or 0) * 1000
    except ValueError:
        start_ms = 0.0
    return (fps, start_ms)


def build_options_from_spec(cfg: dict, spec: Any, *, beat_ms: int | None = None,
                            frame: tuple[float, float] | None = None,
                            beat_grid: list[int] | None = None) -> BuildOptions:
    """把 `JobSpec` 的樣式欄位組成 `BuildOptions`。

    ★`run()` 與樣式設定／字幕時間軸頁的即時預覽端點共用這條路★（2026-09-08）
      兩邊都要把「同一份 spec → 同一份 BuildOptions」的規則走一遍，
      分別各寫一份的話，改一個樣式欄位就要記得改兩處——這正是這個
      專案已經吃過好幾次虧的「兩份實作各自演化」形狀。

      預覽端點不傳 `beat_ms`（跳過 BPM 偵測——那要讀音檔、跑幾百毫秒，
      即時預覽等不了，也不需要這麼精準的倒數節奏），退回 config 的
      `fallback_interval_ms`。
    """
    cd_cfg = cfg.get("countdown", {})
    return BuildOptions(
        theme=spec.theme,
        dual_line=spec.dual_line,
        countdown=spec.countdown,
        infocard=spec.infocard,
        countdown_beats=cd_cfg.get("beats", 4),
        countdown_beat_ms=(beat_ms if beat_ms is not None
                           else cd_cfg.get("fallback_interval_ms", 1000)),
        countdown_beat_grid=beat_grid,
        # ★來自 spec 而不是 config★ 這是「每首歌可以不一樣」的偏好
        #   （慢歌想多留一點反應時間），不是全域設定。
        countdown_lead_ms=spec.countdown_lead_ms,
        min_gap_ms=cd_cfg.get("min_gap_ms", 5000),
        infocard_cfg=cfg.get("infocard", {}),
        wrap=_wrap_config(cfg),
        # 樣式設定頁（§7.3 區塊 A）的單首樣式覆寫——get_theme() 早就支援合併，
        # 只是這條線路之前沒接上（spec 上根本沒有這個欄位）
        theme_overrides=spec.theme_overrides,
        karaoke_tag=spec.karaoke_tag,
        fade_in_ms=spec.fade_in_ms,
        fade_out_ms=spec.fade_out_ms,
        # 字縫接起來的門檻（2026-09-23）。每首歌自己的設定，見 JobSpec 的說明
        word_bridge_ms=spec.word_bridge_ms,
        # 成品畫面的格率（2026-09-24）。由呼叫端用 frame_grid(work_dir) 取得
        frame_rate=frame[0] if frame else None,
        frame_start_ms=frame[1] if frame else 0.0,
    )


def run(work_dir: Path, cfg: dict, spec: Any,
        report: Callable[[float, str], None] | None = None) -> dict[str, Any]:
    """執行 S7，產出 `subtitle.ass`。"""
    work_dir = Path(work_dir)
    say = report or (lambda p, m: None)

    lyrics_path = work_dir / "lyrics.json"
    if not lyrics_path.exists():
        raise FileNotFoundError(f"找不到 {lyrics_path}（S5/S6 是否已完成？）")
    doc = LyricsDoc.model_validate_json(lyrics_path.read_text(encoding="utf-8"))

    if not doc.has_word_timing:
        raise ValueError("lyrics.json 沒有逐字時間軸 —— S6 對齊是否已完成？")

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 間奏用之前一律重算，不可以信任 lyrics.json 裡存的那份 ★★         ║
    # ║                                    （2026-09-18 使用者回報）         ║
    # ║                                                                      ║
    # ║ `gaps` 是 **`lines` 的衍生資料**，而 `lines` 在字幕時間軸頁會被改。   ║
    # ║ 使用者把〈可惜沒如果〉的第一句從 02:27 拖回 03:38 之後，工作區裡     ║
    # ║ 就是「lines 新、gaps 舊」的狀態 —— 倒數提示燈是貼著 `gap.end_ms`     ║
    # ║ 排的（見 plan_countdowns），於是提示燈出現在歌曲早就開唱的地方。     ║
    # ║                                                                      ║
    # ║ ★三條路都要重算，少一條就會不一致★ 這裡（產生成品）、               ║
    # ║   `/api/jobs/{id}/preview-ass`（即時預覽）、`put_lyrics`（存檔）。    ║
    # ║   第一次只補了存檔那條，結果預覽與成品照樣是舊的。                    ║
    # ║                                                                      ║
    # ║ 重算很便宜（純粹掃一遍 lines），而且**冪等** —— 已經是對的就算不動。 ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    doc.gaps = gaps_from_lines(
        doc.lines, doc.duration_ms,
        cfg.get("countdown", {}).get("min_gap_ms", DEFAULT_MIN_GAP_MS))

    cd_cfg = cfg.get("countdown", {})
    beat_ms = cd_cfg.get("fallback_interval_ms", 1000)
    bpm = None
    grid: list[int] | None = None
    if cd_cfg.get("detect_bpm", True) and spec.countdown != "off":
        say(10, "偵測拍點")
        # ★整首的每一拍，不只是平均速度★（2026-10-09）倒數燈要落在真正的拍點上，
        #   見 overlays.snap_to_beats。有快取（beats.json）就不重算
        bpm, grid = detect_beat_grid(work_dir)
        beat_ms = beat_interval_ms(bpm, beat_ms)

    opt = build_options_from_spec(cfg, spec, beat_ms=beat_ms, frame=frame_grid(work_dir),
                                  beat_grid=grid)

    say(50, f"產生 ASS（主題 {spec.theme}）")
    content = build_ass(doc, opt)

    out = work_dir / "subtitle.ass"
    tmp = out.with_suffix(".ass.tmp")
    # ★ASS 必須是 UTF-8★ libass 預設以 UTF-8 讀取，
    # 用系統編碼（cp950）寫出來的中文字幕會變成亂碼
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(out)

    lines = content.splitlines()
    dialogues = [l for l in lines if l.startswith("Dialogue:")]
    say(100, f"{len(dialogues)} 個事件")
    return {
        "path": str(out),
        "size_kb": round(out.stat().st_size / 1024, 1),
        "dialogue_count": len(dialogues),
        "lyric_events": sum(1 for d in dialogues if ",KTV_" in d),
        "countdown_events": sum(1 for d in dialogues if ",Countdown," in d),
        "infocard_events": sum(1 for d in dialogues if ",InfoCard," in d),
        "bpm": round(bpm, 1) if bpm else None,
        "beat_ms": beat_ms,
        "beat_grid": bool(grid),
        "theme": spec.theme,
    }
