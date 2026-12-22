"""設定頁的模型管理、線上 API 供應商、新增模型、yt-dlp 更新（規格書 §6.1、§6.6、§7.4）。

2026-10-11 自 app/web/main.py 原樣搬出（3700 行的單檔拆成五個 router），
函式本體一字未改。對 `app.web.main` 的屬性賦值會同步到這裡（見 main.py 的
_MainModule），所以既有測試的 monkeypatch 照樣攔得到。
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from app.core import config, model_lock, model_registry, secrets
from app.core.models import now_iso
from app.web import models_mgr
from app.web.worker import worker
from app.web.routes.files import _registered_repos
from app.core.fsutil import atomic_write_text

router = APIRouter()
ROOT = config.ROOT


def _aligner_unavailable(aligner_id: str | None) -> str | None:
    """這個對齊器在這台電腦上能不能用；不能用就回原因（能用或不適用回 None）。

    ★直接問對齊器自己的 `unavailable_reason()`★（2026-09-30）navi0105 的權重
      不走 HuggingFace —— 「有沒有裝好」只有它自己知道。
      判準與 S6 的 `resolve_aligner()` 是同一支，所以選單上說能用、執行時就
      不會被降級，反之亦然。
    """
    from app.core.pipeline.s6_align import MANDARIN_ONLY_ALIGNERS  # noqa: PLC0415

    mod_name = MANDARIN_ONLY_ALIGNERS.get(aligner_id or "")
    if not mod_name:
        return None
    import importlib  # noqa: PLC0415
    try:
        return importlib.import_module(
            f"app.core.providers.local.{mod_name}").unavailable_reason()
    except Exception as exc:  # noqa: BLE001 — 查不到狀態不該讓整份清單失敗
        return f"狀態檢查失敗：{type(exc).__name__}"


# ★同步函式（def）★（2026-10-22 /simplify）裡面沒有 await，卻要掃 HuggingFace 快取好幾次——寫成 async def 會卡住
#   整個事件迴圈，製作中的 WebSocket 進度推送跟著停。def 由 FastAPI 丟到執行緒池（同 /api/system/checks）
@router.get("/api/models")
def list_models() -> dict[str, Any]:
    """三類模型清單（§7.5）。讓使用者自由搭配，但標出推薦與實測數據。

    資料來自 `AI模型/models_registry.yaml` —— 那是模型的**單一事實來源**，
    UI 不該另外維護一份清單（會漂移）。
    """
    # ★內建 ＋ 使用者從設定頁新增的★（2026-09-24）兩份檔合併後的同一份清單，
    #   製作頁的選單與設定頁的管理區都從這裡來 —— 新增的模型不必另外登記。
    cats = model_registry.load()["categories"]
    cfg = config.load()

    # 各檔位預設用哪個 —— UI 要標「平衡檔預設」之類
    by_profile: dict[str, dict[str, str]] = cfg.get("profiles", {})

    def rows(kind: str, key: str) -> list[dict[str, Any]]:
        out = []
        for m in cats.get(kind) or []:
            ident = m.get("filename") or m.get("id")
            profiles = [p for p, v in by_profile.items() if v.get(key) in (ident, m.get("id"))]
            # ★安裝狀態要現查磁碟，不能記在登錄檔裡★ 使用者可能剛用命令列
            #   刪過、或在另一台電腦上根本沒下載 —— 登錄檔是「有哪些模型」
            #   的清單，不是「這台機器裝了什麼」的紀錄。
            # ★版本資訊★ 「目前裝的是哪一版」一律現查（HF 快取自己知道、
            #   分離模型算檔案雜湊），只有「鎖在哪一版」才讀鎖定檔 ——
            #   那是唯一無法從現場推導出來的資訊。
            revision = None
            if models_mgr.is_file_model(kind, m):
                files = models_mgr.separation_files(m["filename"])
                installed = bool(files)
                size = sum(f.stat().st_size for f in files)
                revision = model_lock.separation_digest(m["filename"]) if installed else None
                where = str(config.path_of("models_dir") / models_mgr.SEPARATION_DIR_NAME)
            elif m.get("repo"):
                installed, size, where = models_mgr.hf_repo_info(m["repo"])
                revision = model_lock.installed_hf_revision(m["repo"]) if installed else None
            else:
                # WhisperX／MFA 這類沒有 repo 的（未實作或選配），沒有東西可下載
                installed, size, where = False, 0, None
            out.append({
                "id": ident,
                "key": m.get("id"),                     # 操作端點用這個，不會有路徑字元
                "kind": kind,
                "ref": m.get("filename") or m.get("repo"),
                "display_name": m.get("display_name", ident),
                "implemented": m.get("implemented", True),
                "license": m.get("license"),
                "sdr": m.get("sdr_vocals"),
                "measured": m.get("measured"),
                "profiles": profiles,
                "installed": installed,
                "bytes": size,
                "location": where,
                "downloadable": bool(m.get("filename") or m.get("repo")),
                # 目前裝的版本：HF 是 commit、分離模型是權重檔的 sha256 前 12 碼
                "revision": revision,
                # 使用者鎖定的版本（None＝不鎖，抓最新）
                "pinned": model_lock.pinned_revision(m.get("id") or ident),
                # ★分離模型查不到「遠端有沒有新版」★ audio-separator 沒有這種 API，
                #   誠實標出來，不要讓使用者以為檢查過了。
                "can_check_update": not models_mgr.is_file_model(kind, m) and bool(m.get("repo")),
                # 使用者從設定頁新增的（可以從清單移除；內建的不行）
                "user": bool(m.get("user")),
                "stems": m.get("stems"),
                "languages": m.get("languages"),
                "unavailable": _aligner_unavailable(m.get("id")) if kind == "alignment" else None,
            })
        return out

    # ── 線上 API 也要出現在模型清單裡（§6.6）──────────────────────────
    # ★只列「真的能跑的」★ 已啟用、設定合法、金鑰也在。列出不能跑的只會
    #   讓使用者選了之後在 S5 才被降級 —— 那時 S3 的 GPU 已經白跑了。
    #   完整清單（含設定有問題的）在批次佇列頁的「線上 API」區管理。
    from app.core.providers import registry  # noqa: PLC0415

    def remote_rows(cat: str) -> list[dict[str, Any]]:
        out = []
        for r in registry.usable(cat):
            out.append({
                "id": f"remote:{r.id}", "key": f"remote:{r.id}", "kind": "remote",
                "ref": r.endpoint, "remote": True,
                "display_name": f"{r.display_name}（線上）",
                "implemented": True, "license": None, "sdr": None,
                "measured": None, "profiles": [],
                # 線上服務沒有「下載」的概念，借用這兩個欄位讓前端不必特例
                "installed": True, "bytes": 0, "downloadable": False,
                "location": r.endpoint,
            })
        return out

    # ★與 `/api/disk` 共用同一份登錄清單★ 見 `_registered_repos()`
    known = _registered_repos()
    return {
        "separator": rows("separation", "separator") + remote_rows("separation"),
        "asr": rows("asr", "asr") + remote_rows("asr"),
        "aligner": rows("alignment", "aligner") + remote_rows("alignment"),
        # 聲部判斷（§6.4.15）—— 只給設定頁管理用；製作頁的三個選單不讀這個鍵
        "voice": rows("voice_parts", "voice"),
        # 主唱／和聲分離（§4.4.3）—— 設定頁下載；製作頁只看它裝了沒（勾選框旁的提示）
        "backing": rows("backing", "backing"),
        "language_overrides": cfg.get("language_overrides", {}),
        # Silero VAD 內建在 pip 套件裡，沒有下載／刪除的概念，只回報狀態
        "silero": models_mgr.silero_status(),
        # 已經沒有程式在讀、但還佔著空間的舊目錄（只回報，不自動刪）
        "stale": models_mgr.stale_dirs(),
        # 其他佔著 HuggingFace 快取、但不在本專案登錄檔裡的 repo。
        # ★只列不刪★ 它們可能是別的專案在用的，本頁沒有判斷依據。
        "other_cache": _other_hf_repos(known),
        "downloads": models_mgr.manager.status(),
    }


def _other_hf_repos(known: set[str]) -> list[dict[str, Any]]:
    try:
        from huggingface_hub import scan_cache_dir  # noqa: PLC0415

        return sorted(
            ({"repo_id": r.repo_id, "bytes": r.size_on_disk}
             for r in scan_cache_dir().repos if r.repo_id not in known),
            key=lambda x: -x["bytes"])
    except Exception:  # noqa: BLE001 — 沒有快取目錄就是空清單
        return []


def _find_model(key: str) -> dict[str, Any]:
    """在登錄檔裡用 id 找一款模型。★不可以拿網址參數去拼路徑★

    找不到就 404 —— 這同時也是路徑安全的保證：能被操作的永遠只有
    登錄檔裡列出來的那幾款。
    """
    hit = model_registry.find(key)
    if hit is None:
        raise HTTPException(404, f"登錄檔裡沒有這款模型：{key}")
    kind, m = hit
    return {"kind": kind, **m}


# ── 線上 API 供應商（§6.6）────────────────────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 這幾支端點永遠不回傳金鑰值 ★★（§6.6 鐵則 3、4）                       ║
# ║   · 讀取：只回 `api_key_set`（有沒有）與 `api_key_masked`（sk-••••1234）  ║
# ║   · 寫入：金鑰單獨寫進 `.env`，config 只留環境變數名稱                    ║
# ║   · 錯誤訊息：一律先過 `secrets.scrub()` 才往外送                         ║
# ╚══════════════════════════════════════════════════════════════════════════╝
@router.get("/api/providers")
async def list_providers() -> dict[str, Any]:
    from app.core.providers import registry  # noqa: PLC0415

    from app.core.providers.base import ProviderConfig  # noqa: PLC0415

    return {"providers": registry.public_list(),
            # 每個類別能選哪些型別 —— 設定頁的型別選單照這張表開關選項，
            # 不在前端另抄一份（見 ProviderConfig.COMPATIBLE）
            "compatible": ProviderConfig.COMPATIBLE,
            "env_file": str(secrets.ENV_FILE),
            "config_file": str(registry.LOCAL_FILE)}


@router.post("/api/providers")
async def save_provider(payload: dict[str, Any]) -> dict[str, Any]:
    """新增或更新一筆線上 API。金鑰（若有帶）另外寫進 `.env`。"""
    from app.core.providers import registry  # noqa: PLC0415

    body = dict(payload)
    api_key = body.pop("api_key", None)      # ★絕不寫進 config★

    # 金鑰要有地方放：使用者填了金鑰卻沒指定環境變數名稱時，依 id 自動取一個
    if api_key and not body.get("api_key_env"):
        pid = str(body.get("id") or "provider")
        body["api_key_env"] = re.sub(r"[^A-Z0-9_]", "_", pid.upper()) + "_API_KEY"

    try:
        p = registry.save_provider(body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None

    if api_key:
        secrets.write_env_value(p.api_key_env, str(api_key))

    return {"ok": True, "id": p.id,
            "api_key_env": p.api_key_env,
            "api_key_masked": secrets.mask(secrets.key_for(p.api_key_env))}


@router.delete("/api/providers/{provider_id}")
async def remove_provider(provider_id: str) -> dict[str, Any]:
    """移除一筆線上 API 設定。★不動 `.env` 裡的金鑰★

    金鑰可能同時被別的 provider 用（例如同一把 OPENAI_API_KEY 給辨識與對齊
    各設一筆），刪掉設定就順手清金鑰會誤傷。要清金鑰請直接編輯 `.env`。
    """
    from app.core.providers import registry  # noqa: PLC0415

    if not registry.delete_provider(provider_id):
        raise HTTPException(
            404, f"找不到可刪除的「{provider_id}」——"
                 f"若它是手動寫在 config.yaml 裡的，請直接編輯該檔案")
    return {"ok": True}


def _silent_wav(seconds: float) -> bytes:
    """16 kHz 單聲道 16-bit 的無聲 WAV（測試連線用，不碰使用者的素材）。"""
    import struct  # noqa: PLC0415

    pcm = bytes(2 * int(16000 * seconds))   # 全 0 就是無聲，避免在原始碼裡寫跳脫字元
    hdr = (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt "
           + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
           + b"data" + struct.pack("<I", len(pcm)))
    return hdr + pcm


@router.post("/api/providers/{provider_id}/test")
async def test_provider(provider_id: str) -> dict[str, Any]:
    """送一段極短的無聲音訊驗證端點可用（§6.6 的「測試連線」）。

    ★用合成的無聲 WAV，不用使用者的歌★ 測試不該把真實素材送出去，
      而且 0.3 秒的檔案幾 KB，失敗也快。

    支援的組合（2026-09-29 補上第二種 —— 原本只認語音辨識，ElevenLabs 對齊器
    按「測試」一律回「沒有通用的測試方式」，但它的請求長相是固定的，測得了）：
      · 語音辨識 ＋ OpenAI 相容
      · 歌詞對齊 ＋ ElevenLabs（`eleven_forced_alignment`）
    自訂 HTTP 的請求長相因服務而異，仍然沒有通用的測法。
    """
    import tempfile  # noqa: PLC0415

    from app.core.providers import registry  # noqa: PLC0415
    from app.core.providers.base import ProviderError  # noqa: PLC0415

    p = registry.find(provider_id)
    if p is None:
        raise HTTPException(404, f"找不到「{provider_id}」")
    if problems := p.validate():
        raise HTTPException(400, "；".join(problems))

    wav_bytes = _silent_wav(0.3)

    if p.type == "eleven_forced_alignment":
        from app.core.providers.remote import eleven_aligner  # noqa: PLC0415

        t0 = time.perf_counter()
        try:
            # ★同步的 httpx 呼叫丟到執行緒★ 這支是 async handler，直接呼叫會
            #   卡住事件迴圈 —— 測試那幾百毫秒裡其他頁面的 WebSocket 全停。
            r = await asyncio.to_thread(eleven_aligner.ping, p, wav_bytes)
        except RuntimeError as exc:
            raise HTTPException(502, secrets.scrub(str(exc))) from None
        return {"ok": True, "elapsed_s": round(time.perf_counter() - t0, 2),
                "detail": f"網址、金鑰與對齊權限都正常（送出 0.3 秒合成無聲音檔與"
                          f"「測試」兩字，回了 {r['characters']} 個字元的時間戳；"
                          f"沒有用到你的歌）"}

    if p.category != "asr" or p.type != "openai_compatible":
        raise HTTPException(
            400, "目前支援測試連線的是「語音辨識 ＋ OpenAI 相容」與"
                 "「歌詞對齊 ＋ ElevenLabs」；自訂 HTTP 的請求長相因服務而異，"
                 "沒有通用的測試方式")

    from app.core.providers.remote.openai_compatible import (  # noqa: PLC0415
        OpenAICompatibleASR,
    )

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "test.wav"
        wav.write_bytes(wav_bytes)
        t0 = time.perf_counter()
        try:
            _doc, stats = OpenAICompatibleASR(p).transcribe(
                wav, "auto", lambda _p, _m: None)
        except ProviderError as exc:
            # 訊息在 provider 內部已經 scrub 過，這裡再過一次不會有壞處
            raise HTTPException(502, secrets.scrub(str(exc))) from None
        return {"ok": True, "elapsed_s": round(time.perf_counter() - t0, 2),
                "detail": f"端點有回應（辨識出 {stats['lines']} 行，"
                          f"無聲音檔通常是 0 行，這是正常的）"}


# ── 新增模型（設定頁「＋ 新增模型」，2026-09-24 使用者要求）────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 只開放兩類，而且都不必寫程式 ★★                                      ║
# ║   人聲分離：audio-separator 自己的模型目錄（下載、推論都由它處理）        ║
# ║   語音辨識：Whisper 架構的 HuggingFace 模型（與內建 Whisper 同一套載入）  ║
# ║ 歌詞對齊不開放 —— 每個對齊器的輸入格式都不同，換模型等於換前後處理。      ║
# ║                                                                          ║
# ║ ★伺服器自己查、不信前端★ 新增時分軌組成（separation）與架構（asr）都在   ║
# ║   後端重新確認一次：前端說「這是人聲模型」就照收的話，一款去殘響模型會被  ║
# ║   加進製作頁的選單，跑完 S3 才發現沒有伴奏。                              ║
# ╚══════════════════════════════════════════════════════════════════════════╝
CATALOG_CACHE = "separation_catalog.json"     # 在 AI模型/ 底下，跟著 AI模型/* 不入庫


def _catalog_path() -> Path:
    return config.path_of("models_dir") / CATALOG_CACHE


def _read_catalog_cache() -> dict[str, Any] | None:
    p = _catalog_path()
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("items"), list) else None


def _fetch_catalog() -> dict[str, Any]:
    """跑子行程向 audio-separator 要最新的模型目錄，並存成快取。

    ★子行程★ audio_separator 一 import 就拉進 torch，見 separation_catalog.py。
    ★要連網★ 它會抓自己在 GitHub 上的最新清單；離線時講清楚，不要 500。
    """
    import subprocess  # noqa: PLC0415

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "app.core.separation_catalog"],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "取模型清單超過 3 分鐘沒有回應，請稍後再試") from None
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-1:] or ["（沒有錯誤訊息）"]
        raise HTTPException(
            502, f"取不到 audio-separator 的模型清單（需要連網）：{tail[0][:300]}")
    try:
        items = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise HTTPException(502, "模型清單的格式看不懂（audio-separator 可能改版了）") from None
    d = {"fetched_at": now_iso(), "items": items}
    p = _catalog_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(p, json.dumps(d, ensure_ascii=False))   # 換名撞上佔用會重試（fsutil）
    return d


@router.get("/api/models/catalog")
def separation_catalog(refresh: bool = False) -> dict[str, Any]:
    """可以新增的人聲分離模型（audio-separator 目錄裡「人聲 ＋ 伴奏」的那些）。

    ★同步 def★ 要等子行程（約 4 秒），寫成 async 會卡住整個事件迴圈。
    ★預設讀快取★ 清單一週內變動不大；按「重新整理」才連網重抓。
    """
    d = None if refresh else _read_catalog_cache()
    source = "cache"
    if d is None:
        d, source = _fetch_catalog(), "live"
    registered = {m.get("filename"): m for m in model_registry.load()["categories"]["separation"]}
    items = []
    for it in d["items"]:
        m = registered.get(it.get("filename"))
        items.append({**it, "registered": m is not None,
                      "builtin": m is not None and not m.get("user"),
                      "key": m.get("id") if m else None})
    return {"fetched_at": d.get("fetched_at"), "source": source, "items": items}


def _inspect_asr_repo(repo: str) -> dict[str, Any]:
    """向 HuggingFace 查一個 repo 能不能當成 Whisper 架構的語音辨識模型用。

    ★只讀公開的模型資訊★（不下載權重）。檢查四件事，每一件擋下來都要講原因 ——
      「不能加」卻不說為什麼，使用者只會一個一個換著試：
        ① 找得到、不是受限（gated）模型 —— 受限的要登入同意條款，下載必定失敗
        ② 是 transformers 的 Whisper 架構 —— faster-whisper（CTranslate2）等格式
           檔名很像，但載入方式完全不同
        ③ 有 preprocessor_config.json —— 不少微調版只放權重、沿用原版的前處理，
           載入時會在 S5 才失敗（那時 S3 的人聲分離已經白跑了）
        ④ 有分詞器 —— 理由同上
    """
    from huggingface_hub import HfApi  # noqa: PLC0415
    from huggingface_hub.errors import GatedRepoError, RepositoryNotFoundError  # noqa: PLC0415

    try:
        info = HfApi().model_info(repo, files_metadata=True, timeout=20)
    except GatedRepoError:
        return {"repo": repo, "ok": False, "problems": [
            "這是受限模型（要登入 HuggingFace 並同意條款才能下載），本工具無法自動下載"]}
    except RepositoryNotFoundError:
        return {"repo": repo, "ok": False, "problems": [
            "HuggingFace 上找不到這個模型 —— 代號可能打錯，或它是私有模型"]}
    except Exception as exc:  # noqa: BLE001 — 離線、逾時、限流都走這裡
        raise HTTPException(502, f"連不上 HuggingFace，無法檢查（{type(exc).__name__}）") from None

    cfg = info.config or {}
    model_type = cfg.get("model_type")
    archs = cfg.get("architectures") or []
    files = {s.rfilename: (s.size or 0) for s in info.siblings or []}
    problems: list[str] = []
    if info.gated:
        problems.append("這是受限模型（要登入 HuggingFace 並同意條款才能下載），本工具無法自動下載")
    is_whisper = model_type == "whisper" or any("Whisper" in str(a) for a in archs)
    if not is_whisper:
        if "model.bin" in files and not any(f.endswith(".safetensors") for f in files):
            problems.append("這看起來是 faster-whisper（CTranslate2）格式 —— 本工具用 transformers "
                            "載入，請改找同一個模型的原始（transformers）版本")
        else:
            problems.append(f"不是 Whisper 架構（model_type＝{model_type or '未標示'}）。"
                            "其他架構的語音辨識需要寫程式才接得上（例如 firered_asr.py）")
    if is_whisper and "preprocessor_config.json" not in files:
        problems.append("缺少 preprocessor_config.json（音訊前處理設定）—— 載入會失敗。"
                        "這種微調版通常要搭配原版模型的設定檔，本工具不支援")
    if is_whisper and not any(f in files for f in ("tokenizer.json", "vocab.json", "tokenizer_config.json")):
        problems.append("缺少分詞器檔案（tokenizer）—— 載入會失敗")

    ignore = model_registry.download_ignore_for(list(files))
    lic = getattr(info.card_data, "license", None) if info.card_data is not None else None
    return {
        "repo": repo, "ok": not problems, "problems": problems,
        "model_type": model_type, "architectures": archs,
        "license": lic if isinstance(lic, str) else None,
        "download_bytes": model_registry.download_size(files, ignore),
        "repo_bytes": sum(files.values()),
        "download_ignore": ignore,
        "downloads": getattr(info, "downloads", None),
    }


@router.post("/api/models/inspect-asr")
def inspect_asr(payload: dict[str, Any]) -> dict[str, Any]:
    """新增語音辨識模型前的檢查（同步 def：要等 HuggingFace 回應）。"""
    repo = str((payload or {}).get("repo") or "").strip()
    if not model_registry._REPO_RE.match(repo):
        raise HTTPException(400, "請輸入 HuggingFace 的模型代號，格式是「組織/名稱」，"
                                 "例如 openai/whisper-large-v3")
    return _inspect_asr_repo(repo)


@router.post("/api/models/custom")
def add_custom_model(payload: dict[str, Any]) -> dict[str, Any]:
    """把一款模型加進 models_user.yaml（製作頁的選單立刻看得到）。"""
    body = payload or {}
    kind = body.get("kind")
    if kind == "separation":
        cat = _read_catalog_cache()
        filename = str(body.get("filename") or "")
        it = next((x for x in (cat or {}).get("items") or [] if x.get("filename") == filename), None)
        if it is None:
            raise HTTPException(400, "這款模型不在 audio-separator 的清單裡（請先按「載入模型清單」）")
        fields = {**it, "display_name": body.get("display_name") or it.get("name")}
    elif kind == "asr":
        info = _inspect_asr_repo(str(body.get("repo") or "").strip())
        if not info["ok"]:
            raise HTTPException(400, "；".join(info["problems"]))
        fields = {"repo": info["repo"], "display_name": body.get("display_name"),
                  "languages": body.get("languages"), "license": info.get("license"),
                  "download_ignore": info["download_ignore"]}
    else:
        raise HTTPException(400, "只能新增人聲分離（separation）或語音辨識（asr）模型；"
                                 "歌詞對齊需要寫程式才接得上")
    try:
        entry = model_registry.add_user_model(kind, fields)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"ok": True, "model": entry}


@router.delete("/api/models/custom/{key}")
async def remove_custom_model(key: str, with_weights: bool = False) -> dict[str, Any]:
    """把使用者新增的模型從清單移除。`with_weights=1` 連已下載的權重一起刪。

    ★內建的不准移除★ 那些是檔位預設在用的，移掉等於讓檔位指向不存在的模型。
    ★權重刪除走同一支 model_delete★ 不另寫一份刪檔邏輯（HuggingFace 快取有
      自己的刪法，見 models_mgr.delete_hf_repo）。
    """
    hit = model_registry.find(key)
    if hit is None:
        raise HTTPException(404, f"清單裡沒有這款模型：{key}")
    if not hit[1].get("user"):
        raise HTTPException(400, "內建的模型不能從清單移除（檔位預設可能正在用它）；"
                                 "要省空間請按「刪除」只刪權重")
    freed = 0
    if with_weights:
        freed = (await model_delete(key))["freed"]
    model_registry.remove_user_model(key)
    return {"ok": True, "freed": freed}


# ── 環境檢查（2026-10-17，impeccable onboard 方案 B；app/web/envcheck.py）────────
@router.get("/api/system/checks")
def system_checks() -> dict[str, Any]:
    """做一首 KTV 需要的東西這台電腦有沒有：設定頁「環境檢查」卡片＋製作頁擋住製作時的一行提示。

    ★同步 def★ 要跑 ffmpeg／nvidia-smi 子行程（約 0.7 秒），FastAPI 會丟到執行緒池，
    不卡住 WebSocket。★只讀、不連網★ 設定頁打開與製作頁載入時各查一次。"""
    from app.web import envcheck  # noqa: PLC0415

    return envcheck.run_all()


# ── 環境檢查的下載／安裝按鈕（2026-10-17，app/web/installer.py）────────────────
@router.post("/api/system/install/{action_id}")
def system_install(action_id: str) -> dict[str, Any]:
    """開始下載／安裝某一項（背景執行，一次一件）。★使用者在設定頁按了才跑★"""
    from app.web import installer  # noqa: PLC0415

    try:
        return installer.start(action_id)
    except installer.InstallError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/api/system/install-batch")
def system_install_batch(payload: dict[str, Any]) -> dict[str, Any]:
    """「全部補齊」（2026-10-19）：依序下載／安裝勾選的項目 {"ids": [...]}，一件失敗不擋後面。
    ★使用者在設定頁勾好、按了才跑★ 不認得或這台電腦做不了的項目會被略過。"""
    from app.web import installer  # noqa: PLC0415

    ids = payload.get("ids")
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise HTTPException(400, "ids 要是字串陣列")
    try:
        return installer.start_batch(ids)
    except installer.InstallError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/api/system/install")
def system_install_status(full: bool = False) -> dict[str, Any]:
    """目前這件的進度：狀態、最後幾行輸出、已經跑了幾秒。網頁每秒問一次。"""
    from app.web import installer  # noqa: PLC0415

    return installer.status(full=full)


# ── 版本與更新（2026-10-17，app/web/updater.py；設定頁「版本與更新」卡片）────────
# ★三支都是同步 def★ 要跑 git 子行程（fetch 可能要好幾秒），不能卡住事件迴圈。
@router.get("/api/update/status")
def update_status() -> dict[str, Any]:
    """本機版本（commit、日期、有沒有改過的檔案）。★不連網★"""
    from app.web import updater  # noqa: PLC0415

    return updater.status()


@router.post("/api/update/check")
def update_check() -> dict[str, Any]:
    """問 GitHub 有沒有新版（git fetch）。★使用者按了才連網★"""
    from app.web import updater  # noqa: PLC0415

    try:
        return updater.check()
    except updater.UpdateError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/api/update/apply")
def update_apply() -> dict[str, Any]:
    """更新到最新版（git pull --ff-only）。製作中、有改過的檔案、有沒推的 commit 都不做。"""
    from app.web import updater  # noqa: PLC0415

    try:
        return updater.apply(busy=worker.is_running())
    except updater.UpdateError as exc:
        raise HTTPException(409, str(exc)) from None


# ── 外部工具：yt-dlp（設定頁，2026-09-24 使用者要求）──────────────────────
# ★三支都是同步 def★ 要等子行程（--version、pip）或 PyPI 回應，寫成 async
#   會卡住整個事件迴圈（WebSocket 進度推送跟著停）。
@router.get("/api/tools/ytdlp")
def ytdlp_status() -> dict[str, Any]:
    """本機的 yt-dlp：實際在用的那一份，與其他被 PATH 順序擋住的。★不連網★"""
    from app.core import ytdlp_tool  # noqa: PLC0415

    return ytdlp_tool.status()


@router.post("/api/tools/ytdlp/check")
def ytdlp_check() -> dict[str, Any]:
    """問 PyPI 最新版（只讀版本資訊）。★使用者按了才查★ 不在開頁面時自動連外。"""
    from app.core import ytdlp_tool  # noqa: PLC0415

    # ★只查實際在用的那一份★ status() 會對每一份都跑一次 --version（每次
    #   1–2 秒，yt-dlp 啟動要先載入 Python）—— 比對新版只需要在用的那一份
    exe = shutil.which("yt-dlp")
    cur = ytdlp_tool.version_of(Path(exe)) if exe else None
    latest = ytdlp_tool.latest_version()
    return {"current": cur, "latest": latest,
            "outdated": ytdlp_tool.is_outdated(cur, latest), "checked_at": now_iso()}


@router.post("/api/tools/ytdlp/update")
def ytdlp_update() -> dict[str, Any]:
    """更新實際在用的那一份 yt-dlp（只有 pip 與官方執行檔能一鍵更新）。

    ★製作中不准更新★ Windows 上正在執行的 exe 換不掉，pip 會更新到一半失敗；
      而且線上影片的第一步（S1）就是呼叫它。
    """
    from app.core import ytdlp_tool  # noqa: PLC0415

    if worker.is_running():
        raise HTTPException(409, "正在製作中（可能正在用 yt-dlp 下載），請等這首做完再更新")
    st = ytdlp_tool.status()
    active = st["active"]
    if active is None:
        raise HTTPException(404, "找不到 yt-dlp —— 請先安裝：pip install -U yt-dlp")
    try:
        return ytdlp_tool.run_update(Path(active["path"]))
    except ValueError as exc:            # winget／scoop／choco：請使用者自己執行
        raise HTTPException(400, str(exc)) from None


@router.post("/api/models/check-updates")
async def check_model_updates(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """問 HuggingFace「這些 repo 現在的最新 commit 是什麼」，與本機比對。

    ★這是唯一會主動連外的地方之一★ 所以做成 POST 端點由使用者按下去才跑，
      不塞進 `/api/models` —— 那支每開一次設定頁就會呼叫，把離線可用的工具
      變成開頁面就連外，不能接受。

    ★問不到不算失敗★ 離線、限流、私有 repo 都會走到這裡，那時就回報
      「查不到」而不是讓整個請求 500。
    """
    reg = model_registry.load()               # 使用者新增的 ASR 也查得到新版
    wanted = set((payload or {}).get("keys") or [])

    out: list[dict[str, Any]] = []
    for kind, models in (reg.get("categories") or {}).items():
        for m in models or []:
            if models_mgr.is_file_model(kind, m):
                continue                   # 沒有可查的遠端版本，見 can_check_update
            repo = m.get("repo")
            key = m.get("id")
            if not repo or (wanted and key not in wanted):
                continue
            local = model_lock.installed_hf_revision(repo)
            if not local:
                continue                   # 沒裝的不必查，下載時本來就會拿最新的
            remote = model_lock.remote_hf_revision(repo)
            out.append({
                "key": key, "repo": repo,
                "local": local, "remote": remote,
                "pinned": model_lock.pinned_revision(key),
                "status": ("unknown" if not remote
                           else "current" if remote == local else "outdated"),
            })
    return {"items": out}


@router.post("/api/models/{key}/pin")
async def pin_model(key: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """把模型鎖在某一版；`revision` 給空值就是解除鎖定。

    ★鎖定管兩件事★（2026-09-27 擴大，見規格書 §6.1.2）：**下一次下載**抓哪一版，
      以及**每次載入**用哪一版（`model_lock.revision_kwargs_for_repo()`）。原本只有
      前者 —— 載入端呼叫 `from_pretrained(repo)` 沒帶 revision，上游一動、連著網的
      下一次製作就自動換版本，鎖了等於裝飾。

    ★但已經裝好的那一份不會因為這個呼叫而改變★ 鎖的是「以後要用哪一版」；
      要換成別的版本仍得重新下載。這一點要在 UI 講清楚，不然使用者會以為按了
      就換好了。
    """
    rev = str((payload or {}).get("revision") or "").strip()
    model_lock.set_pin(key, rev or None)
    return {"ok": True, "key": key, "pinned": rev or None}


@router.post("/api/models/{key}/download")
async def model_download(key: str) -> dict[str, Any]:
    m = _find_model(key)
    ref = m.get("filename") or m.get("repo")
    if not ref:
        raise HTTPException(400, f"「{m.get('display_name', key)}」沒有可下載的來源")
    # 使用者新增的 ASR 帶著「略過哪些檔案」（多格式的 repo 只抓 PyTorch 那份）
    # ★檔案型交給 audio-separator、其餘走 HuggingFace★ 同一個分類裡可能兩種都有
    kind = m["kind"] if models_mgr.is_file_model(m["kind"], m) else "hf"
    task = models_mgr.manager.start(key, kind, ref, ignore=m.get("download_ignore"))
    return {"ok": True, "task": task.to_dict()}


@router.get("/api/models/{key}/delete-preview")
async def model_delete_preview(key: str) -> dict[str, Any]:
    """刪除前先列出會刪什麼 —— 跟工作區與硬碟清理同一套「先看後刪」原則。"""
    m = _find_model(key)
    if models_mgr.is_file_model(m["kind"], m):
        files = models_mgr.separation_files(m["filename"])
        return {"key": key, "display_name": m.get("display_name", key),
                "count": len(files), "bytes": sum(f.stat().st_size for f in files),
                "files": [{"name": f.name, "bytes": f.stat().st_size} for f in files]}
    repo = m.get("repo")
    installed, size, where = models_mgr.hf_repo_info(repo) if repo else (False, 0, None)
    return {"key": key, "display_name": m.get("display_name", key),
            "count": 1 if installed else 0, "bytes": size,
            "files": [{"name": f"{repo}（HuggingFace 快取）", "bytes": size}] if installed else []}


@router.delete("/api/models/{key}")
async def model_delete(key: str) -> dict[str, Any]:
    """刪除一款模型。★正在下載的不受理★ 邊下載邊刪只會留下半殘的檔案。"""
    m = _find_model(key)
    if models_mgr.manager.is_busy(key):
        raise HTTPException(409, "這款模型正在下載中，請先等它完成")

    freed = 0
    if models_mgr.is_file_model(m["kind"], m):
        for f in models_mgr.separation_files(m["filename"]):
            freed += f.stat().st_size
            # ★這裡刻意不走資源回收桶★ 模型是 GB 級而且隨時能重新下載，
            #   塞進回收桶只是讓硬碟被佔兩次。判準見 app/core/trash.py。
            f.unlink()
    elif m.get("repo"):
        freed = models_mgr.delete_hf_repo(m["repo"])
    return {"ok": True, "freed": freed}


@router.delete("/api/models/stale/{name}")
async def stale_delete(name: str) -> dict[str, Any]:
    """刪掉已經沒有程式在讀的舊模型目錄（只准刪 stale_dirs() 列出的）。"""
    try:
        return {"ok": True, "freed": models_mgr.delete_stale_dir(name)}
    except KeyError:
        raise HTTPException(404, f"沒有這個殘留目錄：{name}") from None
