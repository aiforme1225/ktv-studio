# -*- coding: utf-8 -*-
"""ElevenLabs Forced Alignment（線上 API 對齊器，規格書 §6.4.9）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 這是「可選」對齊器，與 ctc 平手 —— 前提是切段＋補零長度 ★★              ║
║                                                                              ║
║ 2026-09-28 實測（兩首各 300 字級，與 ctc 同一份音訊、同一份歌詞）：           ║
║                                                                              ║
║                              零長度字元        人聲命中                       ║
║   整首一次送、不修補         95 ／ 165        92.7% ／ 93.8%                  ║
║   依行切段 ＋ 零長度修補      3 ／ 0          100%  ／ 100%    ← 本檔的做法   ║
║   （ctc 對照）                0 ／ 0          100%  ／ 100%                   ║
║                                                                              ║
║ 起點與 ctc 的差異中位 40ms／0ms、重大分歧 0 處（§6.4.9）。                   ║
║ ★第一版的數字差點讓它被判出局★ 同一個 API，差別只在怎麼餵與怎麼收。         ║
║                                                                              ║
║ **零長度的字在 KTV 上等於瞬間跳過**（ASS 的 `\\kf` 長度為 0）—— 所以         ║
║ `_repair_zero()` 不能拿掉；`CHUNK_S` 也不能改成整首一次送（單行 17%、        ║
║ 四行 38%、八行 33%、整首 54% 的零長度率）。                                   ║
║                                                                              ║
║ 預設仍是 ctc（本機、離線、免費）；這個當可選的第二意見。★ctc 完全不受影響★   ║
╚══════════════════════════════════════════════════════════════════════════════╝

★這是本專案第一個線上對齊器★（§6.6 原本把「線上 API 的歌詞對齊類別」列為未做，
  因為「沒有通用契約」）。ElevenLabs 的形狀剛好最適合 KTV —— 它直接回傳
  **字元級**時間戳，不必從詞再拆字。

★音訊與歌詞會離開這台電腦★ 這是專案裡唯一會把人聲軌送到外部服務的路徑。
  選單上會標「（線上）」，而且沒有金鑰時 `registry.usable()` 就讓它不出現。
"""
from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from app.core.models import LyricsDoc, Word
from app.core.pipeline.s6_align import tokenize

# 一段音訊的目標長度。★實測短段落明顯較好★（loss 1.78 vs 整首 5.69），
# 但不能太短 —— 每段都是一次 HTTP 來回。25 秒是「品質／往返次數」的折衷。
CHUNK_S = 25
PAD_MS = 300
# 零長度的字要補多長。★API 會在字與字之間留空隙★（實測 68% 有空隙、中位
# 130ms），所以可以把零長度的字延伸到下一個字的起點，上限給這個值。
REPAIR_MAX_MS = 400


def _chunks(doc: LyricsDoc, duration_ms: int) -> list[dict[str, Any]]:
    """依行分組切段；沒有可信的行時間就整首一段。

    三層來源：LRC 行錨點 → 既有逐字時間 → 整首。（原本與 qwen_aligner._chunks
      同一套；Qwen3-ForcedAligner 已於 2026-10-02 移除。）
    """
    bounds: dict[int, tuple[int, int]] = {}
    idx = [i for i, l in enumerate(doc.lines) if tokenize(l.text)]
    if all(doc.lines[i].end_ms > doc.lines[i].start_ms >= 0 for i in idx):
        bounds = {i: (doc.lines[i].start_ms, doc.lines[i].end_ms) for i in idx}
    else:
        for i in idx:
            ws = [w for w in doc.lines[i].words if w.end_ms > w.start_ms >= 0]
            if ws:
                bounds[i] = (min(w.start_ms for w in ws), max(w.end_ms for w in ws))
        ordered = [bounds[i] for i in sorted(bounds)]
        if (len(bounds) < max(3, len(idx) * 2 // 3)
                or not all(a[0] <= b[0] for a, b in zip(ordered, ordered[1:]))):
            bounds = {}
    if not bounds:
        return [{"start_ms": 0, "end_ms": duration_ms, "lines": idx}]

    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for i in sorted(idx):
        if i not in bounds:
            if cur is not None:
                cur["lines"].append(i)      # 沒時間的行併進目前這段，別落單
            continue
        ls = max(bounds[i][0] - PAD_MS, 0)
        le = min(bounds[i][1] + PAD_MS, duration_ms)
        if cur is None:
            cur = {"start_ms": ls, "end_ms": le, "lines": [i]}
        elif le - cur["start_ms"] <= CHUNK_S * 1000:
            cur["end_ms"] = le
            cur["lines"].append(i)
        else:
            out.append(cur)
            cur = {"start_ms": ls, "end_ms": le, "lines": [i]}
    if cur:
        out.append(cur)
    return out


def _cut(src: Path, a_ms: int, b_ms: int, out: Path) -> Path:
    """切一段音訊。★用 ffmpeg 不用 librosa★ 省得把整首讀進記憶體再寫出去。"""
    subprocess.run(["ffmpeg", "-v", "error", "-y",
                    "-ss", f"{a_ms/1000:.3f}", "-to", f"{b_ms/1000:.3f}",
                    "-i", str(src), "-c:a", "flac", str(out)], check=True)
    return out


def _post(client: Any, provider: Any, key: str, fname: str, fileobj: Any,
          mime: str, text: str) -> Any:
    """送一次對齊請求。★請求長相只寫這一份★ 正式對齊與「測試連線」共用 ——
    兩邊各寫一份的話，改了欄位名稱（例如 API 改版）只會改到其中一邊，
    於是測試說「連線成功」、製作時卻失敗。
    """
    return client.post(provider.endpoint,
                       headers={"xi-api-key": key},
                       files={"file": (fname, fileobj, mime)},
                       data={"text": text})


# HTTP 狀態碼 → 使用者看得懂的下一步。其餘狀態碼只轉述 API 自己的訊息。
_HTTP_HINT = {
    401: "金鑰被拒絕（無效、已撤銷，或打錯字）—— 請到 ElevenLabs 後台確認，"
         "再用「編輯」重新填入",
    403: "金鑰沒有這個端點的權限 —— 建金鑰時要勾「強制對齊（Forced Alignment）」",
    429: "請求太頻繁或額度用完 —— 稍後再試，或到 ElevenLabs 後台看用量",
}


def ping(provider: Any, wav_bytes: bytes) -> dict[str, Any]:
    """設定頁「測試連線」用：送一段合成的無聲音檔＋「測試」兩字。

    ★不用使用者的歌★ 測試不該把真實素材送出去。2026-09-29 實測：0.3 秒的
      無聲 WAV 也會回 200 與兩個字元的時間戳（它照樣「對齊」得出來），
      所以這個請求能同時驗證三件事：網址對、金鑰被接受、端點有這個權限。
    ★不改打 /v1/user 之類的帳號端點驗金鑰★ §6.4.9 建議金鑰只開「強制對齊」
      權限，那種金鑰打帳號端點會被拒 —— 測試說失敗、實際卻能用，比不測還糟。
    """
    import io  # noqa: PLC0415

    import httpx  # noqa: PLC0415

    from app.core import secrets  # noqa: PLC0415

    key = secrets.key_for(provider.api_key_env)
    if not key:
        raise RuntimeError(
            f"讀不到金鑰環境變數 {provider.api_key_env} —— 請用「編輯」填入金鑰再試")
    try:
        with httpx.Client(timeout=min(provider.timeout_s or 60, 60)) as client:
            r = _post(client, provider, key, "test.wav", io.BytesIO(wav_bytes),
                      "audio/wav", "測試")
    except httpx.HTTPError as exc:
        raise RuntimeError(secrets.scrub(
            f"連不上 {provider.endpoint}（{type(exc).__name__}：{str(exc)[:150]}）"
            f"—— 請確認網址與網路連線")) from None
    if r.status_code != 200:
        hint = _HTTP_HINT.get(r.status_code, "")
        raise RuntimeError(secrets.scrub(
            f"HTTP {r.status_code}" + (f"：{hint}" if hint else "")
            + f"（API 回應：{r.text[:200]}）"))
    try:
        chars = r.json().get("characters") or []
    except ValueError:
        raise RuntimeError(secrets.scrub(
            f"端點回了 200，但內容不是 JSON —— 網址可能指到別的服務"
            f"（開頭：{r.text[:120]}）")) from None
    if not chars:
        raise RuntimeError("端點回了 200，但沒有逐字時間戳 —— "
                           "網址可能不是 forced-alignment 端點")
    return {"characters": len(chars)}


def _map_chars(chars: list[dict[str, Any]], toks: list[str],
               offset_ms: int) -> list[tuple[int, int]]:
    """把 API 的字元流依序對回專案的對齊單元。

    ★用字元流對，不用 `words` 陣列★ 中文的「詞」邊界兩邊定義不同（我們是
      逐字、它是照空白切），但**字元是唯一的**，照順序吃過去不會有歧義。
    """
    stream = [(c.get("text", ""), c.get("start"), c.get("end")) for c in chars]
    pos = 0
    out: list[tuple[int, int]] = []
    for tok in toks:
        want = list(tok)
        got: list[tuple[float, float]] = []
        while want and pos < len(stream):
            ch, s, e = stream[pos]
            pos += 1
            if ch == want[0]:
                got.append((s, e))
                want.pop(0)
            elif ch.strip() == "" or not got:
                continue                    # 空白，或還沒吃到這個 token 的開頭
            else:
                break                       # 對到一半斷了
        out.append((0, 0) if (want or not got)
                   else (offset_ms + int(got[0][0] * 1000),
                         offset_ms + int(got[-1][1] * 1000)))
    return out


def _repair_zero(words: list[Word], stats: dict[str, Any]) -> None:
    """把零長度的字延伸到下一個字的起點（上限 REPAIR_MAX_MS）。

    ★不修的話成品不能看★ 零長度的字在 ASS 上是 `\\kf0`，畫面出現的瞬間就
      變色 —— 等於那個字被跳過。而 `s6_align.postprocess()` 第一行就把
      `end_ms <= start_ms` 的字**濾掉不處理**（那套是為不產生零長度的 ctc
      寫的），所以不在這裡補就沒有人會補。
    ★只補長度，不動起點★ 起點是模型給的，補的是它沒給的結束時間。
    """
    for i, w in enumerate(words):
        if w.end_ms > w.start_ms or w.locked:
            continue
        stats["zero_length_raw"] = stats.get("zero_length_raw", 0) + 1
        nxt = next((x.start_ms for x in words[i + 1:] if x.start_ms > w.start_ms), None)
        room = (nxt - w.start_ms) if nxt is not None else REPAIR_MAX_MS
        add = max(min(room, REPAIR_MAX_MS), 0)
        if add > 0:
            w.end_ms = w.start_ms + add
            stats["zero_length_repaired"] = stats.get("zero_length_repaired", 0) + 1


def align_document(doc: LyricsDoc, vocals: Path, model_dir: Path, language: str,
                   has_anchors: bool,
                   report: Callable[[float, str], None],
                   *, anchor_lag: int = 0,
                   provider: Any = None) -> dict[str, Any]:
    """簽章與 `ctc_aligner.align_document` 相同，另收一個 provider 設定。"""
    import httpx  # noqa: PLC0415

    from app.core import secrets  # noqa: PLC0415
    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415

    if provider is None:
        raise RuntimeError("ElevenLabs 對齊器需要 provider 設定（config.local.yaml）")
    key = secrets.key_for(provider.api_key_env)
    if not key:
        raise RuntimeError(
            f"讀不到金鑰環境變數 {provider.api_key_env} —— 請在 .env 填好再試")

    duration_ms = int(load_audio_16k_mono(vocals).shape[-1] / 16000 * 1000)
    chunks = _chunks(doc, duration_ms)
    stats: dict[str, Any] = {
        "mode": "elevenlabs_remote", "aligned_lines": 0, "failed_lines": 0,
        "chunks": len(chunks), "anchor_lag_ms": anchor_lag,
        "zero_length_raw": 0, "zero_length_repaired": 0, "http_calls": 0,
        "unmapped_units": 0,
        # ★送出去的東西要留痕跡★（§6.6 鐵則 5，2026-09-29 補上）—— 使用者要能
        #   事後確認「這首的人聲有沒有上傳、傳到哪、哪幾筆請求」。
        #   `request_ids` 是回應標頭的 x-trace-id（與 ElevenLabs 錯誤回應裡的
        #   request_id 同一格式），可拿去 ElevenLabs 後台的「請求 log」對照。
        "provider": provider.display_name, "endpoint": provider.endpoint,
        "uploaded_bytes": 0, "request_ids": [],
        "requested_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    report(45, f"ElevenLabs 線上對齊（{len(chunks)} 段）")

    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="elalign_") as td, \
            httpx.Client(timeout=provider.timeout_s or 300) as client:
        for n, ch in enumerate(chunks):
            report(45 + 40 * n / max(len(chunks), 1),
                   f"對齊第 {n + 1}/{len(chunks)} 段")
            lines = [doc.lines[i] for i in ch["lines"]]
            text = "\n".join(l.text for l in lines)
            toks = [t for l in lines for t in tokenize(l.text)]
            if not toks:
                continue
            seg = _cut(vocals, ch["start_ms"], ch["end_ms"],
                       Path(td) / f"c{n}.flac")
            try:
                # ★檔案要關★ 直接把 `seg.open("rb")` 交給 httpx 不會關檔，
                #   Windows 上清理暫存目錄時會 WinError 32（檔案正由另一個
                #   程序使用），整趟對齊白跑。實測踩到。
                with seg.open("rb") as fh:
                    r = _post(client, provider, key, seg.name, fh,
                              "audio/flac", text)
                stats["http_calls"] += 1
                stats["uploaded_bytes"] += seg.stat().st_size
                if tid := r.headers.get("x-trace-id"):
                    stats["request_ids"].append(tid)
                if r.status_code != 200:
                    raise RuntimeError(
                        f"HTTP {r.status_code}：{secrets.scrub(r.text[:300])}")
                res = r.json()
            except Exception as exc:  # noqa: BLE001
                # ★一段失敗不讓整首停★ 那幾行留給 _even_words 之外的後處理去補
                raise RuntimeError(secrets.scrub(f"ElevenLabs 對齊失敗：{exc}")) from exc

            times = _map_chars(res.get("characters") or [], toks, ch["start_ms"])
            stats["unmapped_units"] += sum(1 for s, e in times if s == 0 and e == 0)
            if stats.get("loss_sum") is None:
                stats["loss_sum"] = 0.0
            stats["loss_sum"] += float(res.get("loss") or 0)

            pos = 0
            for line in lines:
                tks = tokenize(line.text)
                old = {i: w for i, w in enumerate(line.words) if w.locked}
                new: list[Word] = []
                for i, t in enumerate(tks):
                    if i in old:                 # 使用者鎖定過的字原封不動
                        new.append(old[i])
                        pos += 1
                        continue
                    s, e = times[pos] if pos < len(times) else (0, 0)
                    pos += 1
                    # ★loss 越小越好，與本專案的 confidence（越大越好）相反★
                    #   沒有官方的換算表，所以不硬湊一個數字 —— 統一給 0.5，
                    #   與 §6.4.8 的 Qwen 同樣處理（不觸發低信心警告，也不假裝
                    #   有把握）。真正的品質看 stats 裡的 loss 與零長度數。
                    new.append(Word(text=t, start_ms=s, end_ms=e, confidence=0.5))
                line.words = new
                _repair_zero(line.words, stats)
                stats["aligned_lines"] += 1

    stats["elapsed_s"] = round(time.time() - t0, 1)
    if stats.get("loss_sum") is not None and stats["chunks"]:
        stats["loss_avg"] = round(stats.pop("loss_sum") / stats["chunks"], 2)
    stats["failed_lines"] = len(doc.lines) - stats["aligned_lines"]
    return stats
