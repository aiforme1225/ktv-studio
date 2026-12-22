"""線上供應商的登記與增刪（規格書 §6.6）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ UI 新增的 provider 寫進 `config.local.yaml`，不是 `config.yaml` ★★        ║
║                                                                              ║
║ 規格書 §6.6 的範例寫在 `config.yaml`，那是給「手動編輯、想入庫共用」的        ║
║ 情境看的。但 Web UI 產生的內容不一樣：                                        ║
║   · endpoint 常常是機器專屬的（`http://192.168.1.50:9000`）                   ║
║   · enabled 開關是個人偏好                                                    ║
║   · 更重要的是 —— **UI 不該偷改一個會被 commit 的檔案**                       ║
║ `config.local.yaml` 已列入 .gitignore（§9.5 的機器專屬覆寫層），正好。        ║
║                                                                              ║
║ 兩邊都會被讀到：`config.load()` 是 config.yaml ← config.local.yaml 的深層     ║
║ 合併。手動寫在 config.yaml 的 provider 照樣有效，只是 UI 不會去動它 ——        ║
║ 同 id 時 local 覆蓋（list 直接取代，見 config._deep_merge）。                 ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

from typing import Any

import yaml

from app.core import config, secrets
from app.core.providers.base import ProviderConfig

LOCAL_FILE = config.ROOT / "config.local.yaml"


def all_providers() -> list[ProviderConfig]:
    """設定檔裡所有的 provider（含未啟用的）。設定寫壞的那幾筆會被跳過。"""
    out: list[ProviderConfig] = []
    for raw in config.load().get("providers") or []:
        if not isinstance(raw, dict):
            continue
        out.append(ProviderConfig(raw))
    return out


def usable(category: str | None = None) -> list[ProviderConfig]:
    """真的可以拿來跑的：已啟用、設定合法、金鑰也在。

    ★三個條件缺一不可★ 只看 `enabled` 的話，使用者會在製作到一半才發現
      金鑰沒填 —— 那時候 GPU 已經跑完人聲分離了。寧可在選單上就不出現。
    """
    out = []
    for p in all_providers():
        if not p.enabled or p.validate():
            continue
        if category and p.category != category:
            continue
        # 有指定 api_key_env 就一定要拿得到值；沒指定代表這個端點不需要金鑰
        if p.api_key_env and not secrets.key_for(p.api_key_env):
            continue
        out.append(p)
    return out


def find(provider_id: str) -> ProviderConfig | None:
    return next((p for p in all_providers() if p.id == provider_id), None)


def _read_local() -> dict[str, Any]:
    if not LOCAL_FILE.exists():
        return {}
    return yaml.safe_load(LOCAL_FILE.read_text(encoding="utf-8")) or {}


def _write_local(data: dict[str, Any]) -> None:
    """寫回 `config.local.yaml` 並清掉設定快取。

    ★`config.load()` 有 lru_cache★ 不清的話，寫完之後整個行程都還讀到舊值，
      症狀是「UI 新增成功但清單沒變、重開伺服器才出現」。
    """
    header = ("# 這台電腦專屬的設定覆寫（§9.5）。已列入 .gitignore，不會入庫。\n"
              "# `providers:` 由 Web UI 的「新增線上 API」維護 —— 手改也可以，\n"
              "# 但金鑰的值**永遠不要寫在這裡**，只填環境變數名稱（api_key_env）。\n\n")
    # ★先寫暫存檔再換名★（2026-10-22 /simplify）直接覆寫的話，寫到一半出錯會留下半份設定檔、
    #   開頭的說明也沒了 —— themes._write_custom／prefs.save 都是這樣寫的
    tmp = LOCAL_FILE.with_suffix(".yaml.tmp")
    tmp.write_text(header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                   encoding="utf-8")
    tmp.replace(LOCAL_FILE)
    config.load.cache_clear()


def save_provider(raw: dict[str, Any]) -> ProviderConfig:
    """新增或更新一筆 provider（依 id 比對）。回傳驗證過的結果。

    ★更新時以既有那筆為底，只換這次送來的欄位★（2026-09-29）
      設定頁的對話框只有十個欄位，而 custom_http 還有 `method`／
      `request_template`／`response_map` 只能手寫在設定檔裡。整份取代的話，
      在設定頁按一次「編輯 → 儲存」就把它們清光，而且不會報錯 —— 下次製作
      才發現請求長相全變了。與 `models.merge_spec()` 同一個原則。
    """
    data = _read_local()
    rows = [r for r in (data.get("providers") or []) if isinstance(r, dict)]
    old = next((r for r in rows if r.get("id") == raw.get("id")), None)
    p = ProviderConfig({**old, **raw} if old else raw)
    problems = p.validate()
    if problems:
        raise ValueError("；".join(problems))

    rows = [r for r in rows if r.get("id") != p.id]
    rows.append(p.raw)
    data["providers"] = rows
    _write_local(data)
    return p


def delete_provider(provider_id: str) -> bool:
    """從 `config.local.yaml` 移除一筆。回傳是否真的刪到。

    ★寫在 config.yaml 裡的刪不掉★ 那是使用者手動維護、可能要入庫共用的
      內容，UI 不該去動它 —— 回 False 讓上層據實告知，而不是靜靜地失敗。
    """
    data = _read_local()
    rows = [r for r in (data.get("providers") or []) if isinstance(r, dict)]
    kept = [r for r in rows if r.get("id") != provider_id]
    if len(kept) == len(rows):
        return False
    data["providers"] = kept
    _write_local(data)
    return True


def public_list() -> list[dict[str, Any]]:
    """給 Web UI 的清單。★永遠不含金鑰值★（§6.6 鐵則 3）"""
    out = []
    for p in all_providers():
        val = secrets.key_for(p.api_key_env)
        row = p.to_public_dict(key_present=bool(val), key_masked=secrets.mask(val))
        row["problems"] = p.validate()
        # 「已啟用但跑不了」要單獨講，否則使用者只會看到選單裡沒有它
        row["usable"] = (p.enabled and not row["problems"]
                         and (not p.api_key_env or bool(val)))
        out.append(row)
    return out
