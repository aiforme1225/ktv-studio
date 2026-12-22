"""背景工作佇列（規格書 §7.4.1）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼需要這一層：Pipeline.run() 不能直接在 async handler 裡跑 ★★     ║
║                                                                          ║
║ 三個理由，每一個單獨都足以否決「直接 await 它」：                        ║
║                                                                          ║
║ 1. 它是**阻塞**的 —— 一首歌要跑 2–9 分鐘。放進事件迴圈會讓整個伺服器      ║
║    停止回應，連進度查詢都拿不到。                                        ║
║ 2. 它會 **spawn 子行程**（S3／S5-C／S6 的 GPU 隔離）。子行程的生命週期    ║
║    必須由一個明確的擁有者管理，不能散落在 request handler 裡 ——          ║
║    使用者關掉分頁不該讓跑到一半的人聲分離變成孤兒行程。                  ║
║ 3. **同時只能有一個 job 在跑**（§7.4.1：`batch.max_concurrent: 1`）。      ║
║    這不是效能調校而是硬性限制 —— 只有一張 RTX 3050 8GB，兩個 GPU 子行程  ║
║    同時存在必定 OOM。有一條單工作者佇列，這件事在架構上就不可能發生。    ║
╚══════════════════════════════════════════════════════════════════════════╝

設計：一條 daemon 執行緒消化 `queue.Queue`，進度事件經
`loop.call_soon_threadsafe` 推回事件迴圈，再廣播給 WebSocket 訂閱者。

★不用 `asyncio.to_thread` 或 executor★ —— 那些是「把一次呼叫丟到別的執行緒」，
沒有佇列語意；我們要的是「一條有序的、同時只跑一個的工作線」。
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeVar

from app.core import config
from app.core.jobstore import JobStore, phase_of
from app.core.models import JobCancelled, JobSpec
from app.core.pipeline.runner import Pipeline
from app.core.fsutil import atomic_write_text

TicketStatus = Literal["queued", "running", "done", "failed", "cancelled"]


@dataclass
class Ticket:
    """佇列裡的一筆工作。

    ★為什麼需要 ticket 而不是直接用 song_id★
      `song_id` 要等 S1 讀完中繼資料才知道（它由歌手／歌名決定），但
      `POST /api/jobs` 必須**立刻**回傳一個識別碼給前端。先發一張票，
      S1 跑完再把 `song_id` 填回去。
    """
    ticket_id: str
    spec: JobSpec
    status: TicketStatus = "queued"
    song_id: str | None = None
    work_dir: str | None = None
    stage: str | None = None
    percent: float = 0.0
    message: str = ""
    error: str | None = None
    render_only: bool = False
    # ★這一次明確給了哪些 JobSpec 欄位★（2026-09-25）
    #   None ＝ spec 是完整的一份（續跑、重壓），直接整份取代；有值時，落在
    #   既有工作區就只換這幾個，其餘沿用那首歌原本的設定（models.merge_spec）。
    #   ★要跟著票走★ 「重試所有失敗」會拿這張票的 spec 再排一次隊 —— 只帶
    #   spec 不帶它，重試就退回整份取代，把這次修掉的問題再犯一次。
    given: frozenset[str] | None = None
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    phase: str | None = None        # 做完時這首在哪一步（jobstore.phase_of），通知用
    # ★不要放進 to_dict★ Event 不可序列化，而且前端只需要看 status
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "status": self.status,
            "song_id": self.song_id,
            "stage": self.stage,
            "percent": round(self.percent, 1),
            "message": self.message,
            "error": self.error,
            "input_ref": self.spec.input_ref,
            "mode": self.spec.mode,
            "profile": self.spec.profile,
            # 製作頁的進度列「同一首只留最新的一張票」要靠它比先後（2026-10-11：停在預覽的歌
            #   按「產生成品」是第二張票，重新整理後兩張都在，同一首歌出現兩列）
            "created_at": self.created_at,
            # 做完時這首歌在哪一步（jobstore.phase_of）：完成通知要分得出「預覽好了」與
            #   「成品完成」—— 兩種都是 status=done（2026-10-12）
            "phase": self.phase,
            "elapsed_s":round((self.finished_at or time.time()) - self.started_at, 1)
            if self.started_at else None,
        }


class JobWorker:
    """單工作者佇列。整個行程共用一個實例。"""

    def __init__(self) -> None:
        self._q: queue.Queue[Ticket] = queue.Queue()
        self._tickets: dict[str, Ticket] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue] = set()
        self._current: Ticket | None = None
        # ★用「可以跑」當旗標，不是「暫停中」★ Event 的語意是 wait() 等到
        #   被 set，所以正向命名（set＝放行）才不會每次讀都要在腦中反相。
        #   預設 set：全新的佇列本來就該是放行狀態。
        self._go = threading.Event()
        self._go.set()
        # ★伺服器重開前沒做完的票★（2026-10-11）見 _persist 的說明。
        #   載入後**不自動開跑**，等使用者在畫面上按「繼續」—— 重開伺服器常常
        #   正是因為想停下來（改了設定、要拿顯示卡做別的事）。
        self._restorable: list[dict[str, Any]] = []
        self._state_file: Path | None = None

    # ── 生命週期 ──────────────────────────────────────────────────────
    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        """在 FastAPI 啟動時呼叫，綁定事件迴圈並拉起工作執行緒。"""
        self._loop = loop
        if self._state_file is None:
            self._state_file = config.path_of("logs_dir") / "queue.json"
            self._restorable = self._load_unfinished()
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="ktv-worker",
                                            daemon=True)
            self._thread.start()

    # ── 對外 API ──────────────────────────────────────────────────────
    def submit(self, spec: JobSpec, *, render_only: bool = False,
               work_dir: str | None = None,
               given: Iterable[str] | None = None) -> Ticket:
        """排入一筆工作。

        `work_dir` 是「已經知道是哪個工作區」時的捷徑 —— 重壓走這條，
        Pipeline 就不必再跑一次 S1 去辨識（線上來源會整支重抓，見
        runner.py 的說明）。一般新工作不傳，由 S1 自己決定。

        `given` 是呼叫端「明確給了」的欄位名（見 Ticket.given 與
        Pipeline.run 的說明）。製作頁送出時一定要帶，其餘呼叫端傳的是
        完整 spec，不必帶。
        """
        t = Ticket(ticket_id=uuid.uuid4().hex[:12], spec=spec, render_only=render_only,
                   work_dir=work_dir,
                   given=frozenset(given) if given is not None else None)
        with self._lock:
            self._tickets[t.ticket_id] = t
        self._q.put(t)
        self._persist()
        self._broadcast({"type": "queued", "ticket": t.to_dict()})
        return t

    def cancel(self, ticket_id: str) -> tuple[bool, str]:
        """取消一筆工作。回傳 (是否受理, 說明)。

        兩種情況分開處理：
          · **還在排隊** —— 直接標成 cancelled，工作執行緒取出時會跳過。
            不必等它開始跑。
          · **正在跑** —— 豎起旗標，由 `Pipeline` 在階段邊界與子行程等待
            迴圈裡看到並中止（見 `Pipeline.__init__` 的說明）。GPU 子行程
            與 ffmpeg 會被 terminate，所以長階段也是幾百毫秒內就停。

        ★已經結束的不受理★ 回 False 讓上層據實回覆，而不是靜靜地假裝成功。
        """
        with self._lock:
            t = self._tickets.get(ticket_id)
            if t is None:
                return False, "找不到這筆工作"
            if t.status in ("done", "failed", "cancelled"):
                return False, f"這筆工作已經結束（{t.status}），無法取消"
            was_queued = t.status == "queued"
            t.cancel_event.set()
            if was_queued:
                t.status = "cancelled"
                t.finished_at = time.time()
        self._persist()
        self._broadcast({"type": "cancelled" if was_queued else "cancelling",
                         "ticket": t.to_dict()})
        return True, "已從佇列移除" if was_queued else "已送出取消，正在停止目前的階段"

    def pause(self) -> None:
        """暫停佇列：**目前這一首照跑完**，只是不再取下一張票。

        ★不中斷進行中的那一首★ 那是「取消」的語意，兩者不可混為一談 ——
          跑到 S6 的歌被硬停掉，等於白花幾分鐘 GPU。使用者按「全部暫停」
          想要的是「跑完手上這首就先停」，例如要拿 GPU 去做別的事。
        """
        self._go.clear()
        self._broadcast({"type": "queue_paused", "paused": True})

    def resume(self) -> None:
        self._go.set()
        self._broadcast({"type": "queue_paused", "paused": False})

    def is_paused(self) -> bool:
        return not self._go.is_set()

    def clear_finished(self) -> int:
        """把已結束（完成／失敗／取消）的票從清單移除，回傳移除筆數。

        只動 worker 的記憶體清單 —— **不碰工作區與成品**。使用者要刪檔案
        有另外一條路（工作區的刪除鈕），兩件事的後果差太多，不能共用一個按鈕。
        """
        with self._lock:
            gone = [k for k, t in self._tickets.items()
                    if t.status in ("done", "failed", "cancelled")]
            for k in gone:
                del self._tickets[k]
        if gone:
            self._broadcast({"type": "queue_cleared", "removed": len(gone)})
        return len(gone)

    def remove_ticket(self, ticket_id: str) -> tuple[bool, str]:
        """把單一張**已結束**的票移出清單。回傳 (是否受理, 說明)。

        ★還在跑或還在排隊的不受理★ 那應該按「取消」——直接把票抽掉的話，
          工作執行緒還抱著它在跑，清單上卻已經不見，進度就變成無主的。
        """
        with self._lock:
            t = self._tickets.get(ticket_id)
            if t is None:
                return False, "找不到這筆工作"
            if t.status not in ("done", "failed", "cancelled"):
                return False, f"這筆還在進行中（{t.status}），請先取消"
            del self._tickets[ticket_id]
        self._broadcast({"type": "queue_cleared", "removed": 1})
        return True, "已移出清單"

    def retry_failed(self) -> list[str]:
        """把所有失敗的票重新排一次隊，回傳新票的 ticket_id。

        ★舊的失敗票要移除★ 留著的話「失敗 N」會永遠掛在狀態列上，
          使用者分不清那是這次的結果還是上次的殘影。錯誤訊息不會消失 ——
          它在 job.json 裡，失敗詳情是從那裡讀的。

        ★沿用原本的 spec 重跑，不是 render_only★ 失敗多半發生在 AI 階段，
          只重壓等於什麼都沒重試。已完成的階段仍會被 Pipeline 跳過，
          所以這就是「從斷點續跑」。
        """
        with self._lock:
            failed = [t for t in self._tickets.values() if t.status == "failed"]
            for t in failed:
                del self._tickets[t.ticket_id]
        # ★given 要一起帶★ 見 Ticket.given 的說明
        return [self.submit(t.spec, render_only=t.render_only, given=t.given).ticket_id
                for t in failed]

    def current_song_id(self) -> str | None:
        """正在製作中的那首歌的 song_id（沒有就回 None）。

        ★刪除工作區前要先問這個★ 正在跑的工作區裡有 GPU 子行程與
          ffmpeg 開著的檔案，抽掉只會讓它以奇怪的方式失敗。
        """
        t = self._current
        return t.song_id if t else None

    def is_running(self) -> bool:
        """有沒有任何一首正在製作。

        ★不能用 current_song_id() 判斷★ 線上影片在 S1 下載的那段時間，
          歌名還沒解析出來、song_id 是 None —— 而那正是 yt-dlp 在執行的時候
          （更新 yt-dlp 前要問的就是這個，見 /api/tools/ytdlp/update）。
        """
        return self._current is not None

    def tickets(self) -> list[dict[str, Any]]:
        with self._lock:
            return [t.to_dict() for t in
                    sorted(self._tickets.values(), key=lambda x: x.created_at, reverse=True)]

    def get(self, ticket_id: str) -> Ticket | None:
        with self._lock:
            return self._tickets.get(ticket_id)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def snapshot(self) -> dict[str, Any]:
        """佇列狀態列要的統計（§7.4）。"""
        rows = self.tickets()
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        return {"counts": counts, "tickets": rows,
                "current": self._current.ticket_id if self._current else None,
                "paused": self.is_paused(),
                "restorable": self.restorable()}

    # ── 伺服器重開前沒做完的票（2026-10-11）─────────────────────────────
    def restorable(self) -> list[dict[str, Any]]:
        """上次伺服器關掉時還沒做完的票（給畫面列出來問要不要繼續）。"""
        return [{"song_id": r.get("song_id"), "input_ref": r["spec"].get("input_ref"),
                 "was_running": r.get("status") == "running"}
                for r in self._restorable]

    def restore(self) -> list[str]:
        """把上次沒做完的票重新排隊，回傳新票的 ticket_id。

        ★知道工作區就帶著 work_dir★ 續跑不必再跑 S1（線上來源會整支重抓，
          見 runner.py）。做到一半的階段在 job.json 裡是 running／failed，
          next_stage() 會從它重來，已完成的階段照常跳過。
        """
        items, self._restorable = self._restorable, []
        ids: list[str] = []
        for r in items:
            try:
                spec = JobSpec.model_validate(r["spec"])
            except Exception:  # noqa: BLE001 — 舊版留下的格式不合就略過，不讓整批失敗
                continue
            given = r.get("given")
            ids.append(self.submit(spec, render_only=bool(r.get("render_only")),
                                   work_dir=r.get("work_dir"),
                                   given=None if given is None else set(given)).ticket_id)
        self._persist()
        self._broadcast({"type": "restorable", "restorable": []})
        return ids

    def discard_restorable(self) -> int:
        """不要了。★只丟掉這份清單，工作區不動★ 之後照樣可以在工作清單按續跑。"""
        n, self._restorable = len(self._restorable), []
        self._persist()
        self._broadcast({"type": "restorable", "restorable": []})
        return n

    def _persist(self) -> None:
        """把還沒做完的票（排隊中＋製作中）寫進 logs/queue.json。

        ╔══════════════════════════════════════════════════════════════════╗
        ║ ★★ 為什麼要存 ★★（2026-10-11）                                   ║
        ║                                                                  ║
        ║ 票原本只活在記憶體裡。每次改後端都要重開伺服器，排隊中的歌就整批 ║
        ║ 消失 —— 工作區還在、可以續跑，但要一首一首自己找出來按。          ║
        ║ 批次丟了十首、跑到第三首時重開，剩下七首就這樣不見了。            ║
        ╚══════════════════════════════════════════════════════════════════╝

        ★還沒問過使用者的那份（_restorable）也要一起存★ 否則重開兩次，
        第一次留下的清單在第二次就被空的佇列蓋掉。
        已結束的票不存 —— 它們的結果都在各自的 job.json 裡。
        """
        if self._state_file is None:
            return
        with self._lock:
            rows = [{"ticket_id": t.ticket_id, "status": t.status,
                     "spec": t.spec.model_dump(mode="json"),
                     "render_only": t.render_only, "work_dir": t.work_dir,
                     "song_id": t.song_id,
                     "given": sorted(t.given) if t.given is not None else None,
                     "created_at": t.created_at}
                    for t in sorted(self._tickets.values(), key=lambda x: x.created_at)
                    if t.status in ("queued", "running")]
            rows = self._restorable + rows
            try:
                self._state_file.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(self._state_file, json.dumps({"version": 1, "tickets": rows},
                                          ensure_ascii=False, indent=1))   # 換名撞上佔用會重試（fsutil）
            except OSError:
                pass  # 存不了只是失去「重開後接著做」，不能因此讓製作本身失敗

    def _load_unfinished(self) -> list[dict[str, Any]]:
        if self._state_file is None or not self._state_file.exists():
            return []
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            return [r for r in data.get("tickets", [])
                    if isinstance(r, dict) and isinstance(r.get("spec"), dict)]
        except (OSError, ValueError):
            return []

    # ── 內部 ──────────────────────────────────────────────────────────
    def _broadcast(self, msg: dict[str, Any]) -> None:
        """把事件推回事件迴圈再分發。

        ★必須用 call_soon_threadsafe★ 這個方法是在工作執行緒裡被呼叫的，
        直接碰 asyncio.Queue 不是執行緒安全的。
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _push() -> None:
            for q in list(self._subscribers):
                try:
                    q.put_nowait(msg)
                except asyncio.QueueFull:
                    # 訂閱者跟不上就丟掉這則 —— 進度訊息是可丟的，
                    # 前端會在下一則或重連時補到最新狀態
                    pass

        try:
            loop.call_soon_threadsafe(_push)
        except RuntimeError:
            pass  # 迴圈正在關閉

    def _run(self) -> None:
        while True:
            # ★要擋兩次★ 第一次擋「已經暫停了才輪到下一張票」；第二次擋
            #   「在 _q.get() 阻塞等票的期間被按了暫停」—— 少了後者，
            #   暫停中新加入的工作會立刻開跑，看起來像暫停鈕沒作用。
            self._go.wait()
            ticket = self._q.get()
            self._go.wait()
            # 排隊期間被取消的，取出來直接丟掉（狀態在 cancel() 裡已標好）
            if ticket.cancel_event.is_set() and ticket.status == "cancelled":
                self._q.task_done()
                continue
            self._current = ticket
            ticket.status = "running"
            ticket.started_at = time.time()
            self._persist()
            self._broadcast({"type": "started", "ticket": ticket.to_dict()})

            # ★Pipeline 要先建起來留著參考★ 它在 S1 之後就知道 song_id，
            #   而佇列必須在**跑到一半**就顯示歌名、而且可以點進去 ——
            #   等 run() 回傳才填的話，製作中的那一首在 UI 上是點不動的
            #   （使用者實際回報：無法切回正在製作中的第二首）。
            pipe = Pipeline(on_progress=lambda *a: progress(*a),
                            cancel=ticket.cancel_event)

            def progress(stage: str, percent: float, message: str,
                         _t: Ticket = ticket) -> None:
                if not _t.song_id and pipe.store is not None:
                    _t.song_id = pipe.store.job.song_id
                    _t.work_dir = pipe.store.job.work_dir
                    # 知道是哪個工作區了 → 記下來，重開後就能直接續跑、不必再跑 S1
                    self._persist()
                _t.stage = stage or _t.stage
                _t.percent = percent
                _t.message = message
                self._broadcast({"type": "stage_progress", "ticket_id": _t.ticket_id,
                                 "song_id": _t.song_id, "stage": stage,
                                 "percent": round(percent, 1), "message": message})

            try:
                store = pipe.run(ticket.spec, render_only=ticket.render_only,
                                 work_dir=ticket.work_dir, given=ticket.given)
                ticket.song_id = store.job.song_id
                ticket.work_dir = store.job.work_dir
                ticket.phase = phase_of(store.job)
                failed = [n for n, s in store.job.stages.items() if s.status == "failed"]
                if failed:
                    ticket.status = "failed"
                    ticket.error = store.job.stages[failed[0]].error
                else:
                    ticket.status = "done"
            except JobCancelled:
                # ★取消不是失敗★ 分成獨立狀態，否則佇列頁會標成紅色錯誤，
                #   使用者會以為是程式壞了而不是自己按的。
                ticket.status = "cancelled"
                ticket.message = "已取消"
            except Exception as exc:  # noqa: BLE001 — 工作執行緒絕不能死
                ticket.status = "failed"
                ticket.error = f"{type(exc).__name__}: {exc}"

            ticket.finished_at = time.time()
            self._current = None
            self._persist()
            self._broadcast({"type": "finished", "ticket": ticket.to_dict()})
            self._q.task_done()


# 行程共用實例
worker = JobWorker()

T = TypeVar("T")


def workspace_of(song_id: str) -> Path | None:
    """由 song_id 找到工作區目錄。找不到回 None。

    ★不可直接把 song_id 接到路徑上★ 它來自 HTTP 路徑參數，
      `../` 之類的內容會跳出工作區。這裡改為「在既有工作區清單裡比對名稱」，
      從根本上不可能指向外面。
    """
    root = config.path_of("workspace_dir")
    for d in root.iterdir() if root.exists() else []:
        if d.is_dir() and d.name == song_id:
            return d
    return None


def store_of(song_id: str) -> JobStore | None:
    wd = workspace_of(song_id)
    return JobStore.load(wd) if wd else None


# ★找不到就直接 404★（2026-10-22 /simplify）原本每個路由各寫一次
#   「wd = workspace_of(...); if wd is None: raise HTTPException(404, …)」，共 16 處、訊息要一字不差地抄。
# ★查詢留在路由裡、這裡只負責「找不到 → 404」★ 測試會在路由模組上把 workspace_of／store_of 換成
#   假的（指到沙盒工作區）；查詢若搬進這支，攔截就失效、測試會去碰真實工作區。
def require_found(found: T | None, song_id: str) -> T:
    """`found` 是 workspace_of／store_of 的結果；None 就丟 HTTP 404「找不到工作：…」。"""
    if found is None:
        from fastapi import HTTPException  # noqa: PLC0415
        raise HTTPException(404, f"找不到工作：{song_id}")
    return found
