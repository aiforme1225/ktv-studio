"""每首歌「還有幾處待確認」的摘要（2026-10-11，批次佇列的「品質」欄）。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要現算，不能直接讀 S6 的統計 ★★                                ║
║                                                                          ║
║ S6 的 meta（low_confidence_words、crammed_lines…）只在對齊當下算一次。   ║
║ 使用者在時間軸頁修好、鎖定之後，那些數字就過時了 —— 清單上會一直掛著     ║
║ 「154 個字沒把握」，修了等於沒修。所以從**目前的 lyrics.json** 現算。     ║
║                                                                          ║
║ ★判準與字幕時間軸頁的「◀ k／N ▶ 問題跳轉」完全相同★（editor-keys.js 的  ║
║ buildIssues）：清單說 12 處，點進去按 ▶ 也要剛好跳 12 次。               ║
║ scripts/test_quality_summary.py 會在 node 裡實跑那支 JS 逐首比對。         ║
║   · 信心度 < 0.30 且沒鎖定的字，**連成一段算一處**                        ║
║   · S6 標出的問題行（字擠在一起／整行孤立／太長／跑到前面去）：           ║
║     那一行全部鎖定了就不算（使用者確認過了）                             ║
║   · 有人聲卻沒字幕的地方（少寫了一段重複，§6.4.13）                      ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

# 與時間軸頁畫紅框的門檻一致（editor-*.js 的 `confidence < 0.30`；
#   config.yaml 的 alignment.low_confidence_threshold 也是 0.30，test_warning_scope 鎖著）
LOW_CONF = 0.30

# S6 meta 的鍵 → 問題種類（與 editor-keys.js 的 lineKinds 同一份對照）
LINE_KINDS = (("crammed_lines", "crammed"), ("stranded_lines", "stranded"),
              ("over_long_lines", "long"), ("out_of_order_lines", "order"),
              ("unsung_lines", "unsung"))      # 2026-10-21：歌詞多貼了、實際沒唱的行

LABELS = {"conf": "信心度低", "crammed": "字擠在一起", "stranded": "整行孤立在遠處",
          "long": "這行太長", "order": "這行跑到前面去", "missing": "有人聲卻沒字幕",
          "unsung": "這行可能沒唱"}

_cache: dict[str, tuple[float, float, dict[str, Any]]] = {}
_lock = threading.Lock()


def summarize(doc: dict[str, Any], s6_meta: dict[str, Any] | None) -> dict[str, Any]:
    """回傳 {issues, by_kind, words, low_words, locked_words, lines, reviewed_lines}。純函式，測試直接呼叫。

    `reviewed_lines`：整行的字都鎖定的行（字幕時間軸頁的「標為看過」就是把整行鎖定，
    2026-10-12）。批次佇列的品質欄顯示「看過 3／32 行」，看得出這首檢查到哪裡了。
    """
    lines = doc.get("lines") or []
    by_kind: dict[str, int] = {}
    words = low = locked = 0
    # ★有待確認的「行」★（2026-10-23 critique P1）「待確認 53 處」放在一首 35 行的歌上，看起來像 53 個錯；
    #   改講「35 行裡 9 行建議聽一下」—— 一行裡連續幾個紅框、或同一行又被 S6 標了，都只算一行。
    #   ★與 editor-keys.js 的 issueLineCount 同一個判準★（test_quality_summary 拿同一批資料比對兩邊）
    issue_lines: set[Any] = set()
    for line in lines:
        run = False
        for w in line.get("words") or []:
            words += 1
            if w.get("locked"):
                locked += 1
            conf = w.get("confidence")
            bad = (1 if conf is None else conf) < LOW_CONF and not w.get("locked")
            if bad:
                low += 1
                issue_lines.add(line.get("index"))
                if not run:
                    by_kind["conf"] = by_kind.get("conf", 0) + 1
                run = True
            else:
                run = False
    timed = [line for line in lines if line.get("words")]
    reviewed = sum(1 for line in timed if all(w.get("locked") for w in line["words"]))
    meta = s6_meta or {}
    by_index = {line.get("index"): line for line in lines}
    for key, kind in LINE_KINDS:
        for o in meta.get(key) or []:
            line = by_index.get(o.get("index"))
            ws = (line or {}).get("words") or []
            if not ws or all(w.get("locked") for w in ws):
                continue
            by_kind[kind] = by_kind.get(kind, 0) + 1
            issue_lines.add(o.get("index"))
    missing = ((meta.get("missing_repeat") or {}).get("suspects")) or []
    if missing:
        by_kind["missing"] = len(missing)
    # issue_lines：要聽一下的行數；holes：有人聲卻沒字幕的地方（不屬於任何一行，另外講）
    return {"issues": sum(by_kind.values()), "by_kind": by_kind,
            "words": words, "low_words": low, "locked_words": locked,
            "lines": len(timed), "reviewed_lines": reviewed,
            "issue_lines": len(issue_lines), "holes": len(missing)}


def describe(summary: dict[str, Any]) -> str:
    """滑鼠停留的說明：「信心度低 5 段、字擠在一起 2 行」。"""
    unit = {"conf": "段", "missing": "處"}
    parts = [f"{LABELS[k]} {n} {unit.get(k, '行')}"
             for k, n in summary.get("by_kind", {}).items() if n]
    return "、".join(parts) if parts else "沒有待確認的地方"


def for_workspace(work_dir: Path, s6_meta: dict[str, Any] | None,
                  s6_finished_at: str | None = None) -> dict[str, Any] | None:
    """一個工作區的摘要。沒有對齊結果（模式一、還沒跑到 S6）回 None。

    ★依 lyrics.json 的修改時間快取★ 批次佇列頁每次重整都會對每一首呼叫一次，
    沒變的歌不必重讀幾十 KB 的 JSON。S6 重跑（meta 換了）也要重算 ——
    快取鍵帶著 S6 完成時間。
    """
    p = Path(work_dir) / "lyrics.json"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return None
    stamp = hash(s6_finished_at or "")
    key = str(p)
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] == mtime and hit[1] == stamp:
            return hit[2]
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not any(w.get("start_ms") is not None
               for line in doc.get("lines") or [] for w in line.get("words") or []):
        return None                     # 還沒對齊過（只有 S5 的歌詞）
    s = summarize(doc, s6_meta)
    s["text"] = describe(s)
    with _lock:
        _cache[key] = (mtime, stamp, s)
    return s
