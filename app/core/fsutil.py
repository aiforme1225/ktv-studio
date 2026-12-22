"""檔案寫入的共用工具（2026-10-22 /simplify：原本「寫暫存檔再換名」在全專案抄了 13 份，重試另有 3 份）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼一定要「先寫暫存、再換名」，而且換名要能重試 ★★                ║
║                                                                          ║
║ ① 直接覆寫的話，寫到一半斷電／出錯會留下半截 JSON，下次讀就整首壞掉。      ║
║ ② Windows 不讓你取代「正在被開著」的檔案（WinError 5 存取被拒）。         ║
║    讀 lyrics.json／job.json 的人很多：字幕時間軸頁、批次佇列輪詢、另一個   ║
║    開著的伺服器、防毒軟體、雲端硬碟同步 —— 都是幾百毫秒就放手的短暫佔用，  ║
║    等一下再試就好（2026-09-15 S4 卡住、2026-10-02 job.json 存檔失敗都是它）。║
║    原本只有 jobstore／S4／S8 會重試，lyrics.json 的寫入全都不會。           ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import os
import time
from pathlib import Path

REPLACE_ATTEMPTS = 6          # 總共約 6 秒（0.3＋0.6＋…＋1.5），對差一步就完成的寫入很划算


def replace_with_retry(tmp: Path, dst: Path, *, attempts: int = REPLACE_ATTEMPTS) -> None:
    """用 tmp 取代 dst；被別的程式短暫開著（PermissionError）就等一下再試。

    真的一直換不上才拋 —— 而且要講出「檔案被誰開著」，不然使用者只看到一個 WinError 5。
    """
    for i in range(attempts):
        try:
            os.replace(tmp, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise PermissionError(
                    f"無法更新 {Path(dst).name}：檔案正被其他程式開著（防毒掃描、"
                    f"雲端同步，或播放器正在讀它）。等一下再重試這一首即可。"
                ) from None
            time.sleep(0.3 * (i + 1))


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """先寫 `<檔名>.tmp` 再換名取代 `path`（換名撞上佔用會重試）。"""
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding=encoding)
    replace_with_retry(tmp, path)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """同 atomic_write_text，寫位元組。"""
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    replace_with_retry(tmp, path)
