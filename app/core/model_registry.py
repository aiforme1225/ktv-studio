"""模型登錄表：內建（models_registry.yaml）＋ 使用者從設定頁新增的（models_user.yaml）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼另開一個檔，而不是把新增的模型寫回 models_registry.yaml ★★        ║
║                                                           （2026-09-24）     ║
║                                                                              ║
║ `models_registry.yaml` 是手寫維護的，裡面有大量「為什麼選這個模型、實測     ║
║ 數字多少、踩過什麼坑」的註解。程式用 yaml.safe_dump 寫回去會把註解全部      ║
║ 洗掉 —— 與 `使用者偏好.yaml` 不寫進 config.yaml 是同一個理由。              ║
║                                                                              ║
║ ★兩個檔都進版控★ 使用者在一台電腦新增的模型，另一台電腦 pull 下來就看得到  ║
║ （權重各自下載，與 models.lock.json 同一個做法）。否則同一首歌的 job.json   ║
║ 在另一台電腦指著一個「不存在的模型」，只能被降級。                          ║
╚══════════════════════════════════════════════════════════════════════════════╝

★這個模組不 import torch、不 import audio_separator★
  Web 伺服器、GPU 子行程、CLI 都會讀它；任何一個都不該為了「查有哪些模型」
  而載入 1–2 GB 的推論函式庫。

可以用介面新增的只有兩類（見 `USER_KINDS`）：
  separation  audio-separator 模型目錄裡、會輸出「人聲 ＋ 伴奏」的那些
              —— 下載、推論都走 audio-separator，本專案不必多寫一行程式
  asr         Whisper 架構的 HuggingFace 模型（例如各語言的微調版）
              —— 載入與推論和內建的 Whisper 完全相同
歌詞對齊**不開放**：每個對齊器吃的輸入都不同（斷詞、拼音轉寫、時間戳格式），
  換模型等於換一套前後處理，必須寫程式才接得上（規格書 §6.4）。
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

from app.core import config

BUILTIN_FILE = "models_registry.yaml"
USER_FILE = "models_user.yaml"

# voice_parts：合唱歌依聲音判斷聲部的男女聲分離模型（§6.4.15）。檔案型、與分離模型
#   同一個資料夾，但★不是人聲分離模型★ —— 不進製作頁的分離選單
# backing：主唱／和聲再分離的 karaoke 模型（§4.4.3，2026-10-10）。同上，檔案型、
#   與分離模型同一個資料夾，也不進製作頁的分離選單（它吃的是人聲軌，不是原曲）
CATEGORIES = ("separation", "asr", "alignment", "voice_parts", "backing")
USER_KINDS = ("separation", "asr")

# 使用者新增的模型 id 一律加這個前綴 —— 與內建的永遠不會撞名，
# job.json 裡也一眼看得出「這首歌用的是自己加的模型」。
USER_PREFIX = "u_"

# audio-separator 的分軌名稱（小寫）：一款模型要「有人聲、而且其餘全是伴奏的一部分」
# 才能拿來做 KTV。★與 s3_separate.NON_VOCAL_STEMS 一致★（兩邊要一起改）
VOCAL_STEMS = frozenset({"vocals", "vocal"})
NON_VOCAL_STEMS = frozenset({"instrumental", "other", "bass", "drums", "guitar",
                             "piano", "no vocals"})

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{1,63}$")
# HuggingFace repo：<組織或使用者>/<名稱>
_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9._-]{1,95}$")
# audio-separator 的模型檔名（實測目錄裡出現過的副檔名）
_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,158}\.(onnx|pth|ckpt|yaml|th|pt|chpt)$")
_LANGS = ("zh", "yue", "en", "ja", "ko", "auto")
# snapshot_download 的 ignore_patterns（只收簡單的萬用字元樣式）
_GLOB_RE = re.compile(r"^[A-Za-z0-9_*.\-/]{1,40}$")

# ★同一個 repo 常同時放好幾種格式★ 實測 openai/whisper-small 整包 3.9 GB：
#   PyTorch（.bin）、safetensors、TensorFlow（.h5）、Flax（.msgpack）各一份，
#   transformers 用 PyTorch 載入只需要其中一份（約 1 GB）。
HF_JUNK_PATTERNS = ("*.h5", "*.msgpack", "*.onnx", "*.onnx_data", "*.tflite", "*.ot",
                    "*.pb", "*.gguf", "ggml*", "flax_model*", "tf_model*",
                    "onnx/*", "coreml/*", "*.mlmodel", "*.mlpackage/*")


def download_ignore_for(files: list[str]) -> list[str]:
    """依 repo 的檔案清單決定下載時要略過哪些。

    有 safetensors 就連 *.bin 一起略過（transformers 優先載入 safetensors，
    兩份都下載只是讓硬碟被佔兩次）；沒有就得留著 .bin —— 那是唯一的權重。
    """
    ignore = list(HF_JUNK_PATTERNS)
    if any(f.endswith(".safetensors") for f in files):
        ignore.append("*.bin")
    return ignore


def download_size(files: dict[str, int], ignore: list[str]) -> int:
    """套用略過清單之後，實際會下載的位元組數（給畫面顯示）。"""
    from fnmatch import fnmatch  # noqa: PLC0415

    return sum(size or 0 for name, size in files.items()
               if not any(fnmatch(name, pat) for pat in ignore))

_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _models_dir() -> Path:
    return config.path_of("models_dir")


def builtin_path() -> Path:
    return _models_dir() / BUILTIN_FILE


def user_path() -> Path:
    return _models_dir() / USER_FILE


def _read(path: Path) -> dict[str, Any]:
    """讀一個登錄檔（mtime 快取）。不存在、壞掉、格式不對一律當成空的。

    ★壞掉不拋例外★ 使用者手改 models_user.yaml 打錯一個縮排，不該讓整個
      設定頁與製作流程一起掛掉 —— 內建模型照常可用，自己加的暫時不見。
    """
    if not path.exists():
        _cache.pop(str(path), None)
        return {}
    mtime = path.stat().st_mtime
    hit = _cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    import yaml  # noqa: PLC0415
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 — 見 docstring
        data = {}
    if not isinstance(data, dict):
        data = {}
    _cache[str(path)] = (mtime, data)
    return data


def _valid_user_entry(kind: str, m: Any) -> bool:
    """手改的檔什麼都可能出現 —— 每一筆都要驗過才准進登錄表。"""
    if not isinstance(m, dict) or kind not in USER_KINDS:
        return False
    if not isinstance(m.get("id"), str) or not _ID_RE.match(m["id"]):
        return False
    if not m["id"].startswith(USER_PREFIX):
        return False
    if kind == "separation":
        return isinstance(m.get("filename"), str) and bool(_FILENAME_RE.match(m["filename"]))
    return (isinstance(m.get("repo"), str) and bool(_REPO_RE.match(m["repo"]))
            and m.get("backend") == "whisper")


def load() -> dict[str, Any]:
    """合併後的登錄表：`{"categories": {類別: [模型, ...]}}`。

    內建的在前、使用者新增的在後（每筆帶 `user: True`）。使用者的條目若與
    內建的撞到 id、檔名或 repo，一律捨棄 —— 內建的那筆有實測數據與註解，
    不能被一筆手改的資料蓋掉。
    ★回傳的是複本★ 呼叫端改了不會污染快取。
    """
    base = _read(builtin_path())
    cats: dict[str, list[dict[str, Any]]] = {
        k: [copy.deepcopy(m) for m in ((base.get("categories") or {}).get(k) or [])
            if isinstance(m, dict)]
        for k in CATEGORIES}
    taken_ids = {m.get("id") for ms in cats.values() for m in ms}
    taken_refs = {m.get("filename") or m.get("repo") for ms in cats.values() for m in ms}
    user = _read(user_path())
    for kind in USER_KINDS:
        for m in (user.get("categories") or {}).get(kind) or []:
            if not _valid_user_entry(kind, m):
                continue
            ref = m.get("filename") or m.get("repo")
            if m["id"] in taken_ids or ref in taken_refs:
                continue
            taken_ids.add(m["id"])
            taken_refs.add(ref)
            entry = copy.deepcopy(m)
            entry["user"] = True
            entry.setdefault("implemented", True)
            cats[kind].append(entry)
    return {"version": base.get("version", 1), "categories": cats}


def find(key: str) -> tuple[str, dict[str, Any]] | None:
    """用 id 找一款模型，回傳 (類別, 條目)。★只比對、不拼路徑★"""
    for kind, ms in load()["categories"].items():
        for m in ms:
            if m.get("id") == key:
                return kind, m
    return None


def all_repos() -> set[str]:
    """登錄表（含使用者新增）裡的所有 HuggingFace repo。"""
    return {m["repo"] for ms in load()["categories"].values() for m in ms if m.get("repo")}


def user_whisper_repos() -> dict[str, str]:
    """使用者新增的 Whisper 架構 ASR：{id: repo}。"""
    return {m["id"]: m["repo"] for m in load()["categories"]["asr"]
            if m.get("user") and m.get("backend") == "whisper"}


def is_vocal_model(stems: list[str] | None) -> bool:
    """這組分軌能不能拿來做 KTV：要有人聲，而且其餘分軌全是伴奏的一部分。

    ★其餘分軌必須全部認得★ 例如 htdemucs_6s 會輸出 guitar／piano —— 若分離
      階段不認得它們，伴奏就會少掉吉他與鋼琴，而且不會報錯。
    """
    s = {x.lower() for x in stems or []}
    return bool(s & VOCAL_STEMS) and bool(s - VOCAL_STEMS) and (s - VOCAL_STEMS) <= NON_VOCAL_STEMS


def suggest_id(ref: str) -> str:
    """由檔名或 repo 產生 id：`u_` ＋ 小寫英數底線，太長就截斷。"""
    stem = Path(ref).stem if "/" not in ref else ref
    slug = re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_") or "model"
    return (USER_PREFIX + slug)[:64].rstrip("_")


def _write_user(data: dict[str, Any]) -> None:
    """原子寫入 models_user.yaml（先寫暫存檔再換名，寫到一半失敗不會毀掉舊檔）。"""
    import yaml  # noqa: PLC0415

    p = user_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# KTV 影片製作 —— 使用者新增的 AI 模型（設定頁「＋ 新增模型」寫進來的）\n"
        "# ★這個檔進版控★ 兩台電腦共用同一份清單；權重各自下載、不入庫。\n"
        "# 可以手改，但 id 必須以 u_ 開頭；格式不對的條目會被略過（不會讓程式掛掉）。\n"
        "# 內建模型請改 models_registry.yaml，不要寫在這裡。\n\n")
    tmp = p.with_suffix(".yaml.tmp")
    tmp.write_text(header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                   encoding="utf-8")
    tmp.replace(p)
    _cache.pop(str(p), None)


def _user_data() -> dict[str, Any]:
    raw = copy.deepcopy(_read(user_path()))
    cats = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
    return {"version": 1,
            "categories": {k: [m for m in (cats.get(k) or []) if isinstance(m, dict)]
                           for k in USER_KINDS}}


def add_user_model(kind: str, fields: dict[str, Any]) -> dict[str, Any]:
    """新增一款模型到 models_user.yaml。資料不合格一律 ValueError（訊息給人看）。

    只收白名單內的欄位 —— 前端送什麼就寫什麼的話，這個檔會變成任意資料的
    落腳處（而且它進版控）。
    """
    if kind not in USER_KINDS:
        raise ValueError("只能新增人聲分離與語音辨識模型；歌詞對齊需要寫程式才接得上")
    name = str(fields.get("display_name") or "").strip()[:80]
    if kind == "separation":
        filename = str(fields.get("filename") or "").strip()
        if not _FILENAME_RE.match(filename):
            raise ValueError(f"模型檔名格式不對：{filename!r}")
        if not is_vocal_model(fields.get("stems")):
            raise ValueError("這款模型不是「人聲 ＋ 伴奏」的分離模型（例如去殘響、分鼓），"
                             "拿來做 KTV 會得不到伴奏")
        entry: dict[str, Any] = {
            "id": suggest_id(filename), "display_name": name or Path(filename).stem,
            "filename": filename, "arch": str(fields.get("arch") or "")[:20],
            "stems": [str(s)[:20] for s in fields.get("stems") or []][:8],
        }
        for key in ("sdr_vocals", "sdr_instrumental"):
            v = fields.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                entry[key] = round(float(v), 2)
        ref = filename
    else:
        repo = str(fields.get("repo") or "").strip()
        if not _REPO_RE.match(repo):
            raise ValueError(f"HuggingFace 模型代號格式不對：{repo!r}（應為「組織/名稱」）")
        langs = [x for x in (fields.get("languages") or []) if x in _LANGS] or ["auto"]
        entry = {"id": suggest_id(repo), "display_name": name or repo.split("/")[-1],
                 "repo": repo, "backend": "whisper", "languages": langs}
        for key in ("params", "license"):
            if fields.get(key):
                entry[key] = str(fields[key])[:60]
        # 下載時略過的檔案樣式（由伺服器依 repo 的檔案清單算出，見 main.py）
        ignore = [p for p in (fields.get("download_ignore") or [])
                  if isinstance(p, str) and _GLOB_RE.match(p)][:24]
        if ignore:
            entry["download_ignore"] = ignore
        ref = repo

    merged = load()["categories"]
    for ms in merged.values():
        for m in ms:
            if (m.get("filename") or m.get("repo")) == ref:
                raise ValueError(f"「{m.get('display_name', ref)}」已經在清單裡了")
    # id 撞名（兩個不同 repo 產生同一個 slug）：加流水號
    ids = {m.get("id") for ms in merged.values() for m in ms}
    base_id, n = entry["id"], 2
    while entry["id"] in ids:
        entry["id"] = f"{base_id[:60]}_{n}"
        n += 1

    data = _user_data()
    data["categories"][kind].append(entry)
    _write_user(data)
    return {**entry, "user": True, "implemented": True}


def remove_user_model(key: str) -> dict[str, Any] | None:
    """從 models_user.yaml 移除一款。只動使用者新增的，內建的回 None。

    ★不刪權重★ 權重的刪除走既有的「刪除」按鈕（它有先列清單再確認的流程）；
      這裡只負責「清單上還要不要有它」。
    """
    data = _user_data()
    for kind in USER_KINDS:
        for i, m in enumerate(data["categories"][kind]):
            if m.get("id") == key:
                removed = data["categories"][kind].pop(i)
                _write_user(data)
                return {"kind": kind, **removed}
    return None
