# -*- coding: utf-8 -*-
"""下載「世界風景照輪播」背景用的照片（2026-10-11，規格書 §4.3.2.3）。

照片不進 git（六組共約 1 GB），清單 `背景/風景清單.yaml` 進 git —— 比照字型：
換一台電腦 `git pull` 之後跑一次這支就有，sha256 不符的重抓。

★只下載清單上的檔案★ 清單裡每一張都是 Wikimedia Commons 上的公有領域或 CC0 照片
（挑選方式與授權確認見清單檔頭與 app/core/scenery.py）。

用法：
  uv run python scripts/fetch_scenery.py            # 全部（已有且正確的會略過）
  uv run python scripts/fetch_scenery.py --region asia
  uv run python scripts/fetch_scenery.py --check    # 只檢查，不下載
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core import scenery  # noqa: E402

# Wikimedia 要求帶可辨識的 User-Agent（沒帶會被拒）
UA = "ktv-studio/1.0 (personal karaoke tool; https://github.com/aiforme1225/ktv-studio)"


def sha256_of(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(region: str, e: dict) -> str:
    dst = scenery.photo_path(region, e)
    if dst.exists() and sha256_of(dst) == e["sha256"]:
        return "ok"
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".part")
    err = ""
    for attempt in range(5):
        try:
            req = urllib.request.Request(e["download"], headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                tmp.write_bytes(r.read())
            if sha256_of(tmp) != e["sha256"]:
                err = "sha256 不符（Commons 上的檔案可能被換過）"
                tmp.unlink(missing_ok=True)
                break
            tmp.replace(dst)
            return "downloaded"
        except Exception as exc:  # noqa: BLE001 — 網路錯誤重試；429 要等久一點
            err = f"{type(exc).__name__}: {exc}"
            time.sleep(5 * (attempt + 1) if "429" in err else 2 * (attempt + 1))
    tmp.unlink(missing_ok=True)
    return "failed: " + err


def main() -> int:
    ap = argparse.ArgumentParser(description="下載世界風景照輪播的照片")
    ap.add_argument("--region", choices=sorted(scenery.REGIONS), help="只抓這一組")
    ap.add_argument("--check", action="store_true", help="只檢查，不下載")
    ap.add_argument("-j", type=int, default=3, help="同時下載幾張（Wikimedia 會限流，別開太多）")
    args = ap.parse_args()

    m = scenery.manifest()
    regions = [args.region] if args.region else list(scenery.REGIONS)
    if not any(m.get(r) for r in regions):
        print(f"[X] 找不到清單或清單是空的：{scenery.MANIFEST}")
        return 1
    bad = 0
    for r in regions:
        entries = m.get(r) or []
        if args.check:
            miss = [e["file"] for e in entries
                    if not scenery.photo_path(r, e).exists()
                    or sha256_of(scenery.photo_path(r, e)) != e["sha256"]]
            print(f"{scenery.REGIONS[r]}：{len(entries) - len(miss)}／{len(entries)} 張正確"
                  + (f"，缺 {len(miss)} 張" if miss else ""))
            bad += len(miss)
            continue
        with ThreadPoolExecutor(args.j) as ex:
            res = list(ex.map(lambda e: fetch(r, e), entries))
        fails = [(e["file"], x) for e, x in zip(entries, res) if x.startswith("failed")]
        print(f"{scenery.REGIONS[r]}：{len(entries)} 張（新下載 {res.count('downloaded')}、"
              f"已有 {res.count('ok')}、失敗 {len(fails)}）")
        for f, x in fails:
            print(f"   ✗ {f}：{x}")
        bad += len(fails)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
