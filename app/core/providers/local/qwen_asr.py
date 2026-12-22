"""Qwen3-ASR-1.7B 語音辨識（規格書 §6.3.3）。

★只在 GPU 子行程中被 import★

阿里 Qwen3-ASR-1.7B，2.04 B 參數，基於 Qwen3-Omni 的多模態架構。官方
model card 明載 Audio Types 含「Speech, **Singing Voice, Songs with BGM**」
—— 三款 ASR 裡對歌唱的支援寫得最明確的一款。

實測（2026-09-06，同一首 5 分 03 秒華語歌、同一條人聲軌）：

    「獨自　?　在房間」    Qwen3 關 ✅    FireRedASR 光 ❌    Whisper 困 ❌
    尾段「擁抱後隨它去吧」  Qwen3 ✅       FireRedASR 擁抱無罪的翅膀 ❌

那句「關在房間」是決定性的 —— 現有兩款都錯，只有它對。

──────────────────────────────────────────────────────────────────────────
★不要裝 `qwen-asr` 套件★（2026-09-06 查證）

  官方推薦的 `pip install qwen-asr` 把 **`transformers` 釘死在 `==4.57.6`**
  （不是 `>=`），而本專案跑 5.16.1，且 `whisper_asr.py` 明確依賴 5.x 的
  行為（v5 把 `torch_dtype` 改名為 `dtype`）。裝下去會**降級 transformers
  並打壞現有的 Whisper 路徑**。它還一併釘死 accelerate／nagisa／soynlp。

  但 HuggingFace 上有 `-hf` 版本，而 **transformers 5.13+ 已原生支援**這個
  架構（config 標 `transformers_version: 5.13.0.dev0`，且**沒有 auto_map**
  —— 不需要 `trust_remote_code`）。實測我們的 5.16.1 已具備：

      Qwen3ASRForConditionalGeneration    ASR 本體
      Qwen3ASRProcessor                   前處理＋輸出解析
      Qwen3ASRForTokenClassification      ForcedAligner（本專案不用，見下）

  所以整個套件完全不需要碰，**零新增相依**。
──────────────────────────────────────────────────────────────────────────

★為什麼不用 Qwen3-ForcedAligner-0.6B★（2026-09-06 實測後否決）

  官方同時發布了 Qwen3-ForcedAligner-0.6B，宣稱「timestamp accuracy
  surpasses E2E based forced-alignment models」，看起來正好能取代 S6 那個
  CC-BY-NC 授權的對齊模型。但 model card 有個關鍵細節：ASR 那列的
  Audio Types 寫「Speech, Singing Voice, Songs with BGM」，
  **ForcedAligner 那列只寫 Speech**。那個標示是誠實的。

  全量 41 行逐行對齊實測：

      演唱速度                行數   零長度字   中位誤差
      中速 0.4–0.7 秒/字        8      9.0%      70ms
      長拖音 ≥0.7 秒/字        33     32.2%     150ms      ← 崩

  **272 個字裡 72 個是零長度（26.5%）** —— `start == end`。KTV 逐字掃描
  靠 ASS 的 `\\kf`，零長度的字在成品上等於瞬間跳過，而長音正是卡拉OK
  最需要掃準的地方（§4.7 還為此特地加過長音補償）。而這首歌 41 行裡有
  **33 行是長拖音** —— 那不是特例，那是唱歌的本質。

  整首一次對齊更糟：「轟轟烈烈」四字全擠在同一時刻，末句掉到 246 秒
  （實際在 286 秒），312 字只回傳 272 個。它不報錯，但結果不能用。

  所以 S6 維持 ctc-forced-aligner。

授權：Apache 2.0（程式與模型皆是）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from app.core.models import DEFAULT_SINGERS, Line, LyricsDoc, LyricsSource, SongInfo
from app.core.providers.local.vocal_segment import DROP_BELOW_S, peaks_of, segment

SAMPLE_RATE = 16000

# ★用 -hf 版，不是 Qwen/Qwen3-ASR-1.7B★
#   無後綴的那個 repo 是給 `qwen-asr` 套件用的（config 標 transformers 4.57.6，
#   結構是 thinker_config 巢狀）；`-hf` 才是 transformers 原生格式。
HF_REPO = "Qwen/Qwen3-ASR-1.7B-hf"

# ── 語系對應 ──────────────────────────────────────────────────────────────
# `apply_transcription_request(language=...)` 收全名或 ISO code。傳 None
# 就讓模型自己偵測（它本身具備 language identification 能力）。
# yue：Qwen3-ASR 的 30 種語言含粵語（transformers processing_qwen3_asr.py：`"yue": "Cantonese"`）
_QWEN_LANG = {"zh": "Chinese", "yue": "Cantonese", "en": "English", "ja": "Japanese",
              "ko": "Korean"}

# ★台語不走這裡★
#   官方列的 22 種中國方言含「Minnan language」，但那是**靠自動偵測**觸發的
#   方言能力，`language` 參數收的是那 30 種語言，沒有台語這個選項。
#   本專案的台語一律強制 Breeze-ASR-26（§6.3），由 `asr.resolve_asr()` 擋下，
#   不會走到這裡。日後若要驗證 Qwen3 的台語能力，須另外實測再改規格。
SUPPORTED_LANGUAGES = frozenset({"zh", "yue", "en", "ja", "ko", "auto", ""})

# 單段辨識的產出上限。12 秒的段落中文最多約 60 字，256 綽綽有餘；
# 設太大只是讓失控的重複輸出跑更久才停。
MAX_NEW_TOKENS = 256

# ★KTV 字幕不要標點★
#   Qwen3-ASR 會吐標點（這是它相對 FireRedASR 的優勢，代表它有斷句概念），
#   但歌詞字幕不用標點 —— 而且標點會被 S6 當成一個「字」去對齊，浪費一格
#   時間軸。這裡全部拿掉，只留下字。
#
#   ★不要順手把英文撇號也刪掉★ don't／I'm 的撇號是字的一部分。
_PUNCT = re.compile(r"[，。、；：！？「」『』（）《》〈〉…—～·,.;:!?()\[\]\"]+")


def is_supported_language(language: str) -> bool:
    """Qwen3-ASR 在本專案支援的語系。台語見 SUPPORTED_LANGUAGES 的說明。"""
    return language in SUPPORTED_LANGUAGES


def transcribe(vocals: Path, asr_id: str, language: str,
               report: Callable[[float, str], None]) -> tuple[LyricsDoc, dict[str, Any]]:
    """對 `vocals.flac` 轉寫，回傳 (LyricsDoc, 統計)。

    簽章與 `whisper_asr.transcribe()`／`firered_asr.transcribe()` 相同 ——
    由 `providers/local/asr.py` 依模型代號分派。

    ★一律對分離後的人聲軌辨識，不對原曲★（§6.3 結尾）雖然 Qwen3-ASR 官方
    宣稱能處理「Songs with BGM」，但本專案的切段建立在「人聲軌上有能量＝
    有人在唱」這個前提上，而且 S3 分離本來就會跑（要產伴奏）。
    """
    import time  # noqa: PLC0415

    import torch  # noqa: PLC0415

    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415

    device = "cuda" if torch.cuda.is_available() else "cpu"

    report(8, f"載入 Qwen3-ASR-1.7B（{device}）")
    model, processor, dtype = _load(device)

    report(24, "讀取人聲軌")
    # ★不要把路徑字串交給 C++ 層★ 中文路徑會開檔失敗（§9.1.7）。
    waveform = load_audio_16k_mono(vocals).squeeze().cpu().numpy().astype("float32")
    duration_ms = int(len(waveform) / SAMPLE_RATE * 1000)

    report(30, "切段（能量法＋能量谷細分）")
    segments = segment(peaks_of(waveform))
    if not segments:
        return _empty_doc(language, asr_id, duration_ms,
                          "人聲軌上偵測不到任何有聲區間")

    lang_tag = _QWEN_LANG.get(language)   # None ＝ 讓模型自己偵測
    report(34, f"辨識中（{len(segments)} 段，共 {duration_ms / 1000:.0f} 秒音訊）")

    lines: list[Line] = []
    dropped: list[dict[str, Any]] = []
    t0 = time.time()

    for i, (start_ms, end_ms) in enumerate(segments):
        text = _transcribe_one(model, processor, waveform, start_ms, end_ms,
                               lang_tag, device, dtype)
        report(34 + 54 * (i + 1) / len(segments), f"辨識中 {i + 1}/{len(segments)} 段")

        if not text:
            dropped.append({"reason": "辨識結果為空", "text": "",
                            "start_ms": start_ms, "end_ms": end_ms})
            continue
        # 極短段落又只吐一兩個字 → 多半是雜訊或殘留伴奏被當成人聲
        if (end_ms - start_ms) / 1000 < DROP_BELOW_S and len(text) <= 2:
            dropped.append({"reason": f"僅 {(end_ms - start_ms) / 1000:.1f} 秒且只有 "
                                      f"{len(text)} 字（疑似雜訊）",
                            "text": text, "start_ms": start_ms, "end_ms": end_ms})
            continue
        lines.append(Line(index=len(lines), text=text,
                          start_ms=start_ms, end_ms=end_ms))

    elapsed = time.time() - t0
    report(92, "整理轉寫結果")

    doc = LyricsDoc(
        song=SongInfo(language=language),
        source=LyricsSource(
            type="asr", matched_by=asr_id,
            # 行級錨點來自切段，不是模型 —— 與 FireRedASR 路徑相同（§6.3.2）
            had_line_anchors=bool(lines),
            had_word_anchors=False,
        ),
        singers=list(DEFAULT_SINGERS),
        lines=lines,
    )

    stats = {
        "model": asr_id,
        "repo": HF_REPO,
        "device": device,
        "language_used": lang_tag or "auto",
        "raw_segments": len(segments),
        "lines": len(lines),
        "dropped_segments": len(dropped),
        "dropped": dropped,
        "audio_ms": duration_ms,
        "decode_s": round(elapsed, 1),
        "rtf": round(elapsed / (duration_ms / 1000), 4) if duration_ms else None,
    }

    # 釋放（§9.1.3）—— 順序不可調換
    import gc  # noqa: PLC0415
    del model, processor, waveform
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()
    return doc, stats


def _load(device: str):
    """載入模型與 processor。回傳 (model, processor, dtype)。"""
    import torch  # noqa: PLC0415
    from transformers import AutoProcessor, Qwen3ASRForConditionalGeneration  # noqa: PLC0415

    # ★bf16 不是 fp16★ 這個模型的 config 就標 `dtype: bfloat16`，官方範例
    #   也一律用 bf16。fp16 在這種 LLM-style 架構上容易出現數值溢位。
    #   CPU 則必須 fp32 —— bf16 在 CPU 上部分算子沒有實作。
    dtype = torch.bfloat16 if device == "cuda" else torch.float32

    # ★模型走 HF 預設快取，不放進 AI模型/★
    #   AI模型/ 是中文路徑，C++ 層在 Windows 用窄字元 fopen 會失敗（§9.1.7）。
    #   與 S5 的 Whisper／FireRedASR 及 S6 的對齊模型一致。
    # ★版本鎖定★ 見 model_lock.revision_kwargs：沒鎖時展開出來是空的。
    from app.core import model_lock  # noqa: PLC0415

    rev = model_lock.revision_kwargs_for_repo(HF_REPO)
    processor = AutoProcessor.from_pretrained(HF_REPO, **rev)
    model = Qwen3ASRForConditionalGeneration.from_pretrained(
        HF_REPO, dtype=dtype, **rev)
    model.to(device).eval()
    return model, processor, dtype


def _transcribe_one(model, processor, waveform, start_ms: int, end_ms: int,
                    lang_tag: str | None, device: str, dtype) -> str:
    """辨識單一段落，回傳去除標點後的文字。"""
    import torch  # noqa: PLC0415

    chunk = waveform[int(start_ms / 1000 * SAMPLE_RATE):int(end_ms / 1000 * SAMPLE_RATE)]
    if len(chunk) < SAMPLE_RATE // 10:      # 短於 0.1 秒沒有辨識的意義
        return ""

    inputs = processor.apply_transcription_request(
        audio=chunk, language=lang_tag, return_tensors="pt")

    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ `.to(device)` 只搬裝置，不轉 dtype ★★（2026-09-06 實測踩到）    ║
    # ║                                                                  ║
    # ║ 音訊特徵會停在 fp32，撞上 bf16 的權重直接炸：                     ║
    # ║   RuntimeError: Input type (float) and bias type                 ║
    # ║                (struct c10::BFloat16) should be the same         ║
    # ║ 必須把 dtype 一起傳進去 —— BatchFeature.to() 只轉浮點張量，        ║
    # ║ input_ids 這類整數張量不受影響。                                  ║
    # ╚══════════════════════════════════════════════════════════════════╝
    inputs = inputs.to(device, dtype)

    with torch.no_grad():
        out = model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS, do_sample=False)

    # 只取新生成的部分 —— 前面是 prompt（含音訊佔位 token）
    gen = out[:, inputs["input_ids"].shape[1]:]
    # `return_format="transcription_only"` 會剝掉 `language <LANG><asr_text>` 前綴
    text = processor.decode(gen[0], return_format="transcription_only")
    return _PUNCT.sub("", text).strip()


def _empty_doc(language: str, asr_id: str, duration_ms: int,
               reason: str) -> tuple[LyricsDoc, dict[str, Any]]:
    """人聲軌上找不到任何有聲區間時的回傳。

    ★不 raise★ 與整條管線的降級思路一致：讓成品仍然產出（純伴奏影片），
    並把原因寫進統計交給上層報告，而不是在跑完 S3 之後才炸掉。
    """
    doc = LyricsDoc(
        song=SongInfo(language=language),
        source=LyricsSource(type="asr", matched_by=asr_id,
                            had_line_anchors=False, had_word_anchors=False),
        singers=list(DEFAULT_SINGERS),
        lines=[],
    )
    return doc, {"model": asr_id, "repo": HF_REPO, "raw_segments": 0, "lines": 0,
                 "dropped_segments": 0, "dropped": [], "audio_ms": duration_ms,
                 "warning": reason}
