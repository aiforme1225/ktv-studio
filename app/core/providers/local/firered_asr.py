"""FireRedASR-AED 語音辨識（規格書 §6.3 旗艦檔位）。

★只在 GPU 子行程中被 import★

小米 FireRedASR-AED-L，1.1B 參數的 Conformer encoder + Transformer decoder。
官方明載具備**歌唱歌詞辨識**能力，這正是本專案的場景 —— Whisper 系模型
沒有在歌唱資料上訓練過，實測幻覺率明顯偏高（見 `whisper_asr.py` 的
幻覺過濾說明）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 這個模型不吐時間戳，架構上與 Whisper 完全不同 ★★                       ║
║                                                                          ║
║ Whisper 的 `generate(return_segments=True)` 直接給出行級時間戳；          ║
║ FireRedASR-AED 的 `transcribe()` 只回 token 序列 —— **沒有任何時間資訊**， ║
║ 也不吐標點、不斷行。一段音訊進去，一整串文字出來。                        ║
║                                                                          ║
║ 所以「行」的邊界必須由我們自己決定：先切段，再逐段辨識，                  ║
║ **一段就是一行**，段落的起訖時間就是該行的粗略時間。                      ║
║                                                                          ║
║ 這樣做的品質不會比 Whisper 差 —— §6.4 的行級錨點仍然存在（來自切段），    ║
║ 而 S6 的逐字對齊本來就會把行內每個字重新定位。                            ║
╚══════════════════════════════════════════════════════════════════════════╝

──────────────────────────────────────────────────────────────────────────
★為什麼裝 PyPI 的 `fireredasr` 而不是官方 repo★（2026-09-06 實測比對）

  官方 repo 是 https://github.com/FireRedTeam/FireRedASR ，PyPI 上的
  `fireredasr` 0.0.2 是 pengzhendong 的重打包。**模型權重兩邊都是官方的**
  （HuggingFace `FireRedTeam/FireRedASR-AED-L`），差別只在程式碼來源。

  官方 repo **沒有 setup.py／pyproject.toml**，`pip install` 裝不了，
  也沒有 `__init__.py`（它設計成從 repo 根目錄跑腳本，不是當套件用）。
  要用就得把整包複製進本 repo 自行維護。

  重打包版動過 `conformer_encoder.py`：subsampling 後的長度從算術式
  `(L-3)//2+1` 改成切片 `x_mask[:, :, :-2:2]`，mask dtype 從 bool 改成
  uint8。**這是模型核心，不能靠「看起來像格式化」就放行**，所以實測比對：

    同一首歌的 5 個片段（4.4s / 4.6s / 7.9s / 3.8s / 59.0s）
      辨識文字        五段逐字完全相同
      encoder 輸出    形狀相同，mean/std 差異約 1e-5（fp16 捨入級）
      state_dict      兩邊都 strict 吻合
      唯一差異        官方的 mask 有效長度少 2 幀（序列尾端的邊界幀，
                      不影響結果 —— 連 59 秒長段的輸出都逐字相同）

  結論：實質等價，用能寫進 `pyproject.toml` 的那一份。
──────────────────────────────────────────────────────────────────────────

★安裝時必須 `--no-deps`★
  重打包版多宣告了 `modelscope`（阿里雲模型站）、`peft`、`cn2an` ——
  官方 requirements.txt 裡沒有 modelscope。這三個我們一個都用不到：

    modelscope  只被 `fireredasr/models/fireredasr.py` 用（從 ModelScope
                下載模型的便利層）。我們改從 HuggingFace 抓，完全繞過該檔案。
    peft        只被 LLM 版（FireRedASR-LLM）用，AED 版用不到。
    cn2an       只被 `utils/wer.py`（評測腳本）用。

  真正需要的執行期相依只有 `kaldiio`、`kaldi_native_fbank`、`sentencepiece`
  —— 三個都是小套件，實測不動現有任何版本。

授權：Apache 2.0（程式與模型皆是），可自由使用，無 S6 預設對齊模型
      那種 CC-BY-NC 的非商業限制。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from app.core.models import DEFAULT_SINGERS, Line, LyricsDoc, LyricsSource, SongInfo
from app.core.providers.local.vocal_segment import DROP_BELOW_S, peaks_of, segment

SAMPLE_RATE = 16000
HF_REPO = "FireRedTeam/FireRedASR-AED-L"

# 只抓 AED 用得到的檔案。repo 裡沒有別的大檔，但明確列出比較不會在
# 上游新增檔案時多下載幾 GB。
HF_ALLOW = ["cmvn.ark", "dict.txt", "train_bpe1000.model", "model.pth.tar", "config.yaml"]

# ── 解碼參數（官方 README 對 AED 的建議值，不是預設值）─────────────────────
# 套件裡 `speech2text.py` 的 argparse 預設是 beam_size=1／smoothing=1.0／
# penalty=0.0，但官方 README 明確另外列了一組建議值。用建議值。
BEAM_SIZE = 3
NBEST = 1
DECODE_MAX_LEN = 0        # 0 = 不限，由模型自行決定何時輸出 EOS
SOFTMAX_SMOOTHING = 1.25
AED_LENGTH_PENALTY = 0.6
EOS_PENALTY = 1.0

# ── 切段（共用模組）────────────────────────────────────────────────────────
#
# ╔══════════════════════════════════════════════════════════════════════╗
# ║ ★★ 官方明載的輸入長度限制 ★★（README「Input Length Limitations」）    ║
# ║                                                                      ║
# ║   ≤  60 秒   正常                                                    ║
# ║   >  60 秒   may cause hallucination issues（會開始幻覺）             ║
# ║   > 200 秒   trigger positional encoding errors（直接報錯）           ║
# ║                                                                      ║
# ║ 一首歌 4–5 分鐘，**整首丟進去必定觸發第三條**。切段不是最佳化，       ║
# ║ 是這個模型能用的前提。                                                ║
# ╚══════════════════════════════════════════════════════════════════════╝
#
# 切段參數與其實測校準紀錄見 `vocal_segment.py` —— 那些常數是共用的，
# Qwen3-ASR 也走同一套（同樣不吐時間戳，需求一模一樣）。本模組用預設的
# 12 秒上限，遠低於官方的 60 秒門檻，非常安全。

# ★Kaldi fbank 吃的是 int16 範圍，不是 [-1, 1]★（2026-09-06 實測）
#
#   `kaldi_native_fbank` 沿用 Kaldi 的傳統，波形數值以 ±32768 為範圍。
#   套件自己的路徑是 `kaldiio.load_mat(wav_path)`，讀 16-bit PCM WAV
#   **回傳 int16 array**，所以它從來不需要處理這件事。
#
#   我們不能走那條路 —— 那要求傳「路徑字串」進 C++ 層，而本專案的路徑
#   從根目錄起就是中文（§9.1.7）。我們在 Python 層讀成 float32 [-1,1]
#   再餵 `KaldifeatFbank((sr, array))`，就必須自己乘回來。
#
#   ★漏乘不會報錯，只會靜靜地全錯★ 實測以 kaldiio 路徑為基準：
#     直接餵 float [-1,1]   特徵平均絕對誤差 3.043（完全不同的東西）
#     乘 32768 後再餵       特徵平均絕對誤差 0.104（僅剩量化差異）
KALDI_SCALE = 32768.0


def is_supported_language(language: str) -> bool:
    """FireRedASR-AED 是華語模型（`models_registry.yaml` 的 languages: [zh]）。

    訓練語料以中文為主、含中英夾雜，對純英／日／韓歌沒有優勢。
    台語另有 Breeze-ASR-26 強制覆寫（§6.3），不會走到這裡。
    """
    return language in ("zh", "auto", "")


def transcribe(vocals: Path, asr_id: str, language: str,
               report: Callable[[float, str], None]) -> tuple[LyricsDoc, dict[str, Any]]:
    """對 `vocals.flac` 轉寫，回傳 (LyricsDoc, 統計)。

    簽章與 `whisper_asr.transcribe()` 完全相同 —— `s5_asr.run()` 依模型代號
    在兩者之間分派，其餘流程（繁簡轉換、中繼資料、gaps）兩條路共用。

    ★一律對分離後的人聲軌辨識，不對原曲★（§6.3 結尾）伴奏會嚴重干擾辨識率，
    而且這裡的切段直接建立在「人聲軌上有能量＝有人在唱」這個前提上。
    """
    import time  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    import torch  # noqa: PLC0415

    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415

    device = "cuda" if torch.cuda.is_available() else "cpu"

    report(8, f"載入 FireRedASR-AED（{device}）")
    model, tokenizer, fbank, cmvn = _load(device)

    report(22, "讀取人聲軌")
    # ★不要把路徑字串交給 C++ 層★ 中文路徑會開檔失敗（§9.1.7），
    #   `load_audio_16k_mono` 在 Python 層讀檔，只把 array 交出去。
    waveform = load_audio_16k_mono(vocals).squeeze().cpu().numpy().astype("float32")
    duration_ms = int(len(waveform) / SAMPLE_RATE * 1000)

    report(28, "切段（能量法＋能量谷細分）")
    peaks = peaks_of(waveform)
    segments = segment(peaks)
    if not segments:
        # 整首都在門檻以下 —— 人聲軌是空的（S3 分離失敗，或本來就是純伴奏）
        return _empty_doc(language, asr_id, duration_ms, "人聲軌上偵測不到任何有聲區間")

    report(32, f"辨識中（{len(segments)} 段，共 {duration_ms / 1000:.0f} 秒音訊）")
    lines: list[Line] = []
    dropped: list[dict[str, Any]] = []
    t0 = time.time()

    for i, (start_ms, end_ms) in enumerate(segments):
        text = _transcribe_one(model, tokenizer, fbank, cmvn, waveform,
                               start_ms, end_ms, device)
        # 進度 32→88 之間線性推進，讓長歌也有持續回饋
        report(32 + 56 * (i + 1) / len(segments),
               f"辨識中 {i + 1}/{len(segments)} 段")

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
            type="asr",
            matched_by=asr_id,
            # ★行級錨點來自切段，不是模型★ 這是與 Whisper 路徑最大的不同，
            #   但對 S6 而言效果一樣：都有行級錨點可用（§6.4 的最大槓桿）。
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
        "language_used": language,
        "raw_segments": len(segments),
        "lines": len(lines),
        "dropped_segments": len(dropped),
        "dropped": dropped,
        "audio_ms": duration_ms,
        "decode_s": round(elapsed, 1),
        "rtf": round(elapsed / (duration_ms / 1000), 4) if duration_ms else None,
        "beam_size": BEAM_SIZE,
    }

    # 釋放（§9.1.3）—— 順序不可調換
    import gc  # noqa: PLC0415
    del model, tokenizer, fbank, cmvn, waveform, peaks
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()
    return doc, stats


# ── 模型載入 ──────────────────────────────────────────────────────────────
def _load(device: str):
    """下載並建立模型、tokenizer、特徵抽取器。"""
    import torch  # noqa: PLC0415
    from huggingface_hub import snapshot_download  # noqa: PLC0415

    # ★只 import 這三個子模組，不碰 `fireredasr.models.fireredasr`★
    #   那個檔案頂層有 `from modelscope import snapshot_download`，
    #   import 它就會 ModuleNotFoundError（我們刻意沒裝 modelscope）。
    #   它提供的只是「從 ModelScope 下載 + 包一層 transcribe」的便利層，
    #   我們自己從 HuggingFace 抓，那層完全不需要。
    from fireredasr.data.asr_feat import CMVN, KaldifeatFbank  # noqa: PLC0415
    from fireredasr.models.fireredasr_aed import FireRedAsrAed  # noqa: PLC0415
    from fireredasr.tokenizer.aed_tokenizer import (  # noqa: PLC0415
        ChineseCharEnglishSpmTokenizer,
    )

    # ★模型走 HF 預設快取，不放進 AI模型/★
    #   AI模型/ 是中文路徑，而 §9.1.7 記載 C++ 層在 Windows 用窄字元 fopen，
    #   中文路徑會拋 Illegal byte sequence。這裡尤其重要 —— sentencepiece
    #   的 `sp.Load()` 與 kaldiio 的 cmvn 讀取都吃路徑字串。
    #   HF 快取在 %USERPROFILE%\.cache\huggingface，是純 ASCII 路徑。
    #   S5 的 Whisper 路徑與 S6 的對齊模型都是這樣處理，這裡保持一致。
    # ★版本鎖定★ 見 model_lock.revision_kwargs：沒鎖時展開出來是空的。
    from app.core import model_lock  # noqa: PLC0415

    model_dir = Path(snapshot_download(
        HF_REPO, allow_patterns=HF_ALLOW,
        **model_lock.revision_kwargs_for_repo(HF_REPO)))

    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ weights_only=False 是必要的，不是偷懶 ★★（torch 2.6 起）        ║
    # ║                                                                  ║
    # ║ torch 2.6 把 `torch.load` 的 weights_only 預設從 False 改成 True。 ║
    # ║ 這個 checkpoint 除了 `model_state_dict` 還存了一個                ║
    # ║ `args`（argparse.Namespace）—— 建模型時要用它。純權重載入器      ║
    # ║ 不允許還原任意類別，會拋 UnpicklingError 而完全載不進來。          ║
    # ║                                                                  ║
    # ║ 這個檔案來自官方 HuggingFace repo（Apache 2.0），來源可信。        ║
    # ╚══════════════════════════════════════════════════════════════════╝
    with open(model_dir / "model.pth.tar", "rb") as fh:
        pkg = torch.load(fh, map_location="cpu", weights_only=False)

    model = FireRedAsrAed.from_args(pkg["args"])
    model.load_state_dict(pkg["model_state_dict"], strict=True)
    model.eval()

    # ★CPU 必須用 fp32★ 1.1B 參數 fp16 在 CPU 上不但沒有加速，
    #   部分算子根本沒有 half 實作，會直接拋 RuntimeError。
    if device == "cuda":
        model = model.half().cuda()   # 實測峰值 3.04 GB，RTX 3050 8GB 綽綽有餘
    else:
        model = model.float()

    tokenizer = ChineseCharEnglishSpmTokenizer(
        str(model_dir / "dict.txt"), str(model_dir / "train_bpe1000.model"))
    fbank = KaldifeatFbank(num_mel_bins=80, frame_length=25, frame_shift=10, dither=0.0)
    cmvn = CMVN(str(model_dir / "cmvn.ark"))
    return model, tokenizer, fbank, cmvn


def _transcribe_one(model, tokenizer, fbank, cmvn, waveform,
                    start_ms: int, end_ms: int, device: str) -> str:
    """辨識單一段落，回傳文字（已去除頭尾空白）。"""
    import torch  # noqa: PLC0415

    chunk = waveform[int(start_ms / 1000 * SAMPLE_RATE):int(end_ms / 1000 * SAMPLE_RATE)]
    if len(chunk) < SAMPLE_RATE // 10:      # 短於 0.1 秒連一幀 fbank 都算不出來
        return ""

    feat = cmvn(fbank((SAMPLE_RATE, chunk * KALDI_SCALE)))   # ★見 KALDI_SCALE★
    if feat.shape[0] == 0:
        return ""

    feats = torch.from_numpy(feat).float().unsqueeze(0)
    lengths = torch.tensor([feat.shape[0]]).long()
    if device == "cuda":
        feats, lengths = feats.half().cuda(), lengths.cuda()

    with torch.no_grad():
        hyps = model.transcribe(feats, lengths, BEAM_SIZE, NBEST, DECODE_MAX_LEN,
                                SOFTMAX_SMOOTHING, AED_LENGTH_PENALTY, EOS_PENALTY)
    if not hyps or not hyps[0]:
        return ""
    ids = [int(t) for t in hyps[0][0]["yseq"].cpu()]
    return tokenizer.detokenize(ids).strip()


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
