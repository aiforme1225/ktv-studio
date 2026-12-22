"""模型版本的記錄、鎖定與更新檢查（規格書 §6.1）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼需要這個 ★★（2026-09-15 使用者提問「模型的更新機制為何？」）        ║
║                                                                              ║
║ 查下去發現：**程式碼相依鎖得死死的（uv.lock），模型權重卻完全沒鎖**。        ║
║ 所有 HF 下載都沒有帶 `revision`，抓的是 repo 預設分支的當下狀態；而規格書    ║
║ 裡記了大量綁定版本的實測數據（SDR 12.6、顯存 3805 MB、耗時 66–71 秒…）。     ║
║                                                                              ║
║ 最會踩到的是 **Phase 5 的雙機驗證**：整包複製到另一台 `uv sync` 之後，        ║
║ 程式碼必然一致，但模型是各自從 HF 抓的 —— 兩台拿到不同版本時，輸出差異       ║
║ 會非常難歸因。                                                               ║
╚══════════════════════════════════════════════════════════════════════════════╝

★「目前裝的是哪一版」不需要自己記★
  HuggingFace 快取本身就知道（`scan_cache_dir()` 的 `commit_hash`），分離模型
  則可以直接算檔案雜湊。自己另外維護一份只會跟實際狀態脫節 —— 這個專案已經
  在「模型清單」上吃過一次虧（見 `model_fetch.fetch()` 的說明）。

★這個檔案只記「使用者決定鎖在哪一版」★
  那是唯一無法從現場推導出來的資訊。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from app.core import config
from app.core.fsutil import atomic_write_text

LOCK_FILENAME = "models.lock.json"       # 鎖定設定：★要入庫★（兩台電腦靠它對齊）
CACHE_FILENAME = "models.cache.json"     # 雜湊快取：不入庫（含本機 mtime）
SEPARATION_DIR_NAME = "人聲分離"


def lock_path() -> Path:
    return config.path_of("models_dir") / LOCK_FILENAME


def cache_path() -> Path:
    """雜湊快取的位置。

    ★與鎖定設定分開存★ 兩者性質完全不同：`pinned` 是使用者的決定，**要入庫**
      —— 兩台電腦就是靠它對齊版本（Phase 5 雙機驗證）；而 digests 是拿
      「檔案大小＋mtime」當鍵的本機快取，入庫只會讓兩台互相覆寫、製造
      無謂的 git 衝突。混在同一個檔案裡就沒辦法分開處理。
    """
    return config.path_of("models_dir") / CACHE_FILENAME


def load_cache() -> dict[str, Any]:
    p = cache_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def save_cache(data: dict[str, Any]) -> None:
    p = cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=2))   # 換名撞上佔用會重試（fsutil）


def load_lock() -> dict[str, Any]:
    """讀鎖定檔。壞掉或不存在都回空的 —— 鎖定資訊遺失頂多是不鎖，不該讓功能中斷。"""
    p = lock_path()
    if not p.exists():
        return {"version": 1, "pinned": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"version": 1, "pinned": {}}
    if not isinstance(data, dict):
        return {"version": 1, "pinned": {}}
    data.setdefault("version", 1)
    if not isinstance(data.get("pinned"), dict):
        data["pinned"] = {}
    return data


def save_lock(data: dict[str, Any]) -> None:
    """★先寫暫存再取代★ 寫到一半斷電留下半份 JSON，下次就整份讀不進來。"""
    p = lock_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=2))   # 換名撞上佔用會重試（fsutil）


def pinned_revision(model_id: str) -> str | None:
    """這個模型有沒有被鎖在某一版？"""
    v = load_lock()["pinned"].get(model_id)
    return str(v) if v else None


def set_pin(model_id: str, revision: str | None) -> dict[str, Any]:
    """鎖定／解除鎖定。`revision` 給 None 就是解除。"""
    data = load_lock()
    if revision:
        data["pinned"][model_id] = str(revision)
    else:
        data["pinned"].pop(model_id, None)
    save_lock(data)
    return data


# ── 載入時要用哪一版 ─────────────────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 為什麼「鎖定」也必須管到載入端 ★★（2026-09-27）                       ║
# ║                                                                          ║
# ║ 原本 `pinned` 只有 `models_mgr` 的下載任務會讀 —— 也就是設定頁那顆        ║
# ║ 「下載」按鈕。但真正跑模型的地方（`ctc_aligner` 與三個 ASR）呼叫的是      ║
# ║ `from_pretrained(repo)`，**沒帶 revision**。transformers 會去解析         ║
# ║ `main` 分支：只要連著網、上游動了，下一次製作就會**自動下載新版並直接     ║
# ║ 使用**，鎖了也擋不住 —— 鎖定等於只是裝飾。                                ║
# ║                                                                          ║
# ║ 這不是假想：對齊模型 `MahmoudAshraf/mms-300m-1130-forced-aligner` 在      ║
# ║ 2026-04-15 有一筆 commit「Remove word delimiter」，動到的是**斷詞行為**   ║
# ║ 而不是 README。這種變更不會報錯，只會讓對齊結果悄悄變得不一樣。           ║
# ║                                                                          ║
# ║ ★不採用「指到本機 snapshot 目錄」那個做法★ 那條路要嘛得自己重寫一份      ║
# ║   transformers 的檔案挑選邏輯，要嘛就得整包 `snapshot_download`；而對齊   ║
# ║   那個 repo 同時放著 `model.safetensors` 與 `pytorch_model.bin`           ║
# ║   （各 1.26 GB，實測合計 2.5 GB），整包抓會白白多佔 1.26 GB。             ║
# ║   `revision=` 是 `from_pretrained` 的原生參數，只抓真正需要的檔案。       ║
# ╚══════════════════════════════════════════════════════════════════════════╝
def revision_kwargs(model_id: str) -> dict[str, str]:
    """載入模型時要不要指定版本。鎖了回 `{"revision": ...}`，沒鎖回 `{}`。

    ★刻意回傳 dict 而不是字串★ 呼叫端一律寫成 `from_pretrained(repo, **kw)`：
      沒鎖的時候展開出來什麼都沒有，行為與改動前**完全相同** —— 不必在
      每一個呼叫點各寫一次 if，也就不會有哪個呼叫點漏掉。
    """
    rev = pinned_revision(model_id)
    return {"revision": rev} if rev else {}


def revision_kwargs_for_repo(repo: str) -> dict[str, str]:
    """同上，但用 repo 反查 —— 載入端手上通常只有 repo。

    ★為什麼載入端不知道自己的 model_id★ `whisper_asr.py` 同時服務內建的
      Whisper large-v3-turbo、Breeze-ASR-26，以及使用者從設定頁新增的
      Whisper 架構模型，它收到的參數就是 repo。反查登錄表（`load()` 已經
      把使用者新增的合併進去）才涵蓋得完。

    查不到就當成沒鎖 —— 與 `load_lock()` 同一個原則：鎖定資訊缺漏頂多是
    不鎖，絕不能讓製作中斷。
    """
    try:
        from app.core import model_registry  # noqa: PLC0415 — 避免模組層級循環

        for models in (model_registry.load().get("categories") or {}).values():
            for m in models or []:
                if m.get("repo") == repo and m.get("id"):
                    return revision_kwargs(str(m["id"]))
    except Exception:  # noqa: BLE001 — 見上面的說明
        pass
    return {}


# ── 目前裝的是哪一版 ──────────────────────────────────────────────────────
def installed_hf_revision(repo: str) -> str | None:
    """HF 快取裡這個 repo 目前的 commit。沒裝回 None。

    ★同一個 repo 可能留著多個 revision★ 舊版沒被清掉時快取裡會有好幾份。
      取「最後被用到」的那一個 —— 那才是實際會被載入的。
    """
    try:
        from huggingface_hub import scan_cache_dir  # noqa: PLC0415

        for r in scan_cache_dir().repos:
            if r.repo_id != repo:
                continue
            revs = sorted(r.revisions, key=lambda x: x.last_modified or 0, reverse=True)
            if revs:
                return str(revs[0].commit_hash)
    except Exception:  # noqa: BLE001 — 快取不存在或權限問題，當成沒裝
        pass
    return None


def separation_digest(filename: str) -> str | None:
    """分離模型的「版本」＝權重檔的 sha256（取前 12 碼當識別）。

    ★這類模型沒有 commit 可言★ audio-separator 從各自的來源下載，
      唯一穩定的身分就是檔案內容本身。

    ★算完要快取★ 這些權重 80–871 MB，算一次要好幾秒，而設定頁每開一次
      就會問一輪三款。用「大小＋mtime」當快取鍵存進鎖定檔：檔案沒被動過
      就直接用上次的結果，被換掉了自然就重算。
    """
    p = config.path_of("models_dir") / SEPARATION_DIR_NAME / filename
    if not p.exists() or not p.is_file():
        return None

    st = p.stat()
    key = f"{st.st_size}:{int(st.st_mtime)}"
    cache = load_cache()
    hit = cache.get(filename)
    if isinstance(hit, dict) and hit.get("key") == key and hit.get("digest"):
        return str(hit["digest"])

    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()[:12]

    cache[filename] = {"key": key, "digest": digest}
    save_cache(cache)
    return digest


# ── 遠端有沒有新版 ────────────────────────────────────────────────────────
def remote_hf_revision(repo: str, *, timeout_s: float = 10.0) -> str | None:
    """問 HuggingFace 這個 repo 現在的最新 commit。問不到回 None。

    ★問不到不是錯誤★ 離線、私有 repo、對方限流都會走到這裡。這個工具的
      核心賣點是離線可用，「檢查更新」失敗絕不能影響任何既有功能。
    """
    try:
        from huggingface_hub import HfApi  # noqa: PLC0415

        info = HfApi().model_info(repo, timeout=timeout_s)
        return str(info.sha) if info and info.sha else None
    except Exception:  # noqa: BLE001 — 見上面的說明
        return None


def short(rev: str | None, n: int = 12) -> str:
    """commit 太長，畫面上只放前幾碼。"""
    return (rev or "")[:n]
