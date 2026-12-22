"""下載 Web UI 需要的前端第三方檔到 `web/vendor/`。

★這些檔案不入 git★（`.gitignore` 已擋 `web/vendor/`）—— 理由與字型相同：
二進位檔進了 git 歷史就永遠拿不掉，而它們隨時可從 CDN 重新取得。
版本鎖定靠本檔的 `JASSUB_VERSION` ＋ 產出的 `web/vendor/vendor.lock.json`
（記錄實際下載到的大小與 sha256），與 `字型/字型清單.yaml` 同一套思路。

用法：
    uv run python scripts/fetch_vendor.py
    uv run python scripts/fetch_vendor.py --force    重新下載已存在的檔案

──────────────────────────────────────────────────────────────────────────
★為什麼是 JASSUB★（規格書 §7.2）
  它是 libass 的 WebAssembly 版 —— 與後端 ffmpeg 燒字幕用的**同一個渲染
  引擎**。預覽與成品共用同一份 `.ass` 與同一批字型，「預覽即所見」才成立。
  換成任何 HTML/CSS 版的字幕渲染都會與成品有落差。

wavesurfer.js **刻意不在此清單中**：字幕時間軸頁的波形資料來自 `waveform.json`
（已正規化的峰值陣列），而逐字色塊本來就得自繪 Canvas 才能做拖曳與
選取。規格書 §7.3 也寫「或自繪 Canvas」。等 Step 2 真的需要再加。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "web" / "vendor"

# ★版本必須釘死★ JASSUB 的 worker.js 與 worker.wasm 是配對的，
#   混到不同版本會在執行期出現看不懂的 WASM 載入錯誤。
#
#   ★★ 必須用 v1 系列，不可用 v2 ★★（2026-09-04 實測踩到）
#   v2（2.5.x）是**設計給 bundler 用的**：它的 `jassub.js` 直接 import 五個
#   裸模組（`rvfc-polyfill`、`abslink`、`abslink/w3c`、`lfa-ponyfill`、
#   `throughput`）。瀏覽器沒有 bundler 解析不了裸模組，載入時直接拋
#     Failed to resolve module specifier "rvfc-polyfill"
#   而且是**整支模組腳本停擺**——頁面看起來只是「什麼都沒發生」。
#   要用 v2 就得連同傳遞相依一起 vendored 再寫 import map，脆弱且與本專案
#   「雙擊即用、不需 node build」的定位衝突。
#
#   v1.8.8 的 dist/ 是扁平的幾個檔，且提供 `jassub.umd.js`（UMD）與已打包的
#   `jassub.es.js`，兩者都沒有裸匯入，可直接在瀏覽器載入。
JASSUB_VERSION = "1.8.8"
JASSUB_PKG = f"https://data.jsdelivr.com/v1/packages/npm/jassub@{JASSUB_VERSION}"
JASSUB_CDN = f"https://cdn.jsdelivr.net/npm/jassub@{JASSUB_VERSION}"

# 不需要的：sourcemap（只在除錯用）與 TypeScript 型別宣告
SKIP_SUFFIXES = (".map", ".d.ts")

UA = "ktv-studio/1.0 (+https://github.com/aiforme1225/ktv-studio)"

OFFLINE_HINT = ("    這一步需要網路。離線環境可從另一台電腦抓好之後，"
                "整個複製 web/vendor/ 過來。")


def _dist_files() -> list[str]:
    """向 jsDelivr 的 API 問這個版本的 dist/ 有哪些檔案。

    ★不寫死清單★ 版本已釘死所以結果是確定的；改用 API 列舉是為了
      「不會漏檔」—— 見上方 v2 目錄結構的說明。
    """
    req = urllib.request.Request(JASSUB_PKG, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 — 固定網址
            meta = json.loads(r.read())
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"\n[X] 無法取得 jassub@{JASSUB_VERSION} 的檔案清單：{exc}\n{OFFLINE_HINT}"
        ) from exc

    out: list[str] = []

    def walk(node: dict, prefix: str = "") -> None:
        for f in node.get("files", []):
            path = f"{prefix}/{f['name']}"
            if f.get("type") == "directory":
                walk(f, path)
            elif path.startswith("/dist/") and not path.endswith(SKIP_SUFFIXES):
                out.append(path)

    walk(meta)
    if not out:
        raise SystemExit(f"[X] jassub@{JASSUB_VERSION} 的 dist/ 是空的，版本號可能不對")
    return sorted(out)


def fetch(url: str, dst: Path, force: bool) -> dict[str, object]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and not force:
        data = dst.read_bytes()
        print(f"  - 已存在  {dst.relative_to(VENDOR)}（{len(data) / 1024:.0f} KB）")
    else:
        print(f"  下載 {dst.relative_to(VENDOR)}")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 — 固定的 CDN 網址
                data = r.read()
        except urllib.error.URLError as exc:
            raise SystemExit(f"\n[X] 下載失敗：{url}\n    {exc}\n{OFFLINE_HINT}") from exc
        dst.write_bytes(data)
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows cp950（Phase 1 鐵則）
    ap = argparse.ArgumentParser(description="下載 Web UI 的前端第三方檔")
    ap.add_argument("--force", action="store_true", help="重新下載已存在的檔案")
    a = ap.parse_args(argv)

    print(f"JASSUB {JASSUB_VERSION} -> {VENDOR / 'jassub'}")
    paths = _dist_files()
    lock: dict[str, object] = {"jassub_version": JASSUB_VERSION, "files": {}}
    files: dict[str, dict[str, object]] = lock["files"]  # type: ignore[assignment]
    for path in paths:
        rel = "jassub/" + path[len("/dist/"):]
        files[rel] = fetch(JASSUB_CDN + path, VENDOR / rel, a.force)

    (VENDOR / "vendor.lock.json").write_text(
        json.dumps(lock, ensure_ascii=False, indent=2), encoding="utf-8")
    total = sum(int(f["bytes"]) for f in files.values())
    print(f"\n完成，共 {len(paths)} 個檔案／{total / 1024 / 1024:.1f} MB")
    print(f"版本鎖定已寫入 {(VENDOR / 'vendor.lock.json').relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
