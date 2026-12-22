# -*- coding: utf-8 -*-
"""下載 yt-dlp 官方執行檔到專案的 `tools/bin/`（2026-10-19，沒有 winget 的電腦用）。

與 fetch_ffmpeg.py 同一個理由（沒有 winget 就裝不了），但★不釘版本★：yt-dlp 要跟著各網站的改版
一直更新，釘死舊版很快就會下載失敗。改成：
  · 從官方 GitHub（yt-dlp/yt-dlp）最新版下載 yt-dlp.exe
  · ★用同一個版本附的 SHA2-256SUMS 驗證★ 不符就不安裝
  · 之後的更新交給設定頁「yt-dlp」區塊 —— 這份是官方獨立執行檔，app/core/ytdlp_tool.py 會用
    `yt-dlp -U`（官方的自我更新）
app/core/config.py 匯入時會把 `tools/bin/` 加到 PATH 最前面。`tools/` 不進 git。

用法：uv run python scripts/fetch_ytdlp.py [--force]
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tools" / "bin"
BASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
UA = "ktv-studio/1.0 (https://github.com/aiforme1225/ktv-studio)"


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def main() -> int:
    ap = argparse.ArgumentParser(description="下載 yt-dlp 到 tools/bin/")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    dst = BIN / "yt-dlp.exe"
    if dst.exists() and not args.force:
        print(f"yt-dlp 已經在 {dst}，略過（更新請到設定頁的 yt-dlp 區塊）")
        return 0
    print("下載 yt-dlp 最新版（約 18 MB）…", flush=True)
    sums = get(BASE + "SHA2-256SUMS").decode("utf-8", errors="replace")
    want = next((ln.split()[0] for ln in sums.splitlines()
                 if ln.strip().endswith(" yt-dlp.exe") or ln.strip().endswith("*yt-dlp.exe")), None)
    if not want:
        print("[X] 官方的檢查碼清單裡找不到 yt-dlp.exe，不安裝。")
        return 1
    data = get(BASE + "yt-dlp.exe")
    if hashlib.sha256(data).hexdigest() != want.lower():
        print("[X] 下載到的檔案和官方檢查碼不一樣，不安裝。")
        return 1
    BIN.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    print(f"完成：{dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
