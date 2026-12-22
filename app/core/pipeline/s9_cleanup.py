"""S9｜清理與保留策略（規格書 §4.10）。

保留原則：**能讓「二次微調免重跑 AI」成立的檔案一律永久保留，其餘刪除。**

永久保留：job.json / meta.json / lyrics.json / lyrics.s5.json / waveform.json /
          subtitle.ass / instrumental.flac / loudness.json / cover.jpg
壓制後刪：vocals.flac（約 18 MB）—— ★預設其實保留★（config 的 retention.keep_vocals
          預設 true）：重跑 S6、字幕時間軸頁的「對齊已打點的句子」與「純人聲」
          試聽都要它。只有使用者把它關掉才會在這裡刪
          preview.mp4（樣式設定／字幕時間軸頁進入時可自動重生）
          source.wav（S3/S4 的輸入，需要時可從 source.* 重抽，只花 0.3 秒）
          背景預覽/（樣式設定頁點背景卡片時做的底片，隨時能重做，2026-10-05）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.core.pipeline.s8_render import BG_FOOTAGE_DIR

# 壓制成功後可安全刪除的中間檔
# ★主唱／和聲兩軌跟著 vocals.flac 走★（§4.4.3）它們是從人聲軌拆出來的，
#   保留人聲軌（預設）就一起留著；人聲軌不留，它們也沒有理由留。
VOCAL_FILES = ["vocals.flac", "vocals_lead.flac", "vocals_backing.flac", "backing_split.json"]
DISPOSABLE = [*VOCAL_FILES, "preview.mp4", "source.wav"]

# 永久保留（列出來是為了讓意圖顯性化，也方便日後寫檢查）
KEEP_FOREVER = [
    "job.json", "meta.json", "lyrics.json", "waveform.json",
    "subtitle.ass", "instrumental.flac", "loudness.json", "cover.jpg",
    # S5 的行錨點快照。S6 每次都從它出發，少了它就會拿自己
    # 上次的輸出當錨點，一次比一次歪（見 s6_align._restore_anchors_from_s5）。
    "lyrics.s5.json",
    # AI 對齊完、還沒被使用者改過的那一份（§6.4.21）。量「使用者改了什麼」要它
    "lyrics.s6.json",
    # 合唱歌依聲音判斷聲部的能量曲線（§6.4.15）。重算要約 3.5 分鐘 GPU，
    #   而人聲檔被清掉之後就再也算不出來了 —— 開關這個功能都靠它
    "voice_parts.npz",
    # 每一行的聲紋（同上；行的時間改過會自己重算，約 10 秒）
    "voice_lines.npz",
    # S3 的原始伴奏（§4.4.3）。「伴奏保留和聲」切換時 S4 從它重新混 ——
    #   少了它就得重做一次人聲分離才拿得回來
    "instrumental.s3.flac",
]


def _purge_staging(work_dir: Path, source_url: str | None,
                   removed: list[str]) -> int:
    """刪掉這一次的下載暫存，外加空目錄與孤兒。回傳釋出的位元組數。

    ★清理失敗絕不能讓 S9 失敗★ 成品都已經壓好了，為了刪不掉一個暫存檔
      把整首標成失敗完全不成比例。吞掉例外，頂多下次再清。
    """
    from app.core.pipeline.download import (  # noqa: PLC0415
        is_url, purge_staging, scan_staging, staging_dir)

    root = work_dir.parent
    freed = 0
    try:
        keys: list[str] = []
        # ① 這一次自己下載的
        if source_url and is_url(source_url):
            keys.append(staging_dir(root, source_url).name)
        # ② 空目錄，以及工作區裡已經有一份 source.* 的重複
        #   ★沒有工作區在用的（orphan）這裡不清★ S9 不知道佇列裡還有誰要下載同一支，
        #   交給製作頁的「清理下載暫存」（它會先問佇列、再問使用者，2026-10-13）
        for row in scan_staging(root):
            if row["empty"] or row["已在工作區"]:
                keys.append(row["key"])
        if not keys:
            return 0
        r = purge_staging(root, keys=list(dict.fromkeys(keys)))
        if r["removed"]:
            removed.append(f"_下載暫存×{len(r['removed'])}")
        freed = r["freed_bytes"]
    except Exception:  # noqa: BLE001 — 見上面的說明
        return freed
    return freed


def run(work_dir: Path, *, keep_vocals: bool = False, keep_source: bool = True,
        keep_preview: bool = False, source_url: str | None = None) -> dict[str, Any]:
    work_dir = Path(work_dir)
    keep = set()
    if keep_vocals:
        keep.update(VOCAL_FILES)
    if keep_preview:
        keep.add("preview.mp4")

    removed: list[str] = []
    freed = 0
    for name in DISPOSABLE:
        if name in keep:
            continue
        p = work_dir / name
        if p.exists():
            freed += p.stat().st_size
            p.unlink()
            removed.append(name)

    # source.*（原檔複製）另外處理 —— 刪掉的話 yt-dlp 來源要重新下載
    if not keep_source:
        for p in work_dir.glob("source.*"):
            if p.suffix != ".wav":
                freed += p.stat().st_size
                p.unlink()
                removed.append(p.name)

    # ── 下載暫存 ────────────────────────────────────────────────────
    #   ★S1 是「複製」不是「搬移」，所以下載回來的檔案會留下兩份★
    #   走到 S9 代表整條管線都成功了，工作區裡的 `source.*` 就是正本
    #   （而且 S9 預設永久保留），暫存那份是純粹的重複。
    #   實測使用者的 `_下載暫存` 累積到 **491 MB／12 個目錄**，
    #   因為過去沒有任何地方會刪它。
    #
    #   順手掃掉空目錄與孤兒（下載了但工作區已不在的）—— 那些是失敗或
    #   中途放棄的殘骸，留著只會一直長。
    freed += _purge_staging(work_dir, source_url, removed)

    # 樣式設定頁點背景卡片時做的背景預覽底片（2026-10-05）—— 成品壓好了就用不到，
    # 而且隨時能重做。★ignore_errors★ 瀏覽器可能正在讀其中一支（Windows 刪不掉開著
    # 的檔），刪不掉的那幾支留到下次，不該讓整個 S9 失敗。
    bgp = work_dir / BG_FOOTAGE_DIR
    if bgp.exists():
        size = sum(p.stat().st_size for p in bgp.rglob("*") if p.is_file())
        import shutil
        shutil.rmtree(bgp, ignore_errors=True)
        freed += size - (sum(p.stat().st_size for p in bgp.rglob("*") if p.is_file())
                         if bgp.exists() else 0)
        removed.append(f"{BG_FOOTAGE_DIR}/")

    # 世界風景輪播縮好的照片（2026-10-11，backgrounds.plan）：1080p 一首約 20 MB、4K 更多，
    # 隨時能從 背景/風景/ 重做（下次壓制再縮一次，幾秒到幾十秒）
    scn = work_dir / "scenery"
    if scn.exists():
        import shutil
        size = sum(p.stat().st_size for p in scn.rglob("*") if p.is_file())
        shutil.rmtree(scn, ignore_errors=True)
        freed += size - (sum(p.stat().st_size for p in scn.rglob("*") if p.is_file())
                         if scn.exists() else 0)
        removed.append("scenery/")

    # 分離階段的暫存 stem 目錄，正常情況下 S3 已自行清掉
    stems = work_dir / "_stems"
    if stems.exists():
        for p in stems.rglob("*"):
            if p.is_file():
                freed += p.stat().st_size
        import shutil
        shutil.rmtree(stems, ignore_errors=True)
        removed.append("_stems/")

    retained_mb = sum(
        p.stat().st_size for p in work_dir.iterdir() if p.is_file()) / 1024**2
    return {
        "removed": removed,
        "freed_mb": round(freed / 1024**2, 1),
        "retained_mb": round(retained_mb, 1),
    }
