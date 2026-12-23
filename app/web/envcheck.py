"""環境檢查：第一次使用前，這台電腦缺什麼（2026-10-17，impeccable onboard 方案 B）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要有這個 ★★                                                      ║
║                                                                          ║
║ 從 GitHub 下載的一般使用者，第一次打開時缺東西（字幕預覽元件、字型、    ║
║ ffmpeg…）**畫面上什麼都不會講**，要等到某一步才壞：預覽看不到字、壓制  ║
║ 失敗、字型選單變少。這裡把「做一首 KTV 需要的東西」逐項查一次，講清楚    ║
║ 哪些已經好了、哪些擋住製作、哪些可以之後再說，以及怎麼補。               ║
║                                                                          ║
║ 呈現（使用者 10-17 選方案 B）：                                           ║
║   · 設定頁最上面的「環境檢查」卡片列出全部                                ║
║   · 製作頁只有「擋住製作」（level＝bad）的項目才出一行提示，連到設定頁    ║
╚══════════════════════════════════════════════════════════════════════════╝

★只讀、不連網、不下載任何東西★ 補的方法只寫在 fix 裡給人看。
★同步函式★ 要跑 ffmpeg／nvidia-smi 子行程，端點用 def（FastAPI 丟到執行緒池），
  不會卡住 WebSocket 進度推送。

每一項：{id, level, title, detail, fix, link, action}（action：設定頁這一項旁的按鈕，見 installer.py）
  level：ok（好了）／bad（擋住製作，一定要先補）／warn（可以做，但少了某些東西）／
         info（用得到才需要，例如貼 YouTube 連結才要 yt-dlp）
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

from app.core import config, model_registry
from app.web import models_mgr

ROOT = config.ROOT
# 與 launch.py 的 VENDOR_MARK 同一個檔：它在就代表前端第三方檔抓過了
VENDOR_MARK = ROOT / "web" / "vendor" / "jassub" / "jassub.es.js"
FONT_LIST = ROOT / "字型" / "字型清單.yaml"


def _run(cmd: list[str]) -> str | None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=8)
        return r.stdout if r.returncode == 0 else None
    except Exception:  # noqa: BLE001 — 找不到程式、逾時都當「沒有」
        return None


def _item(id_: str, level: str, title: str, detail: str = "", fix: str = "",
          link: str = "", action: str = "") -> dict[str, Any]:
    """link：設定頁上能處理這一項的區塊（#secModels 之類）。
    action：設定頁這一項旁邊的按鈕（app/web/installer.py 的 ACTIONS），這台電腦按不了就不給
    （例如沒有 winget 時，ffmpeg 只給文字說明）。"""
    from app.web import installer  # noqa: PLC0415

    act = None
    if action and installer.available(action):
        # 按鈕字與說明看這台電腦實際會怎麼做（沒有 winget 時換成直接下載）；required＝「全部補齊」預設勾
        a = installer.ACTIONS[action]
        act = {"id": action, "label": installer.label(action), "note": installer.note(action),
               "required": bool(a.get("required")), "mb": a.get("mb", 0), "desc": a.get("desc", "")}
    return {"id": id_, "level": level, "title": title, "detail": detail, "fix": fix, "link": link,
            "action": act}


def check_ffmpeg() -> dict[str, Any]:
    exe = shutil.which("ffmpeg")
    if not exe:
        return _item("ffmpeg", "bad", "找不到影片處理工具 ffmpeg",
                     "沒有它不能做任何影片（讀取來源、調音量、壓製都要用）。",
                     "按右邊的按鈕安裝：有 winget 的電腦用 winget 裝；沒有的話直接下載到專案的 tools 資料夾"
                     "（2026-10-19 起），裝好就能用，不用重開。", action="ffmpeg")
    filters = _run([exe, "-hide_banner", "-filters"]) or ""
    # ★要有 libass★ 燒字幕用的 subtitles／ass 濾鏡。精簡版 ffmpeg 沒有它，
    #   做極速雙音軌沒事，完整 KTV 會在壓製時才失敗。
    if " ass " not in filters and " subtitles " not in filters:
        return _item("ffmpeg", "warn", "ffmpeg 不能燒字幕（缺 libass）",
                     "極速雙音軌照樣能做；完整 KTV 壓製時會失敗。",
                     "換成含 libass 的版本（按右邊的按鈕安裝 Gyan 的版本，它有 libass）。"
                     "裝好後若還是舊的那一份，表示它在 PATH 比較前面，要把舊的移除。", action="ffmpeg")
    return _item("ffmpeg", "ok", "影片處理工具 ffmpeg")


def torch_build() -> str:
    """裝的是哪一版 PyTorch："cuda"／"cpu"／""（沒裝）。

    ★看版本字串、不 import torch★ import 要好幾秒還會初始化 CUDA；`2.6.0+cu124`／`2.6.0+cpu`
    的後綴就說明了是哪一版（pyproject 的 cuda／cpu 兩組，ktv-studio.bat 依有沒有 nvidia-smi 選）。
    """
    from importlib import metadata  # noqa: PLC0415

    try:
        v = metadata.version("torch")
    except metadata.PackageNotFoundError:
        return ""
    return "cuda" if "+cu" in v else "cpu"


def check_vcredist() -> dict[str, Any]:
    """微軟的 Visual C++ 執行元件。★PyTorch 與逐字對齊的 DLL 都要它★ 多數電腦裝過別的軟體就有，
    全新的 Windows 沒有 —— 缺了要等到分離人聲那一步才失敗，訊息也看不懂（2026-12-21）。"""
    import os  # noqa: PLC0415

    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    if all((sys32 / d).exists() for d in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")):
        return _item("vcredist", "ok", "Visual C++ 執行元件")
    return _item("vcredist", "bad", "沒有 Visual C++ 執行元件",
                 "AI（分離人聲、逐字對齊）需要這個微軟的免費元件，沒有它會在製作途中失敗。",
                 "按右邊的按鈕安裝；沒有按鈕的話，到 https://aka.ms/vs/17/release/vc_redist.x64.exe 下載安裝。",
                 action="vcredist")


def check_gpu() -> dict[str, Any]:
    out = _run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    if not out or not out.strip():
        return _item("gpu", "warn", "沒有偵測到 NVIDIA 顯示卡",
                     "還是能做，但 AI 和壓製成品都改用 CPU，一首歌可能要好幾倍的時間；"
                     "超過 1080p 的成品會是 H.264，部分電視可能播不了。"
                     "（所以只裝了約 200 MB 的 CPU 版 PyTorch，沒有下載 2.5 GB 的顯示卡版）",
                     "有 NVIDIA 顯示卡的話，先更新顯示卡驅動程式，再重新執行 ktv-studio.bat。")
    name, _, mem = out.strip().splitlines()[0].partition(",")
    gb = f"（{round(int(mem.strip()) / 1024)} GB）" if mem.strip().isdigit() else ""
    # ★有 N 卡、裝的卻是 CPU 版★：第一次啟動時還沒裝驅動、或手動指定過 KTV_TORCH=cpu。
    #   能做但慢好幾倍，而且使用者不會知道為什麼 —— 講清楚怎麼換（ktv-studio.bat 會自己選 CUDA 版）
    if torch_build() == "cpu":
        return _item("gpu", "warn", f"顯示卡：{name.strip()}{gb}，但裝的是 CPU 版 PyTorch",
                     "現在用 CPU 跑 AI，會慢好幾倍。",
                     "關掉這個視窗後重新執行 ktv-studio.bat，會自動換成顯示卡版（約 2.5 GB）。")
    return _item("gpu", "ok", f"顯示卡：{name.strip()}{gb}", "會用顯示卡加速。")


def check_vendor() -> dict[str, Any]:
    if VENDOR_MARK.exists():
        return _item("vendor", "ok", "字幕預覽元件")
    return _item("vendor", "bad", "字幕預覽元件還沒下載",
                 "沒有它，預覽畫面上看不到歌詞，也不能在網頁上調字幕。",
                 "按右邊的「下載」，好了重新整理頁面。ktv-studio.bat 平常會自動下載，失敗通常是網路問題。",
                 action="vendor")


def check_fonts() -> dict[str, Any]:
    try:
        listed = [f["file"] for f in (yaml.safe_load(FONT_LIST.read_text(encoding="utf-8")) or {}).get("fonts", [])]
    except Exception:  # noqa: BLE001
        listed = []
    have = [f for f in listed if (FONT_LIST.parent / f).exists()]
    if listed and len(have) == len(listed):
        return _item("fonts", "ok", f"字幕字型（{len(have)} 款）")
    return _item("fonts", "warn", f"字幕字型只有 {len(have)} / {len(listed)} 款",
                 "還是能做；字幕樣式能選的字型會變少，選到沒下載的字型會改用內建字型。",
                 "", action="fonts")


MODEL_ROLES = (("separation", "separator", "人聲分離"), ("alignment", "aligner", "逐字對齊"),
               ("asr", "asr", "AI 聽寫"))


def profile_models(profile: str = "balanced", roles: tuple[str, ...] = ("separation", "alignment")
                   ) -> list[dict[str, Any]]:
    """這個檔位要用的模型與裝了沒：[{kind, label, model, installed}]。

    ★環境檢查與 scripts/fetch_models.py（「全部補齊」）共用這一份★ —— 判斷「要哪些、缺哪些」
    只有一個來源，檢查說缺什麼，按下去就補什麼。不能下載的（沒有檔名也沒有 repo，例如選配的 mfa）略過。
    """
    prof = (config.load().get("profiles") or {}).get(profile) or {}
    out = []
    for kind, key, label in MODEL_ROLES:
        if kind not in roles:
            continue
        want = prof.get(key)
        m = next((x for x in model_registry.load()["categories"].get(kind) or []
                  if want in (x.get("filename"), x.get("id"))), None)
        if not m:
            continue
        if models_mgr.is_file_model(kind, m):
            ok = bool(models_mgr.separation_files(m["filename"]))
        elif m.get("repo"):
            ok = models_mgr.hf_repo_info(m["repo"])[0]
        else:
            continue
        out.append({"kind": kind, "label": label, "model": m, "installed": ok})
    return out


def check_models() -> dict[str, Any]:
    """預設檔位（平衡）會用到的人聲分離與逐字對齊模型。★沒裝不擋★ 第一次製作時會自動下載。"""
    missing = [x["label"] for x in profile_models() if not x["installed"]]
    if not missing:
        return _item("models", "ok", "AI 模型（人聲分離、逐字對齊）")
    return _item("models", "warn", f"AI 模型還沒下載（{'、'.join(missing)}）",
                 "第一次按「開始製作」時會自動下載，需要網路，會多等幾分鐘。",
                 "想先下載好：按旁邊的「下載」，或在下面的「AI 模型」區按 ⬇。", link="#secModels",
                 action="models")


def check_ytdlp() -> dict[str, Any]:
    if shutil.which("yt-dlp"):
        return _item("ytdlp", "ok", "線上影片下載工具 yt-dlp")
    return _item("ytdlp", "info", "沒有線上影片下載工具 yt-dlp",
                 "只有貼 YouTube 等網址時才需要；用自己電腦裡的音樂檔、影片檔不受影響。",
                 "", action="ytdlp")


def check_scenery() -> dict[str, Any]:
    """背景「世界風景」五組＋「台灣風景」輪播的照片（選配，約 1.1 GB；照片不入 git，§4.3.2.3）。"""
    from app.core import scenery  # noqa: PLC0415

    try:
        have = sum(len(scenery.available(r)) for r in scenery.REGIONS)
        total = sum(len(lst) for lst in scenery.manifest().values())
    except Exception:  # noqa: BLE001
        have = total = 0
    # ★下載到一半（關掉程式、斷線）要給按鈕補齊★ 原本有一張就算好了，剩下的沒地方按。
    #   少個幾張不算：Commons 上被換掉或刪除的照片補不回來，一直提醒沒有用
    if 0 < have < total * 0.9:
        return _item("scenery", "info", f"世界風景照只下載了一部分（{have}／{total} 張）",
                     "再按一次會接著下載剩下的；不補也能用已經有的這些。", "", action="scenery")
    if have:
        return _item("scenery", "ok", f"世界風景照與台灣風景（{have} 張）")
    return _item("scenery", "info", "世界風景照還沒下載（選配）",
                 "只有背景選「世界風景」才用得到；不下載也能做，背景會用其他款式。", "", action="scenery")


CHECKS = (check_ffmpeg, check_vcredist, check_vendor, check_gpu, check_models, check_fonts, check_ytdlp, check_scenery)


def run_all() -> dict[str, Any]:
    items = []
    for fn in CHECKS:
        try:
            items.append(fn())
        except Exception as e:  # noqa: BLE001 — 某一項查不了不能讓整份檢查失敗
            items.append(_item(fn.__name__.removeprefix("check_"), "warn", "這一項檢查不了", str(e)[:200]))
    count = {lv: sum(1 for i in items if i["level"] == lv) for lv in ("ok", "bad", "warn", "info")}
    return {"items": items, "count": count, "blocking": count["bad"] > 0, "batch": batch_list(items)}


def batch_list(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """「全部補齊」要列的：這台電腦缺、而且按得了的項目（2026-10-19）。

    設定頁的勾選清單與 scripts/setup_env.py 都用這一份。必要的排前面（預設勾）、選配的在後（預設不勾）。
    ★AI 聽寫模型沒有自己的檢查項目★（多數歌查得到歌詞，用不到它，不該在檢查清單上亮警告），
    所以只在這裡補一列：沒裝就給使用者選。
    """
    from app.web import installer  # noqa: PLC0415

    out = []
    for it in items:
        a = it.get("action")
        if it["level"] != "ok" and a:
            out.append({**a, "title": installer.ACTIONS[a["id"]].get("title") or it["title"]})
    try:
        need_asr = any(not x["installed"] for x in profile_models("balanced", ("asr",)))
    except Exception:  # noqa: BLE001 — 查不了就不列，不影響其他項目
        need_asr = False
    if need_asr and installer.available("models_asr"):
        a = installer.ACTIONS["models_asr"]
        out.append({"id": "models_asr", "label": installer.label("models_asr"), "note": installer.note("models_asr"),
                    "required": False, "title": a["title"], "mb": a["mb"], "desc": a["desc"]})
    return sorted(out, key=lambda b: not b["required"])
