"""本機 Web UI 的來源檢查（2026-10-11）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 只綁 127.0.0.1 不夠：瀏覽器本身就在本機 ★★                            ║
║                                                                          ║
║ 伺服器只聽 127.0.0.1，區網的別台電腦連不進來 —— 但**你自己的瀏覽器**     ║
║ 開著的任何網頁都連得到。兩種攻擊路徑：                                   ║
║                                                                          ║
║  1. DNS rebinding：惡意網站把自己的網域先解析到它的伺服器、再改解析到    ║
║     127.0.0.1。之後那個網頁對「自己網域」發的請求就打到本機，而且瀏覽器  ║
║     認為是同源 —— 讀得到回應。`/api/browse` 能列任意資料夾、              ║
║     `/api/lyrics-file` 能讀任意 .txt。★這種請求的 Host 標頭是對方的網域★  ║
║     → 檢查 Host 就擋得住。                                               ║
║                                                                          ║
║  2. 跨站請求：`<img src="http://127.0.0.1:8756/api/pick">` 這種不需要   ║
║     讀回應的請求照樣會執行（會跳出檔案對話框）；表單 POST 也是。          ║
║     → 瀏覽器會附上 `Sec-Fetch-Site`／`Origin`，看到是別的網站就擋。       ║
║                                                                          ║
║ ★不帶這些標頭的請求照樣放行★ CLI、curl、測試程式本來就不會帶，而它們   ║
║ 不是瀏覽器、沒有被網頁操控的問題。                                       ║
╚══════════════════════════════════════════════════════════════════════════╝

寫成純 ASGI 中介層（不用 BaseHTTPMiddleware）：要同時涵蓋 WebSocket，而且
不能緩衝串流回應（預覽影片、音軌都是大檔串流）。
"""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlsplit

# 永遠允許的主機名稱。★不含 0.0.0.0★ 那是「綁全部介面」的意思，不是名稱。
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# 會改東西的 HTTP 方法 —— 這些要再檢查 Origin
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def allowed_hosts() -> frozenset[str]:
    """允許的 Host 名稱（不含連接埠）。

    除了迴路位址，再加上：
      · `KTV_HOST`：使用者自己改了綁定位址（例如 192.168.x.x）時，
        用那個位址連進來的請求當然要放行，否則改了等於打不開
      · `KTV_ALLOWED_HOSTS`：逗號分隔，給自訂的本機名稱（hosts 檔裡設的）
    """
    extra = {os.environ.get("KTV_HOST", "")}
    extra |= set(os.environ.get("KTV_ALLOWED_HOSTS", "").split(","))
    extra = {h.strip().lower().strip("[]") for h in extra}
    extra.discard("")
    extra.discard("0.0.0.0")
    return LOOPBACK_HOSTS | frozenset(extra)


def host_name(host_header: str) -> str:
    """`127.0.0.1:8756` → `127.0.0.1`；`[::1]:8756` → `::1`。"""
    h = host_header.strip().lower()
    if h.startswith("["):                      # IPv6 字面值
        return h[1:h.find("]")] if "]" in h else h[1:]
    return h.rsplit(":", 1)[0] if ":" in h else h


def check(scope: dict[str, Any], allowed: frozenset[str]) -> str | None:
    """回傳拒絕的理由；放行回 None。純函式，測試直接呼叫。"""
    headers = {k.decode("latin-1").lower(): v.decode("latin-1")
               for k, v in scope.get("headers", [])}

    host = headers.get("host", "")
    if host_name(host) not in allowed:
        return (f"Host「{host}」不是本機位址，已拒絕（防 DNS rebinding）。"
                f"若是自己設定的名稱，請加進環境變數 KTV_ALLOWED_HOSTS。"
                f"（寫測試用 TestClient 時請給 base_url='http://127.0.0.1'）")

    # 只有 /api 與 /ws 需要擋跨站 —— 頁面本身被別的網站連過來是正常的（書籤、連結）
    path = scope.get("path", "")
    if not (path.startswith("/api") or path.startswith("/ws")):
        return None

    # ★Sec-Fetch-Site 是瀏覽器自己填的，網頁改不了★ 新版瀏覽器都會帶。
    #   same-site ＝ 同一台主機的其他連接埠（測試伺服器開 8757 時會出現），放行
    if headers.get("sec-fetch-site") == "cross-site":
        return "拒絕來自其他網站的請求（Sec-Fetch-Site: cross-site）"

    is_ws = scope.get("type") == "websocket"
    if is_ws or scope.get("method", "GET").upper() in UNSAFE_METHODS:
        origin = headers.get("origin")
        if origin is not None:
            # 「null」是 sandbox iframe／file:// 送的，一律不收
            o_host = urlsplit(origin).hostname if origin != "null" else None
            if o_host is None or o_host.strip("[]") not in allowed:
                return f"拒絕來自「{origin}」的請求（不是本機頁面）"
    return None


class LocalOnlyMiddleware:
    """擋掉不是本機頁面發出的請求。見模組說明。"""

    def __init__(self, app: Any) -> None:
        self.app = app
        # 啟動時讀一次環境變數就好；測試要換值可直接改這個屬性
        self.allowed = allowed_hosts()

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        reason = check(scope, self.allowed)
        if reason is None:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            # 握手前直接拒絕（瀏覽器端會收到 403）
            await send({"type": "websocket.close", "code": 1008, "reason": "forbidden"})
            return
        body = json.dumps({"detail": reason}, ensure_ascii=False).encode("utf-8")
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json; charset=utf-8"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 內容安全政策（CSP）：漏了一處跳脫也不會執行 ★★（2026-10-22 安全檢查）  ║
# ║                                                                          ║
# ║ 2026-10-22 查到製作頁把歌名直接塞進 innerHTML —— 音檔標籤裡藏            ║
# ║ `<img src=x onerror=…>` 就會在本機頁面執行，而同源請求通得過上面的檢查， ║
# ║ 能呼叫所有本機 API。逐處補 esc() 是治標：下一個新欄位又可能忘記。        ║
# ║ 這裡從根本擋：★只准執行本站的 .js 檔★ —— 行內 <script>、onerror= 這類     ║
# ║ 事件屬性、javascript: 連結、eval 一律不執行。前端本來就沒有行內腳本或     ║
# ║ 行內事件（全部是 ES 模組），所以不影響任何功能。                          ║
# ║   · 'wasm-unsafe-eval'＋worker blob:：JASSUB（字幕預覽）要編譯 WebAssembly、║
# ║     開 Worker                                                            ║
# ║   · style 'unsafe-inline'：大量 style="…" 與 JS 設定的樣式（樣式注入不能   ║
# ║     執行程式，風險低）                                                   ║
# ║   · img／media／font 的 data: blob:：縮圖、預覽影片、JASSUB 載入的字型    ║
# ║   · connect-src 'self'：fetch 與 WebSocket 都只連本機這台伺服器          ║
# ╚══════════════════════════════════════════════════════════════════════════╝
CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; "
       "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; "
       "font-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
       "frame-ancestors 'none'; form-action 'self'")
CSP_EXEMPT_PREFIX = "/static/vendor/"     # 第三方（JASSUB），見 SecurityHeadersMiddleware


class SecurityHeadersMiddleware:
    """每個 HTTP 回應都加上 CSP。純 ASGI：不緩衝串流回應（預覽影片、音軌是大檔）。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        # ★第三方的 JASSUB 不加★ 它的 Worker（jassub-worker.js，emscripten 產生）裡面用到 eval；
        #   Worker 的 CSP 取自「Worker 腳本自己的回應標頭」，所以只有這個資料夾不加，頁面本身照樣受保護
        #   （實測加了之後預覽字幕整個畫不出來：EvalError）
        if scope["type"] != "http" or scope.get("path", "").startswith(CSP_EXEMPT_PREFIX):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                if not any(k.lower() == b"content-security-policy" for k, _v in headers):
                    headers.append((b"content-security-policy", CSP.encode()))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
