# -*- coding: utf-8 -*-
"""環境準備的命令列版（2026-10-17）。★平常不需要它★ —— 設定頁「環境檢查」每個缺的項目旁邊
就有「下載／安裝」按鈕，這支是給習慣命令列、或沒辦法開網頁時用的。

★跟設定頁用同一份★ 要做什麼、怎麼做都在 app/web/installer.py 的 ACTIONS；判斷缺不缺在
app/web/envcheck.py。這裡只是把「缺的、這台電腦按得了的」逐項問一次再做。

  · 字幕預覽元件、字型 → 下載（scripts/fetch_*.py）
  · ffmpeg、yt-dlp    → 用 winget 安裝（★先問★：按「是」＝同意 winget 與該套件的條款）
  · 世界風景照         → 預設不下載（約 1.1 GB；--yes 也不下載）
  · AI 模型            → 不在這裡，第一次製作時自動下載（也可以到設定頁先按 ⬇）

uv 本身不在這裡：這支要靠 uv 才跑得起來（`uv run`）；沒有 uv 時雙擊ktv-studio.bat，它會先問要不要裝。

用法：
    uv run python scripts/setup_env.py           逐項問、缺的才做
    uv run python scripts/setup_env.py --check   只檢查、不做任何事
    uv run python scripts/setup_env.py --yes     全部回答「是」（風景照除外）
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):          # ★cp950 主控台★ 任何 print 之前先設好
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

BAR = "=" * 64
MARK = {"ok": "✓", "bad": "✗", "warn": "!", "info": "–"}


def ask(question: str, default_yes: bool, assume_yes: bool) -> bool:
    """問是／否。--yes 時直接回答是；沒有主控台可問時用預設值。"""
    if assume_yes:
        print(f"{question} → 是（--yes）")
        return True
    hint = "[Y/n]" if default_yes else "[y/N]"
    try:
        ans = input(f"{question} {hint} ").strip().lower()
    except EOFError:
        return default_yes
    return default_yes if not ans else ans in ("y", "yes", "是", "好")


def show(env: dict) -> None:
    for it in env["items"]:
        extra = f" —— {it['detail']}" if it["detail"] and it["level"] != "ok" else ""
        print(f"  {MARK.get(it['level'], '?')} {it['title']}{extra}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="KTV 影片製作：環境準備（命令列版；網頁的設定頁「環境檢查」做的是同一件事）")
    ap.add_argument("--check", action="store_true", help="只檢查，不做任何事")
    ap.add_argument("--yes", action="store_true", help="必要項目全部回答「是」（選配的不下載）")
    a = ap.parse_args(argv)

    from app.web import envcheck, installer

    print(BAR)
    print("  KTV 影片製作 —— 環境檢查" + ("" if a.check else "與準備"))
    print(BAR)
    env = envcheck.run_all()
    show(env)

    # ★與設定頁「全部補齊」同一份清單★（envcheck.run_all 的 batch：缺的、做得到的，含 AI 聽寫模型）
    todo = [{"title": b["title"], "action": b} for b in env["batch"]]
    if a.check or not todo:
        print("\n（只檢查，沒有做任何事）" if a.check else "\n沒有需要準備的東西。")
        return 1 if env["blocking"] else 0

    for it in todo:
        act = it["action"]
        question = f"\n「{it['title']}」：要{act['label']}嗎？" + (f"（{act['note']}）" if act["note"] else "")
        big = not act["required"]                       # 選配（很大、多數人用不到）：預設不下載，--yes 也不下載
        if not ask(question, default_yes=not big, assume_yes=a.yes and not big):
            continue
        ok = installer.run_blocking(act["id"])
        print("  → 好了" if ok else "  → 沒有成功，看上面的訊息")

    print("\n" + BAR)
    env = envcheck.run_all()
    show(env)
    if env["blocking"]:
        print("\n還有要先處理的項目（打 ✗ 的），看上面的說明。")
        return 1
    print("\n可以開始了：雙擊「ktv-studio.bat」打開製作頁。AI 模型會在第一次製作時自動下載。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
