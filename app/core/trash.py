"""刪除檔案：使用者觸發的一律走資源回收桶。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 不是所有刪除都適合走回收桶 ★★（2026-09-16 使用者要求）                    ║
║                                                                              ║
║ 判準是「刪掉的東西救不救得回來，以及刪除的目的是什麼」：                      ║
║                                                                              ║
║   走回收桶（本模組）                                                         ║
║     · 工作區（裡面的 instrumental.flac 是幾十秒 GPU 算出來的）               ║
║     · 成品 .mkv（**完全不可重生**，原始素材沒留就真的沒了）                  ║
║     → 這兩種是使用者按下去才刪的，而且誤刪的代價很高。                        ║
║                                                                              ║
║   維持永久刪除（**刻意不用本模組**）                                         ║
║     · S9 的自動清理 —— 每首歌都會跑，刪的是 vocals.flac／preview.mp4 這種    ║
║       隨時能重生的中間產物。走回收桶只會讓回收桶被每一首歌塞爆。             ║
║     · 設定頁的磁碟清理 —— **它的目的就是把空間拿回來**，進了回收桶等於       ║
║       什麼都沒清，那是自相矛盾的功能。                                       ║
║     · 模型刪除 —— GB 級，而且隨時能重新下載。                                ║
║                                                                              ║
║ ★誤刪要救得回來，但「以為救得回來其實沒有」更糟★                             ║
║   所以本模組回傳「實際上走了哪一條路」，呼叫端必須把它如實轉達給使用者。      ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Literal

Outcome = Literal["trash", "permanent"]

# 送進回收桶失敗時，最多再等多久（秒）。預覽的串流剛被前端切斷時，伺服器
# 那一端要一點時間才會把檔案關掉 —— 幾百毫秒到一兩秒，給 3 秒。
BUSY_WAIT_S = 3.0
BUSY_RETRY_EVERY_S = 0.25


class TrashError(OSError):
    """送不進資源回收桶，而且**什麼都沒有刪**（訊息可以直接給使用者看）。"""


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 送不進回收桶時，不可以改成永久刪除 ★★（2026-10-03 使用者回報）       ║
# ║                                                                          ║
# ║ 使用者刪掉〈遠走高飛〉的工作區、重做一次，新工作區卻變成「_2」，舊資料夾 ║
# ║ 裡只剩一個 instrumental.flac —— 其他檔案沒進回收桶，是**被永久刪除**了。 ║
# ║                                                                          ║
# ║ 經過：製作頁的預覽正在串流那首的伴奏 → 伺服器開著 instrumental.flac →     ║
# ║ send2trash 送整個資料夾失敗（實測：一個檔案被佔用，整個資料夾一樣都沒   ║
# ║ 動，錯誤還寫成「指定的路徑不正確」）→ 舊版的退路 rmtree(ignore_errors)   ║
# ║ 把搬得動的全部永久刪掉、只留下被佔用的那個 → 資料夾還在、meta.json 沒了 ║
# ║ → 下次製作時 S1 判定「同名資料夾已存在且讀不出是哪首」→ 開 _2。          ║
# ║                                                                          ║
# ║ ★舊版那條退路本來是給「這個位置沒有回收桶」用的，但它幾乎碰不到★        ║
# ║   send2trash 在 Windows 8 以後帶 FOFX_RECYCLEONDELETE（「能回收就回收，   ║
# ║   不能就直接刪」），沒有回收桶的磁碟由 Windows 自己處理、不會丟例外。     ║
# ║   真正會走到例外的是**檔案被佔用**之類 —— 正好是最不該永久刪除的時候。    ║
# ║                                                                          ║
# ║ 現在：失敗就先等一下再試（串流剛被切斷，伺服器還沒放手），還是不行就      ║
# ║ **一個檔案都不動**，拋 TrashError 並講出是哪個檔案被佔用。                 ║
# ╚══════════════════════════════════════════════════════════════════════════╝
def delete(path: Path) -> Outcome:
    """把檔案或整個目錄送進資源回收桶。

    回傳實際的結果：

    - `"trash"`      —— 進了資源回收桶，救得回來
    - `"permanent"`  —— 這個環境沒有 send2trash 可用（例如不是用 `uv run`
                        起的伺服器），已經永久刪除

    送不進回收桶（檔案被佔用等）時拋 `TrashError`，**而且什麼都沒有刪** ——
    見上方說明框。呼叫端要把訊息轉給使用者，請他關掉佔用的程式再刪一次。

    ★呼叫端不可以在 async 的事件迴圈裡直接呼叫★ 失敗時會 sleep 重試，
      而佔用檔案的串流多半就在同一個事件迴圈上，卡住它就永遠放不了手。
    """
    p = Path(path)
    if not p.exists():
        return "permanent"          # 本來就沒有，當成已經刪掉

    try:
        from send2trash import send2trash  # noqa: PLC0415
    except ImportError:
        # 環境裡沒有 send2trash（2026-09-29 用系統 python 跑過一次）——
        # 沒有回收桶可用。照 2026-09-16 的決定不讓刪除功能整個失效，
        # 但回傳 "permanent"，呼叫端必須講給使用者聽。
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)
        return "permanent"

    deadline = time.monotonic() + BUSY_WAIT_S
    last: BaseException | None = None
    while True:
        try:
            # ★要傳字串不是 Path★ send2trash 在 Windows 上會把 Path 物件
            #   轉成 str 再丟給 SHFileOperation，中文路徑在某些版本會出問題；
            #   自己先轉成絕對路徑的字串最穩。
            send2trash(str(p.resolve()))
            return "trash"
        except Exception as exc:  # noqa: BLE001 — 任何失敗都一樣：不刪、講清楚
            last = exc
        if time.monotonic() >= deadline:
            break
        time.sleep(BUSY_RETRY_EVERY_S)

    busy = busy_files(p)
    if busy:
        names = "、".join(f"「{n}」" for n in busy)
        raise TrashError(
            f"{names}正在被使用，所以什麼都沒有刪。多半是有地方正在播放它"
            f"（製作頁的預覽、另一個分頁的樣式設定或時間軸頁，或播放器開著成品）"
            f"—— 關掉後再刪一次") from last
    raise TrashError(f"送不進資源回收桶，所以什麼都沒有刪（{last}）") from last


def busy_files(path: Path, limit: int = 3) -> list[str]:
    """列出 `path`（檔案或目錄）裡正被其他程式開著的檔案，最多 `limit` 個。

    做法：以「不跟任何人共用」的方式開一次（CreateFileW、share mode 0）。
    別的程式開著它，Windows 就回 ERROR_SHARING_VIOLATION（32）。
    只有送進回收桶失敗時才會呼叫，用來把錯誤訊息講清楚；非 Windows 回空清單。
    """
    if os.name != "nt":
        return []
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    invalid = wintypes.HANDLE(-1).value
    generic_read, open_existing, sharing_violation = 0x80000000, 3, 32

    p = Path(path)
    files = [p] if p.is_file() else sorted(f for f in p.rglob("*") if f.is_file())
    busy: list[str] = []
    for f in files:
        h = k32.CreateFileW(str(f), generic_read, 0, None, open_existing, 0, None)
        if h == invalid:
            if ctypes.get_last_error() == sharing_violation:
                busy.append(f.name)
                if len(busy) >= limit:
                    break
        else:
            k32.CloseHandle(h)
    return busy


def describe(outcomes: list[Outcome]) -> str:
    """把一批刪除的結果講成一句話，給 UI 直接顯示。"""
    if not outcomes:
        return ""
    if all(o == "trash" for o in outcomes):
        # ★空間沒有真的還回來★ 東西還在回收桶裡佔著 —— 使用者按刪除
        #   常常是為了收硬碟，不講的話他會以為空間已經回來了。
        return "已移到資源回收桶，需要時可以還原（清空回收桶後才會真正釋出空間）"
    # 會回 "permanent" 的只剩「環境裡沒有 send2trash」一種（見 delete()），
    # 所以講成「沒有資源回收桶可用」，不再說「這個位置沒有」
    if all(o == "permanent" for o in outcomes):
        return "★這個環境沒有資源回收桶可用，已永久刪除★"
    n = sum(1 for o in outcomes if o == "permanent")
    return f"已移到資源回收桶；其中 {n} 項沒有資源回收桶可用，★已永久刪除★"
