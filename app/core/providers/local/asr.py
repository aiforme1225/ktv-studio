"""ASR 分派層（規格書 §6.3）。

S5-C 現在有**兩條架構完全不同**的路徑，這一層讓 `s5_asr.run()` 不必知道
自己在跑哪一條：

  whisper_large_v3_turbo   transformers ／ WhisperForConditionalGeneration
  breeze_asr_26            同上（Breeze-ASR-26 就是 whisper-large-v2 的微調版）
  firered_asr              FireRedASR-AED，自有架構，模型自己不吐時間戳

兩邊的 `transcribe()` 簽章相同，回傳同樣的 `(LyricsDoc, stats)`；
繁簡轉換、中繼資料回填、gaps 計算都在 `s5_asr.run()` 裡共用。

★這個模組不 import torch★ —— `resolve_asr()` 要能在父行程呼叫
（決定降級、寫 warnings），實際的模型載入都推遲到函式內部。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:                      # 只為型別標註，執行期不載入（避免拉進 torch）
    from app.core.models import LyricsDoc

# 已實作的 ASR 代號 → 提供實作的模組。
# ★這裡是執行期的事實來源★ `AI模型/models_registry.yaml` 的 `implemented`
#   欄位是給 Web UI 顯示用的，兩邊必須同步 —— 加模型時兩個地方都要改。
IMPLEMENTED: dict[str, str] = {
    "whisper_large_v3_turbo": "app.core.providers.local.whisper_asr",
    "breeze_asr_26": "app.core.providers.local.whisper_asr",
    "firered_asr": "app.core.providers.local.firered_asr",
    "qwen3_asr": "app.core.providers.local.qwen_asr",
}

WHISPER_MODULE = "app.core.providers.local.whisper_asr"


def implemented() -> dict[str, str]:
    """實際可用的 ASR：內建的 ＋ 使用者從設定頁新增的 Whisper 架構模型。

    ★使用者新增的只接受 Whisper 架構★（見 app/core/model_registry.py）——
      它們的載入與推論和內建的 whisper_large_v3_turbo 一模一樣，差別只在
      HuggingFace repo，所以直接交給同一個模組、不必多寫程式。
      別的架構（FireRedASR、Qwen3-ASR 那種）各有自己的前後處理，一定要寫
      一個像 firered_asr.py 的實作才接得上。
    """
    from app.core import model_registry  # noqa: PLC0415 — 不拉 torch，父行程可呼叫

    out = dict(IMPLEMENTED)
    for asr_id in model_registry.user_whisper_repos():
        out.setdefault(asr_id, WHISPER_MODULE)
    return out


# ★有語系限制的模型★ 這些模組要提供 `is_supported_language(language)`。
#   Whisper 系是多語通用的，不在此列。
LANGUAGE_GATED: frozenset[str] = frozenset({"firered_asr", "qwen3_asr"})

# 拿不到指定模型時的退路。多語通用、體積最小、速度最快。
FALLBACK_ASR = "whisper_large_v3_turbo"

# ★台語不能退到 Whisper★（§6.3）
#   規格書明訂「台語一律強制 Breeze-ASR-26，不分檔位」——「其他模型的台語
#   辨識率不堪用，讓使用者在極速檔誤用只會製造大量錯字」。所以台語的退路
#   是 Breeze-ASR-26，不是 FALLBACK_ASR。
#
#   `s5_asr.choose_asr()` 已經會依 config 的 language_overrides 做這層覆寫，
#   但那條路徑只在 CLI 走檔位解析時經過。**Web UI 讓使用者直接指定
#   「模型＝FireRedASR ＋ 語言＝台語」**，那個組合不經過 choose_asr，
#   會一路走到這裡 —— 所以這層也必須擋。
LANGUAGE_FALLBACK: dict[str, str] = {"nan": "breeze_asr_26"}

# ── 線上供應商（§6.6）────────────────────────────────────────────────
# 代號長這樣：`remote:<provider id>`。
# ★用前綴而不是直接用 provider id★ 兩個好處：與本地模型代號永遠不會撞名；
#   而且 job.json 裡一眼看得出「這首歌的歌詞是送到外部服務辨識的」——
#   那件事必須留下痕跡（§6.6 鐵則 5）。
REMOTE_PREFIX = "remote:"


def resolve_asr(asr_id: str, language: str = "auto") -> tuple[str, str | None]:
    """決定實際要用的 ASR。回傳 (實際使用的, 降級原因或 None)。

    與 `s6_align.resolve_aligner()` 對稱：拿不到指定的模型就換一個能跑的，
    並明確告知 —— **不可直接 raise**。使用者選了某個模型跑 ASR，
    若直接拋例外，會在跑完 S3 人聲分離（數十秒的 GPU 工作）之後才炸。

    兩種降級：
      1. 模型未實作 → 換退路模型
      2. 模型不支援該語系 → 換退路模型
         （FireRedASR-AED 是華語模型，對純英／日／韓歌沒有優勢）

    ★退路模型依語系而定★ 台語退到 Breeze-ASR-26 而不是 Whisper，
    見 `LANGUAGE_FALLBACK` 的說明。
    """
    fallback = LANGUAGE_FALLBACK.get(language, FALLBACK_ASR)

    if asr_id.startswith(REMOTE_PREFIX):
        return _resolve_remote(asr_id, fallback)

    if asr_id not in implemented():
        return fallback, (
            f"語音辨識模型 {asr_id} 尚未實作（或已從設定頁移除），"
            f"已自動降級為 {fallback}（§6.3）")

    if asr_id in LANGUAGE_GATED:
        import importlib  # noqa: PLC0415

        mod = importlib.import_module(IMPLEMENTED[asr_id])
        if not mod.is_supported_language(language):
            return fallback, (
                f"{asr_id} 不支援語系 {language}，已自動改用 {fallback}（§6.3）")

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 語系強制覆寫要無條件套用，不能只在「降級時」才生效 ★★            ║
    # ║ （2026-09-14 測試發現的缺口）                                        ║
    # ║                                                                      ║
    # ║ `LANGUAGE_FALLBACK` 原本只被當成「退路」用：模型未實作、或模型不支  ║
    # ║ 援該語系時才換。問題是 **Whisper 兩個條件都不符合** —— 它已實作、    ║
    # ║ 又不在 `LANGUAGE_GATED` 裡，於是「台語 ＋ Whisper」直接放行。        ║
    # ║                                                                      ║
    # ║ 而 `whisper_large_v3_turbo` 正是極速檔與平衡檔的預設 ASR，本檔開頭  ║
    # ║ 也白紙黑字寫著「台語一律強制 Breeze-ASR-26，不分檔位」。            ║
    # ║                                                                      ║
    # ║ 目前這個缺口被上游遮住了（`runner._s5_asr()` 無條件套                ║
    # ║ `s5_asr.choose_asr()`，那裡的 language_overrides 會換回 Breeze），   ║
    # ║ 所以實際跑起來不會出錯。★但這一層存在的理由就是當最後一道防線★     ║
    # ║ —— 上游哪天改了呼叫順序，台語就會無聲無息地用 Whisper 跑完，產出    ║
    # ║ 一整首錯字。防線就該自己站得住。                                     ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    forced = LANGUAGE_FALLBACK.get(language)
    if forced and asr_id != forced:
        return forced, (
            f"語系 {language} 一律強制使用 {forced}，"
            f"已將 {asr_id} 換掉（§6.3）")

    return asr_id, None


def _resolve_remote(asr_id: str, fallback: str) -> tuple[str, str | None]:
    """線上供應商的可用性檢查。不可用就降級，理由要講清楚。

    ★在這裡擋而不是等呼叫時才失敗★ S5 跑在 S3（數十秒 GPU）之後，
      這時才因為「金鑰沒填」炸掉，等於白跑一次人聲分離。
    """
    from app.core.providers import registry  # noqa: PLC0415

    pid = asr_id[len(REMOTE_PREFIX):]
    p = registry.find(pid)
    if p is None:
        return fallback, f"找不到線上語音辨識「{pid}」，已自動改用 {fallback}"
    if p.category != "asr":
        return fallback, f"「{p.display_name}」不是語音辨識服務，已自動改用 {fallback}"
    if problems := p.validate():
        return fallback, f"「{p.display_name}」設定有問題（{problems[0]}），已改用 {fallback}"
    if not p.enabled:
        return fallback, f"「{p.display_name}」尚未啟用，已自動改用 {fallback}"
    if p.api_key_env and not _has_key(p.api_key_env):
        return fallback, (f"「{p.display_name}」的金鑰（環境變數 {p.api_key_env}）"
                          f"沒有設定，已自動改用 {fallback}")
    return asr_id, None


def _has_key(name: str) -> bool:
    from app.core import secrets  # noqa: PLC0415

    return bool(secrets.key_for(name))


def transcribe(vocals: Path, asr_id: str, language: str,
               report: Callable[[float, str], None]) -> tuple[LyricsDoc, dict[str, Any]]:
    """依模型代號分派到對應實作。

    ★只在 GPU 子行程中呼叫★ —— 本地實作都會 import torch。
      線上供應商不需要 GPU，但走同一條路徑才不必在上游多一個分支。
    """
    import importlib  # noqa: PLC0415

    if asr_id.startswith(REMOTE_PREFIX):
        from app.core.providers import registry  # noqa: PLC0415
        from app.core.providers.remote.openai_compatible import (  # noqa: PLC0415
            OpenAICompatibleASR,
        )

        p = registry.find(asr_id[len(REMOTE_PREFIX):])
        if p is None:                       # resolve_asr 已經擋過，這是雙保險
            raise RuntimeError(f"找不到線上語音辨識設定：{asr_id}")
        return OpenAICompatibleASR(p).transcribe(vocals, language, report)

    module = importlib.import_module(implemented()[asr_id])
    return module.transcribe(vocals, asr_id, language, report)
