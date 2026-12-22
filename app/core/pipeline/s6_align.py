"""S6｜逐字強制對齊（規格書 §4.7）。

★本模組只在 GPU 子行程中被 import★（見 `app/core/gpu_worker.py`）

輸入：`vocals.flac` ＋ `lyrics.json`（僅文字，或含行級錨點）
輸出：`lyrics.json`（完整逐字時間軸）＋ `waveform.json`

流程：
  1. VAD 切段          Silero，找出人聲活動區間，同時產出 gaps
  2. 波形擷取          waveform.json（vocals.flac 會在 S9 被刪，必須另存）
  3. 行級錨定          有 LRC 時間戳就把長音檔切成「一行一段」的小任務
  4. 逐字對齊          呼叫對齊模型
  5. 後處理            去重疊、時長上下限、首字不早於 VAD 起點
  6. 保留手動編輯      locked=True 的字時間戳原封不動帶過
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any, Callable

from app.core.audio import extract_waveform, peaks_to_segments
from app.core.models import Gap, Line, LyricsDoc, Word
from app.core.fsutil import atomic_write_text

# 後處理界限（§4.7）
MIN_WORD_MS = 80
MAX_WORD_MS = 6000

# 一行歌詞的合理上限。超過就是對齊把它放到錯的音訊視窗去對了
# —— 實測被污染的《告白氣球》有三行落在 56–145 秒。
# 取 30 秒：最長的抒情長句也遠短於此。
MAX_LINE_MS = 30_000
LINE_HEAD_TOLERANCE_MS = 200   # 每行首字不得早於該行 VAD 區間起點 - 200ms

# 行錨點偏移的偵測參數（見 estimate_anchor_lag）
LAG_SEARCH_BACK_MS = 1500      # 從錨點往前找多久的起唱點
LAG_SEARCH_FWD_MS = 800        # 往後找多久（錨點偏早時用得到）
LAG_MIN_SAMPLES = 5            # 配對到這麼多行才算數，否則不動
LAG_MIN_MS = 200               # 小於這個量級不值得動，量測誤差就有這麼大
LAG_MAX_MS = 2000              # 超過這個量級八成是配對錯了，不要盲目信任
DEFAULT_MIN_GAP_MS = 5000

# 長音補償（§4.7）—— 見 stretch_sustained
SUSTAIN_THRESHOLD = 0.06       # 與 detect_vocal_segments 同一條能量門檻
SUSTAIN_SILENCE_MS = 150       # 連續低於門檻多久，才算「這個音真的收掉了」
SUSTAIN_MIN_GAIN_MS = 100      # 補不到這麼多就不動，避免無意義的微調
SUSTAIN_MAX_MS = 6000          # 單一字的硬上限

# 長音收掉的相對判準：能量掉到「這個字自己的起音強度」的這個比例以下，
# 就算收掉了。
#
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 固定的絕對門檻會被人聲分離的殘留騙掉 ★★（2026-09-08 使用者回報）      ║
# ║                                                                          ║
# ║ 舊版用 SUSTAIN_THRESHOLD（0.06，與 VAD 同一條線）判斷「這個音收了沒」。  ║
# ║ 但分離後的人聲軌上有樂器殘留，能量**根本不會掉到 0.06 以下** ——         ║
# ║ 於是 `_sustain_end` 一路走到上限，把每一行的**最後一個字**拉成幾秒到    ║
# ║ 十幾秒的假長音。                                                         ║
# ║                                                                          ║
# ║ 實測《藉口》：行7 末字 3.9 秒、行32 末字 4.5 秒、行16 末字 11.1 秒、     ║
# ║ 行33 末字 **18.3 秒** —— 而同一行前面的字都是 200–750ms 的正常值。      ║
# ║ 畫面上就是掃光爬在最後一個字上不動，使用者回報「歌詞與人聲對不起來」。  ║
# ║                                                                          ║
# ║ 這與 §4.7 已經記過的「殘留吃掉整段前奏」是同一個形狀：**在分離後的軌**  ║
# ║ **上用絕對門檻判斷有沒有聲音，一定會被殘留騙**。改成相對判準 ——        ║
# ║ 唱的音會衰減，殘留不會跟著衰減，所以「掉到自己起音的三成」這條線        ║
# ║ 對兩者都成立。                                                           ║
# ╚══════════════════════════════════════════════════════════════════════════╝
SUSTAIN_REL_DROP = 0.32

# ── 起音吸附（spectral flux）────────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 為什麼用頻譜變化，不用能量 ★★（2026-09-27，規格書 §6.4.6）           ║
# ║                                                                          ║
# ║ 本檔既有的吸附（_rescue_silent_words／stretch_sustained）都是看**能量**。 ║
# ║ 能量對「有沒有在唱」很靈，對「這個字從哪裡開始」卻很鈍 —— 連唱兩個字     ║
# ║ 中間能量根本不會掉下去，子音起音更是幾乎不帶能量。                        ║
# ║                                                                          ║
# ║ 頻譜變化（相鄰幀的頻譜差）量的是「音色換了沒有」，正好是字的交界。        ║
# ║ 依據：arXiv 2608.30823 在 NUS-48E 歌唱資料上，把起點吸到 ±30ms 內最強的  ║
# ║ 頻譜變化處（且該處夠顯著時），配合集成做到中位起音誤差 23ms。            ║
# ║                                                                          ║
# ║ ★窗口 ±30ms 是抄論文的，不是自己猜的★ 開太大會把字吸到隔壁字的起音。     ║
# ║ ★「夠顯著」才動★ 沒有明顯起音時（長拉音中段、氣音）強行吸附只會亂跑。    ║
# ╚══════════════════════════════════════════════════════════════════════════╝
ONSET_FPS = 100                # 起音包絡的解析度：10ms 一格（±30ms ＝ ±3 格）
ONSET_WINDOW_MS = 30           # 吸附搜尋半徑
ONSET_PROMINENCE = 1.8         # 峰值要高過鄰域中位數這麼多倍才算「夠顯著」
ONSET_CONTEXT_MS = 150         # 算鄰域中位數的範圍（單側）

# 一行之內，相鄰兩個字之間容許的最大空檔。
# 一行歌詞是一個樂句，中間換個氣頂多一兩秒 —— 超過這個數字就不是換氣，
# 是對齊器把那個字放到別的地方去了（見 _pull_in_orphans）。
MAX_INTRA_LINE_GAP_MS = 5000
ORPHAN_WORD_MS = 300           # 拉回來的字至少給這麼長，免得瞬間閃過
# 對齊器「放棄」的字長什麼樣（判斷被丟遠的是不是首字用，見 _pull_in_orphans）。
#   國語＋台語基準裡被丟遠的單字：信心度 0.00–0.06、時長 40–120ms；
#   整行都錯的前群是 0.15／0.16 —— 門檻取在兩者之間。
ORPHAN_GIVEUP_CONF = 0.10
ORPHAN_GIVEUP_MS = 120

# 中文以「單字」為對齊粒度、英文以「整個單字」為粒度（§4.7 步驟 4–5）
_CJK_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF),
               (0x20000, 0x2FA1F))
# ★網頁歌詞常見的符號也是分隔，不是「字」★（2026-10-17 使用者回報〈情深緣盡〉後全面檢查）
#   原本只有基本標點：彎引號 “”‘’、方括號【】［］、⦅⦆、♪、★、・、＊… 都被當成一個要唱的字
#   拿去對齊 —— 時間軸多出怪格子、整句被拖偏、信心度變低。後半段那串就是補上的。
#   ★前端 web/editor-lines.js 的 LYRIC_PUNCT 必須是同一組★（test_infocard_edit.py 會比對）
_PUNCT = set("　 ,.;:?!、，。；：？！「」『』（）()《》〈〉…—-～~\"'"
             "“”‘’【】〔〕［］[]{}｛｝⦅⦆｟｠〖〗〘〙・•·‧＊*／/|｜♪♫♬★☆♡♥※＃#＆&＠@＿_＋+＝=＜＞<>〜〝〞^")
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 看不見的字元也是分隔，不是「字」★★（2026-10-02 使用者回報〈若月亮沒來〉）║
# ║                                                                          ║
# ║ 從歌詞網站複製來的歌詞常夾著兩種看不見的東西：                            ║
# ║   · 各種 Unicode 空白（U+2002 半形全身空白、U+00A0 不斷行空白…）——        ║
# ║     不在 _PUNCT 裡，舊版把「風吹過山 船靠了岸」中間那格切成一個字，        ║
# ║     打點面板多一個空格子、S6 也多對一個假字                               ║
# ║   · U+2800 點字空白 —— 網站拿它假裝空行，它連空白都不算，整行變成一句     ║
# ║     「只有一個看不見的字」的歌詞                                          ║
# ║ 判準：_PUNCT ＋ 任何 isspace() 的字元 ＋ 下面這組看不見的填充字元。       ║
# ║ ★前端 editor.js 的 LYRIC_INVISIBLE 必須一模一樣★（test_lyrics_blanks.py） ║
# ╚══════════════════════════════════════════════════════════════════════════╝
_INVISIBLE = set("⠀ㅤᅟᅠ​‌‍⁠﻿­᠎")


def is_separator(ch: str) -> bool:
    """這個字元在斷詞時是分隔（不佔時間格）嗎：標點、空白、看不見的填充字元。"""
    return ch in _PUNCT or ch in _INVISIBLE or ch.isspace()


def is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _CJK_RANGES)


def tokenize_key(text: str) -> str:
    """比對「兩行是不是同一句」用的鍵：對齊單元接起來，空白標點不算、英文不分大小寫。

    ★用 tokenize() 而不是比原文★ 同一句副歌在歌詞裡常差一個空白或標點
      （「You name it, I have it」與「You name it,I have it」）。
    """
    return "".join(tokenize(text)).lower()


def tokenize(text: str) -> list[str]:
    """把一行歌詞切成對齊單元。

    ★中文按字、英文按整詞★（§4.7）
    英文單字不可拆成字母 —— 掃字掃到單字內部沒有意義，而且對齊模型
    本來就是以詞為單位輸出。標點不參與對齊、不佔時間格。

    「Oh baby 我愛你」→ ["Oh", "baby", "我", "愛", "你"]
    """
    tokens: list[str] = []
    buf = ""
    for ch in text:
        if is_separator(ch):
            if buf:
                tokens.append(buf)
                buf = ""
        elif is_cjk(ch):
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
        else:
            buf += ch
    if buf:
        tokens.append(buf)
    return tokens


# ── VAD ───────────────────────────────────────────────────────────────────
def detect_vocal_segments(audio_path: Path, work_dir: Path, *,
                          method: str = "energy", threshold: float = 0.06,
                          points_per_second: int = 50) -> list[tuple[int, int]]:
    """偵測人聲活動區間。**預設用能量法，不是語音 VAD。**

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼不用 Silero VAD 當預設 ★★（2026-09-04 實測）                 ║
    ║                                                                      ║
    ║ Silero VAD 是針對**說話**訓練的，對歌唱的長音、假音、氣音大量漏檢：    ║
    ║                                                                      ║
    ║   能量法（獨立基準）        人聲佔 68.1%   ← 流行歌的合理比例          ║
    ║   Silero VAD 門檻 0.5       人聲佔 29.7%   ← 漏掉一半以上              ║
    ║   Silero VAD 門檻 0.1       人聲佔 59.4%   ← 放寬到極限仍偏低          ║
    ║                                                                      ║
    ║ 後果不是「稍微不準」而是功能壞掉：實測 9 個間奏有 7 個誤判，          ║
    ║ 9 組倒數提示燈有 4 組亮在演唱中（該區能量比 96–100%）。               ║
    ║                                                                      ║
    ║ 關鍵在於**我們處理的是 S3 分離後的乾淨人聲軌** —— 上面「有能量」      ║
    ║ 就等於「有人在唱」，不需要判斷「這是不是語音」。語音 VAD 那層          ║
    ║ 額外的判斷在這裡只會幫倒忙。                                          ║
    ╚══════════════════════════════════════════════════════════════════════╝

    method: energy（預設）｜silero｜union（兩者聯集，最保守）
    """
    from app.core.audio import extract_waveform  # noqa: PLC0415

    wf_path = work_dir / "waveform.json"
    if not wf_path.exists():
        extract_waveform(audio_path, wf_path, points_per_second)
    peaks = json.loads(wf_path.read_text(encoding="utf-8"))["peaks"]

    energy = peaks_to_segments(peaks, points_per_second, threshold=threshold,
                               min_gap_ms=700, min_seg_ms=400)
    if method == "energy":
        return energy

    silero = run_silero_vad(audio_path)
    if method == "silero":
        return silero
    return _union(energy + silero)


def _union(segs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """合併重疊區間。"""
    out: list[list[int]] = []
    for s, e in sorted(segs):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def run_silero_vad(audio_path: Path) -> list[tuple[int, int]]:
    """Silero VAD，回傳人聲活動區間 [(start_ms, end_ms), ...]。

    ⚠️ 對歌唱漏檢嚴重，**不建議當預設**（見 `detect_vocal_segments`）。
    保留供說話類素材或交叉驗證使用。

    ★模型檔來自 pip 套件★ 不吃專案的 `AI模型/` 目錄 —— 見 `_locate_silero_jit()`。
      早期走 torch.hub 會在 `AI模型/輔助/` 下留一整包 repo（34 MB），那份
      已於 2026-09-14 清除，本函式與它無關。

    ★不用 torch.hub.load，也不用 silero_vad.load_silero_vad()★
      兩者最終都是 `torch.jit.load(路徑字串)`，而 PyTorch 的 C++ 層在
      Windows 用窄字元 fopen —— 本專案的中文路徑會直接讓它拋
      「Illegal byte sequence」。改用 Python 開檔 ＋ file object 載入，
      詳見 `app/core/audio.py` 的說明。
    """
    from silero_vad.utils_vad import get_speech_timestamps  # noqa: PLC0415

    from app.core.audio import load_audio_16k_mono, torch_load_unicode_safe  # noqa: PLC0415

    jit = _locate_silero_jit()
    model = torch_load_unicode_safe(jit, jit=True)
    model.eval()

    wav = load_audio_16k_mono(audio_path)   # Silero 只吃 16 kHz 單聲道
    stamps = get_speech_timestamps(wav, model, sampling_rate=16000,
                                   return_seconds=False)
    # Silero 回傳的是 16 kHz 的取樣點索引，除以 16 得毫秒
    return [(int(s["start"] / 16), int(s["end"] / 16)) for s in stamps]


def _locate_silero_jit() -> Path:
    """找出 silero-vad 套件內附的模型檔。"""
    import silero_vad  # noqa: PLC0415

    base = Path(silero_vad.__file__).parent / "data"
    for name in ("silero_vad.jit", "silero_vad_half.jit"):
        p = base / name
        if p.exists():
            return p
    raise FileNotFoundError(f"找不到 Silero VAD 模型檔（已找過 {base}）")


def gaps_from_vad(segments: list[tuple[int, int]], duration_ms: int,
                  min_gap_ms: int = DEFAULT_MIN_GAP_MS) -> list[Gap]:
    """從 VAD 區間算出間奏。比 S5 用行級錨點初判的版本準確。"""
    gaps: list[Gap] = []
    if not segments:
        return gaps

    if segments[0][0] >= min_gap_ms:
        gaps.append(Gap(start_ms=0, end_ms=segments[0][0],
                        duration_ms=segments[0][0], type="intro", countdown=True))
    for (_, prev_end), (next_start, _) in zip(segments, segments[1:]):
        d = next_start - prev_end
        if d >= min_gap_ms:
            gaps.append(Gap(start_ms=prev_end, end_ms=next_start,
                            duration_ms=d, type="interlude", countdown=True))
    if duration_ms:
        d = duration_ms - segments[-1][1]
        if d >= min_gap_ms:
            gaps.append(Gap(start_ms=segments[-1][1], end_ms=duration_ms,
                            duration_ms=d, type="outro", countdown=False))
    return gaps



# ── 被硬塞進一小段音訊的行（§6.4）────────────────────────────────────────
# ★三個特徵要一起出現才算★ 門檻取自〈夢中的情話〉的實測（30 行）：
#   標記第 0、11 行，第 0 行正是使用者指出的那一行；同一首的其他 28 行
#   （含幾個密度 ×1.46、×1.26 的短句）都沒被標到。
#   ★誤報面只有合成案例驗證過★ 見 scripts/test_crammed_lines.py ——
#   手上只剩這一首真實對齊資料，正常歌曲的誤報率還沒有第二首可以佐證。
CRAMMED_DENSITY_RATIO = 1.45     # 字密度 ≥ 全曲中位數的幾倍
CRAMMED_DURATION_RATIO = 0.7     # 行長度 ≤ 全曲中位數的幾倍
CRAMMED_MIN_LINES = 6            # 行數太少時中位數不穩，乾脆不判斷

# 「孤立行」的判準（見 detect_stranded_lines）。三個值都是拿工作區四首
# 真實的歌校準過的：只報〈可惜沒如果〉那一行，四首的間奏與尾奏全部不報。
STRANDED_GAP_RATIO = 15          # 裂縫 ≥ 全曲間隔中位數的幾倍
STRANDED_MIN_GAP_MS = 20_000     # 且至少要這麼久（快歌的中位數很小）
STRANDED_MAX_ISLAND = 1          # 裂縫某一側只剩幾行才算「孤島」
STRANDED_MIN_LINES = 6           # 同上：行數太少時中位數不穩
# 孤立行的「建議放回哪裡」（2026-10-21，〈開始懂了〉）：從錨點那一行往空白那一側，
#   把間隔小於這個值的人聲段串起來，串到的盡頭就是「有人聲、還沒有字幕」的開頭。
#   3 秒＝一般換氣與小過門的上限；更長的空白就是另一段（前奏、試聽片段）了。
STRANDED_CHAIN_GAP_MS = 3000
STRANDED_MIN_ROOM_MS = 1000      # 那一段沒字幕的人聲至少要這麼長，才給「移過去」的建議

# 「歌詞多貼了、這幾行沒唱」（2026-10-21，〈開始懂了〉）—— 見 detect_unsung_lines
UNSUNG_MIN_SILENT_MS = 2500      # 一行裡沒有人聲的部分至少這麼長
UNSUNG_SILENT_RATIO = 0.6        # 且佔這一行時間的這麼多


def detect_crammed_lines(lines: list[Line], low_confidence_threshold: float = 0.30,
                         ) -> list[dict[str, Any]]:
    """找出「字被擠在很短一段音訊裡」的行。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 這是三種行級錯法裡最嚴重的一種 ★★（2026-09-18 使用者回報）        ║
    ║                                                                      ║
    ║ 〈夢中的情話〉的前奏有一段 3.5 秒的和聲（或人聲分離的殘留），VAD 把   ║
    ║ 它當成人聲；而歌詞是純文字、沒有行級錨點可以把行釘回正確位置 ——      ║
    ║ 於是第一句 11 個字全被塞進那 3.5 秒，**後面每一句跟著往前挪一格**。   ║
    ║                                                                      ║
    ║ 使用者看到的症狀是「人聲還沒唱就出現歌詞」與「倒數結束後接的是第二    ║
    ║ 句」—— ★光看低信心度的統計數字完全猜不到會是這個症狀★，所以要單獨   ║
    ║ 檢出、單獨講，而且要講**症狀**不是講分數。                            ║
    ║                                                                      ║
    ║ ★不改資料★ 與 MAX_LINE_MS／行序倒退同一個原則：改了只是把錯誤藏起來，║
    ║ 而「該往後移多少」沒有可靠依據 —— 只報給使用者去字幕時間軸頁看。      ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ★用中位數不用平均★ 被塞爆的行本身就是極端值，平均會被它自己拉高，
      門檻跟著鬆掉 —— 要偵測的東西不可以參與決定門檻。
    """
    stats = []
    for l in lines:
        span = (l.end_ms - l.start_ms) / 1000
        if l.words and span > 0:
            stats.append((l, span, len(l.words) / span,
                          sum(w.confidence for w in l.words) / len(l.words)))
    if len(stats) < CRAMMED_MIN_LINES:
        return []

    med_dens = median(s[2] for s in stats)
    med_span = median(s[1] for s in stats)
    if med_dens <= 0 or med_span <= 0:
        return []

    out: list[dict[str, Any]] = []
    for l, span, dens, conf in stats:
        if (dens >= med_dens * CRAMMED_DENSITY_RATIO
                and span <= med_span * CRAMMED_DURATION_RATIO
                and conf < low_confidence_threshold):
            out.append({
                "index": l.index, "text": l.text[:24], "start_ms": l.start_ms,
                "words": len(l.words), "seconds": round(span, 1),
                "density": round(dens, 1), "median_density": round(med_dens, 1),
                "confidence": round(conf, 2)})
    return out


def mark_repeated(crammed: list[dict[str, Any]], lines: list[Line]) -> None:
    """在每個擠壓行上標 `repeated`：它的文字在歌詞裡出現不只一次（就地修改）。

    ★為什麼★（2026-09-30，§6.4.13）歌詞多寫一段重複時，多出來那段沒人唱，只好擠在
      剩下的時間裡 —— 擠壓行會是重複的句子。runner 據此把警告的原因講對。
    ★比對用 tokenize_key★ 同一句副歌常差一個空白或標點。
    """
    count = Counter(tokenize_key(l.text) for l in lines)
    by_index = {l.index: l for l in lines}
    for c in crammed:
        line = by_index.get(c["index"])
        c["repeated"] = bool(line) and count[tokenize_key(line.text)] > 1


def _silent_ms(start: int, end: int, segments: list[tuple[int, int]]) -> int:
    """[start, end) 裡沒有人聲的毫秒數（segments 是 detect_vocal_segments 的結果）。"""
    covered = sum(max(0, min(end, e) - max(start, s)) for s, e in segments)
    return max(0, (end - start) - covered)


def suggest_stranded_start(segments: list[tuple[int, int]], anchor_ms: int, bound_ms: int,
                           where: str) -> int | None:
    """孤立行該放回哪裡：錨點旁邊「有人聲、卻還沒有字幕」那一段的開頭；沒有就回 None。

    ★為什麼不直接建議錨點的時間★（2026-10-21 使用者回報〈開始懂了〉）
      第 1 行被對到 0:05（影片開頭的副歌試聽），第 2 行在 0:36 —— 舊版的警告說
      「把第 1 行拖到 0:36 附近」，但 0:36 是第 2 行自己的開頭；真正開唱是 0:29.5，
      0:29.5–0:36 這 6.5 秒有人聲卻沒字幕，那裡才是第 1 行的位置。

    where="after"：孤島在錨點前面（開頭那種）→ 從錨點的行首往前串人聲段，
      間隔 < STRANDED_CHAIN_GAP_MS 就算同一段，串到的最早起點就是建議位置。
    where="before"：孤島在錨點後面（結尾那種）→ 錨點行尾之後若人聲還在繼續，
      建議貼在行尾後面一點。
    bound_ms：孤島那一側的界線（不能越過孤立行原本的位置）。
    """
    segs = sorted(s for s in segments if s[1] > s[0])
    if where == "after":
        cur = anchor_ms
        for s, e in reversed(segs):
            if s >= cur:
                continue                       # 錨點之後的段不管
            if cur - e >= STRANDED_CHAIN_GAP_MS or e <= bound_ms:
                break                          # 隔太久（另一段）或越過孤島了
            cur = max(min(cur, s), bound_ms)
        return cur if anchor_ms - cur >= STRANDED_MIN_ROOM_MS else None
    cur = anchor_ms
    for s, e in segs:
        if e <= cur:
            continue
        if s - cur >= STRANDED_CHAIN_GAP_MS or s >= bound_ms:
            break
        cur = min(max(cur, e), bound_ms)
    if cur - anchor_ms < STRANDED_MIN_ROOM_MS:
        return None
    # ★錨點行尾還在一段人聲裡（人聲沒停、直接接下去）→ 貼在行尾後 0.2 秒★（2026-10-22 code-review）
    #   原本取「行尾 +0.2 秒之後的第一個人聲起點」，連著唱的時候會跳過緊接在後、沒字幕的那一段，
    #   落到下一次換氣之後（晚好幾秒）。不在人聲裡才找下一個起點
    if any(s <= anchor_ms < e for s, e in segs):
        return anchor_ms + 200
    nxt = next((s for s, e in segs if s > anchor_ms and s < cur), None)
    return nxt if nxt is not None else anchor_ms + 200


def detect_unsung_lines(lines: list[Line], segments: list[tuple[int, int]],
                        crammed: list[dict[str, Any]],
                        low_confidence_threshold: float = 0.30) -> list[dict[str, Any]]:
    """找出「歌詞多貼了、實際上沒唱」的行。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 〈開始懂了〉（2026-10-21 使用者回報）★★                           ║
    ║                                                                      ║
    ║ 貼的歌詞在第二段多了「我竟然沒有調頭」「靜靜看你走」兩行，實際上第二 ║
    ║ 段直接從「原來人會變得溫柔」唱起。多出來的兩行沒地方放：一行擠進前一 ║
    ║ 句尾巴 1.4 秒（信心 0.06），一行被攤進 1:34–1:50 的間奏（信心 0.00）。 ║
    ║ 後面的句子反而全部對準 —— 舊的擠壓警告說「後面每一句會跟著往前錯一   ║
    ║ 格」是錯的，使用者需要的是「這兩行沒唱，刪掉」。                      ║
    ╚══════════════════════════════════════════════════════════════════════╝

    判準：一行有 ≥ UNSUNG_MIN_SILENT_MS、且佔 ≥ UNSUNG_SILENT_RATIO 的時間落在**沒有人聲**
    的地方（間奏），平均信心又低 —— 這一行沒人唱。再把緊鄰它、也被標成「擠在一起」的
    低信心行併進來（多貼的通常是連續幾行，一行攤進間奏、其餘擠在旁邊）。
    ★只報不改★ 同 crammed／stranded：刪不刪由使用者聽過決定（真的有歌在間奏裡念白）。
    """
    by_pos = {l.index: k for k, l in enumerate(lines)}
    crammed_idx = {c["index"] for c in crammed}

    def conf(l: Line) -> float:
        return sum(w.confidence for w in l.words) / len(l.words) if l.words else 1.0

    seeds = []
    for l in lines:
        if not l.words or l.end_ms <= l.start_ms or conf(l) >= low_confidence_threshold:
            continue
        silent = _silent_ms(l.start_ms, l.end_ms, segments)
        if silent >= UNSUNG_MIN_SILENT_MS and silent >= (l.end_ms - l.start_ms) * UNSUNG_SILENT_RATIO:
            seeds.append(l)

    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for l in seeds:
        group = [l]
        k = by_pos[l.index]
        for step in (-1, 1):                  # 往前、往後併進緊鄰的擠壓行
            j = k + step
            while 0 <= j < len(lines) and lines[j].index in crammed_idx \
                    and conf(lines[j]) < low_confidence_threshold:
                group.append(lines[j]); j += step
        for g in sorted(group, key=lambda x: x.start_ms):
            if g.index in seen:
                continue
            seen.add(g.index)
            out.append({"index": g.index, "text": g.text[:24], "start_ms": g.start_ms,
                        "silent_ms": _silent_ms(g.start_ms, g.end_ms, segments),
                        "confidence": round(conf(g), 2)})
    return sorted(out, key=lambda x: x["start_ms"])


def detect_stranded_lines(lines: list[Line],
                          segments: list[tuple[int, int]] | None = None) -> list[dict[str, Any]]:
    """找出「被丟到離其他歌詞很遠的地方」的孤立行。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 這是第四種行級錯法，前三種都抓不到它 ★★（2026-09-18 使用者回報）  ║
    ║                                                                      ║
    ║ 〈可惜沒如果〉（12:04 的長片）第一句「假如把犯得起的錯」被對到        ║
    ║ **02:27**，而第二句在 03:41 —— 中間空了 69 秒，其餘 46 行全部正常。   ║
    ║                                                                      ║
    ║ ★為什麼 detect_crammed_lines 抓不到★ 那一行是 8 個字攤在 4.6 秒裡、   ║
    ║   每字 0.578 秒，**比全曲平均還慢** —— 它不是「擠在一起」，而是       ║
    ║   「整行被搬到別的地方」。兩者的形狀完全不同，要分開偵測。            ║
    ║                                                                      ║
    ║ ★不改資料★ 與 crammed／行序倒退同一個原則：該往後移多少沒有可靠依據  ║
    ║   （真的有歌是長獨白開場的），只報給使用者去字幕時間軸頁看。          ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ★判準的難處是「間奏」★
      間奏與孤立行都是「行與行之間隔很久」，光看間隔大小分不出來。
      分辨的方式是看裂縫**兩側各有幾行**：間奏的兩側都是成串的歌詞，
      而被丟錯位置的行會自己孤零零待在一邊。

    ★孤島定義成「只剩 1 行」，不是 2 行★（實測四首真歌校準）
      用 2 行時〈雙人枕頭〉的結尾兩句被誤報 —— 那是長間奏之後的正常收尾。
      誤報的代價比漏報高：警告一旦不準，使用者就不會再看它。
    """
    timed = sorted([l for l in lines if l.has_timing and l.end_ms > l.start_ms],
                   key=lambda l: l.start_ms)
    if len(timed) < STRANDED_MIN_LINES:
        return []

    gaps = [max(0, b.start_ms - a.end_ms) for a, b in zip(timed, timed[1:])]
    if not gaps:
        return []
    # ★絕對下限不可省★ 快歌的間隔中位數可能只有 0.1 秒，光看倍數會讓
    #   一段 3 秒的換氣就超過門檻。
    floor = max(STRANDED_MIN_GAP_MS, median(gaps) * STRANDED_GAP_RATIO)

    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for i, g in enumerate(gaps):
        if g < floor:
            continue
        left, right = i + 1, len(timed) - (i + 1)
        if left <= STRANDED_MAX_ISLAND:
            island, anchor, where = timed[:left], timed[left], "after"
        elif right <= STRANDED_MAX_ISLAND:
            island, anchor, where = timed[left:], timed[i], "before"
        else:
            continue                      # 兩側都成串 —— 這是間奏，正常
        for l in island:
            if l.index in seen:
                continue
            seen.add(l.index)
            # ★建議放回哪裡★（2026-10-21）錨點旁邊有人聲、還沒字幕的那一段開頭；
            #   沒有人聲資料或找不到就 None（UI 不給「移過去」，警告照舊講錨點）
            sug = None
            if segments:
                sug = (suggest_stranded_start(segments, anchor.start_ms, l.end_ms, "after")
                       if where == "after" else
                       suggest_stranded_start(segments, anchor.end_ms, l.start_ms, "before"))
            out.append({
                "suggest_start_ms": sug,
                "index": l.index, "text": l.text[:24],
                "start_ms": l.start_ms, "gap_ms": g,
                # 建議貼到哪一行旁邊 —— 使用者要的是「那它該在哪」，
                # 只講「這行很可疑」等於把問題丟回去
                "suggest_near_index": anchor.index,
                "suggest_near_ms": (anchor.start_ms if where == "after"
                                    else anchor.end_ms),
                "where": where})
    return out


def gaps_from_lines(lines: list[Line], duration_ms: int,
                    min_gap_ms: int = DEFAULT_MIN_GAP_MS) -> list[Gap]:
    """從**歌詞行之間的空檔**算間奏。對齊完成後用它覆蓋 VAD 版本。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 人聲軌的殘留會吃掉整段前奏 ★★（2026-09-07 使用者回報）             ║
    ║                                                                      ║
    ║ `gaps_from_vad` 的前提是「分離後的人聲軌上有能量＝有人在唱」，        ║
    ║ 但分離不可能完美 —— 前奏的吉他與和聲會留下殘響。實測《愛琴海》：      ║
    ║                                                                      ║
    ║    1–14 秒  人聲軌峰值 0.14–0.46   ← 分離殘留，門檻 0.06 全部超過     ║
    ║      15 秒  峰值 0.880             ← 真正開始唱                       ║
    ║                                                                      ║
    ║ 於是第一個有聲區間從 1 秒起算，前奏只剩 1 秒、構不成 5 秒門檻，       ║
    ║ **整首歌一個間奏都沒有** —— 倒數提示燈與前奏資訊卡全部不會出現，      ║
    ║ 而使用者明明把提示燈設成「數字」。                                    ║
    ║                                                                      ║
    ║ 而「進歌」的定義本來就是「下一行歌詞開始」。對齊跑完之後行時間已經    ║
    ║ 定案，直接用它算比回頭猜人聲能量準確得多。                            ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    timed = [l for l in lines if l.has_timing and l.end_ms > l.start_ms]
    if not timed:
        return []
    timed.sort(key=lambda l: l.start_ms)

    gaps: list[Gap] = []
    if timed[0].start_ms >= min_gap_ms:
        gaps.append(Gap(start_ms=0, end_ms=timed[0].start_ms,
                        duration_ms=timed[0].start_ms, type="intro", countdown=True))
    for cur, nxt in zip(timed, timed[1:]):
        d = nxt.start_ms - cur.end_ms
        if d >= min_gap_ms:
            gaps.append(Gap(start_ms=cur.end_ms, end_ms=nxt.start_ms,
                            duration_ms=d, type="interlude", countdown=True))
    if duration_ms:
        d = duration_ms - timed[-1].end_ms
        if d >= min_gap_ms:
            gaps.append(Gap(start_ms=timed[-1].end_ms, end_ms=duration_ms,
                            duration_ms=d, type="outro", countdown=False))
    return gaps


# ── 長音補償（§4.7）────────────────────────────────────────────────────────
def _sustain_end(peaks: list[float], pps: int, start_ms: int, limit_ms: int,
                 threshold: float = SUSTAIN_THRESHOLD) -> int:
    """從 start_ms 往後找「這個音真正收掉」的時刻，不超過 limit_ms。

    走到第一段「連續 SUSTAIN_SILENCE_MS 都低於門檻」就停。中途零星的低點
    是顫音與氣音的自然起伏，不算結束。

    `threshold` 由呼叫端算好 —— 用的是**相對於這個字自己的起音強度**，
    不是固定值（理由見 `SUSTAIN_REL_DROP`）。
    """
    step = 1000.0 / pps
    i = int(start_ms / step)
    stop = min(int(limit_ms / step), len(peaks))
    need = max(int(SUSTAIN_SILENCE_MS / step), 1)
    last_loud, run = i, 0
    while i < stop:
        if peaks[i] >= threshold:
            last_loud, run = i, 0
        else:
            run += 1
            if run >= need:
                break
        i += 1
    return int((last_loud + 1) * step)


def _onset_level(peaks: list[float], pps: int, start_ms: int, end_ms: int) -> float:
    """這個字自己的起音強度（它本來那一段的能量峰值）。"""
    step = 1000.0 / pps
    a = max(int(start_ms / step), 0)
    b = min(max(int(end_ms / step), a + 1), len(peaks))
    seg = peaks[a:b]
    return max(seg) if seg else 0.0


def stretch_sustained(words: list[Word], peaks: list[float], pps: int,
                      limit_ms: int) -> int:
    r"""把被對齊模型吃掉的拖長音補回去。回傳補了幾個字。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼一定要做這一步 ★★（2026-09-04 實測）                         ║
    ║                                                                      ║
    ║ CTC 強制對齊天生只標「起音點」—— 它在字的開頭吐一個尖峰，其餘時間      ║
    ║ 全部輸出 blank。所以每個字拿到的 end_ms 只涵蓋輔音加母音的起頭，      ║
    ║ 長音的尾巴整段不見。實測本曲每一行的尾字都只分到 0.12–0.40 秒，       ║
    ║ 但歌手實際上拖了好幾秒。                                              ║
    ║                                                                      ║
    ║ 直接後果：「我們還可以愛嗎」的「嗎」瞬間掃完變色，接下來好幾秒就       ║
    ║ 杵在那不動 —— 卡拉OK 最關鍵的「長音慢慢掃過去」完全沒有了。           ║
    ║                                                                      ║
    ║ ★用能量決定要不要延伸，不可無條件補到下一個字★                        ║
    ║   `karaoke.py` 陷阱② 說得很清楚：把空檔併進前一個字的 \kf，那個字    ║
    ║   會拖著掃過一段沒人在唱的空白，非常顯眼。所以只有「這段空檔裡still   ║
    ║   有人聲能量」時才延伸 —— 那代表歌手還在同一個母音上。真正的換氣      ║
    ║   停頓沒有能量，維持原樣，空白佔位照舊。兩條規則並不衝突。            ║
    ╚══════════════════════════════════════════════════════════════════════╝

    limit_ms：這一行最後一個字的延伸上界（通常是下一行首字的起點）。
    """
    n = 0
    for i, w in enumerate(words):
        if w.locked:                       # 使用者手動調過的不動
            continue
        ceiling = words[i + 1].start_ms if i + 1 < len(words) else limit_ms
        ceiling = min(ceiling, w.start_ms + SUSTAIN_MAX_MS)
        if ceiling - w.end_ms < SUSTAIN_MIN_GAIN_MS:
            continue
        # ★門檻取「自己的起音強度 × 比例」與絕對門檻的較大者★
        #   前者擋掉殘留，後者確保安靜的字不會因為基準太低而無限延伸。
        thr = max(SUSTAIN_THRESHOLD,
                  _onset_level(peaks, pps, w.start_ms, w.end_ms) * SUSTAIN_REL_DROP)
        end = _sustain_end(peaks, pps, w.end_ms, ceiling, thr)
        if end - w.end_ms >= SUSTAIN_MIN_GAIN_MS:
            w.end_ms = min(end, ceiling)
            n += 1

    # ── 過長的字：用「能量真正收掉的位置」截回來 ──────────────────
    #
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 補償只會延長，但 CTC 自己也會把末字放到視窗盡頭 ★★                ║
    # ║（2026-09-08 實測《藉口》）                                            ║
    # ║                                                                      ║
    # ║ 那一首每行的末字被拉成 3.9／4.5／11.1／18.3 秒，而同一行前面的字     ║
    # ║ 都是 200–750ms。查下去發現最長的那兩行**根本不是補償造成的** ——     ║
    # ║ 是 CTC 在一個很寬的視窗裡把最後一個 token 的結束時間放到了視窗盡頭， ║
    # ║ 上面那段補償看它已經夠長就跳過了。                                    ║
    # ║                                                                      ║
    # ║ ★不要用一個憑空的常數去截★ 量過就知道該截在哪：行33 的末字起音      ║
    # ║ 0.32，1.2 秒後就掉到 0.01；行16 是 0.73→0.70→0.45 然後歸零。        ║
    # ║ 拿同一套相對門檻從字的**起點**重走一次，得到的就是它真正收掉的       ║
    # ║ 時刻 —— 這比「一律截成 6 秒」準得多，也不必猜常數。                  ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    for w in words:
        if w.locked or w.end_ms - w.start_ms <= SUSTAIN_MAX_MS:
            continue
        thr = max(SUSTAIN_THRESHOLD,
                  _onset_level(peaks, pps, w.start_ms,
                               w.start_ms + MIN_WORD_MS) * SUSTAIN_REL_DROP)
        real_end = _sustain_end(peaks, pps, w.start_ms, w.end_ms, thr)
        # 至少留 MIN_WORD_MS，最多不超過硬上限
        w.end_ms = min(max(real_end, w.start_ms + MIN_WORD_MS),
                       w.start_ms + SUSTAIN_MAX_MS)
        w.confidence = min(w.confidence, 0.3)   # 截過的字標成待確認
    return n


# ── 後處理（§4.7 步驟 6）─────────────────────────────────────────────────
def _pull_in_orphans(words: list[Word], log: list[str] | None = None) -> int:
    """把被丟到天邊的尾字拉回來。回傳搬動了幾個字。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ CTC 對不上最後一個字時，會把它扔到整段音訊的最尾端 ★★             ║
    ║（2026-09-07 實測四首歌）                                             ║
    ║                                                                      ║
    ║ 《一路向北》全曲 301.2 秒，最後一行的「粹」被放在 301.10–301.16 秒， ║
    ║ 而前一個字「純」在 263.9 秒就結束了 —— 一行之內空了 37 秒。         ║
    ║ 《擱淺》《淘金小鎮》一模一樣，都是最後一個字、都只有 40–60ms、       ║
    ║ 信心度 0.00–0.01。模型其實已經說了「我不知道」。                     ║
    ║                                                                      ║
    ║ 兩個後果，第二個更隱蔽：                                             ║
    ║   ① 這一行的字幕從 253 秒掛到 301 秒，整段尾奏都杵在畫面上           ║
    ║   ② `stretch_sustained` 拿「下一個字的起點」當延伸上限 —— 上限變成   ║
    ║      天邊，於是前一個字被拉成 7.4 秒的假長音                         ║
    ║                                                                      ║
    ║ 所以要在長音補償**之前**拉回來，兩個問題才會一起消失。               ║
    ║ 不直接刪掉那個字（歌詞完整性比時間準確更重要），而是貼著前一個字排， ║
    ║ 並標成低信心度讓字幕時間軸頁提示使用者確認。                         ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 被丟遠的也可能是「首字」—— 看它是不是模型放棄的那種字 ★★（09-30）║
    ║                                                                      ║
    ║ 舊版一律假設「空檔後面的字」是被丟遠的。國語基準（§6.4.11）抓到反例： ║
    ║ 〈陪我看日出〉第 19 行，CTC 把**首字**「雨」丟到 33 秒前（155.12s），  ║
    ║ 後面 11 個字都對得很準（誤差 9–126ms）。空檔落在第 1、2 字之間，舊版   ║
    ║ 就把**那 11 個對的字整排拉去貼錯的首字**，每字 300ms 排開 ——          ║
    ║ 一行全錯 33 秒，那首的起點 MAE 從原始的 288ms 變成 1,604ms。          ║
    ║                                                                      ║
    ║ ★第一版判準「字少的那群是孤兒」被台語基準推翻★ 台語兩首各有一行是    ║
    ║   CTC **整行都錯**（錯 9–63 秒），只是前群錯得比較少 —— 舊版把後群拉   ║
    ║   去貼前群，誤打誤撞讓錯誤變小；「字少的搬」反而把前群推得更遠，台語   ║
    ║   起點 MAE 152→229ms。字數多寡不是證據。                               ║
    ║                                                                      ║
    ║ ★第二版「前群早於上一行結束」在真實案例裡根本沒觸發★ 「雨」其實緊接  ║
    ║   在上一行後面（155.12s），接著才是 33 秒的間奏 —— 順序並沒有矛盾。    ║
    ║                                                                      ║
    ║ ★現在的判準：前群是「模型放棄」的樣子★（平均信心度 < 0.10、時長中位  ║
    ║   數 ≤ 120ms；上面第一個方框講的就是這個：模型已經說了「我不知道」）。 ║
    ║   台語那兩行整行都錯的前群是 0.16、0.15，不符合 → 維持舊行為。另要求   ║
    ║   前群不多於後群、後群不是放棄的樣子。★看整群不看逐字★ navi0105 會把  ║
    ║   最後一個字拉長橫跨空檔，逐字判斷會被它擋掉（見 _gave_up）。          ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    for i in range(1, len(words)):
        if words[i].locked or words[i - 1].locked:
            continue
        if words[i].start_ms - words[i - 1].end_ms <= MAX_INTRA_LINE_GAP_MS:
            continue

        head, tail = words[:i], words[i:]
        if _head_is_orphan(head, tail):
            # ★前群是孤兒★ 往後搬，緊貼在後群第一個字之前，由後往前排
            if any(w.locked for w in head):
                return 0            # 使用者調過的就不動，不覆蓋他的判斷
            if log is not None:
                log.append("head")   # 事後查得出這次搬的是哪一側
            cursor = tail[0].start_ms
            for w in reversed(head):
                # ★一律給固定長度，不沿用原本的★ 判準已經認定這群是模型放棄的，
                #   它們的時長沒有意義 —— navi0105 會把最後一個拉長到 4.6 秒，
                #   沿用的話前面幾個字會被一起推到 4 秒以前
                dur = ORPHAN_WORD_MS
                w.end_ms = cursor
                w.start_ms = max(cursor - dur, 0)
                w.confidence = min(w.confidence, 0.15)
                cursor = w.start_ms
            return len(head)

        # ★後群是孤兒★（原本的行為）全部往前收攏，貼著空檔前那個字排
        if log is not None:
            log.append("tail")
        moved = 0
        prev_end = words[i - 1].end_ms
        for w in tail:
            if w.locked:                # 使用者調過的就停手，不覆蓋他的判斷
                break
            dur = max(w.end_ms - w.start_ms, ORPHAN_WORD_MS)
            w.start_ms = prev_end
            w.end_ms = prev_end + dur
            w.confidence = min(w.confidence, 0.15)
            prev_end = w.end_ms
            moved += 1
        return moved
    return 0


def _gave_up(group: list[Word]) -> bool:
    """這一群字是不是對齊器「放棄」的樣子：平均信心度幾乎為零、時長中位數極短。

    ★看整群，不看逐字★ navi0105 會把一小群字壓成 20ms 一個、再把最後一個拉長
      橫跨空檔（〈寂寞的季節〉那行：一身琉璃 各 20ms／0.00，白 4620ms／0.15）——
      逐字要求「每個都符合」會被那一個拉長的字擋掉。
    """
    conf = sum(w.confidence for w in group) / len(group)
    durs = sorted(w.end_ms - w.start_ms for w in group)
    return conf < ORPHAN_GIVEUP_CONF and durs[len(durs) // 2] <= ORPHAN_GIVEUP_MS


def _head_is_orphan(head: list[Word], tail: list[Word]) -> bool:
    """空檔前後兩群，是不是前群被丟遠了（見 _pull_in_orphans 的第二個方框）。

    ★前群是放棄的樣子、後群不是，而且前群不多於後群★
      其餘一律 False（＝舊行為：搬後群）。
    """
    return len(head) <= len(tail) and _gave_up(head) and not _gave_up(tail)


# 行內切段用的參數。★不可沿用 detect_vocal_segments 的 400ms★
# 那個是切「間奏」用的，400ms 的容忍度會把行內的字間空隙整個吃掉 ——
# 實測〈告白氣球〉第 5 行的那段靜音只有 300ms，用 400ms 根本看不到它。
WORD_GAP_MS = 160      # 短於此的低能量視為換氣，不切開
WORD_SEG_MS = 120      # 太短的有聲段不獨立成段
# ★救回來的字至少要分到這麼多時間，否則寧可不救★（2026-09-14）
#   見 _rescue_silent_words 的說明。與「極短字」的判準同一個數字：
#   人唱一個字的下限約 120–200ms，短於此在畫面上等於一閃而過。
RESCUE_MIN_PER_WORD_MS = 120

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 靜音救援預設關閉：它的前提被基準證明是錯的 ★★（2026-09-29）           ║
# ║                                                                          ║
# ║ 有了 ground truth（§6.4.10，MIR-MLPop 10 首台語歌／2668 字）之後，        ║
# ║ 第一次量得出「搬完是更接近還是更遠離正確位置」：                          ║
# ║                                                                          ║
# ║   實際搬動 361 字（13.5%）：更接近 63、**更遠離 298（82.5%）**            ║
# ║   誤差中位：搬之前 **29ms** → 搬之後 154ms                                ║
# ║                                                                          ║
# ║ ★搬之前中位誤差只有 29ms —— 那些字本來就對得極準★                        ║
# ║   所以「落在 SUSTAIN_THRESHOLD 之下」**不等於**對齊失敗：多半是氣音、     ║
# ║   輕聲、拖音尾巴，或人聲分離殘留造成的能量波動。                          ║
# ║                                                                          ║
# ║ ★不是「只救低信心字」就能修好★ 按信心度分群後兩群都變差：                ║
# ║   <0.30 的 41 字（搬前中位 17ms）淨 +141ms；≥0.30 的 320 字淨 +259ms。    ║
# ║   低信心字搬之前甚至比高信心字更準 —— 原始設計據以立論的                  ║
# ║   「低信心字中落在靜音區佔 26%、高信心只有 2%」是相關性，不是因果。       ║
# ║                                                                          ║
# ║ 關閉的淨效果：起點 MAE 185→152（−18%）、≤100ms 80.0%→87.4%、              ║
# ║ 結束 MAE 231→196，**10 首逐首全部改善、無一例外**。                       ║
# ║                                                                          ║
# ║ ★2026-09-13 的〈告白氣球〉案例是真的★（CTC 把塞不下的字推進靜音），      ║
# ║   但那是**個案**，而機制對所有落在靜音的字生效 —— 修好少數真問題、        ║
# ║   弄壞大量本來正確的字。函式與它的單元測試都保留，只是不再由              ║
# ║   postprocess 呼叫。                                                     ║
# ║                                                                          ║
# ║ ★重新開啟的條件★ 觸發條件要改成「有明確證據塞不下」—— 例如「該行字數     ║
# ║   超過有聲段依 RESCUE_MIN_PER_WORD_MS 所能容納的數量」—— 而不是現在的     ║
# ║   「落在靜音就搬」。改完必須用 §6.4.10 的基準驗證，不可只看低信心度      ║
# ║   （它在 200ms–2s 區間測不出差別，見 §6.4.10）。                          ║
# ╚══════════════════════════════════════════════════════════════════════════╝
RESCUE_SILENT_ENABLED = False


def _line_segments(peaks: list[float], pps: int,
                   start_ms: int, end_ms: int) -> list[tuple[int, int]]:
    """切出「這一行的區間內」有哪幾段真的在唱（絕對毫秒）。"""
    ms_per_point = 1000 / pps
    i0 = max(0, int(start_ms / ms_per_point))
    i1 = min(len(peaks), int(end_ms / ms_per_point) + 1)
    if i1 - i0 < 2:
        return []
    local = peaks_to_segments(peaks[i0:i1], pps, threshold=SUSTAIN_THRESHOLD,
                              min_gap_ms=WORD_GAP_MS, min_seg_ms=WORD_SEG_MS)
    off = int(i0 * ms_per_point)
    return [(a + off, b + off) for a, b in local]


def _rescue_silent_words(words: list[Word], peaks: list[float], pps: int,
                         start_ms: int, end_ms: int) -> int:
    """把被放進「段與段之間的靜音」的字，拉回它該在的有聲段。

    ★★2026-09-29 起 `postprocess()` 預設不呼叫這支★★ —— 基準量到它 82.5%
    把字搬得**更遠離**正確位置，而被搬的字搬之前中位誤差只有 29ms。
    完整數據、為什麼「只救低信心字」也修不好、以及重新開啟的條件，
    見 `RESCUE_SILENT_ENABLED` 的方框與規格書 §6.4.10。
    函式本身與單元測試都保留，行為未變（下面描述的是它被呼叫時的行為）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 對齊會把塞不下的字丟進沒有人聲的地方 ★★（2026-09-13 實測）        ║
    ║                                                                      ║
    ║ 〈告白氣球〉第 5 行「花店玫瑰 名字寫錯誰?」——那一行的人聲是三段：    ║
    ║   35.18–35.90 ／ 36.24–36.84 ／ 36.98–37.52                          ║
    ║ 第一段 0.72 秒實際唱的是「花店玫瑰」四個字，但 CTC 只認出兩個，      ║
    ║ 「玫」「瑰」「名」因此被推到 35.92–36.22 的**靜音**裡。              ║
    ║                                                                      ║
    ║ ★症狀是「人聲跑在字幕前面」★ 使用者聽得出來，但畫面上不會報錯，     ║
    ║   統計上也只表現為「信心度偏低」——而信心度低的字有 55%，淹掉了。    ║
    ║   全曲 361 字裡有 55 個落在靜音區，低信心字中佔 26%、高信心字只有 2%。║
    ║                                                                      ║
    ║ ★換更好的人聲分離模型救不了★ 實測 htdemucs → Mel-Band RoFormer      ║
    ║   （SDR 9.0 → 12.6，顯存 4.3 倍），低信心 198→196、字時長中位        ║
    ║   80ms→80ms 完全沒變。問題不在音訊多乾淨，在「字被分配到哪一段」。   ║
    ╚══════════════════════════════════════════════════════════════════════╝

    做法：落在靜音的字併回**前一個**有聲段（行首的併給後一個），然後把
    那一段內的字重新等分。只重排「有字被併進來」的段 —— 其餘的段維持
    對齊器原本的判斷，不做多餘的改動。**段裡塞不下就整段不救**
    （見下方 RESCUE_MIN_PER_WORD_MS 的說明）。

    回傳被搬動的字數。
    """
    segs = _line_segments(peaks, pps, start_ms, end_ms)
    if len(segs) < 2:
        return 0                      # 只有一段就沒有「段間」可言

    def seg_of(ms: int) -> int | None:
        for k, (a, b) in enumerate(segs):
            if a <= ms <= b:
                return k
        return None

    owner = [seg_of(w.start_ms) for w in words]
    stray = {i for i, o in enumerate(owner) if o is None}
    if not stray:
        return 0

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 併前段還是後段，要看距離 ★★（2026-09-20 使用者回報）              ║
    # ║                                                                      ║
    # ║ 原本一律併前段，實測會把**樂句開頭**的字拉回上一句：                 ║
    # ║   〈若是月亮還沒來〉第 0 行「風吹過山 船靠了岸」                      ║
    # ║   人聲段 0.91–3.96（唱「風吹過山」）／4.44–7.30（唱「船靠了岸」）    ║
    # ║   「船」被放在 3.96–4.44 的靜音裡 —— 併給前段後那一段變 5 個字        ║
    # ║   重新等分（588ms×5），**「船」整整提早 1.2 秒**。                    ║
    # ║                                                                      ║
    # ║ ★離哪一段近是可以量的，不必猜★ 行首沒有前段、行尾沒有後段時，       ║
    # ║   距離規則自然退化成原本的行為。                                      ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    prev_seen: list[int | None] = []
    p: int | None = None
    for o in owner:
        prev_seen.append(p)
        if o is not None:
            p = o
    next_seen: list[int | None] = [None] * len(owner)
    nx: int | None = None
    for i in range(len(owner) - 1, -1, -1):
        next_seen[i] = nx
        if owner[i] is not None:
            nx = owner[i]

    for i, o in enumerate(owner):
        if o is not None:
            continue
        a_i, b_i = prev_seen[i], next_seen[i]
        if a_i is None or b_i is None:
            owner[i] = a_i if b_i is None else b_i
            continue
        t = words[i].start_ms
        # segs[a_i][1] ＝ 前段的結束；segs[b_i][0] ＝ 後段的開始
        owner[i] = a_i if (t - segs[a_i][1]) <= (segs[b_i][0] - t) else b_i
    if any(o is None for o in owner):
        return 0                      # 整行都沒對上任何段，不亂動

    moved = 0
    for k, (a, b) in enumerate(segs):
        group = [i for i, o in enumerate(owner) if o == k]
        # 只動「有字被併進來」的段；原本就分配好的段不碰
        if not group or not (set(group) & stray):
            continue
        # ★使用者調過的字一律不動★（§4.7）有 locked 就整段放棄重排 ——
        #   繞過它重新等分會把使用者調好的位置擠掉。
        if any(words[i].locked for i in group):
            continue
        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★ 這一段塞不下這麼多字，就整段不救 ★★（2026-09-14 實測）    ║
        # ║                                                              ║
        # ║ 搬回有聲段本身是對的，但段裡塞不下時，等分會把每個字壓成     ║
        # ║ 60–80ms —— 那在畫面上等於**一閃而過，掃光直接跳過那個字**。  ║
        # ║ 七首實測只有〈七里香〉變差（極短字 11→32），因為它 16 行     ║
        # ║ 408 字、平均 **25.5 字/行**（LRCLIB 把多句併成一行），一段   ║
        # ║ 要塞十幾個字。其餘六首都是改善（告白氣球 −47、阿嬤的話 −65）。║
        # ║                                                              ║
        # ║ ★「亮在沒人唱的地方」比「一閃而過」好★ 前者至少看得到、使用 ║
        # ║   者也會在時間軸頁看到紅框；後者是無聲地把那個字的掃光吃掉。 ║
        # ║   所以塞不下就讓它留在原地，不要硬塞。                        ║
        # ╚══════════════════════════════════════════════════════════════╝
        if (b - a) / len(group) < RESCUE_MIN_PER_WORD_MS:
            continue
        span = max(b - a, len(group) * MIN_WORD_MS)
        step = span / len(group)
        for n, i in enumerate(group):
            w = words[i]
            ns, ne = int(a + step * n), int(a + step * (n + 1))
            if (ns, ne) != (w.start_ms, w.end_ms):
                w.start_ms, w.end_ms = ns, ne
                if i in stray:
                    moved += 1
    return moved


def estimate_anchor_lag(lines: list[Line], peaks: list[float], pps: int,
                        threshold: float = SUSTAIN_THRESHOLD) -> int:
    """估計「行錨點比實際起唱晚了多少毫秒」。正值＝錨點偏晚。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ LRC 的行時間戳會系統性偏晚，而行級錨定會把這個錯誤鎖死 ★★         ║
    ║                                    （2026-09-13 使用者實聽 ＋ 實測）  ║
    ║                                                                      ║
    ║ 對齊窗口是「行錨點 −150ms ～ 行尾 +150ms」。錨點晚 0.9 秒時，窗口    ║
    ║ **根本搆不到真正的起唱點** —— CTC 只好把字擠進窗口後段，於是：       ║
    ║   · 字被擠進沒有人聲的空檔（看起來像「字放錯位置」）                 ║
    ║   · 每行開頭那段沒有對應的音（行首信心特別低，實測 37/41 行）        ║
    ║   · 使用者聽到的是「人聲比字幕變色快很多」                           ║
    ║                                                                      ║
    ║ ★實測七首的偏移量與對齊品質幾乎完全相關★                            ║
    ║     告白氣球 +910ms → 低信心 55%     交換餘生 +450ms → 32%           ║
    ║     那些你很冒險的夢 +150ms → 17%    愛我別走 −130ms → **5%**        ║
    ║                                                                      ║
    ║ ★先前三次嘗試都只是在治症狀★ 換更好的分離模型（低信心 198→196）、   ║
    ║   把落在靜音的字搬回有聲段、壓縮靜音後再對齊 —— 全都沒有碰到「窗口  ║
    ║   本身就錯位」這件事。                                               ║
    ║                                                                      ║
    ║ ★不直接改寫錨點★ 錨點是 S5 的產物、S6 重跑要靠它還原（見            ║
    ║   `_restore_anchors_from_s5`）。這裡只回報偏移量，由對齊器拿去放寬   ║
    ║   窗口前緣 —— 改搜尋範圍是可逆的，改資料不是。                       ║
    ╚══════════════════════════════════════════════════════════════════════╝

    做法：對每一行，從錨點往前 1.5 秒起掃，找第一個「靜音 → 有聲」的
    轉換點當作實際起唱，取所有行差值的**中位數**（中位數擋得住個別行
    配對錯的離群值）。樣本太少就回 0，寧可不動。
    """
    step = max(1000 // pps, 1)
    diffs: list[int] = []
    for line in lines:
        a = line.start_ms
        if a is None:
            continue
        i0 = max(0, (a - LAG_SEARCH_BACK_MS) // step)
        i1 = min(len(peaks), (a + LAG_SEARCH_FWD_MS) // step)
        for i in range(i0 + 1, i1):
            if peaks[i - 1] < threshold <= peaks[i]:
                diffs.append(a - i * step)
                break
    if len(diffs) < LAG_MIN_SAMPLES:
        return 0
    diffs.sort()
    lag = diffs[len(diffs) // 2]
    # 只處理「錨點偏晚」。偏早的情況窗口本來就往前開 150ms，夠用了；
    # 而且往後縮窗口只會讓對齊更沒有搜尋空間。
    return lag if lag > LAG_MIN_MS else 0


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ AI 對齊完、還沒被使用者改過的那一份：lyrics.s6.json ★★（2026-10-10）  ║
# ║   （規格書 §6.4.21，參考 karaoke-gen 的「用重建量測人工修改」）           ║
# ║                                                                          ║
# ║ lyrics.json 會被時間軸頁一路改下去，改完就回不到 AI 原本給的時間。         ║
# ║ 留一份 AI 原始輸出，`scripts/measure_user_edits.py` 比對兩份就知道         ║
# ║ 「使用者實際改了哪些字、改了幾秒」—— 這是**使用者自己那批歌**的正確答案， ║
# ║ 而且是真正的國語、台語商業錄音（MIR-MLPop 只有 20 首）。之後要判斷        ║
# ║ 「哪種字最常被改」「紅框標得準不準」，都拿它當第二份評估資料。            ║
# ║ ★只有 S6 寫它★ 每次重新對齊就換成新的 AI 輸出（舊的修改已不適用）。      ║
# ║ ★寫失敗不擋對齊★ 它是事後量測用的，不是製作的一部分。                    ║
# ╚══════════════════════════════════════════════════════════════════════════╝
S6_SNAPSHOT = "lyrics.s6.json"


def save_s6_snapshot(work_dir: Path, doc: LyricsDoc) -> None:
    try:
        p = Path(work_dir) / S6_SNAPSHOT
        atomic_write_text(p, doc.model_dump_json(indent=2))   # 換名撞上佔用會重試（fsutil）
    except OSError:
        pass


def onset_envelope(vocals: Path, fps: int = ONSET_FPS) -> list[float] | None:
    """從人聲音軌算出起音強度包絡（spectral flux）。算不出來回 None。

    ★用 librosa.onset.onset_strength★ 它做的正是「相鄰幀的 mel 頻譜正向差
      再沿頻率加總」—— 也就是論文說的 spectral change。自己寫一份只會重複
      它已經處理好的細節（對數壓縮、中值濾波、邊界）。

    ★算不出來不是錯誤★ librosa 缺席、檔案讀不到、音訊太短都會走到這裡。
      回 None，呼叫端就不做吸附 —— 行為與改版前完全相同。
    """
    try:
        import librosa  # noqa: PLC0415 — 只有 S6 用得到，不該讓其他階段付出 import 成本
        import numpy as np  # noqa: PLC0415
    except ImportError:
        return None
    try:
        y, sr = librosa.load(str(vocals), sr=16000, mono=True)
        if y.size < sr // 10:
            return None
        # hop = sr/fps ⇒ 每格剛好 1000/fps 毫秒（16000/100 = 160）
        env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=max(sr // fps, 1))
        env = np.asarray(env, dtype=float)
        top = float(env.max())
        return (env / top).tolist() if top > 0 else None
    except Exception:  # noqa: BLE001 — 見上面的說明
        return None


def snap_onsets(words: list[Word], flux: list[float], fps: int = ONSET_FPS) -> int:
    """把每個字的起點吸到 ±30ms 內最強的頻譜變化處。回傳移動的字數。

    ★locked 的字一律不動★（與本檔其他後處理一致）

    ★三道安全閘★ 任何一道不過就**不吸附**，不硬湊 ——
      這是純粹的精修，寧可不做也不能把原本對的東西弄壞：
        ① 峰值要高過鄰域中位數 ONSET_PROMINENCE 倍（「夠顯著」）
        ② 吸完這個字不可短於 MIN_WORD_MS
        ③ 吸完不可與前一個字重疊；往前挪時前一個字只能縮、不能被縮到過短
    """
    if not flux or len(words) < 1:
        return 0
    import statistics  # noqa: PLC0415

    step = 1000 / fps
    n = len(flux)
    moved = 0
    for i, w in enumerate(words):
        if w.locked:
            continue
        lo = max(int((w.start_ms - ONSET_WINDOW_MS) / step), 0)
        hi = min(int((w.start_ms + ONSET_WINDOW_MS) / step) + 1, n)
        if hi - lo < 2:
            continue
        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★ 只認「真正的局部極大值」，不認窗口裡的最大值 ★★            ║
        # ║                                                              ║
        # ║ 第一版寫成 `max(seg)`，實測立刻現形：五首歌 24–46% 的字被移動， ║
        # ║ **移動量中位數正好是 30ms（＝窗口半徑）**，21–30ms 那一格佔   ║
        # ║ 66%，而且系統性往後推（128 往後 vs 45 往前）。                ║
        # ║                                                              ║
        # ║ 原因：起音包絡在窗口內若是單調上升，最大值必然落在**邊緣** ——  ║
        # ║ 那不是起音，那是「峰在窗口外面」。等於把每個字都往後推 30ms，  ║
        # ║ 正好是使用者歷史上抱怨過的「字幕慢半拍」。                     ║
        # ║                                                              ║
        # ║ 要求 `flux[k-1] < flux[k] >= flux[k+1]` 就能把這種情況擋掉：   ║
        # ║ 窗口邊緣的點沒有完整的左右鄰居，天然不會被選上。              ║
        # ╚══════════════════════════════════════════════════════════════╝
        peaks_idx = [j for j in range(max(lo + 1, 1), min(hi - 1, n - 1))
                     if flux[j - 1] < flux[j] >= flux[j + 1]]
        if not peaks_idx:
            continue
        k = max(peaks_idx, key=flux.__getitem__)
        peak = flux[k]
        # ① 夠不夠顯著：拿一個大一點的鄰域當基準
        c_lo = max(lo - int(ONSET_CONTEXT_MS / step), 0)
        c_hi = min(hi + int(ONSET_CONTEXT_MS / step), n)
        base = statistics.median(flux[c_lo:c_hi]) if c_hi > c_lo else 0.0
        if peak <= 0 or peak < max(base, 1e-6) * ONSET_PROMINENCE:
            continue
        cand = int(k * step)
        if cand == w.start_ms:
            continue
        # ② 吸完不可太短
        if w.end_ms - cand < MIN_WORD_MS:
            continue
        # ③ 不可與前一個字打架
        prev = words[i - 1] if i else None
        if prev is not None and cand < prev.end_ms:
            if prev.locked or cand - prev.start_ms < MIN_WORD_MS:
                continue
            prev.end_ms = cand          # 只縮不長：兩個字本來就是相接的
        w.start_ms = cand
        moved += 1
    return moved


# ── 句首字被放到換氣之前（§6.4.17）────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 句首字幾乎一定緊貼著第二個字唱 ★★（2026-10-02 使用者回報〈蒲公英的約定〉）║
# ║                                                                          ║
# ║ 兩處「人聲還沒唱，『一』就開始變色」：                                   ║
# ║   · 上一句「哪裡」的「裡」(li) 拉長音，與「一」(yi) 是同一個母音，CTC 把  ║
# ║     整段長音分給了「一」—— 實際 85.38 才唱，對齊結果 83.28（早 2.1 秒）  ║
# ║   · 上一句「進行」唱完有 0.6 秒的靜音，「一」被放在靜音的開頭 ——        ║
# ║     實際 170.08 才唱，對齊結果 169.40                                    ║
# ║ 兩處都是**句首字與第二個字之間隔著一口換氣**。人工標注（MIR-MLPop 國語  ║
# ║ ＋台語 20 首、582 行）裡這種情況只佔 0.6%／1.1%。                        ║
# ║                                                                          ║
# ║ ★既有的防線看不到它★ 「首字不得早於人聲區間起點」（LINE_HEAD_TOLERANCE） ║
# ║   用的人聲區間會把短於 0.7 秒的停頓合併掉，這兩口換氣都在裡面。          ║
# ║                                                                          ║
# ║ ★三個條件都是被基準逼出來的，少一個就會把對的字搬錯★                    ║
# ║   ① 停頓 ≥ HEAD_PAUSE_MS（0.3 秒）：0.22–0.24 秒的「停頓」是句首字自己的  ║
# ║     子音收尾或換音，不是換氣（國語基準兩處，原本只差 9／26ms）             ║
# ║   ② 停頓從句首字開頭就開始時，要 ≥ HEAD_PAUSE_AT_START_MS（0.4 秒）：     ║
# ║     那多半是句首字自己的子音起頭（「他」「擦」的送氣、「猛」的鼻音）      ║
# ║   ③ 句首字在停頓前**有自己的起音、而且唱了一段** → 不搬：那是真的「先唱  ║
# ║     一個字再換氣」（〈小酒窩〉「我～（換氣）還在尋找」）。拿掉這條，國語  ║
# ║     基準的起點 MAE 由 49.9 變差到 59.2ms                                  ║
# ║                                                                          ║
# ║ ★取「最後一段」停頓，不取最長的★ 被放得很遠的首字與第二字之間可能隔著  ║
# ║   好幾段停頓（基準裡有早了 5.86 秒的），離第二字最近的那段之後才是它。  ║
# ║ ★放在後處理之前★ 首字搬走之後，上一句的尾字要靠長音補償補到換氣前 ——   ║
# ║   補償的延伸上限是「下一句首字的起點」，首字還沒搬就補，上限會停在錯的  ║
# ║   位置（〈蒲公英〉的「裡」會停在 83.28）。                                ║
# ╚══════════════════════════════════════════════════════════════════════════╝
HEAD_PAUSE_MS = 300            # 句首字與第二字之間，低能量持續這麼久才算換氣
HEAD_PAUSE_AT_START_MS = 400   # 停頓從句首字開頭就開始時的門檻（見 ②）
HEAD_AT_START_TOL_MS = 100     # 「從開頭就開始」的容許誤差
HEAD_PAUSE_REL = 0.40          # 低能量＝低於這句音量（90 百分位）的這個比例
HEAD_BUMP_FRAMES = 1           # 停頓中間容許幾格零星超過門檻（伴唱、殘響）
HEAD_MIN_ROOM_MS = 150         # 停頓後到第二字之間至少這麼長，首字才直接放進去
HEAD_GUARD_VOICED_MS = 150     # ③：停頓前唱了這麼久……
HEAD_GUARD_DIP_MS = 150        # ③：……而且起音前這麼近的地方有一個低點


def _last_pause(peaks: list[float], pps: int, a_ms: int, b_ms: int,
                thr: float) -> tuple[int, int] | None:
    """[a_ms, b_ms) 裡**最後一段**長度 ≥ HEAD_PAUSE_MS 的低能量段（絕對毫秒）。"""
    step = 1000.0 / pps
    a, b = max(int(a_ms / step), 0), min(int(b_ms / step), len(peaks))
    need = int(HEAD_PAUSE_MS / step)
    best = None
    i = a
    while i < b:
        if peaks[i] >= thr:
            i += 1
            continue
        # 從 i 往後走：低於門檻就延伸；連續超過門檻的格數超過容許值就收尾。
        # ★結尾以「最後一格低點」為準★ 不要用「走到哪裡減掉高點數」去倒推 ——
        #   那樣在「被高點打斷」與「走到搜尋範圍盡頭」兩種收尾會差一格
        #   （第一版就這樣把 0.30 秒的停頓量成 0.28 秒，突變測試抓到的）。
        j, last_low = i, i
        while j < b:
            if peaks[j] < thr:
                last_low = j
            elif j - last_low > HEAD_BUMP_FRAMES:
                break
            j += 1
        k = last_low + 1                    # 停頓的結尾（不含）
        if k - i >= need:
            best = (i, k)                   # 一路往後覆蓋 → 留下的是最後一段
        i = max(j, i + 1)
    return (int(best[0] * step), int(best[1] * step)) if best else None


def _quietest(peaks: list[float], pps: int, a_ms: int, b_ms: int) -> int:
    """[a, b] 中段（30%–70%）能量最低處 —— 兩個字擠在一起時的分界。"""
    step = 1000.0 / pps
    i0 = max(int((a_ms + (b_ms - a_ms) * 0.30) / step), 0)
    i1 = min(int((a_ms + (b_ms - a_ms) * 0.70) / step), len(peaks) - 1)
    if i1 < i0:
        return (a_ms + b_ms) // 2
    _v, i = min((peaks[i], i) for i in range(i0, i1 + 1))
    return int(i * step + step / 2)


def detach_line_heads(lines: list[Line], peaks: list[float], pps: int,
                      log: list[dict[str, Any]] | None = None) -> int:
    """句首字與第二字之間隔著換氣 → 句首字其實是換氣之後才唱的，搬過去。

    回傳搬了幾行（就地修改）。★locked 的字不動★（§4.7）。
    """
    step = 1000.0 / pps
    moved = 0
    for line in lines:
        ws = line.words
        if len(ws) < 2:
            continue
        f, s = ws[0], ws[1]
        if (f.locked or s.locked or f.end_ms <= f.start_ms
                or s.end_ms <= s.start_ms or s.start_ms <= f.start_ms):
            continue
        # 門檻相對於「這兩個字附近的音量」：伴唱與殘響會讓換氣處的能量不到 0，
        # 固定門檻（SUSTAIN_THRESHOLD）抓不到〈蒲公英〉第 8 句那口換氣
        span = sorted(peaks[int(f.start_ms / step):int(s.end_ms / step) + 1])
        level = span[min(int(len(span) * 0.90), len(span) - 1)] if span else 0.0
        thr = max(SUSTAIN_THRESHOLD, level * HEAD_PAUSE_REL)
        v = _last_pause(peaks, pps, f.start_ms, s.start_ms + int(step), thr)
        if v is None:
            continue
        v0, v1 = v
        if v0 - f.start_ms < HEAD_AT_START_TOL_MS and v1 - v0 < HEAD_PAUSE_AT_START_MS:
            continue                                            # 條件 ②
        i0, i1 = int(f.start_ms / step), int(v0 / step)
        voiced = sum(1 for x in peaks[i0:i1] if x >= thr) * step
        d0 = max(int((f.start_ms - HEAD_GUARD_DIP_MS) / step), 0)
        if voiced >= HEAD_GUARD_VOICED_MS and min(peaks[d0:i0 + 3] or [1.0]) < thr:
            continue                                            # 條件 ③
        old = (f.start_ms, f.end_ms)
        if s.start_ms - v1 >= HEAD_MIN_ROOM_MS:
            # 停頓之後、第二字之前有空間 → 首字就在那裡（〈蒲公英〉第 12 句）
            f.start_ms, f.end_ms = v1, s.start_ms
        else:
            # 停頓之後緊接著就是第二字 → 兩個字擠在停頓後那一段（第 8 句）。
            # ★右界取第三個字的起點★ CTC 只標起音點，第二字原始的結束時間
            #   往往只有 0.1 秒（長音補償之後才會補長），拿它當右界會分不出來。
            a = v1
            b = ws[2].start_ms if len(ws) > 2 else s.end_ms
            if b - a < 2 * MIN_WORD_MS:
                continue
            cut = min(max(_quietest(peaks, pps, a, b), a + MIN_WORD_MS), b - MIN_WORD_MS)
            f.start_ms, f.end_ms = a, cut
            s.start_ms = cut
            s.end_ms = max(s.end_ms, cut + MIN_WORD_MS)
        line.start_ms = f.start_ms
        moved += 1
        if log is not None:
            log.append({"index": line.index, "text": line.text[:24],
                        "from_ms": old[0], "to_ms": f.start_ms,
                        "pause": [v0, v1]})
    return moved


def postprocess(line: Line, vad_start_ms: int | None = None, *,
                peaks: list[float] | None = None, pps: int = 50,
                limit_ms: int | None = None,
                flux: list[float] | None = None,
                orphan_log: list[str] | None = None,
                pull_orphans: bool = True) -> int:
    """就地整理一行的逐字時間，並標出可疑的字。

    ★locked=True 的字一律不動★ —— 那是使用者手動調過的，
    重跑對齊時必須原封不動帶過（§4.7）。

    `pull_orphans=False`：孤兒字已經由呼叫端先收攏過了（`run()` 為了讓
    `detach_line_heads` 排在它之後，把這一步提到逐行迴圈之前，見 §6.4.17）。

    回傳 `(孤兒字數, 從靜音區救回的字數)`，兩個都是 0 表示這行沒問題。
    """
    words = [w for w in line.words if w.end_ms > w.start_ms]
    if not words:
        return 0, 0

    # ★先把孤兒字拉回來★ 一定要在長音補償之前，否則前一個字會被那個
    #   飛到天邊的「下一個字起點」當成延伸上限，拉成假長音。
    orphans = _pull_in_orphans(words, orphan_log) if pull_orphans else 0

    # 相鄰字不得重疊；重疊時取中點切分
    for a, b in zip(words, words[1:]):
        if a.locked or b.locked:
            continue
        if a.end_ms > b.start_ms:
            mid = (a.end_ms + b.start_ms) // 2
            a.end_ms = b.start_ms = mid

    # 每行首字不得早於該行 VAD 區間起點 - 容許值
    #
    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ 首字往後夾，後面的字一定要跟著讓位 ★★（2026-09-12 實測抓到） ║
    # ║                                                                  ║
    # ║ 舊版只改 words[0]，於是首字被夾到第二個字**後面**，逐字時間戳    ║
    # ║ 就地倒退。實測〈七里香〉#8（行起點落在 20 秒長間奏裡）：         ║
    # ║   雨[157.96-158.04]  下[157.40-157.70]  ← 第二字比首字還早       ║
    # ║                                                                  ║
    # ║ ★它不會拋錯，也不會產生負的 \kf★ —— S7 有防線，但代價是把前幾   ║
    # ║   個字壓成 80ms/10ms/10ms，畫面上「雨下整夜」在 0.1 秒內閃完，   ║
    # ║   看起來像字幕壞掉。錯誤在 S6 產生，症狀卻要到成品才看得見。     ║
    # ║                                                                  ║
    # ║ ★不可以改成「先夾首字、再跑上面那輪重疊檢查」★ 那個檢查取中點   ║
    # ║   切分（a.end = b.start = 中點），它假設 a.start <= b.start；    ║
    # ║   首字已經被夾到後面時，中點會落在 a.start 之前，首字反而變成    ║
    # ║   負長度，比原本更糟。                                            ║
    # ╚══════════════════════════════════════════════════════════════════╝
    if vad_start_ms is not None and not words[0].locked:
        floor = vad_start_ms - LINE_HEAD_TOLERANCE_MS
        if words[0].start_ms < floor:
            words[0].start_ms = floor
            words[0].end_ms = max(words[0].end_ms, floor + MIN_WORD_MS)
            # 後續字依序讓位，保持單調遞增；各自的時長原封帶著走
            cursor = words[0].end_ms
            for w in words[1:]:
                if w.locked:
                    # 使用者調過的字不動，游標讓給它（§4.7）
                    cursor = max(cursor, w.end_ms)
                    continue
                if w.start_ms >= cursor:
                    break            # 已在游標之後；上面已排除重疊，後面必然也是
                span = max(w.end_ms - w.start_ms, MIN_WORD_MS)
                w.start_ms = cursor
                w.end_ms = cursor + span
                cursor = w.end_ms

    # ★把被丟進靜音區的字拉回有聲段★（2026-09-13 新增，見該函式的說明）
    #   放在首字夾取之後：夾取會整體推移，先做完才知道字最後落在哪。
    #   放在長音補償之前：補償是依「這個字自己的起音」往後找收音點，
    #   起點還在靜音裡的話，它找到的是別的字的音。
    #   ★區間用「字實際佔到的範圍」，不用 line 的錨點★ line.start_ms 這時
    #   還是 S5 的 LRC 錨點，而那個錨點本身就不準（〈告白氣球〉偏晚 910ms）。
    #   拿不準的邊界去切段，只會切出不存在的空隙。
    #   ★2026-09-29 起預設關閉★ 基準量到它 82.5% 把字搬得更遠離正確位置，
    #   而那些字搬之前中位誤差只有 29ms。理由與重啟條件見 RESCUE_SILENT_ENABLED。
    rescued = 0
    if peaks and RESCUE_SILENT_ENABLED:
        rescued = _rescue_silent_words(words, peaks, pps,
                                       words[0].start_ms, words[-1].end_ms)

    # 時長超出合理範圍者標低信心度 —— 不強行修正，交給使用者在時間軸頁判斷。
    # 長拉音本來就可能很長（§4.7 明訂不切斷），所以是「標記」不是「截斷」。
    #
    # ★上下限必須在長音補償的「不同側」判斷★
    #   ・過長 → 補償前判：補償本來就會刻意拉長尾字，放在後面判會把每個
    #     長音都誤標成低信心。
    #   ・過短 → 補償後判：CTC 只標起音點，補償前幾乎每個字都短於下限
    #     （實測 315 個字裡 212 個中標），那不是對齊有問題，是 CTC 的
    #     正常行為 —— 這種警告只會製造雜訊，讓使用者對警告失去信任。
    #     補完仍然過短才是真的可疑。
    for w in words:
        if w.end_ms - w.start_ms > MAX_WORD_MS:
            w.confidence = min(w.confidence, 0.4)

    # 補回被對齊模型吃掉的拖長音（見 stretch_sustained）
    if peaks:
        stretch_sustained(words, peaks, pps,
                          limit_ms if limit_ms is not None else line.end_ms)
        # 跟著字走，不跟舊值 max（理由見 run() 裡寫回行起訖的註解）
        line.end_ms = words[-1].end_ms

    # ★起音吸附放在最後★ 前面每一步都可能整體推移（首字夾取、靜音救援、
    #   長音補償），先讓它們做完，吸附才是在「最終位置」上做精修。
    #   ★只動起點，不動終點★ 終點由長音補償決定，那是另一件事。
    if flux:
        snap_onsets(words, flux)

    for w in words:
        if w.end_ms - w.start_ms < MIN_WORD_MS:
            w.confidence = min(w.confidence, 0.4)

    return orphans, rescued


# ── 主流程 ────────────────────────────────────────────────────────────────
def run(payload: dict[str, Any], report: Callable[[float, str], None]) -> dict[str, Any]:
    """執行 S6。

    payload:
      vocals       分離出的人聲檔
      work_dir     工作區
      model_dir    AI模型根目錄
      aligner      對齊器代號（whisperx | ctc_forced_aligner | mfa）
      language     語系
      min_gap_ms   間奏門檻
      waveform_pps waveform.json 的取樣密度
    """
    work_dir = Path(payload["work_dir"])
    vocals = Path(payload["vocals"])
    model_dir = Path(payload["model_dir"])
    language = payload.get("language", "zh")
    min_gap_ms = payload.get("min_gap_ms", DEFAULT_MIN_GAP_MS)

    lyrics_path = work_dir / "lyrics.json"
    doc = LyricsDoc.model_validate_json(lyrics_path.read_text(encoding="utf-8"))
    _restore_anchors_from_s5(doc, work_dir)

    # ── 2. 波形（先做，因為它零依賴且必留）──────────────────────────
    report(5, "擷取人聲波形")
    wf = extract_waveform(vocals, work_dir / "waveform.json",
                          payload.get("waveform_pps", 50))
    # 波形順便當成能量法偵測人聲的輸入（見 detect_vocal_segments）

    # ── 1. VAD ────────────────────────────────────────────────────────
    report(15, "偵測人聲區間")
    segments = detect_vocal_segments(
        vocals, work_dir,
        method=payload.get("vad_method", "energy"),
        threshold=payload.get("vad_threshold", 0.06))
    doc.gaps = gaps_from_vad(segments, doc.duration_ms, min_gap_ms)
    report(30, f"人聲區間 {len(segments)} 段、間奏 {len(doc.gaps)} 段")

    # ── 3. 行級錨定 ───────────────────────────────────────────────────
    # ★這是對齊品質的最大槓桿★（§6.4）——
    # 有 LRC 時間戳就把長音檔切成「一行一小段」分別對齊，
    # 同時提升準確度並降低顯存需求。
    #
    # ★判斷依據必須是 source.had_line_anchors，不可用 doc.has_line_timing★
    #   S6 跑完會寫入 line.start_ms —— 若用「目前有沒有時間」判斷，重跑 S6
    #   時就會誤以為有錨點，**靜默地從「整首對齊」切換成「行級錨定」**，
    #   而且是拿自己上一輪的輸出當錨點。同一份輸入跑兩次走不同演算法，
    #   結果也不同 —— 這種不具冪等性的行為極難察覺。
    #   `source.had_line_anchors` 記錄的是「歌詞來源」有沒有提供錨點，
    #   不會被 S6 自己汙染。
    has_anchors = doc.source.had_line_anchors

    # ★錨點偏晚的話，對齊窗口要往前開得夠大才搆得到起唱點★（見
    #   estimate_anchor_lag 的說明）。只在有行錨點時才有意義。
    # ★peaks 要自己讀★ extract_waveform 回傳的是檔案大小之類的 metadata，
    #   波形資料在 waveform.json 裡。後處理本來也要用，提前讀一次共用。
    peaks = json.loads(
        (work_dir / "waveform.json").read_text(encoding="utf-8"))["peaks"]
    anchor_lag = 0
    if has_anchors:
        anchor_lag = min(estimate_anchor_lag(doc.lines, peaks,
                                             payload.get("waveform_pps", 50)),
                         LAG_MAX_MS)
    # 進度列上看得到的字：白話（2026-10-17 再評估：原本「行級錨定／無行級錨點」）
    report(35, ("依每一句的時間對齊" + (f"（歌詞的時間偏晚 {anchor_lag} 毫秒，已放寬範圍）"
                                    if anchor_lag else ""))
           if has_anchors else "歌詞沒有每一句的時間，整首一起對齊")

    # ── 4. 逐字對齊 ───────────────────────────────────────────────────
    requested = payload.get("aligner", "ctc_forced_aligner")
    aligner_id, downgrade = resolve_aligner(requested, language)
    report(40, f"逐字對齊（{aligner_id}）"
               + (f"　※{requested} 無法使用，已降級" if downgrade else ""))
    aligned = _align(doc, vocals, model_dir, aligner_id, language, has_anchors,
                     report, anchor_lag=anchor_lag)

    # ── 4b. 逐句打點的修正（§6.4.18）──────────────────────────────────
    # ★每次對齊都要做★ 打點是使用者給的持久約束：換了人聲分離模型、改了語言
    #   而重跑 S6 時，有打點的句子要照樣被修正，不可以被整首對齊的結果蓋回去。
    # ★放在後處理之前★ 與其他對齊結果一樣，接著走長音補償、起音吸附。
    # ★一律用 ctc 重對★ 打點對齊的解碼是 ctc 的（見 ctc_aligner.correct_by_taps）；
    #   使用者選了別的對齊器時，這一步會另外載入 ctc（多約 10 秒）。
    taps: dict[str, Any] = {"realigned": [], "kept": [], "failed": []}
    if any(l.tap_start_ms is not None for l in doc.lines):
        from app.core.providers.local import ctc_aligner  # noqa: PLC0415

        report(86, "依逐句打點修正")
        taps = ctc_aligner.correct_by_taps(doc, vocals, language,
                                           lambda p, m: report(86 + p * 0.03, m))

    # ── 5–6. 後處理與保留手動編輯 ─────────────────────────────────────
    report(90, "後處理")
    pps = payload.get("waveform_pps", 50)
    orphan_lines: list[dict[str, Any]] = []   # 被拉回來的孤兒字

    # ── 5a. 先收攏孤兒字，再把句首字搬到換氣之後（§6.4.17）────────────
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 順序是被基準逼出來的：孤兒字先、句首字後、長音補償最後 ★★        ║
    # ║                                                                      ║
    # ║ ① 孤兒字先：首字與第二字相隔好幾秒時，那是 `_pull_in_orphans` 的     ║
    # ║   事（它看信心度判斷哪一群才是對的）。句首字規則若先動手把空檔填掉，║
    # ║   孤兒字收攏就不再介入 —— 台語基準一句「整句都晚了 9 秒」的歌詞，    ║
    # ║   首字被搬去貼著錯的第二字，整句變成錯 19 秒（起點 MAE 151→162）。   ║
    # ║   換成這個順序後 151→143，20 首沒有一首變差。                        ║
    # ║ ② 句首字在長音補償之前：補償的延伸上限是「下一句首字的起點」，      ║
    # ║   首字還沒搬就補，上一句的尾字會停在錯的位置。所以這兩步都要在      ║
    # ║   逐行迴圈之前、對所有行做完。                                       ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    for line in doc.lines:
        words = [w for w in line.words if w.end_ms > w.start_ms]
        if not words:
            continue
        side: list[str] = []
        moved = _pull_in_orphans(words, side)
        if moved:
            # side：搬的是首字那側（head）還是尾字那側（tail），見 _pull_in_orphans
            orphan_lines.append({"index": line.index, "text": line.text[:24],
                                 "words": moved, "side": side[0] if side else None})
    heads_log: list[dict[str, Any]] = []
    detach_line_heads(doc.lines, peaks, pps, heads_log)

    # ★人聲區間的配對要用搬過之後的行起點★
    vad_by_line = _match_lines_to_vad(doc.lines, segments) if segments else {}
    # ★整首算一次★ 逐行算會重複解碼同一個檔案（實測 5 分鐘歌約 1–2 秒）
    flux = onset_envelope(vocals) if payload.get("snap_onsets", True) else None
    rescued_total = 0                         # 從靜音區救回的字（見 _rescue_silent_words）
    rescued_lines: list[dict[str, Any]] = []
    for i, line in enumerate(doc.lines):
        # 尾字的延伸上界＝下一行首字起點；最後一行則到全曲結束
        nxt = next((l for l in doc.lines[i + 1:] if l.words), None)
        limit = nxt.words[0].start_ms if nxt else doc.duration_ms
        _moved, rescued = postprocess(line, vad_by_line.get(line.index),
                                      peaks=peaks, pps=pps, limit_ms=limit,
                                      flux=flux, pull_orphans=False)
        if rescued:
            rescued_total += rescued
            rescued_lines.append({"index": line.index, "text": line.text[:24],
                                  "words": rescued})
        # ★行的起訖要跟著逐字結果走★ 後處理可能把首字往後夾、把尾字拉長，
        #   但 ASS 的 `Dialogue` 用的是**行**的時間 —— 不同步的話，字幕會
        #   在還沒開始唱的地方就整行出現（實測前奏 34 秒的歌在 0:01 就跳字）。
        if line.words:
            # ★起訖必須來自同一個來源★（2026-09-07）
            #   舊版是 start 取字、end 取 `max(原本的 end, 字的 end)`。
            #   兩個值來自不同框架，只要對齊把某行放歪，就會湊出
            #   「新的早起點 ＋ 舊的晚終點」這種橫跨上百秒的行 ——
            #   實測《告白氣球》有三行變成 56s／145s／136s，字幕在畫面上
            #   掛著不走。原本的 max 是想保住 stretch_sustained 拉長的尾音，
            #   但那個拉長已經寫進 words[-1].end_ms 了，不必再 max 一次。
            line.start_ms = line.words[0].start_ms
            line.end_ms = line.words[-1].end_ms

    # ── 行長度合理性檢查 ────────────────────────────────────────────
    #   ★「有結果」不等於「結果對」★
    #   對齊器一定會回傳東西，所以不能只看它有沒有拋例外。一行歌詞唱超過
    #   MAX_LINE_MS 幾乎不可能，出現就代表這行被放到錯的音訊視窗去對了。
    #   這裡不改資料（改了只是把錯誤藏起來），而是**降信心度並列進回傳值**，
    #   讓警告浮到 UI 上、字幕時間軸頁也會標成待確認。
    over = [l for l in doc.lines
            if l.words and l.end_ms - l.start_ms > MAX_LINE_MS]
    for l in over:
        for w in l.words:
            w.confidence = min(w.confidence, 0.2)
    over_long = [{"index": l.index, "text": l.text[:24],
                  "ms": l.end_ms - l.start_ms} for l in over]

    # ── 行順序單調性檢查 ────────────────────────────────────────────
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 行的順序也要檢查，不只是長度 ★★（2026-09-14 實測）                ║
    # ║                                                                      ║
    # ║ 上面那段只查「一行會不會太長」，但對齊還有另一種錯法：**把某行放到   ║
    # ║ 前面去了**。實測〈我問天〉出現兩處 —— `[01:18.89]` 之後接           ║
    # ║ `[01:10.21]`（早 8.7 秒）、`[03:32.83]` 之後接 `[02:59.80]`（早 33   ║
    # ║ 秒），兩處都是**重複出現的「我問天」被對到前一次的位置**。           ║
    # ║                                                                      ║
    # ║ ★S5 的原始輸出順序是好的★ 實測 `lyrics.s5.json` 57 行零倒退，是      ║
    # ║ S6 對齊後才亂 —— 因為行的起訖跟著對齊後的字走（見上方                ║
    # ║ `line.start_ms = line.words[0].start_ms`），CTC 在重複歌詞上有歧義。 ║
    # ║                                                                      ║
    # ║ 處理方式與 MAX_LINE_MS 完全一致：**不改資料**（改了只是把錯誤藏      ║
    # ║ 起來），降信心度並列進回傳值，讓警告浮到 UI、時間軸頁標成待確認。    ║
    # ║ LRC 輸出端另有排序保護，確保成品格式合法（見 `to_lrc`）。            ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    # ★只報「看得出來」的倒退★（2026-09-14）實測出現過「早了 5 毫秒」這種
    #   取整誤差級的倒退 —— 訊息印出來是「早了 0.0 秒」，對使用者毫無意義，
    #   而且那種程度不影響觀感（LRC 輸出端的排序已經把格式修好了）。
    #   門檻取 100ms：低於這個值的先後差異，人眼在字幕上分辨不出來。
    OUT_OF_ORDER_MIN_MS = 100
    timed_lines = [l for l in doc.lines if l.words]
    out_of_order = []
    for prev, cur in zip(timed_lines, timed_lines[1:]):
        if prev.start_ms - cur.start_ms > OUT_OF_ORDER_MIN_MS:
            for w in cur.words:
                w.confidence = min(w.confidence, 0.2)
            out_of_order.append({
                "index": cur.index, "text": cur.text[:24],
                "start_ms": cur.start_ms, "prev_start_ms": prev.start_ms,
                "earlier_by_ms": prev.start_ms - cur.start_ms})

    crammed = detect_crammed_lines(
        doc.lines, payload.get("low_confidence_threshold", 0.30))
    # ★擠壓的行在歌詞裡重複出現過嗎★（2026-09-30，§6.4.13）歌詞**多寫**一段重複
    #   時，多出來那段沒人唱，只好擠在剩下的時間裡 —— 擠壓行會是重複的文字。
    #   runner 據此把警告的原因講對（原本一律推測是「前奏和聲、分離殘留」）。
    #   實測八首「多寫」全部觸發擠壓警告，但文字把原因講錯了。
    mark_repeated(crammed, doc.lines)
    # 孤立行順便算「該放回哪裡」、多貼沒唱的行 —— 兩者都要看人聲區間（2026-10-21）
    stranded = detect_stranded_lines(doc.lines, segments)
    unsung = detect_unsung_lines(doc.lines, segments, crammed,
                                 payload.get("low_confidence_threshold", 0.30))

    # ★對齊完成後用行時間重算間奏★ VAD 版本是給對齊前用的初判，
    #   它會被人聲分離的殘留騙掉（見 gaps_from_lines 的說明）。
    doc.gaps = gaps_from_lines(doc.lines, doc.duration_ms, min_gap_ms)

    # ★歌詞少寫了一段重複嗎★（2026-09-30，§6.4.13）找「有人聲卻沒字幕」的中段
    #   長洞，把歌詞各段拿去對，對得上就警告。★放在最後★ 行的時間要先定案；
    #   對齊器的模型也已經釋放了（兩份模型並存實測會崩）。★失敗不可以讓 S6 失敗★
    try:
        from app.core.pipeline import missing_repeat  # noqa: PLC0415

        missing = missing_repeat.find(vocals, segments, doc.lines, language, report)
    except Exception as exc:  # noqa: BLE001 — 這只是建議，不能擋住製作
        missing = {"probed": [], "suspects": [],
                   "error": f"{type(exc).__name__}: {exc}"[:200]}

    thr = payload.get("low_confidence_threshold", 0.30)
    # ★信心度剛好是 0 的字也要算進來★（2026-09-13 修正）
    #   舊判準是 `0 < w.confidence < thr`，把 confidence == 0 的字排除在外。
    #   但 0 不是「沒資料」，而是**對齊徹底失敗**的標記：
    #     · `_even_words()` 對不出來時把字平均攤開，信心度標 0
    #     · `_fill_words()` 拿不到該 token 的結果時，補一個信心度 0 的字
    #     · `_score_to_confidence(None)` 回 0
    #   這三種都是最該請使用者確認的字，卻是唯一不被統計到的。
    #   字幕時間軸頁（editor.js）畫紅框用的判準一直是 `confidence < 0.30`（含 0），
    #   所以舊版會出現「畫面標了 198 個字，警告卻說 177 個」的矛盾。
    #   實測：告白氣球漏算 21 字、馬到成功漏算 30 字。
    low = sum(1 for l in doc.lines for w in l.words if w.confidence < thr)
    total = sum(len(l.words) for l in doc.lines)

    # ★一行裡換人唱的，補上每個字的聲部★（2026-10-01，§6.4.14）S5 從歌詞標記
    #   「(女)為何你不懂 (男)別說我不懂」只能記下「哪一段是誰」，逐字要到這裡
    #   才有。對不上的行（使用者改過字）整行不動，不會套到錯的字上。
    from app.core.lyrics.singer_marks import fill_word_singers  # noqa: PLC0415

    singer_parts_lines = fill_word_singers(doc.lines)

    atomic_write_text(lyrics_path, doc.model_dump_json(indent=2))   # 換名撞上佔用會重試（fsutil）
    save_s6_snapshot(work_dir, doc)

    report(100, "完成")
    return {
        "aligner": aligner_id,
        "aligner_requested": requested,
        "aligner_downgraded": downgrade,
        # ★音訊送出去這件事一定要留痕跡★（§6.6 鐵則 5，2026-09-29 補上）
        #   S5 的 asr_uploaded、S3 的 separator_uploaded 早就有，只有線上對齊
        #   一直漏著 —— 使用者用了 ElevenLabs 對齊，畫面上卻完全看不出人聲有
        #   上傳過。runner 會把它寫進 job 的警告。
        "aligner_uploaded": upload_note(aligned),
        "had_line_anchors": has_anchors,
        # ★行錨點偏晚多少★ 0 表示沒偏或偏早。偏移大的歌對齊品質必然差，
        #   這個數字是事後追查「為什麼這首特別爛」最直接的線索。
        "anchor_lag_ms": anchor_lag,
        "vad_segments": len(segments),
        "gaps": len(doc.gaps),
        "lines": len(doc.lines),
        "singer_parts_lines": singer_parts_lines,   # 一行換人、已補上逐字聲部的行數
        "words": total,
        "low_confidence_words": low,
        "waveform": wf,
        "aligned": aligned,
        # ★行長度不合理的行★ 空列表代表沒問題。
        #   runner 會把它變成警告，使用者才知道要去字幕時間軸頁看哪幾行。
        "over_long_lines": over_long,
        # ★被對到前面去的行★（2026-09-14）重複歌詞在 CTC 上有歧義，
        #   實測〈我問天〉的「我問天」被對到前一次出現的位置，行序因此倒退。
        "out_of_order_lines": out_of_order,
        # ★被硬塞進一小段音訊的行★（2026-09-18）字擠在一起、行特別短、
        #   信心特別低 —— 多半是 VAD 把前奏的和聲當成人聲，而歌詞又沒有
        #   行級錨點可以把行釘回正確位置。整首會因此往前錯位一格。
        "crammed_lines": crammed,
        # ★被丟到離其他歌詞很遠的孤立行★（2026-09-18）跟 crammed 是不同的
        #   形狀：那個是「字擠在一起」，這個是「整行搬到別的地方」，
        #   密度反而正常 —— 所以兩支偵測缺一不可。
        "stranded_lines": stranded,
        # ★歌詞多貼了、實際上沒唱的行★（2026-10-21）一行攤進沒有人聲的間奏、
        #   旁邊幾行擠在一起 —— 跟「整首往前錯一格」的擠壓不同，這種只要刪掉那幾行。
        "unsung_lines": unsung,
        # ★歌詞可能少寫了一段重複★（2026-09-30）probed＝試過的洞與最好的候選，
        #   suspects＝信心度達門檻、要警告的。見 missing_repeat.py 的檔頭。
        "missing_repeat": missing,
        # ★被 CTC 丟到音訊尾端、已拉回來的字★
        #   拉回來的位置是估的（貼著前一個字），所以要讓使用者知道。
        "orphan_lines": orphan_lines,
        # ★被丟進行內靜音區、已拉回有聲段的字★（2026-09-13）
        #   位置是「該段等分」估出來的，不是對齊器算的，一樣要講。
        "rescued_words": rescued_total,
        "rescued_lines": rescued_lines,
        # ★句首字被搬到換氣之後的行★（2026-10-02，§6.4.17）不是警告 —— 基準上
        #   搬動的幾乎都搬對了；留著是讓事後追查「這個字為什麼在這裡」有線索。
        "line_heads_moved": heads_log,
        # ★依逐句打點修正的結果★（§6.4.18）realigned＝重對了哪幾句、kept＝整首
        #   對齊本來就跟打點對得上、failed＝解碼失敗（維持整首對齊的結果）
        "tap_corrections": taps,
    }


def run_taps(payload: dict[str, Any], report: Callable[[float, str], None]) -> dict[str, Any]:
    """字幕時間軸頁「對齊已打點的句子」的 GPU 子行程進入點（§6.4.18）。

    ★吃的是頁面上的草稿，不是 lyrics.json★ 使用者可能還有沒存檔的修改；
      這裡只回傳指定那幾句的新逐字時間，由頁面套進草稿（可以復原）。
      ★其他句子一個字都不動★ —— 不重跑 S6，所以手動調過、但沒鎖定的字不會被蓋掉。

    payload：
      work_dir   工作區（讀 waveform.json，做長音補償與起音吸附）
      vocals     人聲軌
      language   語言（台語走台羅）
      doc        頁面上的草稿（LyricsDoc 的 JSON）
      indices    要對齊的句子（line.index）
      force      True＝一律重對並鎖定（使用者指定重打的句子）；
                 False＝只重對跟打點對不上的（「完成打點」）
    """
    work_dir = Path(payload["work_dir"])
    vocals = Path(payload["vocals"])
    doc = LyricsDoc.model_validate(payload["doc"])
    want = set(payload.get("indices") or [])
    from app.core.providers.local import ctc_aligner  # noqa: PLC0415

    stats = ctc_aligner.correct_by_taps(doc, vocals, payload.get("language", "zh"),
                                        lambda p, m: report(p * 0.9, m),
                                        indices=want or None,
                                        force=bool(payload.get("force")))
    done = set(stats["realigned"])
    if done:
        report(92, "長音補償與起音吸附")
        peaks = json.loads((work_dir / "waveform.json").read_text(encoding="utf-8"))["peaks"]
        pps = payload.get("waveform_pps", 50)
        flux = onset_envelope(vocals)
        # ★句首字規則也要跑★（§6.4.17，與 run() 同一個順序：句首字 → 逐行後處理）
        #   瀏覽器實測〈蒲公英〉：打點在正確位置附近，那一句的「一」仍被放到換氣之前
        #   260ms（上一句「裡」與「一」同母音）—— 完整 S6 有這道規則，這條路原本沒跑
        detach_line_heads([l for l in doc.lines if l.index in done], peaks, pps)
        for i, line in enumerate(doc.lines):
            if line.index not in done:
                continue
            nxt = next((l for l in doc.lines[i + 1:] if l.words), None)
            limit = nxt.words[0].start_ms if nxt else doc.duration_ms
            postprocess(line, None, peaks=peaks, pps=pps, limit_ms=limit, flux=flux)
            # ★強制模式：後處理做完才鎖定★ 鎖早了長音補償與起音吸附會跳過它們
            if payload.get("force"):
                for w in line.words:
                    w.locked = True
            if line.words:
                line.start_ms = line.words[0].start_ms
                line.end_ms = line.words[-1].end_ms
    report(100, "完成")
    return {
        **stats,
        # 只回傳重對過的那幾句 —— 頁面只換這些，其他句子維持草稿原樣
        "lines": {str(l.index): json.loads(l.model_dump_json())
                  for l in doc.lines if l.index in done},
    }


def _restore_anchors_from_s5(doc: LyricsDoc, work_dir: Path) -> None:
    """把行錨點還原成 S5 的原始值（就地修改 doc）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ S6 讀寫同一個 lyrics.json，所以它不是冪等的 ★★（2026-09-07）      ║
    ║                                                                      ║
    ║ `STAGE_CONSUMERS` 允許 S6 單獨重跑（換對齊器、或崩潰後續跑）。       ║
    ║ 但 S6 會把對齊後的行起訖寫回 lyrics.json —— 第二次跑時，它拿到的     ║
    ║ 「行錨點」已經是自己上次的輸出，不是 S5 的歌詞時間戳。               ║
    ║                                                                      ║
    ║ 實測《告白氣球》：第一次對齊把某行寫成 0ms 起點，第二次就在那個      ║
    ║ 巨大視窗裡「成功」對齊出一行 145 秒的字幕 —— 字幕在畫面上掛著       ║
    ║ 一分半鐘不走。**每重跑一次就錯得更遠**。                             ║
    ║                                                                      ║
    ║ 解法：S5 的輸出另存一份唯讀快照，S6 永遠從快照取行錨點。             ║
    ║ 只還原 start_ms／end_ms —— 使用者在字幕時間軸頁鎖定的字（locked）    ║
    ║ 存在 lyrics.json 裡，那些必須保留（§4.7）。                          ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    snap = work_dir / "lyrics.s5.json"

    if not snap.exists():
        # 首次執行（或舊工作區）→ 用目前的內容建快照。
        # 舊工作區的 lyrics.json 可能已經是對齊過的，那就只能以它為準；
        # 至少從現在起不會再繼續漂移。
        snap.write_text(doc.model_dump_json(indent=2), encoding="utf-8")
        return

    origin = LyricsDoc.model_validate_json(snap.read_text(encoding="utf-8"))
    by_index = {l.index: l for l in origin.lines}
    for line in doc.lines:
        src = by_index.get(line.index)
        # 文字對不上代表快照過期（例如使用者改了歌詞），這行就不還原
        if src is not None and src.text == line.text:
            line.start_ms = src.start_ms
            line.end_ms = src.end_ms


def _match_lines_to_vad(lines: list[Line], segments: list[tuple[int, int]]) -> dict[int, int]:
    """把每一行對到它該落在的有聲區間起點，供後處理夾住首字。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 防線不可以「要先猜對才會生效」★★（2026-09-06 使用者回報）          ║
    ║                                                                      ║
    ║ 舊版是「取起點最接近的區間，且相差 < 3 秒才採用」。問題是：           ║
    ║ **對齊錯得越離譜，這條防線越不會啟動** —— 它保護得了小偏差，          ║
    ║ 保護不了真正需要它的大偏差。                                          ║
    ║                                                                      ║
    ║ 實測《回到過去》：前奏 34 秒，而對齊器把第一行放在 0 ms。             ║
    ║ 與第一個有聲區間差了 34 秒 → 超過 3 秒門檻 → 不配對 → 首字下限        ║
    ║ 完全沒生效。成品在 0:01 就打出「一盞黃黃舊舊的燈」，而那句要到        ║
    ║ 40 秒才唱，第一個字的 `\\kf` 長達 30 秒。                             ║
    ║                                                                      ║
    ║ 改成：**行起點落在哪個區間裡就用哪個；落在間奏裡就用它後面那個**。    ║
    ║ 這條規則沒有門檻，任何偏差都會被夾住。                                ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    out: dict[int, int] = {}
    if not segments:
        return out
    for l in lines:
        if not l.has_timing:
            continue
        # ① 落在某個有聲區間內 → 就是它
        inside = next((s for s in segments if s[0] <= l.start_ms <= s[1]), None)
        if inside is not None:
            out[l.index] = inside[0]
            continue
        # ② 落在間奏（或整首之前）→ 用後面最近的那個有聲區間
        #    歌詞不可能在沒有人聲的地方開始唱。
        after = next((s for s in segments if s[0] > l.start_ms), None)
        if after is not None:
            out[l.index] = after[0]
            continue
        # ③ 已經超過最後一個有聲區間 → 夾在最後一段的起點
        out[l.index] = segments[-1][0]
    return out


# 已實作的對齊器。其餘一律降級到 FALLBACK_ALIGNER（見 _align 的說明）。
IMPLEMENTED_ALIGNERS = {"ctc_forced_aligner", "navi0105_aligner"}
FALLBACK_ALIGNER = "ctc_forced_aligner"
# ★打點對齊★（2026-10-02，§6.4.18）製作頁「歌詞對齊」選單的一個選項：做完會停在
#   預覽、等使用者到字幕時間軸頁打點。S6 本身照常用 ctc 整首對齊（見 resolve_aligner）。
TAP_ALIGNER = "tap"
# ★已移除的對齊器★（2026-10-02 使用者實測對不準，要求移除；§6.4.8／§6.4.12）
#   舊工作區或另一台電腦的設定可能還指著它們 —— 照樣降級回 ctc，但訊息講實話
#   （「已移除」而不是「尚未實作」，免得使用者以為之後會有）。
REMOVED_ALIGNERS = {"qwen3_forced_aligner": "Qwen3-ForcedAligner-0.6B",
                    "stars_aligner": "STARS"}
# ★只會念國語的對齊器★（2026-09-30）輸出類別是國語拼音（navi0105），其他語言
#   送進去等於叫它把台語／英文當國語念 —— 台羅（§6.4.5）花了一輪才修掉的就是
#   這個錯。"auto" 放行：S5 定案不了語言的歌絕大多數是國語，而選它的人本來就是
#   衝著國語歌來的。值是實作模組名（`unavailable_reason()` 在那裡）。
MANDARIN_ONLY_ALIGNERS = {"navi0105_aligner": "navi_aligner"}


def upload_note(aligned: Any) -> str | None:
    """線上對齊器的「上傳紀錄」—— 本機對齊器回 None。

    ★看 stats 有沒有 endpoint 與 http_calls，不看對齊器名稱★ 線上對齊器
      （目前只有 eleven_aligner）自己把這幾個欄位填進 stats；日後新增別家，
      只要填同樣的欄位就會自動有紀錄，不必回來改這裡。
    ★格式與 S5 的 asr_uploaded 一致★ 開頭都是「這首的○○是送到外部服務」，
      使用者在警告區一眼就能對上是哪一個階段送出去的。
    """
    if not isinstance(aligned, dict) or not aligned.get("endpoint") \
            or not aligned.get("http_calls"):
        return None
    ids = aligned.get("request_ids") or []
    shown = "、".join(ids[:3]) + (f" 等 {len(ids)} 筆" if len(ids) > 3 else "")
    return (f"這首的歌詞對齊是送到外部服務「{aligned.get('provider') or '線上對齊器'}」完成的"
            f"（人聲軌 {aligned.get('uploaded_bytes', 0) / 1048576:.1f} MB 與歌詞，"
            f"分 {aligned['http_calls']} 次請求上傳至 {aligned['endpoint']}，"
            f"{aligned.get('requested_at', '')} 開始"
            + (f"；請求編號 {shown}" if ids else "") + "）")


def resolve_aligner(aligner_id: str, language: str | None = None) -> tuple[str, str | None]:
    """決定實際要用的對齊器。回傳 (實際使用的, 降級原因或 None)。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 對齊器一律降級，不可直接 raise ★★（2026-09-04）                    ║
    ║                                                                      ║
    ║ 規格書 §6.4.1 早就規定 MFA「偵測不到自動降級為 ctc_forced_aligner，  ║
    ║ 不報錯不中斷」—— 但實作只對 MFA 想過這件事，其餘未實作的對齊器直接  ║
    ║ 拋 NotImplementedError。                                             ║
    ║                                                                      ║
    ║ 後果：`--profile speed` 的預設 aligner 是 `whisperx`（§6.5 檔位表），║
    ║ 所以**極速檔位跑模式二必定在 S6 炸掉** —— 而且是在跑完 S3 人聲分離  ║
    ║ 之後才炸，前面幾十秒的 GPU 運算全部白費。                            ║
    ║                                                                      ║
    ║ 使用者選「極速」是在表達「我要快」，不是「我要 whisperx 這個特定演  ║
    ║ 算法」。拿不到就換一個能跑的，並明確告知 —— 這才是降級鏈的意義。    ║
    ╚══════════════════════════════════════════════════════════════════════╝

    `language` 是 S5 定案後的語言（runner 的 `_effective_language`）；
    不給就不檢查語言（舊呼叫端與測試）。
    """
    if aligner_id in MANDARIN_ONLY_ALIGNERS:
        if language and language not in ("zh", "auto"):
            what = {"nan": "台語", "yue": "粵語"}.get(language, f"「{language}」")
            return FALLBACK_ALIGNER, (
                f"對齊器 {aligner_id} 只會念國語，這首是{what}，已改用 {FALLBACK_ALIGNER}"
                + {"nan": "（台語會走台羅，比按國語發音準得多）",
                   "yue": "（粵語會同時試粵拼與國語拼音，取較有把握的）"}.get(language, ""))
        import importlib  # noqa: PLC0415

        mod = importlib.import_module(
            f"app.core.providers.local.{MANDARIN_ONLY_ALIGNERS[aligner_id]}")
        reason = mod.unavailable_reason()
        if reason:
            return FALLBACK_ALIGNER, (
                f"對齊器 {aligner_id} 目前無法使用（{reason}），已改用 {FALLBACK_ALIGNER}")
        return aligner_id, None
    if aligner_id in IMPLEMENTED_ALIGNERS:
        return aligner_id, None
    # ★打點對齊：底層是 ctc 整首對齊，再依打點修正★（§6.4.18）它不是另一個模型，
    #   而是「AI 對齊＋使用者的打點把關」—— 基準模擬實測這樣最準（見
    #   ctc_aligner.correct_by_taps 的方框）。不是降級，所以不回訊息。
    if aligner_id == TAP_ALIGNER:
        return FALLBACK_ALIGNER, None
    if aligner_id in REMOVED_ALIGNERS:
        return FALLBACK_ALIGNER, (
            f"對齊器 {REMOVED_ALIGNERS[aligner_id]} 已移除（實測對不準），"
            f"已改用 {FALLBACK_ALIGNER}")
    # ★線上對齊器：可用才放行，不可用當場降級★（§6.6 的既有原則）
    #   `registry.usable()` 已經檢查過「啟用了、設定合法、金鑰也在」——
    #   金鑰沒填就不該讓使用者跑完 57 秒的人聲分離才發現。
    if aligner_id.startswith("remote:"):
        from app.core.providers import registry  # noqa: PLC0415

        pid = aligner_id.split(":", 1)[1]
        if any(p.id == pid for p in registry.usable("alignment")):
            return aligner_id, None
        return FALLBACK_ALIGNER, (
            f"線上對齊器 {pid} 目前不可用（沒啟用、設定不完整，或 .env 裡沒有"
            f"對應的金鑰），已自動降級為 {FALLBACK_ALIGNER}")
    return FALLBACK_ALIGNER, (
        f"對齊器 {aligner_id} 尚未實作，已自動降級為 {FALLBACK_ALIGNER}"
        f"（§6.4.1 降級鏈）。逐字對齊仍會完成，只是未使用你指定的演算法")


def _align(doc: LyricsDoc, vocals: Path, model_dir: Path, aligner_id: str,
           language: str, has_anchors: bool,
           report: Callable[[float, str], None],
           *, anchor_lag: int = 0) -> dict[str, Any]:
    """呼叫對齊器。呼叫端負責先經 resolve_aligner() 決定 aligner_id。

    ★每個對齊器的 align_document 簽章必須完全相同★ 這裡只做分派，不做轉接 ——
      多一層參數對應就多一個「改了 A 忘了改 B」的地方。新增對齊器見 §6.1.1。
    """
    if aligner_id.startswith("remote:"):
        # ★線上對齊器多收一個 provider 設定★ 端點與金鑰環境變數都在裡面
        from app.core.providers import registry  # noqa: PLC0415
        from app.core.providers.remote.eleven_aligner import (  # noqa: PLC0415
            align_document as remote_align)

        pid = aligner_id.split(":", 1)[1]
        prov = next((p for p in registry.usable("alignment") if p.id == pid), None)
        return remote_align(doc, vocals, model_dir, language, has_anchors, report,
                            anchor_lag=anchor_lag, provider=prov)
    if aligner_id == "navi0105_aligner":
        from app.core.providers.local.navi_aligner import align_document  # noqa: PLC0415
    else:
        from app.core.providers.local.ctc_aligner import align_document  # noqa: PLC0415
    return align_document(doc, vocals, model_dir, language, has_anchors, report,
                          anchor_lag=anchor_lag)
