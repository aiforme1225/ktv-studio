"""版本與更新（2026-10-17，GitHub 公開前的安裝與更新；設定頁「版本與更新」卡片）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 設計 ★★                                                              ║
║                                                                          ║
║ 這個工具是從 GitHub 用 git clone 下載的（README 的安裝方式）。更新就是：   ║
║   ① 問 GitHub 有沒有新的 commit（git fetch，★使用者按了才連網★）          ║
║   ② 有的話列出改了什麼（新 commit 的標題）                               ║
║   ③ 按「更新」做 git pull --ff-only                                       ║
║   ④ ★套件不在這裡同步★ 伺服器正在用這個 Python 環境，Windows 上換不掉     ║
║     正在載入的檔案（torch 的 DLL 等）。重開「ktv-studio.bat」時 `uv run` 會自動  ║
║     依新的 pyproject.toml 同步 —— 所以更新完請使用者重開。               ║
║                                                                          ║
║ ★什麼時候不准更新★（回 409 並講原因，不硬做）                            ║
║   · 正在製作中：程式檔換掉會讓跑到一半的歌出錯                            ║
║   · 有改過的程式檔（git 追蹤的檔案有未提交的修改）：pull 可能衝突或蓋掉   ║
║     —— 開發者自己的電腦就是這種情況，請他用 git 自己處理                 ║
║   · 不在任何遠端分支上（沒有 upstream）、或本機有還沒推上去的 commit      ║
║ ★只用 --ff-only★ 永遠不做 merge、不改寫歷史；不能快轉就停下來講原因。    ║
╚══════════════════════════════════════════════════════════════════════════╝

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 解壓 ZIP 的那一份：改看 GitHub Releases（2026-10-19，公開版）★★      ║
║                                                                          ║
║ 一般使用者是下載 ZIP、不是 git clone，沒有 .git 就沒有 commit 可以比。    ║
║   ① 版本＝pyproject.toml 的 [project] version；新版＝GitHub 最新 Release   ║
║      的標籤（vX.Y.Z）。★使用者按「檢查新版」才連網★                      ║
║   ② 按「更新」：下載那個標籤的原始碼 ZIP（就是 GitHub「Download ZIP」的   ║
║      內容），先全部解到專案裡的暫存資料夾，成功了才換進來；換到一半失敗就  ║
║      全部還原成舊版（2026-10-22）。絕對路徑的條目一律不寫                  ║
║   ③ ★不弄丟東西★ ZIP 裡只有入庫的檔案，所以工作區、成品、模型、字型、    ║
║      風景照、.env、config.local.yaml 本來就不會被碰到；另外★入庫但使用者  ║
║      也會改★的檔案（KEEP_LOCAL：自訂主題、模型版本鎖定、預設底圖）本機有  ║
║      就保留本機的。新版刪掉的檔案不刪（多一個沒用的檔比少一個好）         ║
║   ④ 套件同樣在重開ktv-studio.bat 時由 uv 同步                                   ║
║ 還沒有任何 Release（或 repo 還是私有、API 回 404）時，講明「目前沒有可以  ║
║ 自動更新的版本」，給網址。                                                ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from app.core import config

ROOT = config.ROOT
REPO_URL = "https://github.com/aiforme1225/ktv-studio"
RELEASES_API = "https://api.github.com/repos/aiforme1225/ktv-studio/releases/latest"
UA = "ktv-studio-updater"
# 入庫、但使用者在介面上也會改的檔案：本機有就保留本機的（見檔頭 ③）
KEEP_LOCAL = ("主題/自訂主題.yaml", "AI模型/models.lock.json", "主題/預設底圖.jpg")
# ★保險★ 就算 ZIP 裡出現這些路徑也不寫（它們不入庫，正常不會出現；寫了會蓋掉使用者的資料或執行環境）
NEVER_WRITE = (".git/", ".venv/", "專案工作區/", "輸出/", "logs/", "tools/", "web/vendor/", ".env",
               "config.local.yaml")


class UpdateError(Exception):
    """不能更新（講得出原因的那種）。端點轉成 409。"""


def _git(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def _out(*args: str) -> str:
    r = _git(*args)
    return r.stdout.strip() if r.returncode == 0 else ""


def is_git() -> bool:
    return shutil.which("git") is not None and (ROOT / ".git").exists()


def _version() -> str:
    try:
        import tomllib  # noqa: PLC0415
        return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    except Exception:  # noqa: BLE001
        return "?"


def _dirty() -> list[str]:
    """git 追蹤的檔案裡，有未提交修改的（未追蹤的檔案不算 —— 工作區、成品本來就不入庫）。"""
    # ★不能先 strip★ porcelain 每行前兩格是狀態（「 M」開頭是空白），strip 掉第一行的空白後
    #   位置就跑掉、檔名少一個字
    r = _git("status", "--porcelain", "--untracked-files=no")
    return [ln[3:] for ln in r.stdout.splitlines() if ln.strip()] if r.returncode == 0 else []


def _vtuple(v: str) -> tuple[int, ...]:
    """'v1.2.3'／'1.2.3' → (1, 2, 3)；看不懂的回空的（當作最舊）。"""
    nums = re.findall(r"\d+", v.split("+")[0].split("-")[0])
    return tuple(int(n) for n in nums[:3])


def _latest_release() -> dict[str, Any]:
    """GitHub 最新 Release。★會連網★ 沒有 Release／私有 repo（404）→ UpdateError 講明。"""
    req = urllib.request.Request(RELEASES_API, headers={"User-Agent": UA,
                                                        "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(f"GitHub 上目前沒有可以自動更新的版本。可以到 {REPO_URL} 看看。") from None
        if exc.code == 403:
            raise UpdateError("GitHub 暫時拒絕查詢（一小時內查太多次），稍後再試。") from None
        raise UpdateError(f"連不上 GitHub（HTTP {exc.code}），稍後再試。") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(f"連不上 GitHub：{exc}。請檢查網路。") from None


def _release_check() -> dict[str, Any]:
    rel = _latest_release()
    tag = rel.get("tag_name") or ""
    newer = _vtuple(tag) > _vtuple(_version())
    notes = (rel.get("body") or "").strip()
    # 欄位形狀跟 git 版一致（behind／commits），設定頁同一套畫法
    return {"behind": 1 if newer else 0, "ahead": 0, "dirty": [], "latest": tag,
            "commits": [{"commit": tag, "date": (rel.get("published_at") or "")[:10],
                         "subject": rel.get("name") or tag}] if newer else [],
            "notes": notes[:3000], "zip_url": rel.get("zipball_url"), "release_url": rel.get("html_url"),
            **status()}


def _release_apply() -> dict[str, Any]:
    """下載最新 Release 的原始碼 ZIP，逐檔蓋過程式檔（KEEP_LOCAL 本機有就留著、NEVER_WRITE 不寫）。"""
    info = _release_check()
    if not info["behind"]:
        return {"updated": False, "message": "已經是最新版了。", **info}
    before = _version()
    with tempfile.TemporaryDirectory() as td:
        z = Path(td) / "release.zip"
        req = urllib.request.Request(info["zip_url"], headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=300) as r, z.open("wb") as f:
                shutil.copyfileobj(r, f)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise UpdateError(f"下載新版失敗：{exc}。本機沒有任何改動，可以再試一次。") from None
        try:
            zf = zipfile.ZipFile(z)
        except zipfile.BadZipFile:
            raise UpdateError("下載到的檔案不完整，本機沒有任何改動，請再試一次。") from None
        with zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            # GitHub 的原始碼 ZIP 外面包一層「<repo>-<tag>/」資料夾
            prefix = names[0].split("/", 1)[0] + "/" if names else ""
            if not names or not all(n.startswith(prefix) for n in names) \
                    or f"{prefix}pyproject.toml" not in names:
                raise UpdateError("下載到的不是這個工具的程式（找不到 pyproject.toml），本機沒有任何改動。")
            # ── 先挑出要寫的檔，★全部解到暫存資料夾★，成功了才換進來 ──────────────
            # ★為什麼★（2026-10-22 code-review）原本一支一支直接蓋過本機檔：寫到一半出錯（磁碟滿、
            #   檔案被編輯器鎖住、防毒攔截）就變成一半新版、一半舊版，伺服器重開後整頁壞掉。
            # ★不接受絕對路徑★ 'C:/x'、'/x' 這種條目 ROOT / rel 會直接變成那個絕對路徑，寫到專案外面
            todo: list[tuple[str, str]] = []
            kept: list[str] = []
            for n in names:
                rel = n[len(prefix):]
                rp = Path(rel)
                if (not rel or rp.is_absolute() or rp.drive or rel.startswith(("/", "\\"))
                        or ".." in rp.parts
                        or any(rel == p or rel.startswith(p) for p in NEVER_WRITE)):
                    continue
                dst = (ROOT / rel).resolve()
                if ROOT.resolve() not in dst.parents:
                    continue
                if rel in KEEP_LOCAL and dst.exists():
                    kept.append(rel)
                    continue
                todo.append((n, rel))
            # 暫存放在專案資料夾裡（同一顆磁碟，換名才是原子的；系統暫存常在 C 槽）
            stage = Path(tempfile.mkdtemp(prefix=".update-", dir=ROOT))
            backup = stage / "_old"
            try:
                try:
                    for n, rel in todo:
                        p = stage / "_new" / rel
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_bytes(zf.read(n))
                except OSError as exc:
                    raise UpdateError(f"解開新版時失敗：{exc}。本機沒有任何改動，可以再試一次。") from None
                # ── 換進來：舊檔先搬到 _old；任何一支失敗就全部搬回去 ──
                moved: list[tuple[Path, Path | None]] = []      # (目的地, 舊檔備份；新檔則為 None)
                try:
                    for _n, rel in todo:
                        dst = ROOT / rel
                        old = None
                        if dst.exists():
                            old = backup / rel
                            old.parent.mkdir(parents=True, exist_ok=True)
                            dst.replace(old)
                        moved.append((dst, old))
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        (stage / "_new" / rel).replace(dst)
                except OSError as exc:
                    for dst, old in reversed(moved):
                        try:
                            if dst.exists():
                                dst.unlink()
                            if old is not None:
                                old.replace(dst)
                        except OSError:
                            pass
                    raise UpdateError(f"換上新版時失敗：{exc}（例如檔案正被別的程式開著）。"
                                      "已經全部還原成舊版，關掉開著專案檔案的程式再試一次。") from None
                written = len(todo)
            finally:
                shutil.rmtree(stage, ignore_errors=True)
    after = _version()
    return {"updated": True, "from": before, "to": after, "count": 1, "written": written, "kept": kept,
            "deps_changed": True,
            "message": f"已更新到 {info['latest']}。請關掉伺服器視窗、再雙擊「ktv-studio.bat」，新版才會生效"
                       "（如果有新的套件，重開時會自動下載）。", **status()}


def status() -> dict[str, Any]:
    """本機現況。★不連網★ 設定頁一打開就會呼叫。"""
    if not is_git():
        # 解壓 ZIP 的那一份：可以用 GitHub Releases 更新（mode=release）
        return {"git": False, "mode": "release", "version": _version(), "repo_url": REPO_URL}
    head = _out("log", "-1", "--format=%h%x09%cs%x09%s")
    short, date, subject = (head.split("\t") + ["", "", ""])[:3]
    upstream = _out("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    return {"git": True, "mode": "git", "version": _version(), "commit": short, "date": date, "subject": subject,
            "branch": _out("rev-parse", "--abbrev-ref", "HEAD"), "upstream": upstream or None,
            "dirty": _dirty(), "repo_url": REPO_URL}


def check() -> dict[str, Any]:
    """問遠端有沒有新版（git fetch）。★會連網★ 使用者按「檢查新版」才跑。"""
    if not is_git():
        return _release_check()
    if not _out("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"):
        raise UpdateError("目前的分支沒有對應的遠端分支，沒辦法比對新版。")
    r = _git("fetch", "--quiet", timeout=60)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise UpdateError("連不上 GitHub：" + (msg[-1] if msg else "請檢查網路") )
    behind = int(_out("rev-list", "--count", "HEAD..@{u}") or 0)
    ahead = int(_out("rev-list", "--count", "@{u}..HEAD") or 0)
    log = _out("log", "--format=%h%x09%cs%x09%s", "-20", "HEAD..@{u}")
    commits = [dict(zip(("commit", "date", "subject"), ln.split("\t"))) for ln in log.splitlines() if ln]
    return {"behind": behind, "ahead": ahead, "commits": commits, **status()}


def apply(busy: bool) -> dict[str, Any]:
    """更新到遠端最新版（git pull --ff-only）。★套件在重開ktv-studio.bat 時才同步★"""
    if busy:
        raise UpdateError("正在製作中，請等這首做完再更新（程式檔換掉會讓跑到一半的歌出錯）。")
    if not is_git():
        return _release_apply()
    info = check()
    if info["dirty"]:
        raise UpdateError("有改過的程式檔還沒提交（" + "、".join(info["dirty"][:3])
                          + ("…" if len(info["dirty"]) > 3 else "") + "），自動更新可能會蓋掉它們。請用 git 自己處理。")
    if info["ahead"]:
        raise UpdateError(f"這台電腦有 {info['ahead']} 個還沒推上去的 commit，不能自動更新。請用 git 自己處理。")
    if not info["behind"]:
        return {"updated": False, "message": "已經是最新版了。", **info}
    before = info["commit"]
    deps_before = _out("rev-parse", "HEAD:pyproject.toml") + _out("rev-parse", "HEAD:uv.lock")
    r = _git("pull", "--ff-only", "--quiet", timeout=120)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise UpdateError("更新失敗：" + (msg[-1] if msg else "git pull 沒有成功"))
    deps_after = _out("rev-parse", "HEAD:pyproject.toml") + _out("rev-parse", "HEAD:uv.lock")
    after = status()
    return {"updated": True, "from": before, "to": after.get("commit"), "count": info["behind"],
            "deps_changed": deps_before != deps_after,
            "message": f"已更新 {info['behind']} 個版本。請關掉伺服器視窗、再雙擊「ktv-studio.bat」，新版才會生效"
                       + ("（這次有新的套件，重開時會自動下載）" if deps_before != deps_after else "") + "。",
            **after}
