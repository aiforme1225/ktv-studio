"""ctc-forced-aligner 對齊器（規格書 §6.4 第 2 款，平衡檔位預設）。

★只在 GPU 子行程中被 import★

授權注意：程式為 BSD，但**預設模型 `MahmoudAshraf/mms-300m-1130-forced-aligner`
是 CC-BY-NC 4.0（僅限非商業）**。本專案定位為個人本機使用，符合授權範圍；
日後若有商業用途須更換模型。此限制須在 Web UI 模型選單旁以提示文字標明。
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Callable

from app.core.models import LyricsDoc, Word
from app.core.pipeline.s6_align import tokenize

# ctc-forced-aligner 用 ISO-639-3 語言碼
_ISO3 = {"zh": "zho", "nan": "nan", "yue": "yue", "en": "eng", "ja": "jpn", "ko": "kor",
         "auto": "zho"}

SAMPLE_RATE = 16000   # 對齊模型固定吃 16 kHz


def _iso3(language: str) -> str:
    return _ISO3.get(language, "zho")


# 對齊模型的 HF repo。★與 models_registry.yaml 的 ctc_forced_aligner 同一個★
ALIGNER_REPO = "MahmoudAshraf/mms-300m-1130-forced-aligner"


def _load_model(device: str, dtype):
    """載入對齊模型與 tokenizer，並套用 `models.lock.json` 鎖定的版本。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼不直接用 ctc_forced_aligner.load_alignment_model() ★★       ║
    ║                                                                      ║
    ║ 它的簽章只有 `device` / `model_path` / `attn_implementation` /       ║
    ║ `dtype`，**沒有 `revision`**（見套件的 `alignment_utils.py`），所以   ║
    ║ `models.lock.json` 鎖定的版本根本傳不進去 —— 上游 repo 一動，下一次   ║
    ║ 製作就會自動換版本。而那個函式的內容就是下面這兩行，照抄並補上        ║
    ║ `**rev`，是讓鎖定真正生效的最小改動。                                 ║
    ║                                                                      ║
    ║ ★`word_delimiter_token=None` 不可省★ 這正是上游 2026-04-15 那筆      ║
    ║   「Remove word delimiter」commit 的對應設定。少了它，tokenizer 會把  ║
    ║   詞界符號當成一般 token，切出來的數量與 emissions 對不上。          ║
    ║                                                                      ║
    ║ ★不做成「鎖了才走這條」★ 兩條路會各自演化，而差異只在極少數情況下    ║
    ║   才看得出來（正是本專案吃過虧的那種缺陷形狀）。永遠走同一條。        ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    from transformers import AutoModelForCTC, AutoTokenizer  # noqa: PLC0415

    from app.core import model_lock  # noqa: PLC0415

    rev = model_lock.revision_kwargs_for_repo(ALIGNER_REPO)
    model = (AutoModelForCTC.from_pretrained(ALIGNER_REPO, dtype=dtype, **rev)
             .to(device).eval())
    tokenizer = AutoTokenizer.from_pretrained(
        ALIGNER_REPO, word_delimiter_token=None, **rev)
    return model, tokenizer


def align_document(doc: LyricsDoc, vocals: Path, model_dir: Path, language: str,
                   has_anchors: bool,
                   report: Callable[[float, str], None],
                   *, anchor_lag: int = 0) -> dict[str, Any]:
    """把 `doc.lines[].words[]` 填上逐字時間。就地修改 doc。"""
    import torch  # noqa: PLC0415
    from ctc_forced_aligner import (  # noqa: PLC0415
        generate_emissions,
        get_alignments,
        get_spans,
        postprocess_results,
        preprocess_text,
    )

    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    report(45, f"載入對齊模型（{device}）")
    model, tokenizer = _load_model(device, dtype)

    # ★不用 ctc_forced_aligner.load_audio()★ —— 它把路徑字串交給 C++ 層開檔，
    # 中文路徑會拋「Illegal byte sequence」。改在 Python 層讀成 tensor。
    waveform = load_audio_16k_mono(vocals).to(device=model.device, dtype=model.dtype)
    lang = _iso3(language)

    stats = {"mode": "line_anchored" if has_anchors else "whole_file",
             "aligned_lines": 0, "failed_lines": 0, "device": device}

    stats["anchor_lag_ms"] = anchor_lag
    if has_anchors:
        _align_by_line(doc, waveform, model, tokenizer, lang, stats, report,
                       generate_emissions, get_alignments, get_spans,
                       postprocess_results, preprocess_text,
                       anchor_lag=anchor_lag)
    else:
        _align_whole(doc, waveform, model, tokenizer, lang, stats, report,
                     generate_emissions, get_alignments, get_spans,
                     postprocess_results, preprocess_text)

    # 釋放（§9.1.3）—— 順序不可調換
    import gc  # noqa: PLC0415
    del model, tokenizer, waveform
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()
    return stats


def _mean_score(results: list[dict]) -> float:
    """這次解碼的整體把握程度。分數是 CTC 的平均對數機率，越接近 0 越好。"""
    vals = [r["score"] for r in results if r.get("score") is not None]
    return sum(vals) / len(vals) if vals else float("-inf")


def ctc_label_count(tokens: list[str], tokenizer) -> int:
    """`get_alignments` 實際送進 C++ 的標籤數 —— ★是字母數，不是詞數★。

    它把每個詞（"q i n"、"<star>"）用空白拆開、逐個查字典，所以「親」是 3 個、
    英文 "remember" 是 8 個。這裡照它的做法數，不另外估。
    """
    vocab = {k.lower(): v for k, v in tokenizer.get_vocab().items()}
    vocab["<star>"] = len(vocab)
    return sum(1 for c in " ".join(tokens).split(" ") if c in vocab)


def safe_get_alignments(emissions, tokens: list[str], tokenizer, get_alignments):
    """呼叫 `get_alignments` 之前，用**實際的**格數與字母數擋掉會讓 C++ 寫壞記憶體的輸入。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 這是 0xC0000374（堆積損毀）的根因 ★★（2026-10-02 查出）          ║
    ║                                                                      ║
    ║ `forced_align` 的 C++ 實作沒有邊界檢查：格數只比字母數多一點時就會   ║
    ║ 寫壞記憶體，行程直接消失（換 CPU 也一樣 —— 跟 CUDA 無關）。合成資料  ║
    ║ 實測 1.0～1.1 倍必崩、1.3 倍以上正常；真實的模型輸出比較尖銳，1.5 倍  ║
    ║ 仍崩過（〈蒲公英的約定〉用 navi0105 對齊後，少寫偵測把一段 6 行的   ║
    ║ 候選歌詞送進 8.9 秒的空洞：446 格、294 個字母）。                    ║
    ║                                                                      ║
    ║ 原本的防線用「詞數」估：中文一個詞約 2 個字母還算接近，**歌詞夾英文**║
    ║ 時一個詞有 5～8 個字母，防線嚴重低估，就把會崩的輸入放進去了。       ║
    ║                                                                      ║
    ║ ★要求格數 ≥ 2 × 字母數 ＋ 1★（CTC 每個字母之間都插空白的最壞情況）。 ║
    ║   正常的行完全不受影響：人工標注的行時間，99% 的行是 3.7 倍以上；    ║
    ║   擋下來的只會是真的塞不下的（拋 ValueError，呼叫端走既有的退路）。  ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    need = 2 * ctc_label_count(tokens, tokenizer) + 1
    if emissions.shape[0] < need:
        raise ValueError(f"音訊 {emissions.shape[0]} 格塞不下 {need} 格的對齊需求")
    return get_alignments(emissions, tokens, tokenizer)


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 最後一個字後面也放一個 <star>（2026-10-09，參考 karaoke-jp）★★         ║
# ║                                                                          ║
# ║ `preprocess_text` 預設（star_frequency="segment"）只在**每個詞前面**放    ║
# ║ <star>，最後一個字後面沒有。尾端沒有歌詞的聲音（尾奏哼唱、和聲、分離殘    ║
# ║ 留）就只能跟 blank 搶 —— 而 blank 在有聲的格子上常輸給像母音的後驗機率，  ║
# ║ 最後一個字的結尾於是被一路拖到音訊尾端。這正是 2026-09-07 修過的「尾字    ║
# ║ 被丟到音訊最尾端」：當時是事後用 `_pull_in_orphans` 補救，這裡從源頭讓    ║
# ║ 那段聲音有東西可以認領。                                                 ║
# ║ ★<star> 只吸收聲音、不產生時間★ postprocess_results 會略過它，回傳的     ║
# ║   字數與順序完全不變（呼叫端靠索引對回 words）。                         ║
# ╚══════════════════════════════════════════════════════════════════════════╝
TRAILING_STAR = True


def _run_aligner(chunk, model, tokenizer, text: str, lang: str,
                 generate_emissions, get_alignments, get_spans,
                 postprocess_results, preprocess_text,
                 *, alt_text: str | None = None,
                 stats: dict | None = None) -> list[dict]:
    """對一段音訊 ＋ 一段文字做對齊，回傳 [{text, start, end, score}, ...]（秒）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ alt_text：同一份 emissions 解碼兩次，取比較有把握的那個 ★★       ║
    ║                                                                      ║
    ║ 台語歌用的（見 app/core/tailo.py）：uroman 把漢字一律讀國語音，       ║
    ║ 所以台語歌送進去的音素是錯的。`alt_text` 是同一行的**台羅**版本。     ║
    ║                                                                      ║
    ║ ★貴的是 emissions，不是解碼★ `generate_emissions` 是模型前向         ║
    ║   （整個 S6 的時間幾乎都在這裡），而 `get_alignments` 只是在同一張    ║
    ║   機率矩陣上跑 Viterbi。所以第二次解碼**幾乎免費** —— 這是這個做法    ║
    ║   能成立的關鍵，也是為什麼不必另外載入第二個模型。                    ║
    ║                                                                      ║
    ║ ★逐行各自決定，不是整首二選一★ 實測台語歌常國台語混唱               ║
    ║   （〈若是月亮還沒來〉主歌國語、副歌台語）。逐行比分數，國語句自然    ║
    ║   會選中 uroman，台語句自然會選中台羅，不必事先標記哪一行是什麼語言。 ║
    ║                                                                      ║
    ║ ★台羅那一路必須 romanize=False★ 它已經是羅馬字了，再過一次 uroman    ║
    ║   會把它當成外文再轉一次。                                           ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    emissions, stride = generate_emissions(model, chunk, batch_size=1)

    def _decode(t: str, romanize: bool) -> list[dict]:
        tokens_starred, text_starred = preprocess_text(
            t, romanize=romanize, language=lang)
        if TRAILING_STAR:
            tokens_starred = [*tokens_starred, "<star>"]
            text_starred = [*text_starred, "<star>"]
        segments, scores, blank = safe_get_alignments(emissions, tokens_starred, tokenizer,
                                                      get_alignments)
        spans = get_spans(tokens_starred, segments, blank)
        return postprocess_results(text_starred, spans, stride, scores)

    primary = _decode(text, True)
    if not alt_text:
        return primary
    try:
        alt = _decode(alt_text, False)
    except Exception:  # noqa: BLE001 — 台羅那一路失敗就當它不存在
        if stats is not None:
            stats["tailo_failed"] = stats.get("tailo_failed", 0) + 1
        return primary

    # ★字數不同就不能比★ `_fill_words` 是按索引取結果的，長度不一致會整行錯位。
    #   tailo.romanize_line 已經保證長度相同，這裡是最後一道防線。
    if len(alt) != len(primary):
        if stats is not None:
            stats["tailo_failed"] = stats.get("tailo_failed", 0) + 1
        return primary

    # ★評估用：強制採用替代拼音★（2026-10-11 量粵拼時加；只認環境變數，正式流程不設）
    #   用來回答「分數高的那個，時間真的比較準嗎」—— 兩者不一定一致
    if os.environ.get("KTV_FORCE_ALT_ROMANIZATION") == "1":
        if stats is not None:
            stats["tailo_lines"] = stats.get("tailo_lines", 0) + 1
        return alt
    if _mean_score(alt) > _mean_score(primary):
        if stats is not None:
            stats["tailo_lines"] = stats.get("tailo_lines", 0) + 1
        return alt
    if stats is not None:
        stats["uroman_lines"] = stats.get("uroman_lines", 0) + 1
    return primary


def _uroman_tokens(toks: list[str], lang: str, preprocess_text) -> list[str] | None:
    """拿這些對齊單元的 uroman 羅馬化（＝改版前送進模型的東西）。

    給整首對齊那一路混搭用：轉不出台羅的行得先自己 uroman 好，才能與台羅的
    行拼成一份、以 `romanize=False` 一次送出。

    ★去掉字母之間的空白★ `preprocess_text` 回傳的是 `"w u"` 這種拆開的形式，
      而 `romanize=False` 那條路自己會再拆一次（`" ".join(list(word))`），
      不先併回去就會變成 `"w   u"`。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 空的羅馬化一定要補掉 ★★（2026-09-27 實測抓到）                    ║
    ║                                                                      ║
    ║ uroman 把「一」轉成**空字串**（它當成數字處理掉了）。空字串在          ║
    ║ `" ".join()` 之後就是多餘的空白，`split_text` 一收就把那個 token      ║
    ║ **整個吃掉** —— 實測〈不潮不用花錢〉389 個字變成 387，長度一對不上，  ║
    ║ 整首的台羅就被安全閘擋掉了。                                          ║
    ║                                                                      ║
    ║ ★uroman 原本那條路沒事★ 它是「一個 token 一個列表項」，空字串照樣     ║
    ║   佔著位置；只有「拼成字串再重切」這條路會出事。                      ║
    ║                                                                      ║
    ║ 補的方式是拿台羅的單字讀音（「一」→ tsit）—— 那個字本來就有音，       ║
    ║ 只是 uroman 不給。補不到就回傳 None，呼叫端放棄台羅（不硬湊）。       ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    starred, _ = preprocess_text(" ".join(toks), romanize=True, language=lang)
    out = [t.replace(" ", "") for t in starred if t != "<star>"]
    if len(out) != len(toks):
        return None
    if all(out):
        return out
    # 補空的那幾個字：用這首歌的語言的拼音（台語台羅、粵語粵拼）
    mod = _romanizer(lang)
    if mod is None:
        return None
    for i, v in enumerate(out):
        if v:
            continue
        fb = mod.romanize_line(toks[i])
        if not fb or not fb[0]:
            return None
        out[i] = fb[0]
    return out


def _tailo_text(line_text: str, lang: str) -> str | None:
    """台語歌才算台羅；其餘語言一律回 None（行為與改版前完全相同）。

    ★只對 `nan` 生效★ 使用者的歌大部分是國語，那條路一個位元都不該變。
    """
    if lang != "nan":
        return None
    from app.core import tailo  # noqa: PLC0415 — 只有台語歌才付出 import 成本

    toks = tailo.romanize_line(line_text)
    return " ".join(toks) if toks else None


# ★走替代拼音的語言★（2026-10-11 加粵語）uroman 對漢字一律讀國語音，
#   這兩種語言的音素因此是錯的，各自換成自己的拼音再多解碼一次（逐行取分數高的）。
ALT_ROMANIZATION_LANGS = frozenset({"nan", "yue"})


def _romanizer(lang: str):
    """這個語言的「漢字 → 拼音」模組（nan：台羅；yue：粵拼）；其餘語言 None。"""
    if lang == "nan":
        from app.core import tailo  # noqa: PLC0415
        return tailo
    if lang == "yue":
        from app.core import jyutping  # noqa: PLC0415
        return jyutping
    return None


def _alt_text(line_text: str, lang: str) -> str | None:
    """台語走台羅、粵語走粵拼；其餘語言一律回 None（國語那條路一個位元都不變）。"""
    if lang == "nan":
        return _tailo_text(line_text, lang)
    mod = _romanizer(lang)
    if mod is None:
        return None
    toks = mod.romanize_line(line_text)
    return " ".join(toks) if toks else None


def _even_words(line) -> list[Word]:
    """對齊不出來時的退路：把字**平均攤在該行的時間區間**上。

    ★不能只給 confidence=0 就算了★
    `Word` 的 start_ms／end_ms 預設都是 0，而 `build_karaoke_tokens()` 是
    直接讀這兩個欄位算 `\\kf` 長度的。全部留 0 的話，每個字都會拿到
    `\\kf0` —— 整行在畫面出現的**瞬間就全部變色**，看起來像已經唱完了，
    比沒有逐字效果還糟。

    平均分配至少讓掃光以正確的速度走完整行。字級位置是估的（信心度標 0，
    字幕時間軸頁會標成待確認），但視覺上是對的。
    """
    toks = tokenize(line.text)
    if not toks:
        return []
    span = max(line.end_ms - line.start_ms, 0)
    if span <= 0:                       # 連行級時間都沒有，只能全 0
        return [Word(text=t, confidence=0.0) for t in toks]
    step = span / len(toks)
    return [Word(text=t, confidence=0.0,
                 start_ms=int(line.start_ms + step * i),
                 end_ms=int(line.start_ms + step * (i + 1)))
            for i, t in enumerate(toks)]


def _fill_words(line, results: list[dict], offset_ms: int) -> None:
    """把對齊結果寫回 line.words。**locked 的字不覆蓋**（§4.7）。"""
    tokens = tokenize(line.text)
    existing = {i: w for i, w in enumerate(line.words) if w.locked}

    words: list[Word] = []
    for i, tok in enumerate(tokens):
        if i in existing:
            words.append(existing[i])       # 使用者調過的，原封不動帶過
            continue
        r = results[i] if i < len(results) else None
        if r is None:
            words.append(Word(text=tok, confidence=0.0))
            continue
        words.append(Word(
            text=tok,
            start_ms=offset_ms + int(r["start"] * 1000),
            end_ms=offset_ms + int(r["end"] * 1000),
            confidence=_score_to_confidence(r.get("score")),
        ))
    _backfill_untimed(words, line)
    line.words = words


def _backfill_untimed(words: list[Word], line) -> None:
    """補上沒拿到結果的字的時間（就地修改）。

    ★同一個坑的第二種形狀★
    CTC 偶爾會回傳比字數少的結果（尾端幾個字沒對到）。那幾個字的
    start_ms／end_ms 留在預設的 0，`build_karaoke_tokens()` 就會給它們
    `{BS}{BS}kf0` —— 在畫面出現的瞬間就變色。整行被擋下時會這樣，
    **只漏掉幾個字時也會這樣**，所以兩邊都要補。

    做法：尾端漏掉的字平均攤在「最後一個有時間的字」到「行末」之間；
    中間漏掉的字貼著前一個字（零長度），讓掃光直接跳過去。
    """
    timed = [i for i, w in enumerate(words) if w.end_ms > 0]
    if not timed or len(timed) == len(words):
        return

    last = timed[-1]
    tail = list(range(last + 1, len(words)))
    if tail:
        start = words[last].end_ms
        span = max(line.end_ms - start, len(tail) * 60)   # 至少每字 60ms
        step = span / len(tail)
        for k, i in enumerate(tail):
            words[i].start_ms = int(start + step * k)
            words[i].end_ms = int(start + step * (k + 1))

    for i in range(last):                       # 中間漏掉的
        if words[i].end_ms == 0:
            prev_end = words[i - 1].end_ms if i else words[timed[0]].start_ms
            words[i].start_ms = prev_end
            words[i].end_ms = prev_end


def _score_to_confidence(score: Any) -> float:
    """把 CTC 的平均對數機率轉成 0–1 的信心度。

    ★`postprocess_results` 回傳的 `score` 是 `scores[...].mean()`，
      而 `scores` 來自 CTC forced alignment —— 那是**對數機率，恆為負值**
      （越接近 0 越有信心）。★

    直接 `max(score, 0.0)` 會把每一個字都壓成 0，讓 §7.3 的低信心度標註
    完全失效 —— 而且不會報錯，只會安靜地把整首歌標成「全部可疑」。
    正確做法是取指數還原成機率。
    """
    if score is None:
        return 0.0
    try:
        v = float(score)
    except (TypeError, ValueError):
        return 0.0
    # 已經是 0–1 的機率就直接用；負值視為對數機率
    prob = v if 0.0 <= v <= 1.0 else math.exp(v)
    return round(min(max(prob, 0.0), 1.0), 3)


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 音訊太短塞不下那麼多字時，CTC 會讓整個行程當掉 ★★（2026-09-07 實測）  ║
# ║                                                                          ║
# ║ CTC 對齊的硬性前提是「音訊幀數 ≥ token 數」—— 它要在 token 之間插入      ║
# ║ blank，最壞情況需要 2N+1 幀。幀數不足時動態規劃無解，而                   ║
# ║ ctc-forced-aligner 是在**原生層**炸掉的：                                 ║
# ║                                                                          ║
# ║   · 不是 Python 例外，下面那圈 try/except **完全攔不到**                  ║
# ║   · 整個子行程直接消失（退出碼 127），Queue 裡什麼都沒留下               ║
# ║   · 上層只看得到「子行程異常結束，無回報」，完全查不出是哪一行           ║
# ║                                                                          ║
# ║ 實測《告白氣球》的和聲行 —— LRCLIB 把括號行的時間戳擠在一起：            ║
# ║     行37  209650–209940ms（**290ms**） 「(親愛的 愛上你 從那天起)」14 字 ║
# ║     行38  209940–210510ms（  570ms）  「(甜蜜的很輕易)」          8 字   ║
# ║                                                                          ║
# ║ 所以必須**在呼叫對齊器之前**擋掉，不能靠事後捕捉。                        ║
# ╚══════════════════════════════════════════════════════════════════════════╝
# 模型的輸出幀距（wav2vec2 系列固定 20ms／幀）。
CTC_STRIDE_MS = 20
# 安全係數：CTC 最壞需要 2N+1 幀（token 與 blank 交錯），再乘餘裕。
#
# ★餘裕要留夠，因為失敗一次就會毀掉整首★（2026-09-07 實測）
#   一開始用 1.15，實測《告白氣球》的和聲行「(親愛的 別任性 你的眼睛)」
#   有 48 幀、需求 47 幀 —— **只差一幀就放行**，然後：
#     · 它自己在 CTC kernel 裡出錯，拋出 Python 例外被下面的 try 攔下
#     · 但 **CUDA context 已經壞了**，下一行（4576ms、參數完全正常）
#       一送進去就整個行程消失
#   所以真正崩掉的那一行看起來毫無問題，查起來完全找不到頭緒。
#   邊界值必須留足餘裕，不能踩線放行。
CTC_FRAME_SAFETY = 1.5

# ★不能用「中文字數」估 token 數★（2026-09-07 實測）
#   `preprocess_text(romanize=True)` 會先把中文轉成拼音再切 token ——
#   「親」→ `qin` 就是 3 個。10 個中文字實際上是三、四十個 CTC token，
#   用字數估會嚴重低估，門檻等於沒設（實測 590ms／10 字仍然 segfault）。
#   所以直接呼叫對齊器自己的 preprocess_text 拿真實數量，不要猜。


def line_window_ms(timed: list, n: int, anchor_lag: int = 0) -> tuple[int, int]:
    """第 n 行（`timed` 是有行時間的那些行）的對齊搜尋窗口 (起 ms, 訖 ms)。

    ★從 `_align_by_line` 原樣抽出來的，行為完全不變★（2026-09-30）
    可選對齊器 navi0105（`navi_aligner.py`）逐行對齊時要用**同一套**規則 ——
    兩份實作遲早漂移，而漂移的症狀（行與行互相重疊、整首逐句落後）
    正是下面兩個方框花了兩輪才修掉的。

    ★前一行必須已經對齊完★ 前緣要夾在「前一行實際對齊到的字尾」，
    所以呼叫端必須依序逐行呼叫、每行對完才換下一行。
    """
    line = timed[n]
    total = len(timed)
    # ★窗口前緣要涵蓋真正的起唱點★
    #   原本固定往前開 150ms，理由是「LRC 的行首時間戳常常比實際起唱
    #   早一點點」—— 實測**反過來**：LRCLIB 的錨點系統性偏晚（〈告白
    #   氣球〉中位 +910ms），150ms 的餘裕根本搆不到人真正開口的地方，
    #   CTC 只好把整行的字往後擠。`anchor_lag` 就是量出來的偏移量，
    #   多留 200ms 緩衝。見 s6_align.estimate_anchor_lag。
    head_ms = 150 + (anchor_lag + 200 if anchor_lag else 0)
    lo_ms = line.start_ms - head_ms
    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ 放寬前緣不可以吃進前一行 ★★（2026-09-19 使用者回報）           ║
    # ║                                                                  ║
    # ║ 上面那段為了搆到起唱點，把前緣往前開了 `150 + lag + 200` ——      ║
    # ║ 而後緣是 `end + 150`。兩者相加，**相鄰兩行的窗口重疊了 1.4 秒**： ║
    # ║ CTC 於是把兩行的字排進同一段音訊，結果是行與行的時間互相重疊。   ║
    # ║                                                                  ║
    # ║ 實測（掃全部工作區）：★只有「有行錨點」的歌會重疊★ ——           ║
    # ║   屋頂 32 行（最多 −0.94s）、嘉賓 24 行、堅持 33 行（−1.44s）；  ║
    # ║   沒有行錨點的歌一行都沒有（整首對齊，字本來就依序）。           ║
    # ║ 使用者看到的症狀：**第一句還沒唱完，第二句就開始掃字**，         ║
    # ║ 而被擠到後面的那幾個字在時間軸上細到幾乎看不見（100ms）。        ║
    # ║                                                                  ║
    # ║ ★下界要取「前一行對齊後的真實結束」★ 不是 `prev.end_ms`：       ║
    # ║   `timed` 是 doc.lines 的參照，而 `_fill_words` **只寫**         ║
    # ║   `line.words`，**不回寫 line.start_ms／end_ms** —— 拿           ║
    # ║   `prev.end_ms` 比到的是 LRC 的原始行邊界，而字早就被對到邊界    ║
    # ║   外面去了（〈堅持〉第 0 行：邊界 37.60s，字對到 37.75s），      ║
    # ║   ★第一版就是這樣失效的，33 處重疊一處都沒少★。                 ║
    # ║   前一行的字實際停在哪，只有 `words[-1].end_ms` 知道。           ║
    # ║                                                                  ║
    # ║ 前一行整行都沒對到（words 全空）時才退回用錨點推估：錨點是整首   ║
    # ║ 系統性偏晚 `lag` 的，真實結束就在 `end − lag` 附近。             ║
    # ╚══════════════════════════════════════════════════════════════════╝
    if n > 0:
        prev = timed[n - 1]
        prev_end = max((w.end_ms for w in prev.words if w.end_ms), default=0)
        if not prev_end:
            prev_end = prev.end_ms - (anchor_lag or 0)
        lo_ms = max(lo_ms, prev_end)
    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ 後緣也不可以吃進下一行 ★★（2026-09-20 使用者回報）             ║
    # ║                                                                  ║
    # ║ 後緣是 `line.end_ms + 150`，而 `end_ms` 來自 LRC ——「下一行的     ║
    # ║ 錨點」。錨點整首偏晚 `anchor_lag` 時，下一行的**真實**起唱點早在  ║
    # ║ `next.start_ms - lag` 就到了，窗口卻一路開到 `next.start_ms+150`，║
    # ║ **涵蓋了下一行人聲的開頭**。                                      ║
    # ║                                                                  ║
    # ║ 實測〈若是月亮還沒來〉（lag 1140ms）：第 0 行窗口開到 9.4s，而第  ║
    # ║ 1 行的人聲 8.25s 就開始 —— CTC 把第 0 行的末字「岸」對到 9.28s，  ║
    # ║ 佔掉第 1 行的人聲，第 1 行只好往後排，**整首逐句落後**。          ║
    # ║                                                                  ║
    # ║ ★與前緣的修正對稱，但只能用錨點推估★ 前緣夾得住「前一行實際     ║
    # ║ 對齊到的字尾」，後緣沒有這種東西可用 —— 下一行還沒對齊。          ║
    # ║                                                                  ║
    # ║ ★夾了還有空間才夾★ 錨點重疊嚴重時（cap 落在本行起點之前），      ║
    # ║ 夾下去會讓窗口塌掉，那還不如維持原樣讓 CTC 自己判斷。            ║
    # ╚══════════════════════════════════════════════════════════════════╝
    hi_ms = line.end_ms + 150
    if anchor_lag and n + 1 < total:
        cap = timed[n + 1].start_ms - anchor_lag
        if cap > line.start_ms:
            hi_ms = min(hi_ms, cap)
    return lo_ms, hi_ms


def _align_by_line(doc: LyricsDoc, waveform, model, tokenizer, lang: str,
                   stats: dict, report, *aligner_fns, anchor_lag: int = 0) -> None:
    """★行級錨定：把長音檔切成「一行一小段」分別對齊★（§6.4）

    這是對齊品質的最大槓桿 —— 同時提升準確度並降低顯存需求：
      · 準確度：模型只需在 3–6 秒的窗口內找 8 個字，而不是在 5 分鐘裡找 300 個
      · 顯存：emission 矩陣的大小與音訊長度成正比
    """
    timed = [l for l in doc.lines if l.has_timing]
    total = len(timed)

    for n, line in enumerate(timed):
        if n % 5 == 0:
            report(45 + 40 * n / max(total, 1), f"對齊第 {n+1}/{total} 行")

        lo_ms, hi_ms = line_window_ms(timed, n, anchor_lag)
        s = max(int(lo_ms * SAMPLE_RATE / 1000), 0)
        e = min(int(hi_ms * SAMPLE_RATE / 1000), waveform.shape[-1])
        if e <= s:
            stats["failed_lines"] += 1
            continue

        # ★幀數不夠就別送進去★ 送進去會讓整個行程當掉，而且是攔不到的
        #   原生崩潰（見檔頭 CTC_STRIDE_MS 那段的說明）。
        toks = tokenize(line.text)
        avail_ms = (e - s) * 1000 / SAMPLE_RATE
        frames = avail_ms / CTC_STRIDE_MS
        # ★數字母，不是數詞★（2026-10-02）原本是 len(preprocess_text(...)[0])，
        #   那是「詞」的個數 —— 英文一個詞就有 5～8 個字母，防線會嚴重低估。
        #   這裡只是提早擋、記進 too_short；真正的防線在 safe_get_alignments。
        try:
            preprocess_text = aligner_fns[4]   # 順序見 align_document 的呼叫
            n_ctc = ctc_label_count(preprocess_text(" ".join(toks), romanize=True,
                                                    language=lang)[0], tokenizer)
        except Exception:  # noqa: BLE001 — 估不出來就退回保守估計，總比不擋好
            n_ctc = len(toks) * 8
        if n_ctc and frames < (2 * n_ctc + 1) * CTC_FRAME_SAFETY:
            line.words = _even_words(line)
            stats["failed_lines"] += 1
            stats.setdefault("too_short", []).append(
                {"index": line.index, "text": line.text[:24],
                 "ms": round(avail_ms), "ctc_tokens": n_ctc,
                 "need_ms": round((2 * n_ctc + 1) * CTC_FRAME_SAFETY * CTC_STRIDE_MS)})
            continue

        try:
            # ★必須先斷詞再用空白串起來★
            # 中文句子沒有字間空白，preprocess_text 只會依現有空白切分 ——
            # 直接丟 line.text（「街燈一盞一盞亮起來 我們慢慢走回家」）只會得到
            # **2 個 token** 而不是 12 個字，於是每行只有前兩個字對得到時間。
            results = _run_aligner(waveform[s:e], model, tokenizer,
                                   " ".join(tokenize(line.text)), lang, *aligner_fns,
                                   alt_text=_alt_text(line.text, lang), stats=stats)
            _fill_words(line, results, offset_ms=int(s * 1000 / SAMPLE_RATE))
            stats["aligned_lines"] += 1
        except Exception:  # noqa: BLE001 — 單行失敗不該讓整首停下
            line.words = _even_words(line)
            stats["failed_lines"] += 1


def _align_whole(doc: LyricsDoc, waveform, model, tokenizer, lang: str,
                 stats: dict, report, *aligner_fns) -> None:
    """沒有行級錨點時，整首一次對齊再切回各行。

    準確度明顯不如行級錨定 —— 模型要在整首歌裡找數百個字的位置，
    一旦中間對錯就會連鎖歪掉。這是「純文字歌詞」路徑的固有代價。
    """
    report(50, "整首對齊（無行級錨點，準確度較低）")
    per_line = [tokenize(l.text) for l in doc.lines]
    flat = [t for toks in per_line for t in toks]
    if not flat:
        return

    # ★整首那一路也要給台羅★ 逐行版本有 alt_text，這裡沒有的話，查不到
    #   行錨點的台語歌（最需要幫忙的那種）反而享受不到。
    #   整首只能整份換：任何一行轉不出來就全部退回 uroman。
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 整首那一路：逐行混搭台羅與 uroman，不可以全有全無 ★★             ║
    # ║                                                                      ║
    # ║ 第一版寫成「任一行轉不出台羅就整首放棄」，實測立刻失效：台羅覆蓋率    ║
    # ║ 約 95%，一首 40 行的歌幾乎必然有一行轉不出來 —— 於是**整首都用不到**。 ║
    # ║ 而沒有行錨點的歌（`_align_whole` 就是為它們存在的）正是最需要幫忙的： ║
    # ║ 實測〈不潮不用花錢〉沒有行錨點，低信心度 39.6%，是五首裡最差的。      ║
    # ║                                                                      ║
    # ║ ★整首只能一次送出一種 romanize 旗標★ 所以轉不出台羅的行要**自己先    ║
    # ║   用 uroman 轉好**，與台羅的行拼在一起，整份以 romanize=False 送出。  ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    # `aligner_fns` 的順序見 align_document 的呼叫：
    #   generate_emissions, get_alignments, get_spans, postprocess_results, preprocess_text
    preprocess_text = aligner_fns[4]
    alt_flat: list[str] = []
    has_tailo = False
    for line in doc.lines:
        toks = tokenize(line.text)
        if not toks:
            continue
        tl = _alt_text(line.text, lang)
        if tl:
            alt_flat.extend(tl.split(" "))
            has_tailo = True
        else:
            ur = _uroman_tokens(toks, lang, preprocess_text)
            if ur is None:          # 補不到就整首放棄台羅（見 _uroman_tokens）
                has_tailo = False
                break
            alt_flat.extend(ur)
    # ★長度必須與 flat 完全相同★ `_fill_words` 是按索引取結果的
    alt_text = " ".join(alt_flat) if has_tailo and len(alt_flat) == len(flat) else None
    results = _run_aligner(waveform, model, tokenizer, " ".join(flat), lang,
                           *aligner_fns, alt_text=alt_text, stats=stats)

    cursor = 0
    for line, toks in zip(doc.lines, per_line):
        chunk = results[cursor:cursor + len(toks)]
        cursor += len(toks)
        _fill_words(line, chunk, offset_ms=0)
        if chunk:
            line.start_ms = line.words[0].start_ms
            line.end_ms = line.words[-1].end_ms
            stats["aligned_lines"] += 1
        else:
            stats["failed_lines"] += 1


# ── 逐句打點的修正（§6.4.18，2026-10-02）──────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 為什麼不直接把打點當成 LRC 行錨點逐句對齊 ★★（基準模擬實測）          ║
# ║                                                                          ║
# ║ 直覺做法是「打點＝自己做的 LRC」，走 `_align_by_line`。但拿人工標注的句  ║
# ║ 首當作**完美**打點去模擬，結果反而比整首對齊差（國語起點 MAE 47→83ms、    ║
# ║ 台語 143→168ms）。兩個原因：                                             ║
# ║   ① 每句的搜尋範圍延伸到下一句開頭，而句子前面沒有「下一句的字」擋著，  ║
# ║     最後一個字被推到範圍尾端（晚 1～3 秒）                                ║
# ║   ② 每句各自切一小段音訊算模型輸出，前後文不足，句首字系統性晚約 0.16 秒 ║
# ║                                                                          ║
# ║ 所以改成：★模型輸出整首算一次★（保留前後文），只在**解碼**時用打點限制  ║
# ║ 範圍，並把★下一句的第一個字放進去當擋板★（解完丟掉），尾字就不會被推走。║
# ║ 而且★只修正跟打點對不上的句子★（「偏差」模式）—— 整首對齊本來就對的句子 ║
# ║ 原封不動。完美打點的模擬：國語 47.4→47.4（整首對齊本來就準）、台語        ║
# ║ 142.8→86.3（起點）、189→137（結束）。                                    ║
# ╚══════════════════════════════════════════════════════════════════════════╝
TAP_HEAD_MS = 300            # 打點往前多留多少（校準過的打點仍有約 ±60ms 的誤差）
TAP_DEVIATION_MS = 300       # 「偏差」模式：句首與打點差超過這個值才重對
TAP_GUARD_TAIL_MS = 600      # 擋板（下一句第一個字）要有地方放
TAP_MAX_WINDOW_MS = 30_000   # 一句的搜尋範圍上限（最後一句、或下一句離很遠時）


def _decode_slice(em, stride: float, tokenizer, text: str, alt: str | None, lang: str,
                  get_alignments, get_spans, postprocess_results, preprocess_text) -> list[dict]:
    """在一段 emissions 上解碼（與 `_run_aligner` 同一套：uroman／台羅取分數高的）。"""
    def one(t: str, romanize: bool) -> list[dict]:
        ts, tx = preprocess_text(t, romanize=romanize, language=lang)
        seg, sc, blank = safe_get_alignments(em, ts, tokenizer, get_alignments)
        return postprocess_results(tx, get_spans(ts, seg, blank), stride, sc)

    best = one(text, True)
    if alt:
        try:
            a = one(alt, False)
            if len(a) == len(best) and _mean_score(a) > _mean_score(best):
                best = a
        except Exception:  # noqa: BLE001 — 台羅那一路失敗就當它不存在
            pass
    return best


def _first_start(line) -> int | None:
    return next((w.start_ms for w in line.words if w.end_ms > w.start_ms), None)


def correct_by_taps(doc: LyricsDoc, vocals: Path, language: str,
                    report: Callable[[float, str], None], *,
                    indices: set[int] | None = None, force: bool = False) -> dict[str, Any]:
    """依逐句打點（`line.tap_start_ms`）修正句子。就地修改 doc。

    · `force=False`（偏差模式）：句首與打點差超過 `TAP_DEVIATION_MS` 才重對 ——
      S6 每次都會跑這一步，「打點」因此是持久的約束，重跑對齊不會被蓋回去。
    · `force=True`（強制模式）：使用者在時間軸頁指定重打的句子，一律重對。
      ★呼叫端要在後處理之後鎖定這些字★（s6_align.run_taps）—— 使用者明確要求
      過，之後的偏差模式不可以把它改回去；但鎖早了長音補償會跳過它們。
    · `indices`：只處理這幾句（None＝所有有打點的句子）。
    · ★整句都鎖定的句子不碰★ 那是逐字打點（或手動調好）的結果。
    """
    targets = [l for l in doc.lines
               if l.tap_start_ms is not None and l.words
               and (indices is None or l.index in indices)
               and not all(w.locked for w in l.words)]
    stats: dict[str, Any] = {"realigned": [], "kept": [], "failed": []}
    if not targets:
        return stats
    if not force:
        need = [l for l in targets
                if (fs := _first_start(l)) is None or abs(fs - l.tap_start_ms) > TAP_DEVIATION_MS]
        stats["kept"] = [l.index for l in targets if l not in need]
        targets = need
        if not targets:
            return stats

    import torch  # noqa: PLC0415
    from ctc_forced_aligner import (  # noqa: PLC0415
        generate_emissions, get_alignments, get_spans, postprocess_results, preprocess_text)

    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    report(10, f"載入對齊模型（{device}）")
    model, tokenizer = _load_model(device, dtype)
    waveform = load_audio_16k_mono(vocals).to(device=model.device, dtype=model.dtype)
    report(30, "計算整首的模型輸出")
    em, stride = generate_emissions(model, waveform, batch_size=1)
    lang = _iso3(language)
    fns = (get_alignments, get_spans, postprocess_results, preprocess_text)

    lines = doc.lines
    pos = {id(l): k for k, l in enumerate(lines)}
    duration = doc.duration_ms or int(waveform.shape[-1] * 1000 / SAMPLE_RATE)
    for n, line in enumerate(targets):
        report(40 + 50 * n / len(targets), f"重對第 {line.index + 1} 句")
        tap = line.tap_start_ms
        k = pos[id(line)]
        toks = tokenize(line.text)
        if not toks:
            continue
        # 前緣：打點往前留 TAP_HEAD_MS，但不吃進上一句的字（上一句的字蓋過打點
        #   時以打點為準 —— 上一句多半才是錯的那個）
        lo = tap - TAP_HEAD_MS
        prev = next((lines[j] for j in range(k - 1, -1, -1) if lines[j].words), None)
        if prev is not None:
            pe = max((w.end_ms for w in prev.words if w.end_ms > w.start_ms), default=0)
            if pe:
                lo = max(lo, min(pe, tap - 40))
        # 後緣：下一句的開頭（有打點用打點），並把下一句第一個字放進來當擋板
        nxt = next((lines[j] for j in range(k + 1, len(lines)) if lines[j].words), None)
        ns = None
        if nxt is not None:
            ns = nxt.tap_start_ms if nxt.tap_start_ms is not None else _first_start(nxt)
        guard: list[str] = []
        if ns is not None and ns > tap:
            guard = tokenize(nxt.text)[:1]
            hi = ns + TAP_GUARD_TAIL_MS
        else:
            hi = duration
        hi = min(hi, tap + TAP_MAX_WINDOW_MS, duration)
        f0 = max(int(lo / stride), 0)
        f1 = min(int(hi / stride), em.shape[0])
        alt = None
        if lang in ALT_ROMANIZATION_LANGS:
            a1 = _alt_text(line.text, lang)
            a2 = _alt_text(nxt.text, lang) if guard else ""
            if a1 and (not guard or a2):
                alt = a1 + ((" " + a2.split(" ")[0]) if guard else "")
        try:
            res = _decode_slice(em[f0:f1], stride, tokenizer, " ".join(toks + guard), alt,
                                lang, *fns)
        except Exception as exc:  # noqa: BLE001 — 一句失敗不擋其他句
            stats["failed"].append({"index": line.index, "reason": f"{type(exc).__name__}: {exc}"[:160]})
            continue
        # ★字級聲部要帶過去★ `_fill_words` 會換成全新的 Word，而使用者可能在時間軸頁
        #   右鍵把某幾個字標成別的聲部（接唱句）—— 重對的是時間，不是誰唱的。
        #   字數對不上（改過字）就不帶，免得聲部錯位到別的字上。
        singers = ([w.singer for w in line.words]
                   if len(line.words) == len(toks) else None)
        _fill_words(line, res[:len(toks)], offset_ms=int(f0 * stride))
        if singers is not None and len(line.words) == len(singers):
            for w, sg in zip(line.words, singers):
                w.singer = sg
        # ★不在這裡鎖定★ 鎖定的字會被長音補償與起音吸附跳過 —— 強制模式的
        #   鎖定要等後處理做完（見 s6_align.run_taps）。
        line.start_ms = line.words[0].start_ms
        line.end_ms = line.words[-1].end_ms
        stats["realigned"].append(line.index)

    import gc  # noqa: PLC0415

    del model, tokenizer, waveform, em
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()
    return stats
