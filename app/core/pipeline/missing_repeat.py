# -*- coding: utf-8 -*-
"""歌詞「少寫了一段重複」的偵測（S6 後處理之後呼叫，規格書 §6.4.13）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要有這一支 ★★（2026-09-30 使用者要求評估後實作）                   ║
║                                                                              ║
║ 網路歌詞常把重複的副歌省略不寫。文字裡少了一段、演唱卻有，對齊器只好把      ║
║ 附近幾行拉去別的地方。實測（`scripts/measure_repeat_mismatch.py`，8 首有    ║
║ 人工標注的歌故意少寫一段）：5／8 首有 1–6 行錯 **11–65 秒** —— 而 S6 原本   ║
║ 的四種偵測（擠壓、孤立、太長、倒退）**一次都沒發出警告**。                   ║
║                                                                              ║
║ ★訊號：一段有人在唱、卻沒有被任何一行蓋到的洞★ 但光看長度會誤報 —— 有些   ║
║   歌本來就有不帶歌詞的哼唱、和聲，或人聲分離的殘留（實測正常歌曲裡也有      ║
║   12.4、13.1 秒的洞）。                                                       ║
║                                                                              ║
║ ★判準：把歌詞裡每一段連續 2–6 行拿去對那個洞，看對不對得上★                ║
║   真的少寫了副歌，副歌的文字對上去會很有把握；哼唱、殘留則對不上：            ║
║     少寫造成的洞 10 個：最好候選信心 0.43–0.80（9 個 ≥ 0.54）                ║
║     本來就沒歌詞的洞 4 個：0.34–0.43                                         ║
║   門檻 0.50：出錯的 5 首全部抓到、4 個正常的洞沒有誤報。                     ║
║   ★不只試「重複過的」段落★ 網路歌詞把副歌省略到只剩一次時，它在文字裡      ║
║   就不重複了。                                                               ║
║                                                                              ║
║ ★只警告、不自動補歌詞★ 對得上的通常只是 2 行的片段，實際少掉的是整段；     ║
║   自動補要猜「補哪幾行、補幾次、補在哪」，猜錯會在畫面上多出沒唱的歌詞。      ║
╚══════════════════════════════════════════════════════════════════════════════╝

★只有真的出現洞才載入模型★ 大部分的歌沒有這種洞（使用者 9 首裡 2 首有，而且都
  判定為正常的哼唱），不會多花任何時間。
★模型用完立刻釋放，也不與對齊器的模型並存★ 實測兩份 ctc 模型同時載在一個行程裡，
  台語歌在 S6 裡 Segmentation fault；S6 的對齊器在呼叫這裡之前已經釋放了自己的模型。
★偵測失敗不可以讓 S6 失敗★ 呼叫端包 try —— 這只是建議。
"""
from __future__ import annotations

import statistics
from pathlib import Path
from typing import Any, Callable

from app.core.models import Line

HOLE_MIN_MS = 8000       # 只看至少這麼長的洞（短的多半是換氣、句間停頓）
PROBE_MIN_CONF = 0.50    # 最好的候選信心度達到這個才警告（見檔頭的實測）
BLOCK_SIZES = range(2, 7)
MAX_HOLES = 5            # 一首最多試這麼多個洞（長的優先），控制最壞情況的耗時


def uncovered(segments: list[tuple[int, int]], lines: list[Line]) -> list[tuple[int, int]]:
    """有人聲、卻沒有被任何一行的時間蓋到的區段（長的在前）。"""
    spans = sorted((l.start_ms, l.end_ms) for l in lines if l.end_ms > l.start_ms)
    out = []
    for s, e in segments:
        cur = s
        for a, b in spans:
            if b <= cur or a >= e:
                continue
            if a > cur:
                out.append((cur, a))
            cur = max(cur, b)
            if cur >= e:
                break
        if cur < e:
            out.append((cur, e))
    return sorted(out, key=lambda x: x[0] - x[1])


def mid_holes(segments: list[tuple[int, int]], lines: list[Line],
              min_ms: int = HOLE_MIN_MS) -> list[tuple[int, int]]:
    """歌曲**中段**（第一行開始到最後一行結束之間）、夠長的洞，長的在前。

    ★前奏、尾奏的洞不看★ 那裡本來就常有不帶歌詞的哼唱或分離殘留，而且
      少寫的段落兩側一定還有歌詞 —— 洞只會出現在中段。
    """
    timed = [l for l in lines if l.end_ms > l.start_ms]
    if not timed:
        return []
    first, last = min(l.start_ms for l in timed), max(l.end_ms for l in timed)
    return [h for h in uncovered(segments, timed)
            if h[1] - h[0] >= min_ms and h[0] >= first and h[1] <= last][:MAX_HOLES]


def candidate_blocks(texts: list[str]) -> list[tuple[int, int, tuple[str, ...]]]:
    """歌詞裡每一段連續 2–6 行（相同文字的只留第一次），(起始行, 行數, 文字)。"""
    out, seen = [], set()
    for k in BLOCK_SIZES:
        for s in range(0, len(texts) - k + 1):
            block = tuple(texts[s:s + k])
            if block not in seen:
                seen.add(block)
                out.append((s, k, block))
    return out


def probe(vocals: Path, holes: list[tuple[int, int]], texts: list[str],
          language: str) -> list[dict[str, Any]]:
    """每個洞：把每一段候選歌詞拿去對，回傳最好的那一個（每個洞一筆）。

    ★一個洞只做一次模型前向★ 貴的是 emissions，換候選只重跑 Viterbi ——
      解碼方式照抄 `ctc_aligner._run_aligner`（台語一樣同時試台羅、取分數高的）。
    """
    if not holes:
        return []
    import gc  # noqa: PLC0415

    import torch  # noqa: PLC0415
    from ctc_forced_aligner import (  # noqa: PLC0415
        generate_emissions, get_alignments, get_spans, postprocess_results,
        preprocess_text)

    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415
    from app.core.pipeline.s6_align import tokenize  # noqa: PLC0415
    from app.core.providers.local import ctc_aligner as C  # noqa: PLC0415

    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model, tok = C._load_model(dev, torch.float16 if dev == "cuda" else torch.float32)
    iso = C._iso3(language)
    wave = load_audio_16k_mono(vocals).to(device=model.device, dtype=model.dtype)
    blocks = candidate_blocks(texts)
    out: list[dict[str, Any]] = []
    try:
        for a, b in holes:
            emissions, stride = generate_emissions(model, wave[..., a * 16:b * 16], batch_size=1)

            def decode(text: str, romanize: bool) -> list[dict]:
                ts, tx = preprocess_text(text, romanize=romanize, language=iso)
                # ★幀數不夠就不送★ CTC 塞不下會在原生層崩潰（0xC0000374），Python 攔不到。
                #   ★用實際的格數與字母數★（2026-10-02）原本用「詞數」估，但送進去的是
                #   字母數（中文一個字 3–5 個、夾英文更多）—— 在國語基準上評估 navi0105 時，
                #   S6 就在這裡整個行程消失（規格書 §6.4.16）
                seg, sc, blank = C.safe_get_alignments(emissions, ts, tok, get_alignments)
                return postprocess_results(tx, get_spans(ts, seg, blank), stride, sc)

            best: dict[str, Any] | None = None
            for s, k, block in blocks:
                try:
                    res = decode(" ".join(x for l in block for x in tokenize(l)), True)
                    alt = [C._tailo_text(l, iso) for l in block]
                    if all(alt):
                        try:
                            r2 = decode(" ".join(alt), False)
                            if len(r2) == len(res) and C._mean_score(r2) > C._mean_score(res):
                                res = r2
                        except Exception:  # noqa: BLE001 — 台羅那一路失敗就當它不存在
                            pass
                except Exception:  # noqa: BLE001 — 塞不下或斷詞失敗就跳過這個候選
                    continue
                if not res:
                    continue
                conf = statistics.fmean(C._score_to_confidence(r.get("score")) for r in res)
                if best is None or conf > best["conf"]:
                    best = {"start_ms": a, "end_ms": b, "conf": round(conf, 3),
                            "cover": round((res[-1]["end"] - res[0]["start"]) * 1000 / (b - a), 2),
                            "line": s, "k": k, "text": list(block)}
            if best:
                out.append(best)
    finally:
        del model, tok, wave
        gc.collect()
        if dev == "cuda":
            torch.cuda.empty_cache()
    return out


def find(vocals: Path, segments: list[tuple[int, int]], lines: list[Line], language: str,
         report: Callable[[float, str], None] | None = None) -> dict[str, Any]:
    """回傳 {"probed": 每個試過的洞的最好候選, "suspects": 信心度達門檻、要警告的}。"""
    holes = mid_holes(segments, lines)
    if not holes:
        return {"probed": [], "suspects": []}
    if report:
        report(95, f"檢查 {len(holes)} 段有人聲卻沒字幕的地方，是不是少寫了重複的歌詞")
    probed = probe(vocals, holes, [l.text for l in lines], language)
    return {"probed": probed,
            "suspects": [p for p in probed if p["conf"] >= PROBE_MIN_CONF]}
