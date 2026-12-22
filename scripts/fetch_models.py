# -*- coding: utf-8 -*-
"""先把某個檔位要用的 AI 模型下載好（2026-10-19，設定頁「全部補齊」用）。

不下載也能做 —— 第一次按「開始製作」時會自動下載；這支是讓使用者「一次補齊、之後離線用」。
★要下載哪些、裝了沒，和環境檢查用同一份判斷★（`envcheck.profile_models`），檢查說缺什麼就補什麼。
下載方式與設定頁「AI 模型」區的 ⬇ 相同：
  · 人聲分離（檔案型）→ 子行程 `python -m app.core.model_fetch <檔名>`（audio-separator 會拉 torch，隔離）
  · 其他（HuggingFace）→ snapshot_download，有鎖定版本就抓那一版（model_lock），略過用不到的格式

用法：
  uv run python scripts/fetch_models.py                    # 平衡檔位：人聲分離＋逐字對齊
  uv run python scripts/fetch_models.py --asr              # 再加 AI 聽寫（Whisper，約 1.6 GB）
  uv run python scripts/fetch_models.py --profile speed
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core import model_lock  # noqa: E402
from app.web import envcheck, models_mgr  # noqa: E402


def fetch(item: dict) -> bool:
    m, kind = item["model"], item["kind"]
    name = m.get("display_name") or m.get("id")
    print(f"→ 下載 {item['label']}：{name}", flush=True)
    if models_mgr.is_file_model(kind, m):
        r = subprocess.run([sys.executable, "-m", "app.core.model_fetch", m["filename"]], cwd=ROOT)
        return r.returncode == 0
    from huggingface_hub import snapshot_download  # noqa: PLC0415

    kw: dict = {}
    if rev := model_lock.pinned_revision(m["id"]):
        kw["revision"] = rev
    if m.get("download_ignore"):
        kw["ignore_patterns"] = list(m["download_ignore"])
    try:
        snapshot_download(m["repo"], **kw)
        return True
    except Exception as exc:  # noqa: BLE001 — 一個失敗不擋其他的，最後統一回報
        print(f"   ✗ {type(exc).__name__}: {exc}", flush=True)
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="先下載某個檔位要用的 AI 模型")
    ap.add_argument("--profile", default="balanced", choices=("speed", "balanced", "flagship"))
    ap.add_argument("--asr", action="store_true", help="也下載 AI 聽寫模型（歌詞查不到時才用得到）")
    args = ap.parse_args()

    roles = ("separation", "alignment", "asr") if args.asr else ("separation", "alignment")
    items = envcheck.profile_models(args.profile, roles)
    todo = [x for x in items if not x["installed"]]
    for x in items:
        if x["installed"]:
            print(f"✓ {x['label']}已經有了：{x['model'].get('display_name') or x['model'].get('id')}")
    bad = [x["label"] for x in todo if not fetch(x)]
    if bad:
        print(f"[X] 沒下載成功：{'、'.join(bad)}（檢查網路後再按一次；或第一次製作時會自動再試）")
        return 1
    print("AI 模型都準備好了。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
