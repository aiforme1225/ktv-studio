"""入口 B：本地 Web UI（規格書 §7）。

★本模組會被父行程 import，不得引入 torch★
所有 GPU 工作都經 `worker` 丟到背景執行緒，再由它 spawn 子行程。

★只綁 127.0.0.1★ 這是個人本機工具，沒有登入機制也沒有權限模型。
綁 0.0.0.0 等於把「讀取本機任意工作區檔案」的能力開放給區網。

★本檔只放骨架★（2026-10-11 拆檔）建立 app、來源檢查中介層、系統資訊、
WebSocket、頁面與靜態檔。API 端點依頁面／功能分在 `app/web/routes/`：
  jobs（工作與佇列）／editor（樣式設定、時間軸）／files（本機檔案、硬碟）／
  models（模型、線上 API、yt-dlp）／themes（主題、預設、字型）
"""

from __future__ import annotations

import asyncio
import sys as _sys
import types as _types
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.core import config
from app.web import quiet_loop
from app.web.guard import LocalOnlyMiddleware, SecurityHeadersMiddleware
from app.web.worker import worker

ROOT = config.ROOT
WEB_DIR = ROOT / "web"

@asynccontextmanager
async def lifespan(_: FastAPI):
    """把背景工作佇列綁到事件迴圈上。

    ★用 lifespan 而不是 @app.on_event★ 後者在新版 FastAPI 已標為棄用。
    """
    quiet_loop.install(asyncio.get_running_loop())     # 瀏覽器切斷連線不印 Traceback
    worker.start(asyncio.get_running_loop())
    yield


app = FastAPI(title="KTV-Studio", docs_url="/api/docs", redoc_url=None,
              lifespan=lifespan)
# ★只接受本機頁面發出的請求★（2026-10-11）只綁 127.0.0.1 擋不住「你自己的
#   瀏覽器裡開著的惡意網頁」—— DNS rebinding 與跨站請求都打得進來，
#   而 /api/browse、/api/lyrics-file 讀得到本機檔案。見 app/web/guard.py
app.add_middleware(LocalOnlyMiddleware)
# ★內容安全政策★（2026-10-22）只准執行本站的 .js —— 漏了一處跳脫也不會變成可執行的程式，見 guard.py
app.add_middleware(SecurityHeadersMiddleware)


# ── 系統資訊 ──────────────────────────────────────────────────────────────
# ★同步函式（def）★（2026-10-22 /simplify）裡面沒有 await，卻要開 nvidia-smi／ffmpeg 子行程——寫成 async def 會卡住
#   整個事件迴圈，製作中的 WebSocket 進度推送跟著停。def 由 FastAPI 丟到執行緒池（同 /api/system/checks）
@app.get("/api/system")
def system_info() -> dict[str, Any]:
    """GPU、ffmpeg、模型就緒狀態（§7.5）。"""
    import shutil
    import subprocess

    def _q(field: str) -> str | None:
        try:
            out = subprocess.run(
                ["nvidia-smi", f"--query-gpu={field}", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=5)
            return out.stdout.strip().splitlines()[0].strip() if out.returncode == 0 else None
        except Exception:  # noqa: BLE001
            return None

    ffmpeg = shutil.which("ffmpeg")
    ver = None
    if ffmpeg:
        try:
            ver = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=5
                                 ).stdout.splitlines()[0]
        except Exception:  # noqa: BLE001
            pass

    return {
        "gpu_name": _q("name"),
        "vram_total_mb": _q("memory.total"),
        "vram_free_mb": _q("memory.free"),
        "ffmpeg": ver,
        "workspace_dir": str(config.path_of("workspace_dir")),
        "output_dir": str(config.path_of("output_dir")),
    }


# ── 各頁面／功能的端點（2026-10-11 自本檔拆出，見 app/web/routes/）────────────
from app.web.routes import editor as _r_editor  # noqa: E402
from app.web.routes import files as _r_files  # noqa: E402
from app.web.routes import jobs as _r_jobs  # noqa: E402
from app.web.routes import models as _r_models  # noqa: E402
from app.web.routes import themes as _r_themes  # noqa: E402

for _r in (_r_jobs, _r_editor, _r_files, _r_models, _r_themes):
    app.include_router(_r.router)

ROUTER_MODULES = (_r_jobs, _r_editor, _r_files, _r_models, _r_themes)

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 相容：`main.<名稱>` 讀得到、也攔截得到搬出去的名稱 ★★                 ║
# ║                                                                          ║
# ║ 測試與腳本大量寫 `from app.web.main import STYLE_FIELDS`、               ║
# ║ `main.create_jobs(...)`，這裡把各 router 模組的名稱抄一份過來，讀取照舊。 ║
# ║                                                                          ║
# ║ ★攔截才是危險的那一半★ 測試會寫 `main.store_of = 假的` 把資料導到暫存區。║
# ║ 拆檔之後 router 裡的程式讀的是**自己模組**的 store_of —— 只改 main 上的    ║
# ║ 那一份，攔截就靜靜失效，測試轉頭去讀寫**真實的工作區**。所以對 main 的     ║
# ║ 屬性賦值會同步到每個有同名屬性的 router 模組（_MainModule.__setattr__）。 ║
# ║ 正式執行時沒有人對 main 賦值，這段只對測試有作用。                       ║
# ║ scripts/test_web_split.py 鎖住這件事。                                    ║
# ╚══════════════════════════════════════════════════════════════════════════╝
for _r in ROUTER_MODULES:
    for _k, _v in vars(_r).items():
        if not _k.startswith("__") and _k not in globals():
            globals()[_k] = _v


class _MainModule(_types.ModuleType):
    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        for mod in ROUTER_MODULES:
            if hasattr(mod, name):
                setattr(mod, name, value)


_sys.modules[__name__].__class__ = _MainModule


# ── WebSocket ─────────────────────────────────────────────────────────────
@app.websocket("/ws/queue")
async def ws_queue(ws: WebSocket) -> None:
    """佇列整體狀態推送（§7.5）。連上先給一份完整快照，之後推增量。"""
    await ws.accept()
    q = worker.subscribe()
    try:
        await ws.send_json({"type": "snapshot", **worker.snapshot()})
        while True:
            await ws.send_json(await q.get())
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 — 單一連線出錯不該影響其他人
        pass
    finally:
        worker.unsubscribe(q)


@app.websocket("/ws/jobs/{ticket_id}")
async def ws_job(ws: WebSocket, ticket_id: str) -> None:
    """單一工作的進度推送。只轉發該 ticket 的訊息。"""
    await ws.accept()
    q = worker.subscribe()
    try:
        t = worker.get(ticket_id)
        if t:
            await ws.send_json({"type": "snapshot", "ticket": t.to_dict()})
        while True:
            msg = await q.get()
            tid = msg.get("ticket_id") or (msg.get("ticket") or {}).get("ticket_id")
            if tid == ticket_id:
                await ws.send_json(msg)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        worker.unsubscribe(q)


# ── 前端靜態檔 ────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    p = WEB_DIR / "index.html"
    if not p.exists():
        return HTMLResponse("<h1>web/index.html 不存在</h1>", status_code=500)
    return HTMLResponse(p.read_text(encoding="utf-8"))


@app.get("/{page}.html", response_class=HTMLResponse)
async def page(page: str) -> HTMLResponse:
    """把 web/*.html 直接當頁面服務，讓導覽列的 /editor.html 之類能運作。

    ★只接受單一檔名、不接受路徑★ `page` 來自 URL，含 `/` 或 `..` 的內容
      會跳出 web/ 目錄。用比對檔名的方式，從根本上不可能指向外面。
    """
    p = next((f for f in WEB_DIR.glob("*.html") if f.stem == page), None)
    if p is None:
        raise HTTPException(404, f"找不到頁面：{page}.html")
    return HTMLResponse(p.read_text(encoding="utf-8"))


class NoCacheStatic(StaticFiles):
    """靜態檔一律要求瀏覽器重新驗證。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 沒有 Cache-Control 的話瀏覽器會「啟發式快取」★★（2026-09-05 踩到）║
    ║                                                                      ║
    ║ Starlette 的 StaticFiles 會給 `ETag` 與 `Last-Modified`，但**不給    ║
    ║ `Cache-Control`**。缺了它，瀏覽器會自行推測一個快取期限（常見作法   ║
    ║ 是 `(now - Last-Modified) * 10%`），期限內**連問都不問**就用舊檔。   ║
    ║                                                                      ║
    ║ 而首頁 `/` 走的是我們自己的 HTMLResponse，沒有快取標頭 —— 於是使用者║
    ║ 拿到的是**新的 HTML ＋ 舊的 JS**。實際症狀：新按鈕在 HTML 裡看得到  ║
    ║ 但點了沒反應（舊 JS 不認得它），下拉選單全空（選項改由 JS 填，舊 JS ║
    ║ 不會填）。這種「一半新一半舊」的狀態極難自己看出來。                ║
    ║                                                                      ║
    ║ `no-cache` 不是「不要快取」，是「每次都要向伺服器確認」—— 檔案沒變  ║
    ║ 時仍然回 304，成本極低，而且這是 localhost。                        ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """

    def is_not_modified(self, response_headers, request_headers) -> bool:  # noqa: ANN001
        response_headers.setdefault("cache-control", "no-cache")
        return super().is_not_modified(response_headers, request_headers)

    async def get_response(self, path: str, scope):  # noqa: ANN001, ANN201
        r = await super().get_response(path, scope)
        r.headers.setdefault("cache-control", "no-cache")
        return r


if WEB_DIR.exists():
    app.mount("/static", NoCacheStatic(directory=WEB_DIR), name="static")


def serve(host: str = "127.0.0.1", port: int = 8756, reload: bool = False) -> None:
    """啟動伺服器。`ktv-studio.bat` 走這裡。"""
    import uvicorn
    uvicorn.run("app.web.main:app" if reload else app,
                host=host, port=port, reload=reload, log_level="info")


if __name__ == "__main__":
    serve()
