"""S5-C｜ASR 語音辨識轉寫（規格書 §4.6 C、§6.3）。

★這是 S5 的第三條路，且是唯一需要 GPU 的一條★
`--lyrics-source auto|manual` 在父行程直接跑（見 `s5_lyrics.py`）；
`--lyrics-source asr` 走這裡，由 `gpu_worker` 派到子行程執行。

──────────────────────────────────────────────────────────────────────────
★為什麼 ASR 不是備援而是常態路徑★（規格書 §4.6 A 實測）

  LRCLIB 對華語新歌的收錄率明顯偏低 —— 實測「還可以愛嗎／黃霄雲」
  （2019 熱門華語歌）**精確查詢 404、模糊搜尋 0 筆**；經典老歌「月亮
  代表我的心／鄧麗君」則命中 20 筆。

  在爬蟲來源實作出來之前，ASR 是「線上查不到歌詞」時唯一能自動產出
  成品的路徑。沒有它，每首查不到的歌都要人工先備好一份歌詞檔 ——
  批次模式（一次丟一整個資料夾）等於失效。
──────────────────────────────────────────────────────────────────────────

★ASR 的輸出天生帶行級錨點★
  Whisper 的 segment 時間戳直接就是行級錨點，而 §6.4 說那是 S6 對齊品質
  的最大槓桿。所以「ASR → S6」的逐字準度反而**優於**「手打純文字歌詞
  → S6」（後者完全沒有錨點，只能整首對齊）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from app.core.lyrics.base import normalize_cjk
from app.core.pipeline.s5_lyrics import DEFAULT_MIN_GAP_MS, compute_gaps
from app.core.fsutil import atomic_write_text


def run(payload: dict[str, Any], report: Callable[[float, str], None]) -> dict[str, Any]:
    """執行 S5-C。產出 `lyrics.json`。

    payload:
      work_dir      工作區
      vocals        分離出的人聲檔（★不對原曲辨識★，伴奏會嚴重干擾辨識率）
      asr           ASR 模型代號
      language      語系（已由父行程解析完成，這裡不再猜）
      opencc_mode   繁簡正規化模式
      min_gap_ms    間奏門檻
      meta          S1 的中繼資料（歌名／歌手／時長）
    """
    # ★走分派層，不直接 import 特定實作★
    #   S5-C 現在有兩條架構完全不同的路徑（transformers ／ FireRedASR 自有），
    #   由 `providers.local.asr` 依模型代號分派。
    from app.core.providers.local.asr import resolve_asr, transcribe  # noqa: PLC0415

    work_dir = Path(payload["work_dir"])
    vocals = Path(payload["vocals"])
    if not vocals.exists():
        raise FileNotFoundError(
            f"ASR 需要分離後的人聲軌，但找不到 {vocals}（S3 是否已完成？）")

    requested = payload.get("asr", "whisper_large_v3_turbo")
    language = payload.get("language", "auto")
    # ★語系要先取出再解析模型★ FireRedASR-AED 是華語模型，
    #   遇到英／日／韓歌要降級 —— 那個判斷需要 language。
    asr_id, downgrade = resolve_asr(requested, language)
    meta = payload.get("meta") or {}

    report(10, f"語音辨識（{asr_id}）" + ("　※已降級" if downgrade else ""))
    doc, stats = transcribe(vocals, asr_id, language, report)

    # ── 繁簡正規化（§4.6.1）──────────────────────────────────────────
    # ★這不是防禦性設計，是必需品★ Whisper 系模型對中文預設輸出**簡體**，
    #   不轉換成品就會出現簡體字幕。與線上歌詞來源走同一個轉換器。
    opencc_mode = payload.get("opencc_mode", "s2tw")
    converted = 0
    if opencc_mode != "off":
        for line in doc.lines:
            zh = normalize_cjk(line.text, opencc_mode)
            if zh != line.text:
                converted += 1
                line.text = zh
        doc.source.opencc_applied = converted > 0

    # 中繼資料以 S1 為準 —— 那是使用者的檔案
    doc.song.title = meta.get("title", "")
    doc.song.artist = meta.get("artist", "")
    doc.song.album = meta.get("album", "")
    doc.duration_ms = meta.get("duration_ms", 0)

    # 最後一行若沒有結束時間，補到全曲結束
    if doc.lines and doc.lines[-1].end_ms <= doc.lines[-1].start_ms:
        doc.lines[-1].end_ms = doc.duration_ms or doc.lines[-1].start_ms

    doc.gaps = compute_gaps(doc, payload.get("min_gap_ms", DEFAULT_MIN_GAP_MS))

    out = work_dir / "lyrics.json"
    atomic_write_text(out, doc.model_dump_json(indent=2))   # 換名撞上佔用會重試（fsutil）

    report(100, f"辨識完成，{len(doc.lines)} 行")
    return {
        "source": "asr",
        "matched_by": asr_id,
        "asr_requested": requested,
        "asr_downgraded": downgrade,
        # ★音訊送出去這件事一定要留痕跡★（§6.6 鐵則 5）
        #   runner 會把它寫進 job 的 warnings，成品旁邊的警告區看得到。
        #   使用者事後想確認「這首歌的歌詞是不是上傳過」時，job.json 就是答案。
        "asr_uploaded": (
            f"這首的語音辨識是送到外部服務「{stats.get('provider', asr_id)}」完成的"
            f"（人聲軌 {stats.get('uploaded_bytes', 0) / 1048576:.1f} MB 已上傳至 "
            f"{stats.get('endpoint', '')}）"
            if asr_id.startswith("remote:") else None),
        "line_count": len(doc.lines),
        "has_line_anchors": doc.source.had_line_anchors,
        "has_word_anchors": False,
        "opencc_applied": doc.source.opencc_applied,
        "opencc_converted_lines": converted,
        "gap_count": len(doc.gaps),
        "can_skip_align": False,
        **stats,
    }


# ── 語系判定（§6.3.1）─────────────────────────────────────────────────────
# ★父行程用，不 import torch★ 放在這裡是因為它只服務 ASR 路徑。
DEFAULT_TAIGI_KEYWORDS = [
    "台語", "臺語", "閩南", "閩南語", "河洛", "洛語",
    "Taigi", "Tâi-gí", "Taiwanese", "Hokkien",
]
# ★粵語也一樣靠名稱判定★（2026-10-11）粵語流行歌的歌詞幾乎都是書面中文
#   （MIR-MLPop 粵語 30 首只有 1 首出現「嘅、咗、冇」這類口語字），看歌詞分不出
#   來；而「(粵語版)」這種標題很常見。台語先比 —— 兩組字串沒有重疊。
DEFAULT_YUE_KEYWORDS = ["粵語", "粤语", "廣東話", "广东话", "Cantonese"]


def resolve_language(explicit: str, source_path: Path,
                     keywords: list[str] | None = None) -> tuple[str, str | None]:
    """決定送給 ASR 的語系。回傳 (語系, 判定說明或 None)。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ Whisper 偵測不到台語，`auto` 永遠選不到 Breeze-ASR-26 ★★         ║
    ║                                                                      ║
    ║ Whisper 的語言標籤集合裡**沒有台語（nan）** —— 台語音訊送進去做語言 ║
    ║ 偵測，結果必定是 `zh`（國語）。所以 §6.3 那張「nan → Breeze-ASR-26」║
    ║ 的表在純 auto 模式下是一條死路。                                     ║
    ║                                                                      ║
    ║ 補救是檔名關鍵字前置判定：檢查檔案名稱**及其上兩層資料夾名稱**，    ║
    ║ 命中就強制 nan。這樣「一整個台語歌資料夾丟進去批次」才會自動生效， ║
    ║ 不必逐首指定。                                                       ║
    ╚══════════════════════════════════════════════════════════════════════╝

    優先序（§6.3.1，命中即停）：
      1. 使用者顯式指定 —— 永遠優先
      2. 檔名／資料夾關鍵字 → 強制 nan（台語）或 yue（粵語，2026-10-11）
      3. Whisper 自行偵測（在 zh/en/ja/ko 之間）

    ★判定結果不只給語音辨識用★（2026-09-30）runner 在 S5 開頭呼叫它、兩條
      歌詞路都用，並把結果記進 S5 的 meta（`language_resolved`）讓 S6 讀 ——
      原本只有 AI 聽寫用得到，S6 仍拿 `spec.language`（auto），於是辨識用台語
      模型、逐字對齊卻按國語發音。★說明只講「判定了什麼」★ 判定之後會改變
      哪些事（辨識模型、對齊走台羅）依歌詞來源而不同，由呼叫端補上。
    """
    if explicit and explicit != "auto":
        return explicit, None

    kws = keywords or DEFAULT_TAIGI_KEYWORDS
    # 檔名 ＋ 往上兩層資料夾名
    parts = [source_path.stem, *[p.name for p in list(source_path.parents)[:2]]]
    haystack = " ".join(parts).lower()
    for kw in kws:
        if kw.lower() in haystack:
            hit = next(p for p in parts if kw.lower() in p.lower())
            return "nan", f"已依名稱「{hit}」自動判定為台語"
    for kw in DEFAULT_YUE_KEYWORDS:
        if kw.lower() in haystack:
            hit = next(p for p in parts if kw.lower() in p.lower())
            return "yue", f"已依名稱「{hit}」自動判定為粵語"

    # 交給 Whisper 自己偵測（它在 zh/en/ja/ko 之間分得出來）
    return "auto", None


def choose_asr(profile_asr: str, language: str, cfg: dict) -> str:
    """依語系覆寫 ASR 模型。台語一律強制 Breeze-ASR-26，不分檔位（§6.3）。

    這層與 `config.resolve_models()` 的 `language_overrides` 是同一個規則，
    但 `resolve_language()` 可能在**解析模型之後**才把語系改成 nan
    （檔名關鍵字判定），所以這裡要再套一次，否則檔名判定出來的台語
    仍然會用到 whisper。
    """
    override = (cfg.get("language_overrides", {}).get(language) or {}).get("asr")
    return override or profile_asr

