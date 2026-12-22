"""yt-dlp 的版本檢查與更新（設定頁的「yt-dlp」區塊，2026-09-24 使用者要求）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼 yt-dlp 需要更新機制 ★★                                           ║
║                                                                              ║
║ yt-dlp 走**外部指令**、不釘在 pyproject.toml 裡（見 download.py 開頭）——    ║
║ 因為 YouTube 這類網站幾週就改一次播放器，舊版 yt-dlp 會開始出現「簽章解析   ║
║ 失敗」「403」「找不到可下載的格式」。它的版本號就是發布日期（2026.08.19），  ║
║ 通常每隔幾週就有新版。                                                      ║
║                                                                              ║
║ ★不自動更新★ 更新要連網、會換掉一個執行檔；由使用者按下去才做，而且只在   ║
║   「沒有在製作」的時候做（Windows 上正在執行的 exe 換不掉）。               ║
╚══════════════════════════════════════════════════════════════════════════════╝

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 更新方法取決於「當初怎麼裝的」★★（2026-09-24 在這台電腦實測）           ║
║                                                                              ║
║ 這台電腦同時有兩份：                                                        ║
║   Python312\\Scripts\\yt-dlp.exe      2026.08.19   pip 裝的（PATH 在前，實際用它）║
║   WinGet\\Packages\\yt-dlp…\\yt-dlp.exe 2026.06.09   winget 裝的（被前者擋住）   ║
║ 用錯方法更新（例如對 pip 版跑 yt-dlp -U）不是失敗就是更新到沒在用的那份。   ║
║ 所以先判斷**實際會被用到的那一份**是怎麼裝的，再給對應的方法：             ║
║   pip         <那個 python> -m pip install -U yt-dlp   ← 可以一鍵更新       ║
║   standalone  yt-dlp -U（官方執行檔的自我更新）        ← 可以一鍵更新       ║
║   winget／scoop／choco  只給指令，請使用者自己在終端機執行 —— 這幾個套件    ║
║               管理員可能要求同意條款或系統管理員權限，不該由程式代答        ║
╚══════════════════════════════════════════════════════════════════════════════╝

★這個模組不連網，除了 latest_version()★ 狀態查詢只跑本機的 `yt-dlp --version`。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

PYPI_URL = "https://pypi.org/pypi/yt-dlp/json"
VERSION_TIMEOUT_S = 20
UPDATE_TIMEOUT_S = 300

_VER_RE = re.compile(r"(\d{4})\.(\d{1,2})\.(\d{1,2})(?:\.(\d+))?")

KIND_LABEL = {"pip": "pip 安裝", "standalone": "官方執行檔", "winget": "winget 安裝",
              "scoop": "scoop 安裝", "choco": "Chocolatey 安裝"}


def parse_version(s: str | None) -> tuple[int, ...] | None:
    """`2026.08.19`（yt-dlp 印的）與 `2026.8.19`（PyPI 的）要比得起來 —— 轉成數字元組。"""
    m = _VER_RE.search(s or "")
    if not m:
        return None
    return tuple(int(x) for x in m.groups() if x is not None)


def find_all() -> list[Path]:
    """PATH 上所有的 yt-dlp，依 PATH 順序（第一個就是 download.py 實際會用的那個）。"""
    exts = ([e.lower() for e in os.environ.get("PATHEXT", ".EXE;.CMD;.BAT").split(";") if e]
            if os.name == "nt" else [""])
    seen: set[str] = set()
    out: list[Path] = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d.strip():
            continue
        for ext in exts:
            p = Path(d.strip().strip('"')) / f"yt-dlp{ext}"
            try:
                if p.is_file():
                    key = os.path.normcase(str(p.resolve()))
                    if key not in seen:
                        seen.add(key)
                        out.append(p)
            except OSError:
                continue
    # ★以 shutil.which 的結果為準排第一★ download.py 用的就是它，兩邊不能各說各話
    active = shutil.which("yt-dlp")
    if active:
        a = os.path.normcase(str(Path(active).resolve()))
        out.sort(key=lambda p: os.path.normcase(str(p.resolve())) != a)
        if not out or os.path.normcase(str(out[0].resolve())) != a:
            out.insert(0, Path(active))
    return out


def classify(exe: Path) -> dict[str, Any]:
    """判斷這一份 yt-dlp 是怎麼裝的。回傳 {kind, python?}。"""
    low = os.path.normcase(str(exe)).replace("/", "\\")
    parent = exe.parent
    # pip：<prefix>\Scripts\yt-dlp.exe 旁邊（上一層）有 python.exe；venv 的 POSIX 版是 bin/python
    if parent.name.lower() == "scripts":
        py = parent.parent / "python.exe"
        if py.exists():
            return {"kind": "pip", "python": str(py)}
        py = parent / "python.exe"            # venv（Windows）的 python 跟 exe 在同一層
        if py.exists():
            return {"kind": "pip", "python": str(py)}
    if parent.name == "bin" and (parent / "python").exists():
        return {"kind": "pip", "python": str(parent / "python")}
    if "\\winget\\" in low:
        return {"kind": "winget"}
    if "\\scoop\\" in low:
        return {"kind": "scoop"}
    if "chocolatey" in low:
        return {"kind": "choco"}
    return {"kind": "standalone"}


def version_of(exe: Path) -> str | None:
    """跑 `yt-dlp --version`。跑不動（壞掉、被防毒擋、逾時）回 None，不拋例外。"""
    try:
        r = subprocess.run([str(exe), "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=VERSION_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    v = (r.stdout or "").strip().splitlines()
    return v[0].strip() if r.returncode == 0 and v else None


def update_command(exe: Path, info: dict[str, Any] | None = None) -> list[str] | None:
    """可以由本工具直接執行的更新指令；需要使用者自己執行的回 None。"""
    info = info or classify(exe)
    if info["kind"] == "pip":
        return [info["python"], "-m", "pip", "install", "-U", "yt-dlp"]
    if info["kind"] == "standalone":
        return [str(exe), "-U"]
    return None


def manual_command(exe: Path, info: dict[str, Any] | None = None) -> str:
    """給人看、可以直接貼進終端機的更新指令。"""
    info = info or classify(exe)
    kind = info["kind"]
    if kind == "pip":
        return f'"{info["python"]}" -m pip install -U yt-dlp'
    if kind == "winget":
        return "winget upgrade --id yt-dlp.yt-dlp -e"
    if kind == "scoop":
        return "scoop update yt-dlp"
    if kind == "choco":
        return "choco upgrade yt-dlp（需要以系統管理員身分執行）"
    return f'"{exe}" -U'


def active_manual_command() -> str:
    """實際在用的那一份的更新指令 —— 給下載失敗的錯誤訊息用（不跑任何子行程）。"""
    exe = shutil.which("yt-dlp")
    return manual_command(Path(exe)) if exe else "pip install -U yt-dlp"


def status() -> dict[str, Any]:
    """本機狀態：實際在用的那一份，與其他（被 PATH 順序擋住、不會被用到的）。"""
    rows = []
    for i, exe in enumerate(find_all()):
        info = classify(exe)
        rows.append({
            "path": str(exe), "active": i == 0, "kind": info["kind"],
            "kind_label": KIND_LABEL.get(info["kind"], info["kind"]),
            "python": info.get("python"),
            "version": version_of(exe),
            "can_auto_update": update_command(exe, info) is not None,
            "manual_command": manual_command(exe, info),
        })
    return {"active": rows[0] if rows else None, "others": rows[1:]}


def latest_version(timeout: float = 10) -> str | None:
    """PyPI 上的最新正式版（只讀公開的版本資訊，不下載任何檔案）。連不上回 None。"""
    try:
        req = urllib.request.Request(PYPI_URL, headers={"User-Agent": "ktv-studio"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — 固定的 https 網址
            return str(json.load(resp)["info"]["version"])
    except Exception:  # noqa: BLE001 — 離線、逾時、PyPI 改格式都當「查不到」
        return None


def is_outdated(current: str | None, latest: str | None) -> bool | None:
    """目前版本是否比 PyPI 舊。任一邊讀不出版本時回 None（不知道就說不知道）。"""
    a, b = parse_version(current), parse_version(latest)
    if a is None or b is None:
        return None
    return a[:3] < b[:3]


def run_update(exe: Path) -> dict[str, Any]:
    """更新指定的那一份（只准自動更新 pip 與官方執行檔兩種）。

    ★回傳前後版本★ 指令「成功」不代表真的換了版本（例如已是最新、或更新到
      另一個 Python 底下）—— 拿實際跑出來的 --version 對照才算數。
    """
    info = classify(exe)
    cmd = update_command(exe, info)
    if cmd is None:
        raise ValueError(f"{KIND_LABEL.get(info['kind'], info['kind'])}的 yt-dlp 請在終端機執行："
                         f"{manual_command(exe, info)}")
    before = version_of(exe)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=UPDATE_TIMEOUT_S)
        rc, output = r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        rc, output = -1, f"更新超過 {UPDATE_TIMEOUT_S} 秒沒有結束"
    except OSError as exc:
        rc, output = -1, f"{type(exc).__name__}: {exc}"
    after = version_of(exe)
    tail = "\n".join(output.strip().splitlines()[-25:])
    return {"ok": rc == 0, "returncode": rc, "before": before, "after": after,
            "changed": before != after, "command": " ".join(cmd), "output": tail}
