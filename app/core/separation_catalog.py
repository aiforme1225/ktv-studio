"""列出 audio-separator 支援、而且能拿來做 KTV 的人聲分離模型（獨立可執行模組）。

★為什麼是子行程★ 與 `model_fetch.py` 同一個理由：`audio_separator.separator`
  一 import 就把 torch 拉進來（實測 2.6 秒、上 GB 的記憶體），Web 伺服器是常駐
  行程，不能為了「看一張清單」永久吞下它。

★清單從哪裡來★ audio-separator 自己維護的模型目錄（`list_supported_model_files()`，
  會連網抓最新版，實測 1.3 秒）。2026-09-24 實測 0.47.0 共 169 款，其中能輸出
  「人聲 ＋ 伴奏」的 77 款 —— 其餘是去殘響、去回音、分鼓、分和聲等用途，
  拿來做 KTV 會得不到伴奏，所以不列（判準見 model_registry.is_vocal_model）。

用法：
    python -m app.core.separation_catalog      → stdout 印出 JSON
"""

from __future__ import annotations

import json
import sys
from typing import Any

from app.core import model_registry


def _sdr(scores: dict[str, Any] | None, stem: str) -> float | None:
    v = ((scores or {}).get(stem) or {}).get("SDR")
    return round(float(v), 2) if isinstance(v, (int, float)) else None


def build() -> list[dict[str, Any]]:
    from app.core.ort_quiet import separator_class  # noqa: PLC0415 — 會拉進 torch

    Separator = separator_class()  # noqa: N806 — 沒有 N 卡時不印一整排 CUDA 載入失敗

    raw = Separator(info_only=True, log_level=40).list_supported_model_files()
    out: list[dict[str, Any]] = []
    for arch, models in (raw or {}).items():
        for name, info in (models or {}).items():
            stems = [str(s) for s in info.get("stems") or []]
            filename = info.get("filename")
            if not filename or not model_registry.is_vocal_model(stems):
                continue
            scores = info.get("scores") or {}
            # 伴奏的 SDR：2 軌模型叫 instrumental／other；Demucs 沒有這一項
            sdr_inst = _sdr(scores, "instrumental") or _sdr(scores, "other")
            out.append({
                "filename": filename, "name": name, "arch": arch, "stems": stems,
                "sdr_vocals": _sdr(scores, "vocals"), "sdr_instrumental": sdr_inst,
            })
    # 人聲 SDR 高的排前面（沒有分數的放最後）—— 選模型時最先要看的就是它
    out.sort(key=lambda m: -(m["sdr_vocals"] or -1))
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        items = build()
    except Exception as exc:  # noqa: BLE001 — 行程邊界：錯誤原樣帶回父行程
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(items, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
