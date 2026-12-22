"""OpenAI 相容的線上語音辨識（規格書 §6.6）。

適用於 OpenAI 的 `/v1/audio/transcriptions`，以及照抄同一份契約的服務
（Groq、多數自架的 whisper.cpp server）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 一定要拿 verbose_json，不能只拿純文字 ★★                                  ║
║                                                                              ║
║ 預設的 `response_format=json` 只回一整串 `text`，**沒有時間戳**。而          ║
║ §6.4 講得很明白：「有無行級錨點是 S6 對齊品質的最大槓桿」—— 沒有錨點的       ║
║ 歌詞只能整首對齊，逐字準度會明顯變差。`verbose_json` 會回 `segments`，       ║
║ 每段帶 start／end，那正是本地 Whisper 路徑拿來當行級錨點的東西。             ║
║                                                                              ║
║ 少了它不會報錯，只會靜靜地產出比較差的成品 —— 正是這個專案最怕的形狀。      ║
╚══════════════════════════════════════════════════════════════════════════════╝

★音訊會離開這台電腦★ 這是整個專案唯一會把使用者的音檔上傳出去的路徑。
  呼叫端（S5）必須在 job 的 warnings 留下紀錄，UI 也要事先告知（§6.6 鐵則 5）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core import secrets
from app.core.providers.base import BaseASR, ProviderConfig, ProviderError, ReportFn

if TYPE_CHECKING:
    from app.core.models import LyricsDoc

# 上傳前的大小檢查用。OpenAI 官方上限 25 MB，Groq 也是；
# 實際值由 provider 設定的 max_file_mb 決定，這裡只是預設。
MB = 1024 * 1024


class OpenAICompatibleASR(BaseASR):
    def __init__(self, cfg: ProviderConfig) -> None:
        self.cfg = cfg

    # ── 對外 ──────────────────────────────────────────────────────────
    def transcribe(self, audio_path: Path, language: str,
                   report: ReportFn) -> tuple[LyricsDoc, dict[str, Any]]:
        from app.core.models import (  # noqa: PLC0415 — 延遲載入，父行程用得到本模組
            DEFAULT_SINGERS, Line, LyricsDoc, LyricsSource, SongInfo,
        )

        size = audio_path.stat().st_size
        limit = int(self.cfg.max_file_mb * MB)
        if size > limit:
            # ★先擋下來，不要送出去才被對方拒絕★ 上傳 30 MB 再收到 413，
            #   使用者已經等了好幾十秒，而且頻寬白花。
            raise ProviderError(
                f"人聲軌 {size / MB:.1f} MB 超過「{self.cfg.display_name}」的上限 "
                f"{self.cfg.max_file_mb:.0f} MB。請改用本地模型，或在該 API 的設定裡"
                f"調高「檔案大小上限」（若對方服務允許）。")

        report(5, f"上傳人聲軌到 {self.cfg.display_name}")
        data = self._post_audio(audio_path, language)
        report(80, "解析辨識結果")

        lines = self._lines_from(data)
        doc = LyricsDoc(
            song=SongInfo(language=language),
            source=LyricsSource(
                type="asr",
                matched_by=f"remote:{self.cfg.id}",
                had_line_anchors=any(l.has_timing for l in lines),
                had_word_anchors=False,      # 這個契約只到 segment 級
            ),
            singers=list(DEFAULT_SINGERS),
            lines=lines,
        )
        stats: dict[str, Any] = {
            "provider": self.cfg.id,
            "endpoint": self.cfg.endpoint,
            "model": self.cfg.model,
            "lines": len(lines),
            "uploaded_bytes": size,
            "had_segments": bool(data.get("segments")),
        }
        report(95, f"取得 {len(lines)} 行")
        return doc, stats

    # ── 內部 ──────────────────────────────────────────────────────────
    def _post_audio(self, audio_path: Path, language: str) -> dict[str, Any]:
        import httpx  # noqa: PLC0415

        headers = {}
        key = secrets.key_for(self.cfg.api_key_env)
        if key:
            headers["Authorization"] = f"Bearer {key}"

        form: dict[str, Any] = {
            "model": self.cfg.model or "",
            # ★要時間戳就得指定這個★ 見檔頭的說明
            "response_format": "verbose_json",
        }
        # `auto` 不送 language 欄位，讓對方自己偵測；送 "auto" 反而會被當成語言代碼
        if language and language != "auto":
            form["language"] = language

        try:
            with audio_path.open("rb") as fh:
                files = {"file": (audio_path.name, fh, "application/octet-stream")}
                with httpx.Client(timeout=self.cfg.timeout_s) as client:
                    r = client.post(self.cfg.endpoint, headers=headers,
                                    data=form, files=files)
        except Exception as exc:  # noqa: BLE001 — 網路層什麼都可能拋
            # ★訊息一定要先 scrub★ httpx 的例外會把 request 內容（含
            #   Authorization header）一起印出來，那會直接把金鑰寫進 job.json。
            raise ProviderError(
                f"呼叫「{self.cfg.display_name}」失敗："
                f"{secrets.scrub(f'{type(exc).__name__}: {exc}')}") from None

        if r.status_code >= 400:
            raise ProviderError(
                f"「{self.cfg.display_name}」回應 {r.status_code}："
                f"{secrets.scrub(r.text[:300])}")
        try:
            return r.json()
        except json.JSONDecodeError:
            raise ProviderError(
                f"「{self.cfg.display_name}」回應不是 JSON："
                f"{secrets.scrub(r.text[:200])}") from None

    @staticmethod
    def _lines_from(data: dict[str, Any]) -> list[Any]:
        """把回應轉成 Line 清單。有 segments 就用它，沒有就退回整段純文字。"""
        from app.core.models import Line  # noqa: PLC0415

        segs = data.get("segments") or []
        lines: list[Any] = []
        for s in segs:
            text = str(s.get("text") or "").strip()
            if not text:
                continue
            start_ms = int(float(s.get("start") or 0) * 1000)
            end_ms = int(float(s.get("end") or 0) * 1000)
            lines.append(Line(index=len(lines), text=text,
                              start_ms=start_ms, end_ms=max(end_ms, start_ms)))

        if lines:
            # 與本地 Whisper 路徑同樣的修補：結束時間沒超過開始就用下一行的開始補
            for cur, nxt in zip(lines, lines[1:]):
                if cur.end_ms <= cur.start_ms:
                    cur.end_ms = nxt.start_ms
            return lines

        # ★沒有 segments 也要能用★ 有些相容實作只回 text。這時整首當一行，
        #   S6 會退回「整首對齊」—— 品質較差但不至於失敗。
        text = str(data.get("text") or "").strip()
        return [Line(index=0, text=text, start_ms=0, end_ms=0)] if text else []
