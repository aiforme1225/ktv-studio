"""共用的 ffmpeg 執行器：邊跑邊回報進度，過程中可被取消。

原本 S8 自己有一份（`s8_render._run_ffmpeg`），S4 則是直接 `subprocess.run`。
抽出來共用之後，S4 也免費得到「可取消」與「有進度」兩件事 —— 它實測要跑
22 秒，在那之前畫面上只有一個不動的 10%（2026-09-15 使用者回報「按了好像
沒反應」）。

★為什麼不用 `-progress pipe:1`★
  那個輸出格式確實比較好解析，但要另外接一條 stdout 管線，而 stdout 目前
  是 DEVNULL；解析 stderr 既有的 `time=` 不必動命令列，風險小得多。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

# ffmpeg 進度行長這樣：
#   size=   14592KiB time=00:01:22.86 bitrate=1442.6kbits/s speed=40.2x
_TIME_RE = re.compile(r"time=(\d+):(\d\d):(\d\d)\.(\d+)")

# 輪詢間隔。取消旗標與進度都靠它 —— 太長會讓取消變遲鈍，太短是白燒 CPU。
_POLL_S = 0.2


def probe_duration(path: Path, stream: str = "a:0") -> float:
    """取得媒體長度（秒）。拿不到就回 0，呼叫端要能接受「算不出百分比」。"""
    for args in (["-select_streams", stream, "-show_entries", "stream=duration"],
                 ["-show_entries", "format=duration"]):
        out = subprocess.run(
            ["ffprobe", "-v", "error", *args, "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).stdout.strip().splitlines()
        for line in out:
            try:
                d = float(line)
            except ValueError:
                continue
            if d > 0:
                return d
    return 0.0


def format_duration_s(path: Path, *, timeout: float | None = None) -> float | None:
    """容器（format）時長，秒。量不到（檔案壞了、不是媒體、ffprobe 失敗）回 None。

    ★跟 probe_duration 不同★ 那支先看音軌的 stream duration；這支只看容器 —— 驗證檔案、
      比對成品長度用的是容器時長（s3 外部服務回傳的音軌、s8 成品）。
    """
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout).stdout.strip()
        return float(out) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def first_video_stream(path: Path, entries: str, *, check: bool = False,
                       timeout: float | None = None) -> dict[str, Any] | None:
    """第一條**真正的**影片串流（ffprobe json 的 stream dict）；純音訊回 None。

    ★內嵌封面也是 video 串流，必須排除★ 帶專輯封面的 mp3 在 ffprobe 眼中有一條
      `mjpeg 600x600 (attached pic)`；取 `v:0` 會拿到它（成品只有一幀、畫質記成 600p）。
      判準是 disposition 的 attached_pic：真影片 0、封面 1。原本 s1／s7／s8 各寫一份。
    entries：要的欄位，例如 "codec_name,width,height"。
    check=True：ffprobe 失敗就丟 CalledProcessError（s8 要讓壓製失敗講清楚）；否則回 None。
    """
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v",
             "-show_entries", f"stream={entries}:stream_disposition=attached_pic",
             "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=check, timeout=timeout).stdout
    except subprocess.CalledProcessError:
        raise
    except (OSError, subprocess.SubprocessError):
        if check:
            raise
        return None
    import json  # noqa: PLC0415

    try:
        streams = json.loads(out or "{}").get("streams") or []
    except json.JSONDecodeError:
        return None
    for s in streams:
        if not (s.get("disposition") or {}).get("attached_pic"):
            return s
    return None


def _last_time_s(text: str) -> float | None:
    """從 ffmpeg 的輸出裡取最後一個 `time=` 的秒數。"""
    m = None
    for m in _TIME_RE.finditer(text):
        pass
    if m is None:
        return None
    h, mi, s, frac = m.groups()
    return int(h) * 3600 + int(mi) * 60 + int(s) + float(f"0.{frac}")


def run(cmd: list[str], *, total_s: float = 0.0,
        report: Callable[[float], None] | None = None,
        cancel: Any | None = None,
        cleanup: list[Path | None] | None = None,
        low_priority: bool = False) -> tuple[int, str]:
    """跑 ffmpeg，回傳 (returncode, stderr)。

    `report(pct)` 會在進度前進時被呼叫，`pct` 是 0–100 的浮點數；`total_s`
    為 0 時算不出百分比，就完全不回報（而不是亂猜一個數字）。

    ★stderr 導到暫存檔而不是 PIPE★ ffmpeg 會持續往 stderr 寫進度；用 PIPE
      又不即時讀走的話，管線緩衝區塞滿後 ffmpeg 會**卡死在寫入**，而輪詢
      迴圈裡沒辦法安全地邊等邊讀（`communicate` 只能呼叫一次）。寫檔沒有
      這個問題，而且進度也是從這個檔案讀回來的。

    ★不能用 `subprocess.run`★ 那是阻塞的，取消旗標要等它整個跑完才看得到。

    取消時會刪掉 `cleanup` 列的半成品 —— 被中斷的 ffmpeg 會留下一個長度
    不對的檔案，留著它下次續跑會被當成「已完成」。

    `low_priority`：用較低的行程優先權跑（2026-10-05）。樣式設定頁點背景卡片時，
      整首底片與「先讓畫面動起來」的 10 秒短片同時在做；實測搶 CPU 讓短片從
      0.8–1.2 秒拖到 1.7–2.1 秒。整首那支降一級，短片就先做完。管線自己的壓制不用。
    """
    from app.core.models import JobCancelled  # noqa: PLC0415

    last_pct = -1.0
    with tempfile.TemporaryFile() as errf:
        # Windows 用行程優先權類別；其他系統用 nice（只是讓位，不是限制）
        extra: dict[str, Any] = {}
        if low_priority:
            if sys.platform == "win32":
                extra["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS
            else:
                extra["preexec_fn"] = lambda: os.nice(5)
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=errf, **extra)
        read_pos = 0
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                for f in (cleanup or []):
                    if f is not None and Path(f).exists():
                        Path(f).unlink(missing_ok=True)
                raise JobCancelled("使用者已取消")

            # ★讀完要把游標放回去★ ffmpeg 還在往同一個檔案寫，我們只是旁讀；
            #   不還原位置的話它下次寫入會接在我們讀到的地方，輸出就斷了。
            if report is not None and total_s > 0:
                end = errf.tell()
                if end > read_pos:
                    errf.seek(read_pos)
                    chunk = errf.read(end - read_pos).decode("utf-8", "replace")
                    errf.seek(end)
                    read_pos = end
                    cur = _last_time_s(chunk)
                    if cur is not None:
                        # 只進不退，而且留 1% 給呼叫端的「完成」訊息
                        pct = min(cur / total_s * 100.0, 99.0)
                        if pct - last_pct >= 1.0:
                            last_pct = pct
                            report(pct)
            time.sleep(_POLL_S)

        errf.seek(0)
        err = errf.read().decode("utf-8", "replace")
    return proc.returncode, err
