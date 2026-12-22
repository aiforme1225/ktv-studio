"""Web UI 啟動器 —— `ktv-studio.bat` 實際執行的就是這支。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼啟動邏輯要放在 Python 而不是 .bat 裡 ★★（2026-09-05 實測踩到）  ║
║                                                                          ║
║ **cmd.exe 是用系統 ANSI 碼頁（繁中 Windows 是 cp950）逐行讀批次檔的**，  ║
║ 而現代編輯器與工具寫出來的是 UTF-8。中文寫在 .bat 裡的後果不是「顯示成  ║
║ 亂碼」這麼單純 —— 被誤讀的多位元組序列會**把行結構本身吃掉**，於是      ║
║ `set`、`REM`、`echo` 全部變成「不是內部或外部命令」：                    ║
║                                                                          ║
║     '?鎪腩?set' 不是內部或外部命令、可執行的程式或批次檔。               ║
║     '鍩 ?REM' 不是內部或外部命令、可執行的程式或批次檔。                 ║
║                                                                          ║
║ ★`chcp 65001` 救不了★ 它改的是**主控台輸出**的碼頁，不是 cmd 解析批次   ║
║ 檔本身所用的編碼。存成 cp950 也不是好解法 —— 那綁死了系統語系。          ║
║                                                                          ║
║ 正解：**.bat 保持純 ASCII，只負責叫起 Python**。所有中文訊息在這裡輸出， ║
║ 而 Python 可以明確指定 UTF-8（本專案本來就到處這樣做）。                 ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

# ★必須在任何 print 之前★（§3.1 的 cp950 鐵則）
for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8756
# JASSUB 的進入點。它在就代表前端資源抓過了。
VENDOR_MARK = ROOT / "web" / "vendor" / "jassub" / "jassub.es.js"


def ensure_vendor() -> bool:
    """前端第三方檔不入 git，第一次啟動要先抓。已存在就直接跳過。"""
    if VENDOR_MARK.exists():
        return True
    print("第一次啟動，正在下載前端資源（JASSUB，約 8 MB）…\n")
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "fetch_vendor.py")],
                       cwd=ROOT)
    if r.returncode != 0:
        print("\n[X] 前端資源下載失敗。")
        print("    請檢查網路後重試，或從另一台已下載好的電腦")
        print("    整個複製 web/vendor/ 資料夾過來。")
        return False
    print()
    return True


def open_browser_later(url: str, delay: float = 1.5) -> None:
    """等伺服器起來再開瀏覽器。開不起來不該影響服務本身。"""
    def go() -> None:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    threading.Timer(delay, go).start()


def port_in_use(host: str, port: int) -> bool:
    """這個埠現在能不能綁？

    ★必須在叫起 uvicorn **之前**檢查★（2026-09-14 使用者實際踩到）
    uvicorn 自己會攔下 bind 失敗，印一行英文 ERROR 之後 `sys.exit(1)` ——
    那是 SystemExit，下面的 `except OSError` **永遠接不到**，寫好的中文說明
    等於沒有。使用者看到的是一行 WinError，加上 `ktv-studio.bat` 無條件附上的
    「uv 沒裝就去裝」——**而真正的原因是伺服器已經在跑了**，照著去裝 uv
    只是白忙一場。
    """
    import socket  # noqa: PLC0415

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    host = os.environ.get("KTV_HOST", DEFAULT_HOST)
    port = int(os.environ.get("KTV_PORT", DEFAULT_PORT))
    no_browser = "--no-browser" in argv

    if not ensure_vendor():
        return 1

    url = f"http://{host}:{port}"
    if port_in_use(host, port):
        print()
        print(f"[X] 連接埠 {port} 已經被占用，伺服器沒有啟動。")
        print()
        print("    最常見的原因是「它已經在跑了」（另一個視窗、或先前沒關掉）：")
        print(f"      · 直接用瀏覽器打開就好：http://{host}:{port}")
        print("      · 想重開的話，先關掉原本那個視窗，再執行一次")
        print()
        print("    如果確定沒在跑，是別的程式占用了這個埠，可以換一個：")
        print("      set KTV_PORT=8757")
        print("      ktv-studio.bat")
        print()
        return 1

    print("=" * 58)
    print("  KTV-Studio｜KTV 影片製作")
    print(f"  {url}")
    print()
    print("  關閉這個視窗即可停止伺服器。")
    print("=" * 58)
    print()

    if not no_browser:
        open_browser_later(url)

    from app.web.main import serve
    try:
        serve(host=host, port=port)
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        # 最常見的是連接埠被占用 —— 講清楚，不要吐一行 WinError
        print(f"\n[X] 無法在 {host}:{port} 啟動伺服器：{exc}")
        print(f"    連接埠可能已被占用。可設定環境變數 KTV_PORT 換一個，例如："
              f"\n      set KTV_PORT=8757")
        return 1
    print("\n伺服器已停止。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
