"""`.env` 載入與金鑰遮罩（規格書 §6.6「金鑰管理鐵則」）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 五條鐵則，這個模組負責其中三條 ★★                                         ║
║                                                                              ║
║   1. `config.yaml` 只記錄環境變數**名稱**（`api_key_env`），永不記錄值        ║
║   2. 值存在 `.env`，`.env` 已列入 .gitignore  ← `load_env()`                  ║
║   3. UI 只顯示 `sk-••••••••1234`              ← `mask()`                      ║
║   4. 日誌／錯誤訊息／job.json 不得出現金鑰值   ← `scrub()`                     ║
║   5. 線上 API 預設 `enabled: false`（在 config 那層）                          ║
║                                                                              ║
║ ★不引入 python-dotenv★ 這個專案的定位是「雙擊ktv-studio.bat 就能用」，能少一個      ║
║   相依就少一個。`.env` 的格式簡單到自己解析只要二十行，而且我們只需要         ║
║   `KEY=VALUE` 這一種形式 —— 不支援 export 前綴、多行值那些 shell 語法。       ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import os
from pathlib import Path

from app.core.config import ROOT

ENV_FILE = ROOT / ".env"

# 認得的金鑰環境變數名稱長相。用來決定「這個變數該不該被 scrub 掉」——
# 比對名稱而不是值的長相，才不會把一般設定值誤判成金鑰。
_SECRET_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def load_env(path: Path | None = None) -> int:
    """把 `.env` 讀進 `os.environ`，回傳載入的筆數。

    ★已存在的環境變數優先★ 用 `setdefault` 而不是覆寫 —— 使用者在命令列
      臨時 `set GROQ_API_KEY=...` 跑一次，不該被檔案裡的舊值蓋掉。

    檔案不存在就回 0，這是正常狀況（沒有用線上 API 的人根本不需要它）。
    """
    p = path or ENV_FILE
    if not p.exists():
        return 0
    n = 0
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if not k:
            continue
        os.environ.setdefault(k, v)
        n += 1
    return n


def read_env_file(path: Path | None = None) -> dict[str, str]:
    """把 `.env` 讀成 dict（不動 os.environ）。供寫回時保留其他項目用。"""
    p = path or ENV_FILE
    out: dict[str, str] = {}
    if not p.exists():
        return out
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write_env_value(name: str, value: str, path: Path | None = None) -> None:
    """寫入（或更新）`.env` 裡的一個變數，其餘內容原樣保留。

    ★整檔重寫而不是 append★ 同一個變數出現兩次時，行為取決於誰後讀到，
      那種檔案最難除錯。讀進來、改一個鍵、整份寫回，永遠只有一筆。

    ★順便更新 os.environ★ 否則使用者在 UI 填完金鑰，還要重開伺服器才生效。
    """
    p = path or ENV_FILE
    data = read_env_file(p)
    data[name] = value
    lines = ["# 線上 API 金鑰。此檔已列入 .gitignore，絕不可入庫（§6.6）。",
             "# config.yaml 只記錄「環境變數名稱」（api_key_env），永不記錄金鑰值本身。",
             ""]
    lines += [f"{k}={v}" for k, v in sorted(data.items())]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[name] = value


def mask(value: str | None) -> str:
    """把金鑰變成可以安全顯示的樣子：`sk-••••••••1234`。

    ★保留頭尾★ 使用者要能認出「我填的是哪一把」，但中間必須遮掉。
      太短的一律全遮 —— 短金鑰露出頭尾等於露出一大半。
    """
    if not value:
        return ""
    if len(value) <= 8:
        return "•" * 8
    head = value[:3] if value[:3].isascii() and not value[:3].isdigit() else value[:2]
    return f"{head}{'•' * 8}{value[-4:]}"


def secret_values() -> list[str]:
    """目前環境裡所有「看起來是金鑰」的值，供 `scrub()` 比對。"""
    return [v for k, v in os.environ.items()
            if v and len(v) >= 8 and any(h in k.upper() for h in _SECRET_HINTS)]


def scrub(text: str) -> str:
    """把文字裡出現的任何金鑰值換成遮罩版本。

    ★錯誤訊息一定要先過這裡再往外送★ HTTP 客戶端的例外訊息很愛把整個
      request（含 Authorization header）印出來，那會直接把金鑰寫進
      job.json 與畫面上的錯誤提示 —— 而 job.json 是會被使用者貼到
      GitHub issue 上的東西。
    """
    if not text:
        return text
    for v in secret_values():
        if v in text:
            text = text.replace(v, mask(v))
    return text


_loaded = False


def ensure_loaded() -> None:
    """確保 `.env` 已經被讀進來。重複呼叫沒有成本。

    ★不能只在 Web 啟動時載入一次★ ASR 是在 **GPU 子行程** 裡跑的
      （spawn 出來的全新行程），那邊沒有經過 launch.py。只要有人要取金鑰
      就確保載入過，哪一條路徑進來都不會漏。
    """
    global _loaded
    if not _loaded:
        load_env()
        _loaded = True


def key_for(api_key_env: str | None) -> str | None:
    """取出某個 provider 的金鑰值。沒設定或空字串都回 None。"""
    if not api_key_env:
        return None
    ensure_loaded()
    return os.environ.get(api_key_env) or None
