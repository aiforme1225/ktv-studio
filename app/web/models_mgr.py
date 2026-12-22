"""模型下載／刪除管理（規格書 §7.4「模型管理」）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 模型存在兩個完全不同的地方，不能用同一套路徑邏輯 ★★                       ║
║                                                                              ║
║ ┌─ 人聲分離 ────────────────────────────────────────────────────────────┐   ║
║ │ 落在 `AI模型/人聲分離/`，由 audio-separator 下載。                     │   ║
║ │ 一款模型不只一個檔：`.ckpt` ＋ 同名 `.yaml`；HTDemucs 更是             │   ║
║ │ `htdemucs.yaml` 裡寫著 `models: ['955717e8']`，真正的權重是            │   ║
║ │ `955717e8-8726e21a.th` —— 刪除時要一起處理，否則留下 84 MB 的孤兒。    │   ║
║ └───────────────────────────────────────────────────────────────────────┘   ║
║ ┌─ 語音辨識／歌詞對齊 ──────────────────────────────────────────────────┐   ║
║ │ **刻意不放在 `AI模型/`**，走 HuggingFace 預設快取。                    │   ║
║ │ 原因見 models_registry.yaml：`AI模型/` 是中文路徑，而 PyTorch 的 C++   │   ║
║ │ 層在 Windows 用窄字元 fopen，中文路徑會拋 Illegal byte sequence        │   ║
║ │ （§9.1.7）。所以這幾款一律用 huggingface_hub 的快取 API 管理。         │   ║
║ └───────────────────────────────────────────────────────────────────────┘   ║
║                                                                              ║
║ Silero VAD 兩邊都不是 —— 它**內建在 `silero-vad` pip 套件裡**                 ║
║ （`silero_vad/data/silero_vad.jit`，見 s6_align.py 的 `_locate_silero_jit`）， ║
║ 沒有東西可以下載或刪除，只回報狀態。                                          ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core import config

SEPARATION_DIR_NAME = "人聲分離"
# 檔案型、由 audio-separator 下載到 SEPARATION_DIR_NAME 的模型類別。
#   聲部判斷（§6.4.15）的男女聲分離模型也是這種，下載／刪除／統計都同一套
FILE_KINDS = ("separation", "voice_parts", "backing")


def is_file_model(kind: str, m: dict) -> bool:
    """這款模型是不是「audio-separator 的檔案」（否則是 HuggingFace 快取）。

    ★不能只看分類★ 聲部判斷（voice_parts）裡兩個男女聲分離模型是檔案，聲紋模型
      （WavLM）卻是 HuggingFace 的 repo —— 只看分類會把聲紋模型當成檔案去找，
      設定頁永遠顯示「未下載」、下載鈕也會叫錯工具。
    """
    return kind in FILE_KINDS and bool(m.get("filename"))


# ── 下載任務 ──────────────────────────────────────────────────────────────
@dataclass
class DownloadTask:
    """一次下載的狀態。★大小未知時 total 留 0★

    前端看到 total=0 就只顯示「已下載 N MB」而不畫百分比進度條 ——
    硬湊一個假的百分比比沒有進度條更糟。
    """
    model_id: str
    status: str = "downloading"          # downloading | done | failed
    total: int = 0                       # 位元組；0 代表未知
    done_bytes: int = 0
    error: str | None = None
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "status": self.status,
            "total": self.total,
            "done_bytes": self.done_bytes,
            "error": self.error,
            "elapsed_s": round((self.finished_at or time.time()) - self.started_at, 1),
        }


def _dir_bytes(root: Path) -> int:
    if not root.exists():
        return 0
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())


class ModelManager:
    """下載任務的登記簿。行程共用一個實例。"""

    def __init__(self) -> None:
        self._tasks: dict[str, DownloadTask] = {}
        self._lock = threading.Lock()

    # ── 對外 ──────────────────────────────────────────────────────────
    def status(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: t.to_dict() for k, t in self._tasks.items()}

    def is_busy(self, model_id: str) -> bool:
        with self._lock:
            t = self._tasks.get(model_id)
            return t is not None and t.status == "downloading"

    def start(self, model_id: str, kind: str, ref: str,
              ignore: list[str] | None = None) -> DownloadTask:
        """開始下載。已經在下載中就直接回傳原本那筆，不重複開。

        `kind` 是 "separation"（走子行程）或其他（走 HuggingFace）。
        `ref` 對分離模型是檔名，對其他是 HF repo id。
        `ignore` 只對 HuggingFace 有效：不下載的檔案樣式（見 model_registry
        的 download_ignore —— 同一個 repo 常同時放 PyTorch／TensorFlow／Flax
        三種格式，實測 openai/whisper-small 整包 3.9 GB，用得到的只有約 1 GB）。
        """
        with self._lock:
            cur = self._tasks.get(model_id)
            if cur is not None and cur.status == "downloading":
                return cur
            task = DownloadTask(model_id=model_id)
            self._tasks[model_id] = task

        if kind in FILE_KINDS:
            target, args = self._run_separation, (task, ref)
        else:
            target, args = self._run_hf, (task, ref, ignore)
        threading.Thread(target=target, args=args, daemon=True,
                         name=f"model-dl-{model_id}").start()
        return task

    # ── 兩種下載方式 ──────────────────────────────────────────────────
    def _run_separation(self, task: DownloadTask, filename: str) -> None:
        """分離模型：丟給子行程，父行程只看目錄長多大。

        ★進度用「目錄變大了多少」估★ audio-separator 沒有可掛的進度回呼，
          而下載中的檔案是實際寫在目的地目錄裡的，所以量目錄大小就是最
          誠實的進度來源。總量未知，所以不畫百分比（見 DownloadTask）。
        """
        model_dir = config.path_of("models_dir") / SEPARATION_DIR_NAME
        before = _dir_bytes(model_dir)
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "app.core.model_fetch", filename],
                cwd=str(config.ROOT),          # 以專案根目錄跑，-m 才找得到 app 套件
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
            )
            while proc.poll() is None:
                task.done_bytes = max(0, _dir_bytes(model_dir) - before)
                time.sleep(1.0)
            _out, err = proc.communicate()
            if proc.returncode != 0:
                task.status = "failed"
                task.error = (err or "").strip()[-400:] or f"子行程結束碼 {proc.returncode}"
            else:
                task.status = "done"
            task.done_bytes = max(0, _dir_bytes(model_dir) - before)
        except Exception as exc:  # noqa: BLE001 — 執行緒絕不能死
            task.status = "failed"
            task.error = f"{type(exc).__name__}: {exc}"
        finally:
            task.finished_at = time.time()

    def _run_hf(self, task: DownloadTask, repo: str, ignore: list[str] | None = None) -> None:
        """HuggingFace 模型：在執行緒裡跑，進度同樣用「目錄長多大」量。

        ╔══════════════════════════════════════════════════════════════════╗
        ║ ★★ 不要用 snapshot_download 的 tqdm_class 掛進度 ★★（實測結論）  ║
        ║                                                                  ║
        ║ 看起來是正規做法，實際在 huggingface_hub 1.30 有兩個坑：          ║
        ║   1. 非 TTY 環境（Web 伺服器就是）進度條是 disabled 狀態，        ║
        ║      tqdm 的 __init__ 會提早 return，**連 self.unit 都沒設**，    ║
        ║      想靠 unit=="B" 過濾根本過濾不到。                            ║
        ║   2. 它同時開「Downloading bytes」與「Reconstructing」兩個位元組  ║
        ║      計數條，兩邊收到**同一批** update()，相加會變成兩倍。        ║
        ║   （另外 init 時 total=0，總量當下也還不知道。）                  ║
        ║                                                                  ║
        ║ 量目的地目錄反而穩：下載中的 blob 是實際寫在快取裡的（.incomplete ║
        ║ 也算），版本升級也不會壞。代價是不知道總量 —— 所以不畫百分比，    ║
        ║ 只顯示「已下載 N MB」。假的百分比比沒有更糟。                      ║
        ╚══════════════════════════════════════════════════════════════════╝
        """
        from huggingface_hub import constants, snapshot_download  # noqa: PLC0415

        from app.core import model_lock  # noqa: PLC0415

        # ★鎖定的話就抓那一版★ 沒鎖就照舊抓預設分支的最新狀態 ——
        #   這是刻意的：多數使用者要的是「裝最新的就好」，鎖定是給
        #   「兩台電腦必須一模一樣」那種場合用的（見 model_lock 的說明）。
        #   ★載入端也吃同一個鎖★（2026-09-27，規格書 §6.1.2）——
        #   只鎖下載擋不住 `from_pretrained` 去解析 `main`。
        revision = model_lock.pinned_revision(task.model_id)

        # 快取目錄命名規則：models--<org>--<name>
        cache_dir = Path(constants.HF_HUB_CACHE) / f"models--{repo.replace('/', '--')}"
        before = _dir_bytes(cache_dir)

        stop = threading.Event()

        def _poll() -> None:
            while not stop.wait(1.0):
                task.done_bytes = max(0, _dir_bytes(cache_dir) - before)

        watcher = threading.Thread(target=_poll, daemon=True, name="model-dl-watch")
        watcher.start()
        try:
            kw: dict[str, Any] = {"revision": revision} if revision else {}
            if ignore:
                kw["ignore_patterns"] = list(ignore)
            snapshot_download(repo, **kw)
            task.status = "done"
        except Exception as exc:  # noqa: BLE001 — 執行緒絕不能死
            task.status = "failed"
            task.error = f"{type(exc).__name__}: {exc}"
        finally:
            stop.set()
            task.done_bytes = max(0, _dir_bytes(cache_dir) - before)
            task.finished_at = time.time()


manager = ModelManager()


# ── 安裝狀態與刪除目標 ────────────────────────────────────────────────────
def separation_files(filename: str) -> list[Path]:
    """一款分離模型在磁碟上實際佔用的所有檔案。

    ★HTDemucs 要多讀一層★ `htdemucs.yaml` 的內容是 `models: ['955717e8']`，
      真正 84 MB 的權重是 `955717e8-8726e21a.th`。只刪 yaml 的話，那支 .th
      會變成永遠不會被清掉、也看不出屬於誰的孤兒檔。
    """
    root = config.path_of("models_dir") / SEPARATION_DIR_NAME
    if not root.exists():
        return []

    out: list[Path] = []
    stem = Path(filename).stem
    for f in root.iterdir():
        if f.is_file() and f.stem == stem:
            out.append(f)

    # yaml 內若列了權重雜湊前綴，把對應的 .th 一併算進來
    main_yaml = root / f"{stem}.yaml"
    if main_yaml.exists():
        try:
            import yaml  # noqa: PLC0415

            data = yaml.safe_load(main_yaml.read_text(encoding="utf-8")) or {}
            for sig in data.get("models") or []:
                for f in root.glob(f"{sig}*"):
                    if f.is_file() and f not in out:
                        out.append(f)
        except Exception:  # noqa: BLE001 — 讀不懂就只刪同名檔，不要因此整個失敗
            pass
    return out


def hf_repo_info(repo: str) -> tuple[bool, int, str | None]:
    """(是否已下載, 佔用位元組, 快取目錄)。掃不到快取一律當成未安裝。"""
    try:
        from huggingface_hub import scan_cache_dir  # noqa: PLC0415

        for r in scan_cache_dir().repos:
            if r.repo_id == repo:
                return True, r.size_on_disk, str(r.repo_path)
    except Exception:  # noqa: BLE001 — 快取目錄不存在或權限問題
        pass
    return False, 0, None


def delete_hf_repo(repo: str) -> int:
    """刪掉一個 HuggingFace 快取 repo，回傳釋出的位元組。

    ★用 huggingface_hub 自己的 delete_revisions★ 快取目錄裡有 blobs／
      snapshots／refs 三層，還有符號連結 —— 自己 rmtree 會留下壞掉的
      參照，之後重新下載會拿到半殘的快取。
    """
    from huggingface_hub import scan_cache_dir  # noqa: PLC0415

    info = scan_cache_dir()
    hits = [r for r in info.repos if r.repo_id == repo]
    if not hits:
        return 0
    revs = [rev.commit_hash for r in hits for rev in r.revisions]
    strategy = info.delete_revisions(*revs)
    freed = strategy.expected_freed_size
    strategy.execute()
    return freed


def silero_status() -> dict[str, Any]:
    """Silero VAD 的狀態。它內建在 pip 套件裡，沒有下載／刪除的概念。"""
    try:
        import silero_vad  # noqa: PLC0415

        base = Path(silero_vad.__file__).parent / "data"
        size = _dir_bytes(base)
        return {"installed": True, "bytes": size, "location": str(base)}
    except Exception:  # noqa: BLE001
        return {"installed": False, "bytes": 0, "location": None}


def stale_dirs() -> list[dict[str, Any]]:
    """已經沒有程式在用、但還佔著空間的舊模型目錄。

    `AI模型/輔助/snakers4_silero-vad_master` 是早期走 torch.hub 時留下的
    （34 MB）—— 現在 Silero 直接用 pip 套件內附的 jit 檔（見 s6_align.py
    的 `_locate_silero_jit`），這份已經沒有人讀了。只回報、不自動刪。
    """
    out = []
    aux = config.path_of("models_dir") / "輔助" / "snakers4_silero-vad_master"
    if aux.exists():
        out.append({"name": "snakers4_silero-vad_master",
                    "path": str(aux), "bytes": _dir_bytes(aux),
                    "why": "早期用 torch.hub 時留下的；現在 Silero VAD 改用 "
                           "pip 套件內附的模型檔，這份已經沒有程式讀它"})
    return out


def delete_stale_dir(name: str) -> int:
    """刪掉 stale_dirs() 列出的其中一個目錄，回傳釋出的位元組。

    ★只准刪 stale_dirs() 自己列出來的★ 名稱來自網址，絕不可以直接
      接到路徑上 —— 改成在既有清單裡比對，從根本上指不到別的地方去。
    """
    for row in stale_dirs():
        if row["name"] == name:
            size = row["bytes"]
            shutil.rmtree(row["path"])
            return size
    raise KeyError(name)
