"""字型版本驗證（規格書 §8.1）。

「預覽即所見」的前提是**瀏覽器預覽與最終壓制用的是同一份字型檔**。
字型只要換了版本，同一個字的字寬就可能改變 —— 斷行位置跟著變，
預覽看起來剛好一行的句子，壓出來就多折了一行。

字型檔本身不入 git（58 MB，見 .gitignore），改用雜湊鎖定：
`字型/字型清單.yaml` 記下每個檔的 sha256，這裡負責比對。

比對不過**只警告不擋流程** —— 使用者可能刻意換了自己的字型，
那是他的自由；我們的責任是讓他知道預覽與成品可能對不上。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

MANIFEST_NAME = "字型清單.yaml"
_CHUNK = 1 << 20


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def verify(fonts_dir: Path) -> list[str]:
    """比對字型目錄與清單，回傳問題描述（空清單＝全部相符）。"""
    manifest = fonts_dir / MANIFEST_NAME
    if not manifest.exists():
        return []                       # 沒有清單就沒有可鎖的版本，不算問題

    try:
        entries = (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("fonts", [])
    except yaml.YAMLError as e:
        return [f"{MANIFEST_NAME} 解析失敗：{e}"]

    problems: list[str] = []
    for e in entries:
        name = e.get("file", "")
        path = fonts_dir / name
        if not path.exists():
            problems.append(f"缺少字型 {name}（見 {MANIFEST_NAME} 的取得方式）")
            continue
        # 先比大小 —— 便宜，且絕大多數的版本不同這裡就看得出來
        if (want := e.get("bytes")) and path.stat().st_size != want:
            problems.append(f"{name} 大小不符（清單 {want}，實際 {path.stat().st_size}）")
            continue
        if (want := e.get("sha256")) and sha256_of(path) != want:
            problems.append(f"{name} 內容與清單不符，預覽與成品的斷行可能不一致")
    return problems
