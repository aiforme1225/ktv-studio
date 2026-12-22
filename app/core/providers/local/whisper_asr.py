"""Whisper 系語音辨識（規格書 §6.3 第 2、3 款）。

★只在 GPU 子行程中被 import★

涵蓋兩款模型，共用同一條程式路徑 —— 因為 Breeze-ASR-26 是
**whisper-large-v2 的微調版**，在 HF 上就是一個標準的
`WhisperForConditionalGeneration`：

  whisper_large_v3_turbo   openai/whisper-large-v3-turbo   多語通用（極速／平衡檔位）
  breeze_asr_26            MediaTek-Research/Breeze-ASR-26  台語專用（不分檔位強制）

──────────────────────────────────────────────────────────────────────────
★為什麼用 transformers 而不是 faster-whisper★（2026-09-04 決定）

  faster-whisper（CTranslate2 後端）確實快好幾倍，但它**自帶一套 CUDA／
  cuDNN 的版本需求**，與本專案的 torch cu124 並存是有風險的 —— 這正是
  §9.1.4 那個坑的形狀：onnxruntime-gpu 預設版是為 CUDA 13 建置，載入時
  噴 `cublas64_13.dll` 找不到，而且**CUDA provider 是靜默失效**，不會報錯，
  只會偷偷掉回 CPU。

  transformers 已經在相依裡（ctc-forced-aligner 帶進來的），且直接跑在
  torch 自己的 CUDA runtime 上 —— 沒有第二套 CUDA 需要對版。
  代價是慢一些，但 ASR 只佔整條管線的一小段，不值得為它引入一整類
  版本衝突風險。日後若要換 faster-whisper，介面不用動。
──────────────────────────────────────────────────────────────────────────

授權：Whisper large-v3-turbo 為 MIT；Breeze-ASR-26 為 Apache 2.0。兩者
皆可自由使用（與 S6 預設對齊模型的 CC-BY-NC 限制不同）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from app.core.models import DEFAULT_SINGERS, Line, LyricsDoc, LyricsSource, SongInfo

SAMPLE_RATE = 16000   # Whisper 固定吃 16 kHz

# 模型代號 → HuggingFace repo（§6.3）
MODEL_REPOS: dict[str, str] = {
    "whisper_large_v3_turbo": "openai/whisper-large-v3-turbo",
    "breeze_asr_26": "MediaTek-Research/Breeze-ASR-26",
}

# yue：Whisper large-v3 起有粵語標籤（2026-10-11 加，transformers 的 TO_LANGUAGE_CODE 有 "cantonese"）
_WHISPER_LANG = {"zh": "chinese", "yue": "cantonese", "en": "english", "ja": "japanese",
                 "ko": "korean"}


def repo_of(asr_id: str) -> str:
    """模型代號 → HuggingFace repo：內建的查 MODEL_REPOS，其餘查使用者新增的。

    ★找不到要講清楚★ 走到這裡代表 resolve_asr 已經放行、卻在子行程裡查不到
      —— 最可能是剛好在製作中從設定頁把它移除了。KeyError 只會印出代號，
      使用者看不懂發生什麼事。
    """
    if asr_id in MODEL_REPOS:
        return MODEL_REPOS[asr_id]
    from app.core import model_registry  # noqa: PLC0415

    repo = model_registry.user_whisper_repos().get(asr_id)
    if not repo:
        raise RuntimeError(f"找不到語音辨識模型 {asr_id} 的來源 —— "
                           f"它可能剛從設定頁的模型清單移除了")
    return repo

# Whisper 的感受野固定 30 秒。超過就走它自己的長音檔（long-form）流程。
WINDOW_S = 30

# ★短於 30 秒的音訊要補靜音撐過門檻★
#   Whisper 的 generate 只有在輸入超過 30 秒時才走 long-form 流程、才會回傳
#   `segments`（我們要的行級時間戳）。短音訊走 short-form，只回 token 序列。
#   與其為那條路另寫一套時間戳解析，不如補靜音讓兩種輸入走同一條路 ——
#   多出來的靜音區段會在 `_to_lines` 依真實長度濾掉。
#   （實務上 KTV 歌曲不會短於 30 秒，這是防呆不是主要路徑。）
PAD_TO_S = 30.5

# ── 幻覺過濾（★實測校準，不是猜的★）──────────────────────────────────────
#
# 實測一首 5 分 03 秒的華語歌，46 個 segment 裡有 3 個是幻覺：
#
#   起迄(秒)         有聲比例  長度    文字
#   0.00– 29.98      35.1%   29.98s  作词 李宗盛                      ← 前奏
#   202.26–232.24    24.4%   29.98s  作词 李宗盛                      ← 間奏
#   288.98–318.96     0.0%   29.98s  请不吝点赞 订阅 转发 打赏支持…    ← 尾奏
#
# 真實歌詞行的有聲比例是 50–100%、長度 1.2–10 秒。兩個特徵都分得開：
#
#   規則一（主）：**整窗長度 ＋ 內容稀疏** —— 見下方的修正說明。
#   規則二（備）：**人聲能量比例過低** —— 沿用本專案既有的判準：處理的是
#     S3 分離後的乾淨人聲軌，「有能量＝有人唱」（§4.7 改用能量法的同一個
#     理由）。門檻取保守值，只殺掉明顯是靜音的段落。
#
# ★最後那句「请不吝点赞 订阅 转发」是 Whisper 的著名幻覺★ —— 來自訓練
#   語料裡大量的 YouTube 字幕結尾。它出現在尾奏（有聲比例 0.0%），若不濾掉
#   會變成成品字幕的最後一行，非常顯眼。
#
# ╔══════════════════════════════════════════════════════════════════════╗
# ║ ★★ 規則一原本「只看長度」，把 83% 的歌詞當幻覺丟掉 ★★（2026-09-12）  ║
# ║                                                                      ║
# ║ 舊版的理由是「真實歌詞行不可能唱 30 秒不換氣，這條判準沒有模糊地帶」。║
# ║ 那句話對**會逐句斷開的模型**成立 —— 但它是模型行為，不是事實。        ║
# ║                                                                      ║
# ║ 實測 Breeze-ASR-26（台語，whisper-large-v2 微調）：它對每個 30 秒視窗 ║
# ║ 吐出**一個橫跨整段、裝滿正確辨識結果**的 segment，完全不細分。        ║
# ║   〈阿嬤的話〉12 段 → 保留 2 段（丟掉 83%）                           ║
# ║   〈馬到成功〉 9 段 → 保留 3 段（丟掉 67%）                           ║
# ║ 丟掉的全是正確歌詞，對照原片導唱字幕逐句吻合。★不報錯、不失敗，       ║
# ║ 只是靜靜產出一支 5 分鐘卻只有 2 行字幕的成品★。                      ║
# ║                                                                      ║
# ║ 規則一誤把「**有內容但沒細分**」當成「**沒有內容**」。改為長度之外再  ║
# ║ 看兩個內容特徵，各抓一種幻覺（門檻取自實測，不是憑感覺）：            ║
# ║                                                                      ║
# ║   相異字比例 —— 抓**重複型**。〈馬到成功〉前奏「快點…走 快點 快點…」  ║
# ║     28 字裡只有 3 個相異字（14%）；16 段實測資料依此排序後，14% 與    ║
# ║     次低的 51% 之間有 37 個百分點的斷層，門檻取中間偏低的 30%。       ║
# ║   文字密度 —— 抓**稀疏型**。相異字比例對它無效（「请不吝点赞 订阅     ║
# ║     转发」9 個字全部相異，比例 100%），但它 30 秒只有 13 個字。       ║
# ║     上面那三個既有幻覺的密度是 0.17／0.17／0.43 字/秒，而真實內容是   ║
# ║     1.3–3.6，門檻取 0.6。                                            ║
# ║                                                                      ║
# ║ ★通過判準的長 segment 不可以直接當一行★ —— 那會變成「一行 40 字、    ║
# ║   橫跨 30 秒」的不可用字幕。改用 Whisper 自己輸出的空格斷句切行       ║
# ║   （它本來就斷在「最後一程要到成功 對人話一瓶心 心若無貪」這種地方）， ║
# ║   時間按字數比例粗分，**逐字細節交給 S6 強制對齊修正** —— 那本來就是  ║
# ║   S6 的職責，不需要在這裡算準。                                       ║
# ╚══════════════════════════════════════════════════════════════════════╝
FULL_WINDOW_RATIO = 0.95      # 長度 ≥ 視窗的這個比例即視為「整窗」
MIN_VOICED_RATIO = 0.25       # 有聲比例低於此即丟棄
VOICED_AMPLITUDE = 0.06       # 判定「有聲」的振幅門檻，與 alignment.vad_threshold 一致
PEAKS_PER_SECOND = 50         # 每 20ms 一格，與 waveform.json 同一套取樣
# 整窗 segment 的內容判準（實測門檻，見上方說明）
MIN_UNIQUE_RATIO = 0.30       # 相異字比例低於此＝重複型幻覺（實測幻覺 14%、真實內容 ≥51%）
MIN_WINDOW_DENSITY = 0.6      # 字/秒低於此＝稀疏型幻覺（實測幻覺 0.17–0.43、真實內容 1.3–3.6）

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 規則三：密度**過高** —— 極短的段落卻塞滿文字 ★★（2026-09-14 實測）  ║
# ║                                                                          ║
# ║ 既有的兩條規則各有盲區，合起來仍漏掉一整類幻覺：                        ║
# ║   · 規則一只檢查「整窗」（長度 ≥ 95% 視窗）的段落；                     ║
# ║   · 規則二看人聲能量，而前奏**常常是有聲音的**（和聲、分離殘留）。      ║
# ║                                                                          ║
# ║ 實測〈我問天〉（官方 KTV 版）：前奏 15–25 秒的有聲比例高達 **72%**，    ║
# ║ 遠高於規則二的 25% 門檻，於是 Whisper 對著那段音樂硬辨識出來的東西      ║
# ║ 一路通過兩條規則，變成成品字幕開頭那幾行「財經商聚創社區議員」          ║
# ║ 「請大家多多費用」。                                                     ║
# ║                                                                          ║
# ║ 但這類幻覺有個極明顯的共同特徵：**時間戳與字數完全不成比例**。          ║
# ║   實測幻覺：67 字 / 0.14 秒 = **478 字/秒**；183 字 / 1.38 秒 = 133。   ║
# ║   實測真實（3 首台語歌 62 行）：中位 1.77、平均 1.71、**最大 3.25**。   ║
# ║ 兩者之間有 **40 倍的斷層**，門檻取中間偏低的 15（真實值的 4.6 倍餘裕，  ║
# ║ 距最低的幻覺仍有 8.8 倍）—— 與規則一門檻的取法一致：找斷層、取偏低側。 ║
# ║                                                                          ║
# ║ ★丟掉是對的，即使它萬一不是幻覺★ 密度破表代表**時間戳本身就是壞的**，  ║
# ║ 而 S5 的行時間會成為 S6 的行級錨點 —— §6.4.2 記得很清楚：錨點不準      ║
# ║ 「不是槓桿而是枷鎖」，會把整行的字往錯的地方擠。與其留一個爛錨點，      ║
# ║ 不如丟掉並記進 dropped 清單讓使用者看見。                               ║
# ╚══════════════════════════════════════════════════════════════════════════╝
MAX_DENSITY = 15.0            # 字/秒上限（實測真實最大 3.25、幻覺 133–478）

# 抗幻覺門檻。★Whisper 沒有在歌唱資料上訓練過，幻覺率明顯高於說話★
#   實測 30 秒的純前奏（幾乎沒有人聲）被辨識成「作词 李宗盛」—— 一個
#   與這首歌完全無關、但在訓練語料裡很常見的字串。這三個門檻是 Whisper
#   內建的抑制機制，預設值對說話夠用，對歌唱必須明確開啟。
NO_SPEECH_THRESHOLD = 0.6
LOGPROB_THRESHOLD = -1.0
COMPRESSION_RATIO_THRESHOLD = 1.35
# 溫度回退：前一個溫度產出的結果若觸發上面的門檻，就升溫重試
TEMPERATURE_FALLBACK = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def transcribe(vocals: Path, asr_id: str, language: str,
               report: Callable[[float, str], None]) -> tuple[LyricsDoc, dict[str, Any]]:
    """對 `vocals.flac` 轉寫，回傳 (LyricsDoc, 統計)。

    ★一律對分離後的人聲軌辨識，不對原曲★（§6.3 結尾）伴奏會嚴重干擾辨識率。

    ★Whisper 的 segment 時間戳直接成為行級錨點★
      這是 ASR 路徑意外的最大好處：§6.4 說「有無行級錨點是 S6 對齊品質的
      最大槓桿」，而手打的純文字歌詞（`--lyrics-source manual` 配 .txt）
      完全沒有錨點、只能整首對齊。ASR 反而天生就有，所以 ASR → S6 的
      逐字準度會**優於**純文字歌詞 → S6。
    """
    import numpy as np  # noqa: PLC0415
    import torch  # noqa: PLC0415
    from transformers import AutoProcessor, WhisperForConditionalGeneration  # noqa: PLC0415

    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415

    repo = repo_of(asr_id)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32

    report(20, f"載入 {asr_id}（{device}）")
    # ★模型走 HF 預設快取，不放進 AI模型/★
    #   AI模型/ 是中文路徑，而 §9.1.7 記載 PyTorch 的 C++ 層在 Windows 用
    #   窄字元 fopen，中文路徑會拋 Illegal byte sequence。S6 的對齊模型
    #   已經是這樣處理（`ctc_aligner.py` 收了 model_dir 但沒用它），
    #   這裡保持一致。
    # ★transformers 5.x 的參數叫 `dtype`，不是 `torch_dtype`★（2026-09-04 查證）
    #   v5 把 `torch_dtype` 改名為 `dtype`。`from_pretrained` 吃 **kwargs 所以
    #   兩個名字都收得下，但 **`pipeline()` 的簽章裡只有 `dtype`** —— 傳
    #   `torch_dtype` 會被塞進 kwargs 靜靜忽略，模型就以 fp32 載入：
    #   顯存翻倍、速度變慢，而且**不會有任何錯誤訊息**。
    # ★版本鎖定★ `models.lock.json` 鎖了就載入那一版；沒鎖時 `**rev` 展開
    #   出來是空的，行為與改動前完全相同（見 model_lock.revision_kwargs）。
    from app.core import model_lock  # noqa: PLC0415

    rev = model_lock.revision_kwargs_for_repo(repo)
    processor = AutoProcessor.from_pretrained(repo, **rev)
    model = WhisperForConditionalGeneration.from_pretrained(
        repo, dtype=dtype, **rev)
    model.to(device)

    # ★不要把路徑字串交給 transformers★ 中文路徑會讓 C++ 層開檔失敗（§9.1.7）。
    #   在 Python 層讀成 numpy array 再送進去。
    waveform = load_audio_16k_mono(vocals).squeeze().cpu().numpy()
    real_duration_ms = int(len(waveform) / SAMPLE_RATE * 1000)

    pad = int(PAD_TO_S * SAMPLE_RATE) - len(waveform)
    if pad > 0:
        waveform = np.pad(waveform, (0, pad))

    lang_tag = _WHISPER_LANG.get(language)
    if language == "nan":
        # ★台語用 Breeze-ASR-26，但它的語言標籤仍是 chinese★
        #   Whisper 的標籤集合裡沒有台語（§6.3.1）。Breeze 是在 whisper
        #   架構上微調的，推論時仍以 chinese 為標籤，輸出的是華語漢字轉寫。
        lang_tag = "chinese"

    report(40, f"辨識中（{real_duration_ms / 1000:.0f} 秒音訊）")
    inputs = processor(waveform, sampling_rate=SAMPLE_RATE, return_tensors="pt",
                       truncation=False, padding="longest",
                       return_attention_mask=True).to(device, dtype)

    gen_kwargs: dict[str, Any] = {
        "task": "transcribe",
        "return_timestamps": True,
        "return_segments": True,
        # ★關掉「以前文為條件」★ 開著的話一旦幻覺出一句，後面會順著它繼續編，
        #   在歌曲的長間奏處特別容易整段跑掉。
        "condition_on_prev_tokens": False,
        "temperature": TEMPERATURE_FALLBACK,
        "no_speech_threshold": NO_SPEECH_THRESHOLD,
        "logprob_threshold": LOGPROB_THRESHOLD,
        "compression_ratio_threshold": COMPRESSION_RATIO_THRESHOLD,
    }
    if lang_tag:
        gen_kwargs["language"] = lang_tag

    with torch.no_grad():
        out = model.generate(**inputs, **gen_kwargs)

    report(85, "整理轉寫結果")
    # 幻覺過濾要用「未補靜音之前」的真實波形算能量
    # 與 firered／qwen 共用同一支峰值算法（2026-10-22 /simplify：原本這裡另抄一份）
    from app.core.providers.local.vocal_segment import peaks_of  # noqa: PLC0415
    peaks = peaks_of(waveform[: int(real_duration_ms / 1000 * SAMPLE_RATE)])
    lines, dropped = _to_lines(out, processor, real_duration_ms, peaks)

    stats = {
        "model": asr_id,
        "repo": repo,
        "device": device,
        "language_used": lang_tag or "auto",
        "raw_segments": _segment_count(out),
        "lines": len(lines),
        "dropped_segments": len(dropped),
        "dropped": dropped,
        "audio_ms": real_duration_ms,
    }

    doc = LyricsDoc(
        song=SongInfo(language=language),
        source=LyricsSource(
            type="asr",
            matched_by=asr_id,
            # ★Whisper 的 segment 時間戳就是行級錨點★
            had_line_anchors=any(l.has_timing for l in lines),
            had_word_anchors=False,   # segment 級，不到逐字
        ),
        singers=list(DEFAULT_SINGERS),
        lines=lines,
    )

    # 釋放（§9.1.3）—— 順序不可調換
    import gc  # noqa: PLC0415
    del out, inputs, model, processor, waveform
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()
    return doc, stats


def _segments_of(out: Any) -> list[dict[str, Any]]:
    """從 generate 的回傳取出 segment 清單。取不到回空。"""
    try:
        segs = out["segments"]
    except (TypeError, KeyError, IndexError):
        return []
    # long-form 的回傳是「每個 batch 一份 segment 清單」，本專案 batch 恆為 1
    return list(segs[0]) if segs else []


def _segment_count(out: Any) -> int:
    return len(_segments_of(out))


def _to_lines(out: Any, processor: Any, real_duration_ms: int,
              peaks: Any = None) -> tuple[list[Line], list[dict[str, Any]]]:
    """把 `generate(return_segments=True)` 的輸出轉成 `Line[]`。

    回傳 (行清單, 被丟棄的段落)。丟棄清單要回報給使用者 —— 靜靜刪掉
    模型的輸出，出問題時完全無從追查。

    ★超出真實音訊長度的 segment 一律丟棄★
      短音訊會被補靜音撐過 30 秒門檻（見 PAD_TO_S），而 Whisper 會對靜音
      產生幻覺，補出來的那段常常冒出一句與歌曲無關的常見字串。
    """
    lines: list[Line] = []
    dropped: list[dict[str, Any]] = []
    full_window_ms = int(WINDOW_S * FULL_WINDOW_RATIO * 1000)

    def voiced_ratio(a_ms: int, b_ms: int) -> float | None:
        """該區間的人聲有聲比例；無波形資料或區間為空時回 None。

        ★抽成函式是因為切行後的每一行也要驗★ —— 整窗 segment 被切成多行
        之後，如果直接收下，就會繞過規則二。而「请不吝点赞 订阅 转发」那類
        幻覺的密度（0.67 字/秒）與慢板歌詞重疊，光靠內容判準分不開，
        真正分得開的是「它出現在尾奏、有聲比例 0.0%」。
        """
        if peaks is None or not len(peaks):
            return None
        a = int(a_ms / 1000 * PEAKS_PER_SECOND)
        b = min(int(b_ms / 1000 * PEAKS_PER_SECOND), len(peaks))
        if b <= a:
            return None
        return float((peaks[a:b] > VOICED_AMPLITUDE).mean())

    for seg in _segments_of(out):
        text = processor.tokenizer.decode(
            seg["tokens"], skip_special_tokens=True).strip()
        if not text:
            continue
        start_ms = int(float(seg["start"]) * 1000)
        end_ms = int(float(seg["end"]) * 1000)

        if start_ms >= real_duration_ms:
            dropped.append({"reason": "補靜音區", "text": text,
                            "start_ms": start_ms, "end_ms": end_ms})
            continue
        end_ms = min(end_ms, real_duration_ms)

        # 規則三：文字密度過高 → 時間戳與字數不成比例（見上方方框說明）
        #   ★放在最前面★ 這是三條規則裡最明確的異常：不必看內容、不必看能量，
        #   單看「這段時間塞得下這麼多字嗎」就能判定。
        compact_all = text.replace(" ", "")
        dur_all_s = (end_ms - start_ms) / 1000
        if dur_all_s > 0 and compact_all:
            density_all = len(compact_all) / dur_all_s
            if density_all > MAX_DENSITY:
                dropped.append({
                    "reason": f"{density_all:.0f} 字/秒，時間戳與字數不成比例"
                              f"（實測真實上限 3.3 字/秒）",
                    "text": text, "start_ms": start_ms, "end_ms": end_ms})
                continue

        # 規則一：整段佔滿一個 30 秒視窗 —— 但**長度不是唯一判準**，
        #   還要看內容是不是稀疏／高度重複（理由見檔頭的方框說明）
        if end_ms - start_ms >= full_window_ms:
            compact = text.replace(" ", "")
            dur_s = (end_ms - start_ms) / 1000
            density = len(compact) / dur_s if dur_s > 0 else 0.0
            uniq = len(set(compact)) / len(compact) if compact else 0.0
            if uniq < MIN_UNIQUE_RATIO or density < MIN_WINDOW_DENSITY:
                dropped.append({
                    "reason": f"整窗且內容稀疏（相異字 {uniq:.0%}、{density:.1f} 字/秒）",
                    "text": text, "start_ms": start_ms, "end_ms": end_ms})
                continue

            # 有真實內容 → 依 Whisper 自己的空格斷句切成多行。
            #   ★時間只求大致對，不求精準★ 逐字時間由 S6 強制對齊重算，
            #   這裡給的只是讓 S6 有行級錨點可用的起點。
            parts = [p for p in text.split() if p]
            if len(parts) > 1:
                total = sum(len(p) for p in parts)
                cur = start_ms
                for i, p in enumerate(parts):
                    # 最後一段直接收在 end_ms，避免整數除法累積的誤差留下空隙
                    e = end_ms if i == len(parts) - 1 else \
                        min(cur + int((end_ms - start_ms) * len(p) / total), end_ms)
                    if e > cur:
                        # ★切出來的行一樣要過規則二★ 否則會繞過人聲能量檢查，
                        #   放行「请不吝点赞 订阅 转发」那類落在尾奏的幻覺
                        r = voiced_ratio(cur, e)
                        if r is not None and r < MIN_VOICED_RATIO:
                            dropped.append({
                                "reason": f"人聲能量僅 {r:.0%}（疑似幻覺）",
                                "text": p, "start_ms": cur, "end_ms": e})
                        else:
                            lines.append(Line(index=len(lines), text=p,
                                              start_ms=cur, end_ms=e))
                    cur = e
                continue
            # 切不開（整段沒有空格）→ 落到下面當成單行處理

        # 規則二：人聲能量比例過低 → 那段沒有人在唱
        ratio = voiced_ratio(start_ms, end_ms)
        if ratio is not None and ratio < MIN_VOICED_RATIO:
            dropped.append({"reason": f"人聲能量僅 {ratio:.0%}（疑似幻覺）",
                            "text": text, "start_ms": start_ms, "end_ms": end_ms})
            continue

        lines.append(Line(index=len(lines), text=text,
                          start_ms=start_ms, end_ms=max(end_ms, start_ms)))

    # 結束時間若沒有超過開始（Whisper 偶爾會吐同值），用下一行的開始補
    for cur, nxt in zip(lines, lines[1:]):
        if cur.end_ms <= cur.start_ms:
            cur.end_ms = nxt.start_ms
    return lines, dropped
