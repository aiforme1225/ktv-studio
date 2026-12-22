"""三類模型的抽象介面（規格書 §6.6）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 介面的簽章刻意跟**既有的本地實作**對齊，不另造一套 ★★                     ║
║                                                                              ║
║ 本地實作早就存在且跑了好幾個月（`providers/local/whisper_asr.py` 等），       ║
║ 如果抽象介面自己定義一組漂亮的簽章，就得在中間多一層轉接 —— 而那一層         ║
║ 正是日後「兩邊各自演化」的溫床。所以反過來：介面照抄既有簽章，               ║
║ 線上實作去配合它，`s5_asr.run()` 那些呼叫端一行都不用改。                     ║
║                                                                              ║
║ 具體對齊點：                                                                  ║
║   · ASR 回 `(LyricsDoc, stats)` —— 與 `local/whisper_asr.transcribe()` 相同   ║
║   · 分離回 `{"vocals": Path, "instrumental": Path}` —— 與 S3 子行程的產物相同 ║
║   · 三者都吃一個 `report(percent, message)` 回呼，進度才能推到 Web UI         ║
╚══════════════════════════════════════════════════════════════════════════════╝

★這個模組不可 import torch★ 與 `providers/local/asr.py` 同理：它會被父行程
  在「決定要用哪個 provider」時載入，那時候還不該把 GPU 堆疊拉進來。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:                      # 只為型別標註，執行期不載入
    from app.core.models import LyricsDoc

ReportFn = Callable[[float, str], None]


class ProviderError(RuntimeError):
    """線上供應商呼叫失敗。

    ★訊息在拋出前一定要先過 `secrets.scrub()`★ HTTP 例外很愛把整個
      request 印出來（含 Authorization header）。這個類別本身不做遮罩 ——
      遮罩在產生訊息的地方做，因為只有那裡知道原始文字。
    """


class BaseSeparator(ABC):
    """人聲分離提供者。本地模型與線上 API 都實作這個介面。"""

    @abstractmethod
    def separate(self, audio_path: Path, out_dir: Path,
                 report: ReportFn) -> dict[str, Path]:
        """回傳 {"vocals": Path, "instrumental": Path}。"""


class BaseASR(ABC):
    """語音辨識提供者。"""

    @abstractmethod
    def transcribe(self, audio_path: Path, language: str,
                   report: ReportFn) -> tuple[LyricsDoc, dict[str, Any]]:
        """回傳 (LyricsDoc, 統計)。簽章與本地實作一致。"""


class BaseAligner(ABC):
    """逐字對齊提供者。"""

    @abstractmethod
    def align(self, audio_path: Path, lyrics: LyricsDoc, language: str,
              report: ReportFn) -> LyricsDoc:
        """回傳補上逐字時間戳的 LyricsDoc。"""


# ── provider 設定 ─────────────────────────────────────────────────────────
class ProviderConfig:
    """`config.yaml` 的 `providers:` 裡的一筆，驗證過的形式。

    ★用普通 class 而不是 pydantic★ 這裡的驗證規則帶有「哪些欄位在哪種
      type 下才必填」這種條件式，寫成 pydantic 的 validator 反而更繞；
      而且它要能在**設定寫壞時給人看得懂的中文訊息**，不是拋一串
      ValidationError。
    """

    CATEGORIES = ("separation", "asr", "alignment")
    # ★eleven_forced_alignment 是第一個「對齊類」的線上型別★（2026-09-28）
    #   §6.6 原本把它列為未做，理由是「沒有通用契約」—— 確實沒有，所以這裡
    #   是針對 ElevenLabs 的專用型別，不假裝它是通用的。
    TYPES = ("openai_compatible", "custom_http", "eleven_forced_alignment")
    # ★每個類別實際接得上的型別★（2026-09-29）—— 執行期的分派**只看類別**：
    #   線上 ASR 一律交給 OpenAICompatibleASR（local/asr.py）、線上對齊一律交給
    #   eleven_aligner（s6_align._align）。所以「歌詞對齊 ＋ OpenAI 相容」這種
    #   組合存得進去、選單上也出現，跑到 S6 才把請求用錯的格式送出去。
    #   在這裡擋下，設定頁也拿這張表決定型別選單能選哪些（/api/providers）。
    COMPATIBLE: dict[str, tuple[str, ...]] = {
        "asr": ("openai_compatible",),
        "separation": ("custom_http",),
        "alignment": ("eleven_forced_alignment",),
    }

    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw = raw
        self.id: str = str(raw.get("id") or "")
        self.display_name: str = str(raw.get("display_name") or self.id)
        self.category: str = str(raw.get("category") or "")
        self.type: str = str(raw.get("type") or "openai_compatible")
        self.endpoint: str = str(raw.get("endpoint") or "")
        self.model: str | None = raw.get("model")
        self.api_key_env: str | None = raw.get("api_key_env")
        self.timeout_s: float = float(raw.get("timeout_s") or 120)
        self.max_file_mb: float = float(raw.get("max_file_mb") or 25)
        self.enabled: bool = bool(raw.get("enabled", False))
        # custom_http 專用
        self.method: str = str(raw.get("method") or "POST").upper()
        self.request_template: dict[str, Any] = raw.get("request_template") or {}
        self.response_map: dict[str, Any] = raw.get("response_map") or {}

    def validate(self) -> list[str]:
        """回傳問題清單（空的代表沒問題）。訊息一律講人話。"""
        bad: list[str] = []
        if not self.id:
            bad.append("缺少 id")
        if self.category not in self.CATEGORIES:
            bad.append(f"category 必須是 {'／'.join(self.CATEGORIES)} 其中之一"
                       f"（目前是「{self.category}」）")
        if self.type not in self.TYPES:
            bad.append(f"type 必須是 {'／'.join(self.TYPES)} 其中之一"
                       f"（目前是「{self.type}」）")
        elif (self.category in self.COMPATIBLE
              and self.type not in self.COMPATIBLE[self.category]):
            bad.append(f"「{self.category}」類別只接得上 "
                       f"{'／'.join(self.COMPATIBLE[self.category])} 型別"
                       f"（目前是「{self.type}」，執行時會把請求用錯的格式送出去）")
        if not self.endpoint.startswith(("http://", "https://")):
            bad.append("endpoint 必須是 http:// 或 https:// 開頭的網址")
        if self.type == "openai_compatible" and not self.model:
            bad.append("OpenAI 相容型別必須填 model（要呼叫哪個模型）")
        # ★金鑰只能放環境變數名稱★ 直接把金鑰寫進 config.yaml 會被 commit 進去
        if isinstance(self.api_key_env, str) and (
                len(self.api_key_env) > 64 or " " in self.api_key_env):
            bad.append("api_key_env 看起來像金鑰本身，而不是環境變數名稱 ——"
                       "這裡只能填名稱（例如 GROQ_API_KEY），金鑰的值要放 .env")
        return bad

    def to_public_dict(self, *, key_present: bool, key_masked: str) -> dict[str, Any]:
        """給 Web UI 的形式。★永遠不含金鑰值★"""
        return {
            "id": self.id, "display_name": self.display_name,
            "category": self.category, "type": self.type,
            "endpoint": self.endpoint, "model": self.model,
            "api_key_env": self.api_key_env,
            "api_key_set": key_present, "api_key_masked": key_masked,
            "timeout_s": self.timeout_s, "max_file_mb": self.max_file_mb,
            "enabled": self.enabled,
            "kind": "remote",
        }
