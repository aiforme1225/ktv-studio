"""自訂 HTTP 的線上人聲分離（規格書 §6.6 的 `type: custom_http`）。

給自架服務用 —— 對方的請求／回應長相由使用者在設定裡描述：

```yaml
  - id: my_custom_separator
    category: separation
    type: custom_http
    endpoint: "http://192.168.1.50:9000/separate"
    method: POST
    request_template:
      audio_field: "file"                    # 音檔要放在哪個 multipart 欄位
      extra: { "model": "bs_roformer" }      # 一起送出的其他欄位
    response_map:
      vocals_url: "$.result.vocals"          # 到哪裡找人聲檔網址
      instrumental_url: "$.result.instrumental"
```

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 只支援「回傳網址再下載」，不支援直接回傳二進位 ★★                         ║
║                                                                              ║
║ 分離的產物是兩支動輒數十 MB 的音檔。把它們塞進一個 JSON 回應（base64）       ║
║ 會讓記憶體用量翻三倍、而且完全無法顯示下載進度。回網址再各自下載是這類       ║
║ 服務的通例，也讓大檔可以串流寫入磁碟。                                        ║
║                                                                              ║
║ `$.a.b` 這種路徑只支援「一路往下取 key」—— 不是完整的 JSONPath。真正的       ║
║ JSONPath 要拉一個新相依（jsonpath-ng），而設定檔裡會用到的就是取巢狀欄位。   ║
║ 陣列索引寫成 `$.a.0.b` 也支援（純數字段落當索引）。                           ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from app.core import secrets
from app.core.providers.base import (
    BaseSeparator, ProviderConfig, ProviderError, ReportFn,
)

MB = 1024 * 1024
CHUNK = 1 << 20          # 下載時每次寫 1 MB


def dig(data: Any, path: str) -> Any:
    """依 `$.a.b.0.c` 取值。取不到回 None（不拋，由呼叫端給人話訊息）。"""
    if not path:
        return None
    cur = data
    for part in path.lstrip("$").strip(".").split("."):
        if part == "":
            continue
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
        if cur is None:
            return None
    return cur


class CustomHttpSeparator(BaseSeparator):
    def __init__(self, cfg: ProviderConfig) -> None:
        self.cfg = cfg

    def separate(self, audio_path: Path, out_dir: Path,
                 report: ReportFn) -> dict[str, Path]:
        import httpx  # noqa: PLC0415

        size = audio_path.stat().st_size
        limit = int(self.cfg.max_file_mb * MB)
        if size > limit:
            # ★要講怎麼辦★ 人聲分離送的是 S1 抽出的整首未壓縮 WAV（5 分鐘約
            #   50 MB），而設定頁的內建上限 25 MB 是照 Groq 語音辨識訂的 ——
            #   不調高的話，每一首都會卡在這裡。
            raise ProviderError(
                f"音檔 {size / MB:.1f} MB 超過「{self.cfg.display_name}」的上限 "
                f"{self.cfg.max_file_mb:.0f} MB。人聲分離送的是整首未壓縮的 WAV"
                f"（5 分鐘約 50 MB）—— 若對方服務收得下，請到設定頁「線上 API」"
                f"用「編輯」把「檔案大小上限」調高。")

        tpl = self.cfg.request_template or {}
        field = str(tpl.get("audio_field") or "file")
        extra = {k: str(v) for k, v in (tpl.get("extra") or {}).items()}

        headers = {}
        key = secrets.key_for(self.cfg.api_key_env)
        if key:
            headers["Authorization"] = f"Bearer {key}"

        report(5, f"上傳音檔到 {self.cfg.display_name}")
        try:
            with audio_path.open("rb") as fh:
                files = {field: (audio_path.name, fh, "application/octet-stream")}
                with httpx.Client(timeout=self.cfg.timeout_s) as client:
                    r = client.request(self.cfg.method, self.cfg.endpoint,
                                       headers=headers, data=extra, files=files)
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"呼叫「{self.cfg.display_name}」失敗："
                f"{secrets.scrub(f'{type(exc).__name__}: {exc}')}") from None

        if r.status_code >= 400:
            raise ProviderError(f"「{self.cfg.display_name}」回應 {r.status_code}："
                                f"{secrets.scrub(r.text[:300])}")
        try:
            data = r.json()
        except json.JSONDecodeError:
            raise ProviderError(f"「{self.cfg.display_name}」回應不是 JSON："
                                f"{secrets.scrub(r.text[:200])}") from None

        rmap = self.cfg.response_map or {}
        out: dict[str, Path] = {}
        for stem, key_path in (("vocals", "vocals_url"),
                               ("instrumental", "instrumental_url")):
            url = dig(data, str(rmap.get(key_path) or ""))
            if not url:
                raise ProviderError(
                    f"在「{self.cfg.display_name}」的回應裡，依 response_map 的 "
                    f"`{key_path}: {rmap.get(key_path)}` 找不到網址。"
                    f"實際回應的最外層欄位：{list(data)[:8]}")
            # ★相對網址要以 endpoint 為基準補齊★ 自架服務常回 `/files/xxx.wav`，
            #   原樣交給 httpx 會直接拋「缺少協定」
            full = urljoin(self.cfg.endpoint, str(url))
            report(30 if stem == "vocals" else 65, f"下載 {stem}")
            out[stem] = self._download(full, out_dir / f"{stem}{_ext(full)}",
                                       headers if same_origin(full, self.cfg.endpoint)
                                       else {})
        report(95, "分離完成")
        return out

    def _download(self, url: str, dest: Path, headers: dict[str, str]) -> Path:
        """串流下載到磁碟。★不要 r.content★ 那會把整支檔案讀進記憶體。

        `headers` 由呼叫端決定要不要帶金鑰 —— 見 `same_origin()`。
        """
        import httpx  # noqa: PLC0415

        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            with httpx.Client(timeout=self.cfg.timeout_s) as client, \
                    client.stream("GET", url, headers=headers) as r:
                if r.status_code >= 400:
                    raise ProviderError(f"下載 {url} 失敗：HTTP {r.status_code}")
                with tmp.open("wb") as fh:
                    for chunk in r.iter_bytes(CHUNK):
                        fh.write(chunk)
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"下載分離結果失敗：{secrets.scrub(f'{type(exc).__name__}: {exc}')}"
            ) from None
        tmp.replace(dest)
        return dest


def same_origin(url: str, endpoint: str) -> bool:
    """兩個網址是不是同一個來源（協定＋主機＋連接埠）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 金鑰只送給設定裡那個服務，不送給它回傳的任意網址 ★★（2026-09-29）║
    ║                                                                      ║
    ║ 分離結果的下載網址是**對方回應裡的資料**，常見的是雲端儲存的預簽網址║
    ║ （S3、GCS …），主機根本不是 endpoint。原本下載時一律帶上             ║
    ║ `Authorization: Bearer <金鑰>`，等於把金鑰交給回應裡寫的任何主機。   ║
    ║ 預簽網址本身就帶授權，不需要我們的金鑰；同一台服務的下載才需要。     ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    a, b = urlsplit(url), urlsplit(endpoint)

    def port(u: Any) -> int | None:
        return u.port or {"http": 80, "https": 443}.get(u.scheme)

    return (a.scheme, (a.hostname or "").lower(), port(a)) == \
           (b.scheme, (b.hostname or "").lower(), port(b))


def _ext(url: str) -> str:
    """從網址猜副檔名。猜不到就用 .wav —— 下游一律會再轉成 FLAC。"""
    tail = url.split("?")[0].rsplit("/", 1)[-1]
    if "." in tail:
        ext = "." + tail.rsplit(".", 1)[-1].lower()
        if len(ext) <= 6 and ext[1:].isalnum():
            return ext
    return ".wav"
