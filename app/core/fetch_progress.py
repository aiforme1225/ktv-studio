"""下載腳本回報進度（2026-12-23，使用者：下載風景照時看不到進度，5 分半鐘畫面都沒動）。

scripts/fetch_*.py 有兩種跑法：在終端機直接跑、由設定頁「全部補齊」在背景跑（app/web/installer.py）。
同一個 report() 兩邊都能用：
  · 設定頁：環境變數 KTV_PROGRESS=1，印一行 `@@progress {json}`，installer 收走變成進度條，不進訊息框
  · 終端機：印一行看得懂的字
★一定要 flush★ 輸出接到管線時 Python 會先存在緩衝區，沒 flush 就要等到整支跑完才看得到。
"""
from __future__ import annotations

import json
import os
import time

MARK = "@@progress "
_last = 0.0


def report(done: float, total: float, unit: str, *, mb: float | None = None,
           eta_s: float | None = None, force: bool = False) -> None:
    """done／total：做了多少（unit 是單位：張、支、MB）；mb：已下載量；eta_s：大約還要幾秒。
    一秒最多印一次（最後一次用 force=True，或 done 到 total 時一定印）。"""
    global _last
    web = os.environ.get("KTV_PROGRESS") == "1"
    now = time.monotonic()
    if not force and done < total and now - _last < (0.8 if web else 5):
        return
    _last = now
    if web:
        print(MARK + json.dumps({"done": round(done, 1), "total": round(total, 1), "unit": unit,
                                 "mb": None if mb is None else round(mb),
                                 "eta_s": None if eta_s is None else round(eta_s)}, ensure_ascii=True), flush=True)
        return
    print(f"  {done:.0f}／{total:.0f} {unit}" + (f"（{mb:.0f} MB）" if mb is not None else "")
          + (f"，大約還要 {max(1, round(eta_s / 60))} 分鐘" if eta_s else ""), flush=True)


def parse(line: str) -> dict | None:
    """installer 用：是進度行就回 dict，不是（或壞掉）回 None。"""
    if not line.startswith(MARK):
        return None
    try:
        d = json.loads(line[len(MARK):])
        return d if isinstance(d, dict) and d.get("total") else None
    except ValueError:
        return None
