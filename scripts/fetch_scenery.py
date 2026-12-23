# -*- coding: utf-8 -*-
"""下載「世界風景照輪播」背景用的照片（2026-10-11，規格書 §4.3.2.3）。

照片不進 git（六組共約 1 GB），清單 `背景/風景清單.yaml` 進 git —— 比照字型：
換一台電腦 `git pull` 之後跑一次這支就有，不對的重抓（怎樣算對：scenery.verify）。
★Commons 上真的被換掉的照片直接略過，不算失敗★（2026-12-23）再試也不會成功，少幾張照樣能用；
只有網路問題（再試有用的那種）才回報失敗。

★只下載清單上的檔案★ 清單裡每一張都是 Wikimedia Commons 上的公有領域或 CC0 照片
（挑選方式與授權確認見清單檔頭與 app/core/scenery.py）。

用法：
  uv run python scripts/fetch_scenery.py            # 全部（已有且正確的會略過）
  uv run python scripts/fetch_scenery.py --region asia
  uv run python scripts/fetch_scenery.py --check    # 只檢查，不下載
"""
from __future__ import annotations

import argparse
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core import fetch_progress, scenery  # noqa: E402

# Wikimedia 要求帶可辨識的 User-Agent（沒帶會被拒）
UA = "ktv-studio/1.0 (personal karaoke tool; https://github.com/aiforme1225/ktv-studio)"


def fetch(region: str, e: dict) -> str:
    """回 ok（本來就有）／downloaded／changed（Commons 上換成別張了）／failed: 原因"""
    dst = scenery.photo_path(region, e)
    if dst.exists() and scenery.verify(dst, e):
        return "ok"
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".part")
    err = ""
    for attempt in range(5):
        try:
            req = urllib.request.Request(e["download"], headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                tmp.write_bytes(r.read())
            if not scenery.verify(tmp, e):
                tmp.unlink(missing_ok=True)
                return "changed"
            tmp.replace(dst)
            return "downloaded"
        except urllib.error.HTTPError as exc:
            err = f"HTTP {exc.code}"
            if exc.code in (404, 410):          # 檔案被 Commons 刪掉：再試也沒有
                return "changed"
            time.sleep((5 if exc.code == 429 else 2) * (attempt + 1))      # 429＝限流，等久一點
        except Exception as exc:  # noqa: BLE001 — 網路錯誤重試
            err = f"{type(exc).__name__}: {exc}"
            time.sleep(2 * (attempt + 1))
    tmp.unlink(missing_ok=True)
    return "failed: " + err


def check_only(regions: list[str], m: dict) -> int:
    bad = 0
    for r in regions:
        entries = m.get(r) or []
        miss = [e for e in entries
                if not (p := scenery.photo_path(r, e)).exists() or not scenery.verify(p, e)]
        print(f"{scenery.REGIONS[r]}：{len(entries) - len(miss)}／{len(entries)} 張正確"
              + (f"，缺 {len(miss)} 張" if miss else ""))
        bad += len(miss)
    return 1 if bad else 0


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
    if args.check:
        return check_only(regions, m)

    # ★六組排成一個佇列，每好一張就回報一次進度★ 原本整組（約 65 張）抓完才印一行，
    #   使用者在設定頁看了 5 分多鐘都沒動靜，以為當掉了（2026-12-23）
    jobs = [(r, e) for r in regions for e in m.get(r) or []]
    res: dict[str, list[tuple[str, str]]] = {r: [] for r in regions}
    left = {r: len(m.get(r) or []) for r in regions}
    t0, got, new = time.monotonic(), 0, 0
    fetch_progress.report(0, len(jobs), "張", mb=0, force=True)
    with ThreadPoolExecutor(args.j) as ex:
        futs = {ex.submit(fetch, r, e): (r, e) for r, e in jobs}
        for done, fu in enumerate(as_completed(futs), 1):
            r, e = futs[fu]
            x = fu.result()
            res[r].append((e["file"], x))
            if x == "downloaded":
                new += 1
                got += scenery.photo_path(r, e).stat().st_size
            # 剩餘時間只用「真的下載的」來估（已經有的瞬間就過），前 10 張還不準，不講
            eta = (time.monotonic() - t0) / new * (len(jobs) - done) if new >= 10 else None
            fetch_progress.report(done, len(jobs), "張", mb=got / 1e6, eta_s=eta)
            left[r] -= 1
            if not left[r]:                      # 這一組好了就印一行結果
                xs = [v for _, v in res[r]]
                n = {k: xs.count(k) for k in ("downloaded", "ok", "changed")}
                bad = [(f, v) for f, v in res[r] if v.startswith("failed")]
                print(f"{scenery.REGIONS[r]}：新下載 {n['downloaded']} 張、本來就有 {n['ok']} 張"
                      + (f"、略過 {n['changed']} 張（維基共享資源上已經換掉或刪除，不影響使用）" if n["changed"] else "")
                      + (f"、失敗 {len(bad)} 張" if bad else ""), flush=True)
                for f, v in bad:
                    print(f"   ✗ {f}：{v.removeprefix('failed: ')}", flush=True)
    failed = sum(v.startswith("failed") for xs in res.values() for _, v in xs)
    if failed:
        print(f"[X] 有 {failed} 張因為網路問題沒抓到，再按一次會只補這幾張。", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
