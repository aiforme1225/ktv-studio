# -*- coding: utf-8 -*-
"""下載 ffmpeg 到專案的 `tools/bin/`（2026-10-19，沒有 winget 的電腦用）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要有這支 ★★                                                    ║
║                                                                          ║
║ 設定頁「環境檢查」本來用 winget 裝 ffmpeg（Gyan.FFmpeg）。但較舊的 Win10、 ║
║ 企業版 LTSC、或被公司政策拿掉 Microsoft Store 的電腦沒有 winget，按鈕就  ║
║ 不能按 —— 公開給一般人用之後，這種電腦一定會遇到。                       ║
║                                                                          ║
║ 這支直接下載 winget 那個套件的同一個來源（Gyan 的 Windows 版本，放在      ║
║ GitHub 的 GyanD/codexffmpeg），解壓 ffmpeg.exe／ffprobe.exe 到           ║
║ `tools/bin/`。app/core/config.py 匯入時會把這個資料夾加到 PATH           ║
║ 最前面，所以程式裡 34 處 `["ffmpeg", …]` 都不用改。                       ║
╚══════════════════════════════════════════════════════════════════════════╝

★版本與 sha256 釘死★ 不抓「最新版」：下載的是會被執行的程式，內容必須跟這裡記的一模一樣才解壓。
  7.1.1 essentials：實測有本專案用到的全部濾鏡與編碼器 —— subtitles／ass（libass）、perspective、
  xfade、loudnorm、h264_nvenc／hevc_nvenc、libx264、libmp3lame、flac（2026-10-19）。
★不進 git★ `tools/` 在 .gitignore（約 170 MB 的執行檔）。

用法：
  uv run python scripts/fetch_ffmpeg.py            # 已有且正確就略過
  uv run python scripts/fetch_ffmpeg.py --force
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tools" / "bin"

VERSION = "7.1.1"
URL = (f"https://github.com/GyanD/codexffmpeg/releases/download/{VERSION}/"
       f"ffmpeg-{VERSION}-essentials_build.zip")
SHA256 = "04861d3339c5ebe38b56c19a15cf2c0cc97f5de4fa8910e4d47e5e6404e4a2d4"
EXES = ("ffmpeg.exe", "ffprobe.exe")          # ffplay 用不到，不解
UA = "ktv-studio/1.0 (https://github.com/aiforme1225/ktv-studio)"


def main() -> int:
    ap = argparse.ArgumentParser(description="下載 ffmpeg 到 tools/bin/")
    ap.add_argument("--force", action="store_true", help="已經有了也重新下載")
    args = ap.parse_args()

    if not args.force and all((BIN / e).exists() for e in EXES):
        print(f"ffmpeg 已經在 {BIN}，略過（要重抓加 --force）")
        return 0
    print(f"下載 ffmpeg {VERSION}（約 90 MB）…", flush=True)
    with tempfile.TemporaryDirectory() as td:
        z = Path(td) / "ffmpeg.zip"
        h = hashlib.sha256()
        req = urllib.request.Request(URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=120) as r, z.open("wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got, last = 0, -1
            while chunk := r.read(1 << 20):
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                pct = got * 100 // total if total else 0
                if pct // 10 != last:          # 每 10% 印一行（環境檢查的進度框逐行顯示）
                    last = pct // 10
                    print(f"  {pct}%（{got / 1e6:.0f} MB）", flush=True)
        if h.hexdigest() != SHA256:
            print(f"[X] 檔案內容和記錄的不一樣（sha256 {h.hexdigest()}），不安裝。")
            return 1
        BIN.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(z) as zf:
            for name in zf.namelist():
                base = name.rsplit("/", 1)[-1]
                if base in EXES and "/bin/" in name:
                    (BIN / base).write_bytes(zf.read(name))
    missing = [e for e in EXES if not (BIN / e).exists()]
    if missing:
        print(f"[X] 壓縮檔裡找不到 {missing}")
        return 1
    print(f"完成：{BIN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
