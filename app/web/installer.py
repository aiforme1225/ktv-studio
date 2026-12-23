"""環境檢查的「下載／安裝」按鈕（2026-10-17，使用者：不要另一個安裝.bat，直接在設定頁處理）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 分工 ★★                                                              ║
║   ktv-studio.bat：只負責 uv（設定頁本身要靠 uv 準備的 Python 環境才跑得起來，  ║
║             所以這一步沒辦法在網頁上做）。沒有 uv 時先問再裝。          ║
║   這裡：其他所有東西 —— 設定頁「環境檢查」每個缺的項目旁邊一顆按鈕：      ║
║     字幕預覽元件／字型／風景照 → 下載（跑 scripts/fetch_*.py）            ║
║     ffmpeg／yt-dlp           → 用 winget 安裝                             ║
║   scripts/setup_env.py（命令列版）用同一份 ACTIONS，不另寫一份。          ║
╚══════════════════════════════════════════════════════════════════════════╝

★一次只跑一件★ 背景執行緒跑子行程，輸出逐行收進記憶體（最後 200 行），網頁每秒問一次進度。
★winget 的條款★ 網頁上不能像終端機那樣讓使用者逐一按同意，所以帶
  --accept-package-agreements／--accept-source-agreements —— ★按鈕旁邊明講「按下去＝同意
  winget 與該套件的條款」★，由使用者自己決定要不要按（不是程式在背後代答）。
★裝完不用重開★ winget 會把工具加進使用者的 PATH（登錄檔），但這個伺服器行程的 PATH 是啟動時
  的那一份 —— 裝完從登錄檔重讀一次，shutil.which 馬上就找得到，環境檢查也就會變成 ✓。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from typing import Any

from app.core import config, fetch_progress

ROOT = config.ROOT
PY = sys.executable

WINGET_FLAGS = ["-e", "--source", "winget", "--accept-package-agreements",
                "--accept-source-agreements", "--disable-interactivity"]

# id → 怎麼做。label 是按鈕上的字、note 是按鈕旁的說明（網頁上看得到）。
# ★fallback★（2026-10-19，公開版）：winget 類在沒有 winget 的電腦（舊 Win10、LTSC、公司鎖掉 Store）
#   改成直接下載到專案的 tools/bin/（config.add_tools_to_path 會把它放進 PATH）。
# ★required★ 「全部補齊」預設勾的必要項目；其他是選配（使用者自己勾）。
# ★mb／desc★ 「全部補齊」清單上的大小（下載量，MB；2026-10-19 實測）與一句白話說明 —— 按鈕上的
#   「約 X GB」由勾選的 mb 加總，清單與總數同一個來源。
ACTIONS: dict[str, dict[str, Any]] = {
    "ffmpeg": {"label": "用 winget 安裝", "winget": "Gyan.FFmpeg", "required": True,
               "title": "影片處理工具 ffmpeg", "mb": 90, "desc": "沒有它不能做任何影片",
               "note": "按下去＝同意 winget 與 ffmpeg 的授權條款",
               "fallback": {"label": "下載", "cmd": [PY, "scripts/fetch_ffmpeg.py"],
                            "note": "這台電腦沒有 winget，直接下載到專案的 tools 資料夾（約 90 MB）"}},
    # 沒有 fallback：微軟的安裝檔要系統管理員權限，沒有 winget 時環境檢查給官方下載網址
    "vcredist": {"label": "用 winget 安裝", "winget": "Microsoft.VCRedist.2015+.x64", "required": True,
                 "title": "Visual C++ 執行元件", "mb": 25, "desc": "AI 運算需要的微軟免費元件",
                 "note": "按下去＝同意 winget 與微軟的授權條款；Windows 會問是否允許變更，請按「是」"},
    "vendor": {"label": "下載", "cmd": [PY, "scripts/fetch_vendor.py"], "required": True,
               "title": "字幕預覽元件", "mb": 8, "desc": "網頁上預覽字幕用", "note": "約 8 MB"},
    "fonts": {"label": "下載全部字型", "cmd": [PY, "scripts/fetch_fonts.py", "--all"], "required": True,
              "title": "字幕字型", "mb": 210, "desc": "不下載也能做，字型選擇會變少", "note": "約 210 MB"},
    "models": {"label": "下載", "cmd": [PY, "scripts/fetch_models.py"], "required": True,
               "title": "AI 模型（人聲分離、逐字對齊）", "mb": 2100,
               "desc": "不先下載的話，第一次製作時也會自動下載",
               "note": "平衡檔位要用的模型，約 2.1 GB；不先下載的話，第一次製作時也會自動下載"},
    "ytdlp": {"label": "用 winget 安裝", "winget": "yt-dlp.yt-dlp",
              "title": "線上影片下載工具 yt-dlp", "mb": 18, "desc": "只有貼 YouTube 等網址才需要",
              "note": "按下去＝同意 winget 與 yt-dlp 的授權條款",
              "fallback": {"label": "下載", "cmd": [PY, "scripts/fetch_ytdlp.py"],
                           "note": "這台電腦沒有 winget，下載官方執行檔到專案的 tools 資料夾（約 18 MB）"}},
    "models_asr": {"label": "下載", "cmd": [PY, "scripts/fetch_models.py", "--asr"],
                   "title": "AI 聽寫模型", "mb": 1600, "desc": "歌詞查不到、改用 AI 聽寫時才需要",
                   "note": "歌詞查不到、改用 AI 聽寫時才用得到，約 1.6 GB"},
    "scenery": {"label": "下載", "cmd": [PY, "scripts/fetch_scenery.py"],
                "title": "世界風景照與台灣風景照", "mb": 1110, "desc": "純音樂檔的背景輪播",
                "note": "約 1.1 GB，會花一些時間"},
}


class InstallError(Exception):
    """不能開始（講得出原因的那種）。端點轉成 409。"""


def has_winget() -> bool:
    return shutil.which("winget") is not None


def _spec(action_id: str) -> dict[str, Any]:
    """這台電腦實際會怎麼做：winget 類沒有 winget 時換成 fallback 那一套（按鈕字、說明、指令）。"""
    a = ACTIONS[action_id]
    if a.get("winget") and not has_winget() and a.get("fallback"):
        return {**a, **a["fallback"], "winget": None}
    return a


def label(action_id: str) -> str:
    return _spec(action_id)["label"]


def note(action_id: str) -> str:
    return _spec(action_id).get("note", "")


def available(action_id: str) -> bool:
    """這一台電腦按得了這顆按鈕嗎（winget 類沒有 winget 時要有 fallback）。"""
    a = ACTIONS.get(action_id)
    return bool(a) and (not _spec(action_id).get("winget") or has_winget())


def command(action_id: str) -> list[str]:
    a = _spec(action_id)
    if a.get("winget"):
        return ["winget", "install", "--id", a["winget"], *WINGET_FLAGS]
    return list(a["cmd"])


def _after(action_id: str) -> None:
    """裝完讓這個伺服器行程馬上找得到：winget 改了登錄檔的 PATH、fallback 下載到 tools/bin/。"""
    refresh_path()
    config.add_tools_to_path()


def refresh_path() -> None:
    """從登錄檔重讀 PATH（系統＋使用者），補進這個行程 —— winget 剛裝好的工具馬上找得到。"""
    if os.name != "nt":
        return
    try:
        import winreg  # noqa: PLC0415
    except ImportError:
        return
    parts: list[str] = []
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, r"Environment")):
        try:
            with winreg.OpenKey(hive, key) as k:
                val, _ = winreg.QueryValueEx(k, "Path")
                parts += [os.path.expandvars(p) for p in str(val).split(";") if p.strip()]
        except OSError:
            continue
    cur = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys(cur + parts))   # 保留順序、去重


# ── 背景執行（網頁用）─────────────────────────────────────────────────────
# ★「全部補齊」＝一個佇列★（2026-10-19）：queue 是還沒輪到的、results 是做完的（id → ok／failed）。
#   一次只跑一件、照順序；一件失敗不擋後面的（每件互相獨立），最後一起回報哪些沒成功。
#   單顆按鈕就是只有一件的佇列 —— 兩種按法走同一條路。
_lock = threading.Lock()
_job: dict[str, Any] = {"id": None, "state": "idle", "lines": deque(maxlen=200), "rc": None,
                        "started": None, "ended": None, "queue": [], "results": {}, "order": [],
                        "progress": None}    # 這一項做到哪（fetch_progress.parse 的 dict；沒有回報的項目是 None）


def _pump(proc: subprocess.Popen, sink) -> int:
    """逐行讀子行程輸出。★\\r 也當換行★ 下載進度常用 \\r 原地更新，不切的話整段進度擠成一行。"""
    buf = b""
    while True:
        chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
        if not chunk:
            break
        buf += chunk
        while True:
            cut = min((i for i in (buf.find(b"\n"), buf.find(b"\r")) if i >= 0), default=-1)
            if cut < 0:
                break
            line, buf = buf[:cut], buf[cut + 1:]
            if line.strip():
                sink(line.decode("utf-8", errors="replace").rstrip())
    if buf.strip():
        sink(buf.decode("utf-8", errors="replace").rstrip())
    return proc.wait()


def _run_one(action_id: str) -> int:
    lines: deque = _job["lines"]
    _job["progress"] = None

    def sink(line: str) -> None:
        # 進度行收走變成進度條，不進訊息框（不然 200 行很快就被進度洗掉，看不到真正的訊息）
        p = fetch_progress.parse(line)
        if p:
            _job["progress"] = p
        elif not line.startswith(fetch_progress.MARK):
            lines.append(line)

    lines.append(f"── {ACTIONS[action_id].get('title', action_id)} ──")
    try:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
               "PYTHONUNBUFFERED": "1",      # 接到管線時 print 會卡在緩衝區，跑完才看得到
               "KTV_PROGRESS": "1"}
        proc = subprocess.Popen(command(action_id), cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
        rc = _pump(proc, sink)
    except FileNotFoundError as exc:
        lines.append(f"找不到程式：{exc}")
        rc = -1
    _after(action_id)
    return rc


def _worker() -> None:
    """依序做完佇列。每件做完記結果；全部做完才把 state 改成 done／failed（有任何一件失敗就是 failed）。"""
    while True:
        with _lock:
            if not _job["queue"]:
                bad = [k for k, v in _job["results"].items() if v != "ok"]
                _job.update(state="failed" if bad else "done", rc=1 if bad else 0, ended=time.time(), id=None,
                            progress=None)
                return
            aid = _job["queue"].pop(0)
            _job["id"] = aid
        rc = _run_one(aid)
        with _lock:
            _job["results"][aid] = "ok" if rc == 0 else "failed"


def start_batch(action_ids: list[str]) -> dict[str, Any]:
    """依序做一串（「全部補齊」）；只有一件就是原本的單顆按鈕。重複、不認得、這台按不了的直接略過。"""
    ids = [a for a in dict.fromkeys(action_ids) if a in ACTIONS and available(a)]
    if not ids:
        raise InstallError("沒有可以下載／安裝的項目（這台電腦沒有 winget 時，部分項目要照說明自己安裝）。")
    with _lock:
        if _job["state"] == "running":
            raise InstallError("另一個項目正在下載／安裝，等它好了再按。")
        _job.update(state="running", rc=None, started=time.time(), ended=None, queue=ids[:], results={},
                    order=ids[:], progress=None)
        _job["lines"].clear()
    threading.Thread(target=_worker, daemon=True, name="install-batch").start()
    return status()


def start(action_id: str) -> dict[str, Any]:
    if action_id not in ACTIONS:
        raise InstallError(f"沒有這個項目：{action_id}")
    if not available(action_id):
        raise InstallError("這台電腦沒有 winget（Windows 10 舊版沒有內建），請照說明自己安裝。")
    return start_batch([action_id])


def status(full: bool = False) -> dict[str, Any]:
    """目前這一批的進度。order＋titles 讓設定頁重新打開時也畫得出「第幾／共幾項」；
    full＝整段輸出（「看完整訊息」，最多 200 行），平常只回最後 12 行。"""
    with _lock:
        return {"id": _job["id"], "state": _job["state"], "rc": _job["rc"], "progress": _job["progress"],
                "queue": list(_job["queue"]), "results": dict(_job["results"]), "order": list(_job["order"]),
                "titles": {a: ACTIONS[a].get("title", a) for a in _job["order"] if a in ACTIONS},
                "lines": list(_job["lines"]) if full else list(_job["lines"])[-12:],
                "elapsed": round((_job["ended"] or time.time()) - _job["started"], 1) if _job["started"] else 0}


# ── 同步執行（命令列 setup_env.py 用：輸出直接給使用者看）──────────────────
def run_blocking(action_id: str) -> bool:
    print(f"\n→ {' '.join(command(action_id))}")
    try:
        ok = subprocess.run(command(action_id), cwd=ROOT).returncode == 0
    except FileNotFoundError as exc:
        print(f"  找不到程式：{exc}")
        ok = False
    _after(action_id)
    return ok
