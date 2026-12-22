"""S1｜輸入擷取與正規化（規格書 §4.2）。

不使用 GPU，在父行程直接執行即可。

產出：
  source.*    原檔複製或下載結果，**不做任何轉碼**
  source.wav  抽出的音軌（供 S3 分離、S4 量測用；沿用來源取樣率）
  meta.json   歌名／歌手／詞曲／專輯 ＋ 來源檔雜湊
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

AUDIO_EXT = {".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".opus", ".wma"}
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts", ".flv"}
MEDIA_EXT = AUDIO_EXT | VIDEO_EXT


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 「請確認歌手／歌名」這一類警告，判斷要集中在這裡 ★★（2026-09-15）     ║
# ║                                                                          ║
# ║ 這一類警告有**兩則**不同的訊息，看來源而定：                             ║
# ║   · 線上來源（yt-dlp）→「歌手／歌名**取自影片標題**（…）」               ║
# ║   · 本機檔案（檔名解析）→「歌手／歌名是**由檔名**「…」推測的：…」        ║
# ║                                                                          ║
# ║ 而 `/api/jobs/{id}/meta` 的清除邏輯原本寫死 `"由檔名" not in w` ——       ║
# ║ **只認得後者**。使用者改完歌手歌名、按了確認，meta.json 明明已經變成     ║
# ║ user_confirmed／high 了，那則警告卻還掛在畫面上（2026-09-15 回報）。     ║
# ║                                                                          ║
# ║ 規格書自己早就寫過「不要讓前端去比對警告字串 —— 那種耦合在訊息改寫時     ║
# ║ 會靜靜失效」，這次是後端踩了同一個坑。集中在這裡之後，日後多一種來源     ║
# ║ 或改文案，只要顧好這個函式。                                             ║
# ╚══════════════════════════════════════════════════════════════════════════╝
META_CONFIRM_PREFIX = "歌手／歌名"


def is_meta_confirm_warning(message: str) -> bool:
    """這則警告是不是在請使用者確認歌手／歌名？"""
    return str(message or "").startswith(META_CONFIRM_PREFIX)


def collect_inputs(refs: list[str]) -> tuple[list[str], list[str]]:
    """展開資料夾，回傳 (要處理的項目清單, 略過的說明)。

    項目可能是**本機路徑字串**，也可能是**線上影片連結** —— 後者原樣帶過，
    真正的下載在 S1 執行時才做（那時才有進度可以回報給使用者）。

    ★放在這裡而不是 cli.py★ CLI 與 Web UI 兩個入口都要用同一套展開規則，
    各寫一份遲早會漂移（例如支援的副檔名一邊加了另一邊沒加）。
    """
    from app.core.pipeline.download import (  # noqa: PLC0415
        coerce_url, is_url, looks_like_bare_url)

    out: list[str] = []
    skipped: list[str] = []
    for ref in refs:
        if is_url(ref):
            # 已經有協定了，但可能是 `https://https://…` 那種重疊的
            out.append(coerce_url(ref) or ref.strip())
            continue
        p = Path(ref)
        if p.is_dir():
            found = sorted(f for f in p.rglob("*")
                           if f.is_file() and f.suffix.lower() in MEDIA_EXT)
            if not found:
                skipped.append(f"{ref}（資料夾裡沒有可處理的音訊／影片檔）")
            out += [str(f) for f in found]
        elif p.is_file():
            out.append(str(p))
        elif looks_like_bare_url(ref):
            # ★順序很重要：先確認它不是檔案，才當網址★（2026-09-15）
            #   製作頁的網址輸入框會自己補協定，但 CLI 的 --input 與 Web UI
            #   送來的清單是混合的，同一個參數可能是檔案、資料夾或網址。
            #   反過來先猜網址的話，打錯字的檔名就會被補成 https:// 拿去下載，
            #   使用者看到的是下載失敗而不是「找不到這個檔案」。
            out.append(coerce_url(ref))
        else:
            skipped.append(f"{ref}（找不到）")
    return out, skipped

# Windows 檔名不允許的字元（§4.2 song_id 安全化規則）
_ILLEGAL = r'\\/:*?"<>|'
_ILLEGAL_RE = re.compile(f"[{re.escape(_ILLEGAL)}]")

SONG_ID_MAX = 80
SONG_ID_TRUNC = 74  # 截斷後留 6 碼雜湊 ＋ 一個底線


@dataclass
class SongMeta:
    """`meta.json` 的內容。lyricist／composer 為非必填（§4.2）。"""
    title: str = ""
    artist: str = ""
    album: str = ""
    lyricist: str = ""
    composer: str = ""
    language: str = "auto"
    duration_ms: int = 0
    source_sha256: str = ""
    source_file: str = ""
    # ★線上來源的穩定身分★（2026-09-14）本機檔案留空，走 source_sha256。
    #   線上影片的下載檔雜湊每次都不同（mkv 的 SegmentUID 是隨機的），
    #   只有正規化網址算出來的鍵才穩定 —— 見 `download.source_key()`。
    source_key: str = ""
    # ★線上來源下載時選的畫質★（2026-10-08，download.QUALITIES 之一）本機檔案
    #   留空。重送同一個連結時拿它比對：選的畫質不同才重抓，相同就沿用。
    #   舊工作區沒有這個欄位 ＝ download.LEGACY_QUALITY（改版前的效果是 1080）。
    download_quality: str = ""
    # 線上來源下載的是影片（video）還是只有音樂（audio）。舊工作區沒有＝video
    download_kind: str = ""
    # 來源實際的影像規格（本機檔案也記）。純音訊兩者都是空的／0。
    video_codec: str = ""
    video_height: int = 0
    meta_source: str = ""          # 中繼資料來自降級鏈的哪一層
    meta_confidence: str = "high"  # high | low —— 檔名解析的結果標 low
    needs_manual_meta: bool = False
    warnings: list[str] = field(default_factory=list)


# ── song_id 生成（§4.2）──────────────────────────────────────────────────
def strip_illegal(text: str) -> str:
    """去掉 Windows 檔名不允許的字元，**保留空格**。**保留中文，不轉拼音。**

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 冒號在 NTFS 上不是「無效字元」，是 ADS 分隔符 ★★（2026-09-12）    ║
    ║                                                                      ║
    ║ 輸出檔名原本直接用 `f"{title} - {artist}"`，沒經過任何清理。實測      ║
    ║ 〈告白氣球〉的 artist 是「周杰倫 Jay Chou (特別演出: 派偉俊)」——     ║
    ║ 那個冒號讓 ffmpeg 把 266 MB 的成品寫進了 **Alternate Data Stream**： ║
    ║                                                                      ║
    ║   「…(特別演出」            ← 檔案總管只看得到這個，大小 0 bytes     ║
    ║     :: 串流「 派偉俊).mkv」  ← 整支影片藏在這裡，266.4 MB            ║
    ║                                                                      ║
    ║ ★S8 回報 done、size_mb 266.4、零錯誤★ —— 因為寫入確實成功了，只是   ║
    ║ 寫到了另一個地方。使用者看到的是一個 0 bytes 的檔案，而且**複製到    ║
    ║ USB 或網路磁碟時 ADS 會被直接丟棄，資料永久消失**。                  ║
    ║                                                                      ║
    ║ 本函式與 `sanitize_component()` 的差別只在空白：song_id 是目錄名，   ║
    ║ 空白轉底線；輸出檔名要給人看，空格必須留著（「七里香 Orange Jasmine  ║
    ║ - 周杰倫 Jay Chou.mkv」才是預期的樣子）。                            ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    text = unicodedata.normalize("NFC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")  # 去控制字元
    text = _ILLEGAL_RE.sub("", text)
    return text.strip(" .")                    # 去頭尾點與空白（Windows 會自行截掉）


# 成品檔名的內建格式（2026-10-08 使用者要求「歌手_歌名」）。
#   ★config.yaml 的 output.filename_template 可以改★ 規格書 §4.2 一直寫著有這個
#   設定，但改版前程式根本沒讀它、寫死成「歌名 - 歌手」。
DEFAULT_FILENAME_TEMPLATE = "{artist}_{title}"
# 某個變數是空的（查不到歌手）時，連同它後面的分隔符號一起從**模板**拿掉，
#   否則「{artist}_{title}」會變成「_孤單心事」。
#   ★只動模板、不動套好的檔名★ 歌名裡本來就有的「-」「_」（Hi-Fi、A_B）不能被清掉。
_TPL_SEP = r"[\s_\-–—·]*"
_TEMPLATE_EDGE = re.compile(r"^[\s_\-–—·]+|[\s_\-–—·]+$")


def output_name(meta: dict[str, Any], cfg: dict[str, Any] | None = None,
                *, profile: str = "") -> str:
    """成品檔名（不含副檔名）。

    格式取自 `config.yaml` 的 `output.filename_template`（內建「{artist}_{title}」），
    可用 {title}／{artist}／{album}／{date}／{profile}。例：
      藍又時 + 孤單心事          → 藍又時_孤單心事
      向蕙玲&沈建豪 + 東京戀情    → 向蕙玲&沈建豪_東京戀情
      （沒有歌手）+ 孤單心事      → 孤單心事

    ★每個變數都先過 strip_illegal★ 冒號在 NTFS 上是 ADS 分隔符，成品會被寫進
      另一個檔案的資料流（見 strip_illegal 的方框）—— 套模板之前就要清，
      模板本身的字元則由最後一次 strip_illegal 把關。
    ★模板寫壞了不能讓整支成品出不來★ 不認得的變數、格式錯誤一律退回內建格式。
    """
    from datetime import date as _date  # noqa: PLC0415
    tpl = ((cfg or {}).get("output") or {}).get("filename_template") \
        or DEFAULT_FILENAME_TEMPLATE
    values = {
        "title": strip_illegal(str(meta.get("title") or "")),
        "artist": strip_illegal(str(meta.get("artist") or "")),
        "album": strip_illegal(str(meta.get("album") or "")),
        "date": _date.today().isoformat(),
        "profile": strip_illegal(profile),
    }
    def fill(t: str) -> str:
        for k, v in values.items():
            if not v:
                # 「{artist}_」整段拿掉；在結尾的（「 - {artist}」）由下面的頭尾清理收掉
                t = re.sub(r"\{" + k + r"\}" + _TPL_SEP, "", t)
        return _TEMPLATE_EDGE.sub("", t).format(**values)

    try:
        name = fill(str(tpl))
    except (KeyError, IndexError, ValueError):
        name = fill(DEFAULT_FILENAME_TEMPLATE)
    name = strip_illegal(name)
    # 連歌名都沒有（理論上 S1 會擋，但不能讓檔名變成「.mkv」）
    return name or values["title"] or "untitled"


def sanitize_component(text: str) -> str:
    """把一段文字轉成 Windows 檔名安全的形式（**空白轉底線**，給 song_id 用）。"""
    text = strip_illegal(text)
    text = re.sub(r"\s+", "_", text)          # 連續空白 → 單一底線
    return text.strip(" ._")                   # 去頭尾點、空白、底線


def make_song_id(meta: SongMeta, sha256: str) -> str:
    """`{artist}_{title}`；缺 artist 時只用 `{title}`。超長截斷並附雜湊前 6 碼。"""
    artist = sanitize_component(meta.artist)
    title = sanitize_component(meta.title) or "unknown"
    base = f"{artist}_{title}" if artist else title
    if len(base) > SONG_ID_MAX:
        base = f"{base[:SONG_ID_TRUNC]}_{sha256[:6]}"
    return base


def workspace_source_key(meta: dict[str, Any]) -> str:
    """取出某個工作區的線上來源鍵，舊格式也要認得（2026-09-14）。

    新版直接記在 `source_key`。**2026-09-14 之前建立的工作區沒有這個欄位**，
    但它們的 `source_file` 指向 `…/_下載暫存/<key>/<檔名>` —— 那層目錄名
    就是同一個鍵，可以原地還原。

    ★這個回填不能省★ 少了它，使用者既有的每一個線上來源工作區，都會在
    升級後的第一次執行被判成「不同版本」而另開 `_2`，等於把這次要修的
    問題再犯一次，而且是對著已經做好的成品犯。
    """
    from app.core.pipeline.download import STAGING_DIRNAME  # noqa: PLC0415

    if key := meta.get("source_key"):
        return str(key)
    src = str(meta.get("source_file", ""))
    if not src:
        return ""
    # ★用 re.split 而不是 Path().parts★ meta.json 可能是在另一台電腦寫的，
    #   路徑分隔符不保證與本機一致，交給 pathlib 會拆不開。
    parts = re.split(r"[\\/]+", src)
    if STAGING_DIRNAME in parts:
        i = parts.index(STAGING_DIRNAME)
        if i + 1 < len(parts):
            return parts[i + 1]
    return ""


def source_matches(meta: dict[str, Any], sha256: str, source_key: str = "") -> bool:
    """這個工作區（的 meta.json）跟眼前這個來源是不是同一個。

    ★整個專案「是不是同一首」只有這一條規則★ S1 決定沿用哪個工作區、
    製作頁在送出前標出「這首做過」（`/api/probe-meta`），都走這裡 ——
    兩邊各寫一份的話，畫面說「做過」、實際卻另開 `_2` 的情況遲早會出現。

      兩邊都是線上來源（都有鍵）→ 鍵說了算，不看檔案雜湊（理由見
                                   resolve_workspace 的方框）
      其餘                       → 比對 SHA256 前 16 碼
    ★雜湊有一邊是空的就不算相同★ 兩個空字串相等，不代表是同一個檔案。
    """
    existing_key = workspace_source_key(meta)
    if source_key and existing_key:
        return existing_key == source_key
    existing_sha = str(meta.get("source_sha256") or "")
    return bool(sha256) and bool(existing_sha) and existing_sha[:16] == sha256[:16]


def _workspace_metas(workspace_root: Path) -> list[tuple[Path, dict[str, Any]]]:
    """列出每個工作區與它的 meta.json 內容。★新到舊★（依 job.json 的修改時間）。

    ★為什麼要排新到舊★ 2026-09-25 之前，改過歌名的歌重送時會另開一個工作區
    （見 find_existing_workspace 的方框），所以同一個來源可能有兩份。那時要
    沿用的應該是使用者**最近在做**的那一份，而不是名字排在前面的那一份。
    """
    root = Path(workspace_root)
    if not root.is_dir():
        return []
    rows: list[tuple[float, Path, dict[str, Any]]] = []
    for d in root.iterdir():
        # 跳過 `_下載暫存` 這類系統目錄
        if not d.is_dir() or d.name.startswith("_"):
            continue
        meta_path = d / "meta.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — 壞掉的 meta.json 當作沒這個工作區
            continue
        job = d / "job.json"
        stamp = (job if job.exists() else meta_path).stat().st_mtime
        rows.append((stamp, d, meta))
    rows.sort(key=lambda r: r[0], reverse=True)
    return [(d, meta) for _stamp, d, meta in rows]


def find_existing_workspace(workspace_root: Path, sha256: str,
                            source_key: str = "") -> tuple[Path, dict[str, Any]] | None:
    """依**來源身分**找既有工作區，不看目錄名。回傳 (工作區, meta.json 內容)。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 先認來源、再看名字 ★★（2026-09-25）                               ║
    ║                                                                      ║
    ║ 原本只有 `resolve_workspace()`：先用「歌手_歌名」算出目錄名，再看那  ║
    ║ 個目錄是不是同一個來源。但目錄名取自**當下**的歌手歌名 —— 使用者在  ║
    ║ 進度區改過歌名（`/api/jobs/{id}/meta` 只改 meta.json、不搬目錄）或送 ║
    ║ 出前在已選清單改了字，重送同一個檔案時算出來的目錄名就對不上，於是  ║
    ║ 另開一個新工作區、**所有 AI 階段從頭再跑一次**，做過的調整也都不在。 ║
    ║                                                                      ║
    ║ 製作頁「選到做過的歌就帶入它的設定」讓這件事非修不可：送出前還不知  ║
    ║ 道最後的歌名，只能靠來源身分判斷「做過沒」；S1 若仍照名字找，畫面說  ║
    ║ 「做過、沿用它的設定」，實際卻落在一個新工作區。兩邊共用這一支就不會 ║
    ║ 對不上。                                                             ║
    ║                                                                      ║
    ║ 找不到才退回 `resolve_workspace()` 依名字排（`_2`、`_3`）—— 同一首歌 ║
    ║ 的不同錄音（Live 版）來源不同，照舊各自一個工作區。                  ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    for d, meta in _workspace_metas(workspace_root):
        if source_matches(meta, sha256, source_key):
            return d, meta
    return None


def existing_workspace_for(ref: str, workspace_root: Path) -> tuple[Path, dict[str, Any]] | None:
    """送出製作**之前**判斷這個輸入做過沒有（給 `/api/probe-meta` 用）。

    判定規則與 S1 完全相同（`source_matches`），差別只在「怎麼省時間」：
      · 線上連結：網址正規化的鍵在下載前就算得出來，直接比對
      · 本機檔案：要算 SHA256 —— 但一整個資料夾的 MV 逐一算完要好幾秒，
        所以先用**檔案大小**篩：工作區裡的 `source.*` 是原檔的逐位元組複本
        （S1 用 copy2），大小不同就不可能是同一個檔案。只有大小對得上、或
        那個工作區的 `source.*` 已經被清掉（沒得比）時才真的去算雜湊。
    """
    from app.core.pipeline.download import is_url, source_key as url_source_key  # noqa: PLC0415

    if is_url(ref):
        key = url_source_key(ref)
        return find_existing_workspace(workspace_root, "", key) if key else None

    p = Path(ref)
    if not p.is_file():
        return None
    size = p.stat().st_size
    worth_hashing = False
    for d, meta in _workspace_metas(workspace_root):
        # ★要比的是原檔的複本，不是 S1 抽出來的 source.wav★ 兩支都叫 source.*，
        #   原檔是什麼副檔名要看 meta.json 記的 source_file。
        suffix = Path(re.split(r"[\\/]+", str(meta.get("source_file", "")))[-1]).suffix.lower()
        copy = d / f"source{suffix}" if suffix in MEDIA_EXT else None
        if copy is None or not copy.exists() or copy.stat().st_size == size:
            worth_hashing = True        # 大小對得上，或原檔複本已被清掉（沒得比）
            break
    if not worth_hashing:
        return None
    return find_existing_workspace(workspace_root, sha256_of(p), "")


def resolve_workspace(workspace_root: Path, song_id: str, sha256: str,
                      source_key: str = "") -> tuple[Path, bool]:
    """決定工作區目錄，處理同名衝突（§4.2）。

    回傳 (目錄, 是否沿用既有工作區)。

    同名時判斷「是不是同一個來源」：
      是 → 沿用（使用者重複匯入同一首，視為續跑／重壓，不重跑 AI）
      否 → 產生 _2、_3…（同一首歌的 Live 版、不同錄音版本）

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 線上來源不能用檔案雜湊判身分 ★★（2026-09-14 實測，本次修正）      ║
    ║                                                                      ║
    ║ 原本只比對 `source_sha256`。對本機檔案沒問題，但線上影片每次重抓的   ║
    ║ mkv 都帶著**隨機的 SegmentUID／TrackUID**，雜湊必然不同（實測 3900   ║
    ║ 萬 bytes 只差 60 個 byte，全在檔頭那幾個 UID）。                     ║
    ║                                                                      ║
    ║ 而 S9 預設會清掉下載暫存，於是「同一個 YouTube 連結跑第二次」必然    ║
    ║ 重抓 → 雜湊不同 → 開 `_2` → **重跑全部 AI**。實測白燒 93 秒 GPU。   ║
    ║                                                                      ║
    ║ 所以線上來源改以 `source_key`（正規化網址的雜湊）為準，兩邊都有鍵    ║
    ║ 時**以鍵為唯一判準**：鍵相同就是同一支影片，鍵不同就是不同影片，     ║
    ║ 都不必再看檔案雜湊。只有本機檔案（沒有鍵）才走 SHA256 那條路。       ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    candidate = workspace_root / song_id
    n = 1
    while candidate.exists():
        meta_path = candidate / "meta.json"
        if meta_path.exists():
            try:
                existing = json.loads(meta_path.read_text(encoding="utf-8"))
                # 兩邊都是線上來源：鍵說了算，不看檔案雜湊（見 source_matches）
                if source_matches(existing, sha256, source_key):
                    return candidate, True
            except Exception:
                pass  # meta.json 壞掉就當成不同來源，另開目錄
        n += 1
        candidate = workspace_root / f"{song_id}_{n}"
    return candidate, False


def find_workspace_by_source_key(
        workspace_root: Path, key: str) -> tuple[Path, dict[str, Any]] | None:
    """用線上來源鍵找既有工作區。回傳 (工作區裡的 source.*, meta.json 內容)。

    ★這一步是為了「連下載都不必」★（2026-09-14）
    `resolve_workspace()` 只能在**下載完之後**才判斷得出要不要沿用，那時
    整支影片已經抓回來了。但線上來源的鍵在下載前就算得出來 —— 既然工作區
    裡的 `source.*` 就是當初那份下載檔的位元組複本，直接用它即可。

    ★判準是「原始檔還在不在」★ 只有 meta.json 不夠：S9 清理過的工作區
    可能已經沒有 `source.*`，那就真的得重抓。
    """
    if not key:
        return None
    # ★與 find_existing_workspace 同一個順序（新到舊）★ 同一支影片有兩份
    #   工作區時，兩條路才會挑中同一份（見 _workspace_metas）。
    for d, meta in _workspace_metas(workspace_root):
        if workspace_source_key(meta) != key:
            continue
        source = next((p for p in sorted(d.glob("source.*"))
                       if p.suffix.lower() in MEDIA_EXT), None)
        if source is not None:
            return source, meta
    return None


# ── 中繼資料降級鏈（§4.2）───────────────────────────────────────────────
# 檔名解析支援的格式。★底線分隔是下載工具最常見的形式★，但
# 「歌手_歌名」與「歌名_歌手」在字面上無法區分，故標 low confidence，
# 由 Web UI 的待補欄位讓使用者確認。
_FILENAME_PATTERNS: list[tuple[re.Pattern, tuple[str, str], str]] = [
    (re.compile(r"^\[(?P<a>[^\]]+)\]\s*(?P<t>.+)$"), ("a", "t"), "high"),   # [歌手]歌名
    (re.compile(r"^(?P<a>.+?)\s+-\s+(?P<t>.+)$"), ("a", "t"), "high"),      # 歌手 - 歌名
    (re.compile(r"^(?P<t>.+?)-(?P<a>.+)$"), ("a", "t"), "low"),             # 歌名-歌手
    (re.compile(r"^(?P<a>[^_]+)_(?P<t>.+)$"), ("a", "t"), "low"),           # 歌手_歌名
]


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 檔名的畫質後綴與雜訊詞（2026-10-02 使用者回報〈愛笑的眼睛〉）★★       ║
# ║                                                                          ║
# ║ 檔名「林俊傑  愛笑的眼睛 完整版MV_480p」被解析成 歌手＝「林俊傑  愛笑的   ║
# ║ 眼睛 完整版MV」、歌名＝「480p」—— 下載工具在尾巴加了畫質，而「歌手_歌名」 ║
# ║ 那條規則看到底線就切。檔名解析原本完全沒有清雜訊（線上影片的標題有一整套 ║
# ║ clean_video_title，本機檔案一條都沒用到）。                              ║
# ║                                                                          ║
# ║ 現在：① 先去掉尾巴的畫質標記 ② 照原本的規則拆 ③ 兩邊都用 tidy_name 清掉 ║
# ║ 「完整版」「MV」「官方」這類雜訊 ④ 都沒拆開、只剩「兩段漢字中間空白」時， ║
# ║ 前段當歌手（「林俊傑 愛笑的眼睛」是華語 MV 檔名最常見的寫法）。          ║
# ║ 除了「[歌手]歌名」「歌手 - 歌名」之外一律標 low，製作頁送出前會請使用者確認。║
# ╚══════════════════════════════════════════════════════════════════════════╝
# 尾巴的畫質標記：480p、1080p60、4K、HD、60fps…（可以連著好幾個，也可以包在括號裡）。
# ★前面必須是分隔符號或開頭★ `MV480p` 這種黏在英文字後面的不算 —— 寧可留著，
#   也不要把歌名尾巴的英文字母切掉。
_QUALITY_TAIL = re.compile(
    r"(?:^|[\s_\-.]+|(?<=[^\x00-\x7f]))[(\[【]?\s*"
    # 畫質（480p、4K、HD…）與音訊碼率（320k、128kbps —— MP3 下載工具常加，
    # 2026-10-03 使用者的〈林俊傑_愛笑的眼睛_320k.mp3〉被解析成歌名＝320k）
    r"(?:\d{3,4}\s*p(?:\d{2})?|[248]\s*k|\d{2,3}\s*k(?:bps)?|uhd|fhd|hd|sd|hq|\d{2}\s*fps)"
    r"\s*[)\]】]?$", re.IGNORECASE)
# 只剩「兩段漢字中間空白」：前段 2–4 個漢字當歌手（華語歌手名幾乎都在這個長度）
_CJK_SPACE_SPLIT = re.compile(r"^([㐀-鿿]{2,4})\s+([㐀-鿿]+)$")


def strip_quality_suffix(stem: str) -> str:
    """去掉檔名尾巴的畫質標記（可能連著好幾個，例如 `_1080p_HD`）。"""
    prev = None
    while prev != stem:
        prev = stem
        stem = _QUALITY_TAIL.sub("", stem).rstrip(" _-.")
    return stem


def parse_filename_ex(stem: str) -> tuple[str, str, str, str]:
    """從檔名猜歌手與歌名。回傳 (artist, title, confidence, 用了哪條規則)。

    規則代號：bracket（[歌手]歌名）、dash（歌手 - 歌名）、title_dash（歌名-歌手）、
    underscore（歌手_歌名）、space（歌手 歌名，只限兩段漢字）、none（只猜得出歌名）。
    """
    from app.core.pipeline.download import tidy_name  # noqa: PLC0415 — 避免循環匯入

    raw = stem.strip()
    stem = strip_quality_suffix(raw) or raw

    def clean(part: str) -> str:
        # 清完變成空字串（整段都是雜訊）就留原樣 —— 寧可多一點字，不要變成空白
        return tidy_name(part).strip() or part.strip()

    rules = ("bracket", "dash", "title_dash", "underscore")
    for (pattern, (ak, tk), conf), rule in zip(_FILENAME_PATTERNS, rules):
        m = pattern.match(stem)
        if m:
            return clean(m.group(ak)), clean(m.group(tk)), conf, rule
    title = clean(stem)
    m = _CJK_SPACE_SPLIT.match(title)
    if m:
        return m.group(1), m.group(2), "low", "space"
    return "", title, "low", "none"


_SEP_CHARS = re.compile(r"[\s_\-\[\]【】]+")


def filename_trimmed(stem: str, artist: str, title: str) -> bool:
    """解析時有沒有丟掉檔名裡的字（畫質標記、「完整版」「MV」之類）。

    把分隔符號都拿掉之後，檔名應該剛好等於「歌手＋歌名」或「歌名＋歌手」
    （格式 3 是歌名在前）；兩種都對不上，就是有字被清掉了 —— S1 的提醒要講出來，
    使用者才知道畫面上的歌名不是檔名的原文。
    ★不能用「歌名在不在檔名裡」判斷★ 〈愛笑的眼睛〉那個檔名清掉了「完整版MV_480p」，
    但歌名本身仍是檔名的一段，那樣判斷就永遠不會提醒。
    """
    norm = lambda s: _SEP_CHARS.sub("", s)  # noqa: E731 — 只在這裡用
    whole = norm(stem)
    return whole not in (norm(artist + title), norm(title + artist))


def parse_filename(stem: str) -> tuple[str, str, str]:
    """從檔名猜歌手與歌名。回傳 (artist, title, confidence)。見 parse_filename_ex。"""
    artist, title, conf, _rule = parse_filename_ex(stem)
    return artist, title, conf


# 提醒使用者確認時，依「用了哪條規則」說明為什麼要確認（★開頭必須是 META_CONFIRM_PREFIX★）
_FILENAME_RULE_NOTE = {
    "title_dash": "連字號兩邊誰是歌手在字面上分不出來（「A-B」可能是歌名-歌手，也可能是歌手-歌名）",
    "underscore": "底線兩邊誰是歌手在字面上分不出來（「A_B」可能是歌手_歌名，也可能是歌名_歌手）",
    "space": "檔名只用空白隔開，判定前面那段是歌手（「林俊傑 愛笑的眼睛」的寫法）",
    "none": "檔名裡看不出歌手，只判定了歌名",
}


def read_embedded_tags(path: Path) -> dict[str, str]:
    """第 1 層：檔案內嵌標籤。mutagen 讀不到就回空 dict。"""
    try:
        from mutagen import File as MutagenFile  # noqa: PLC0415
    except ImportError:
        return {}
    try:
        f = MutagenFile(str(path), easy=True)
        if not f or not f.tags:
            return {}
        out: dict[str, str] = {}
        for key, tag in (("title", "title"), ("artist", "artist"), ("album", "album"),
                         ("lyricist", "lyricist"), ("composer", "composer")):
            vals = f.tags.get(tag)
            if vals:
                out[key] = str(vals[0]).strip()
        return {k: v for k, v in out.items() if v}
    except Exception:
        return {}


class UnreadableSource(ValueError):
    """來源檔無法解析。訊息要讓使用者看得懂，不是丟 Python 例外。"""


def probe_duration_ms(path: Path) -> int:
    """取得時長，順便驗證檔案真的能讀。

    ★不要讓 CalledProcessError 直接冒到使用者面前★
    批次跑 50 首時看到一整行 ffprobe 的參數陣列，完全看不出是哪裡出問題。
    副檔名對不代表內容對 —— 改副檔名的文字檔、下載到一半的檔案都會走到這裡。
    """
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        hint = detail[-1] if detail else "ffprobe 未提供原因"
        raise UnreadableSource(
            f"無法讀取「{path.name}」—— 檔案可能損毀、下載未完成，或內容與副檔名不符（{hint}）")
    out = proc.stdout.strip()
    if not out:
        raise UnreadableSource(f"「{path.name}」沒有可用的時長資訊，可能不是有效的音訊／影片檔")
    return int(float(out) * 1000)


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    """來源檔雜湊。用於工作區衝突判定（§4.2）。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


def has_video_stream(path: Path) -> bool:
    """來源是否真的有影像。

    ★內嵌封面也是一條 video 串流，必須排除★（2026-09-04 實測）
      帶專輯封面的 mp3／m4a／flac 在 ffprobe 眼中長這樣：

          Stream #0:1: Video: mjpeg, 600x600 (attached pic)

      只看 `codec_type=video` 的話，**任何一支有封面的 mp3 都會被判成
      「有影像的來源」** —— 這是極常見的情況（音樂軟體幾乎都會寫封面）。
      後果是整條 S2／S8 走錯分支：拿一張 600x600 的封面當視訊軌，
      成品只有一幀畫面。

      分辨的關鍵是 disposition 的 `attached_pic` 旗標：真影片是 0，
      封面是 1。逐條檢查，只要有任何一條非封面的視訊串流就算有影像。
    """
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v",
         "-show_entries", "stream_disposition=attached_pic",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout
    return any(line.strip() == "0" for line in out.splitlines())


def video_stream_info(path: Path) -> dict[str, Any]:
    """第一條真影像串流的 {codec, width, height}。沒有影像（純音訊）回空 dict。

    給「這首實際是什麼畫質」用（製作頁標示、模式一的編碼相容性提醒）。
    ★與 has_video_stream 同一個判準，排除內嵌封面★ 不然一支帶封面的 mp3
      會被記成「600p、mjpeg」。
    """
    from app.core.ffmpeg import first_video_stream  # noqa: PLC0415  （排除封面的判準在那裡，全專案一份）

    s = first_video_stream(path, "codec_name,width,height")
    if s is None:
        return {}
    return {"codec": str(s.get("codec_name") or ""),
            "width": int(s.get("width") or 0), "height": int(s.get("height") or 0)}


def extract_audio(src: Path, dst: Path) -> None:
    """抽出音軌為 WAV。**沿用來源取樣率**，不強制升到 48kHz（§4.4）。"""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src),
         "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", str(dst)],
        check=True,
    )


# ── 主流程 ────────────────────────────────────────────────────────────────
def run(src: Path | str, workspace_root: Path,
        report: Callable[[float, str], None] | None = None,
        *, meta_title: str | None = None,
        meta_artist: str | None = None,
        download_quality: str | None = None,
        download_kind: str | None = None,
        requality: bool = False,
        cancel: Any = None) -> dict[str, Any]:
    """執行 S1。回傳工作區路徑與中繼資料。

    `src` 可以是本機路徑，也可以是**線上影片連結** —— 後者先經 yt-dlp
    下載到暫存區（§4.2），再照本機檔案的流程走下去。

    `meta_title`／`meta_artist` 是**使用者在送出製作之前就確認過的**歌手
    與歌名（§4.2 的第 4 層）。有給就蓋掉所有推測，並直接標成高信心度 ——
    那三層推測存在的理由就是「沒有人告訴我們」，人說了就不必再猜。

    `download_quality` —— 線上來源要下載的畫質（download.QUALITIES）。
    `download_kind` —— "video"（內建）或 "audio"（只下載音樂）。
    `requality` —— 這一次**明確選了**畫質或下載內容（runner 依 `given` 判斷）。只有這時候
      做過的連結才會在畫質不同時重抓；沒選的話沿用工作區那份，不論它是什麼畫質
      —— 否則製作頁一次送好幾首時，畫面上那一個畫質會把每一首都重抓一遍
      （與 merge_spec「沒動過的欄位沿用」同一個原則）。
    """
    from app.core.pipeline.download import (  # noqa: PLC0415
        DEFAULT_KIND, DOWNLOAD_KINDS, LEGACY_QUALITY, download, is_url,
        normalize_quality, quality_label, source_key as url_source_key, staging_key)

    say = report or (lambda p, m: None)
    online: dict[str, Any] | None = None
    src_key = ""                      # 線上來源的穩定身分，本機檔案留空
    reuse_meta: dict[str, Any] | None = None
    # 依來源身分找到的既有工作區（見 find_existing_workspace）
    existing_dir: Path | None = None
    # 換畫質重抓時，工作區裡舊的 source.* 要換成新的（見下面複製那一段）
    replace_source = False
    want_q = normalize_quality(download_quality)
    want_kind = download_kind if download_kind in DOWNLOAD_KINDS else DEFAULT_KIND
    # 比對用的鍵：只要音樂是 "audio"（畫質不重要），影片是畫質
    want_key = staging_key(want_kind, want_q)
    label = lambda k: "只有音樂" if k == "audio" else quality_label(k)  # noqa: E731

    if isinstance(src, str) and is_url(src):
        src_key = url_source_key(src)
        # ★先問「這支影片是不是已經做過」再決定要不要下載★（2026-09-14）
        #   S9 會清掉下載暫存，所以同一個連結跑第二次原本必然重抓 ——
        #   但工作區裡的 `source.*` 就是當初那份檔案，拿來用即可。
        hit = find_workspace_by_source_key(Path(workspace_root), src_key)
        had_key = ""
        if hit is not None:
            had_key = staging_key(hit[1].get("download_kind") or DEFAULT_KIND,
                                  hit[1].get("download_quality") or LEGACY_QUALITY)
        if hit is not None and requality and had_key != want_key:
            # ╔══════════════════════════════════════════════════════════════╗
            # ║ ★★ 做過的連結換畫質：只換影片，不重跑 AI ★★（2026-10-08）    ║
            # ║                                                              ║
            # ║ 工作區照用（existing_dir），只把 source.* 換成新下載的那份。 ║
            # ║ ★source.wav 不重抽★ 每個畫質的音訊是同一條串流（實測都是     ║
            # ║ YouTube 的 251，見 download.format_args 的方框），重抽只會讓   ║
            # ║ S3 之後的檔案時間戳全部「過期」。畫質這個欄位登記在 S7       ║
            # ║ （PARAM_AFFECTS_STAGE）—— S7 要依新的格率重算掃描、S8 重壓。 ║
            # ╚══════════════════════════════════════════════════════════════╝
            existing_src, reuse_meta = hit
            existing_dir = existing_src.parent
            say(0, f"從「{label(had_key)}」改成「{label(want_key)}」，"
                   f"重新下載（人聲分離與對齊的結果照用）")
            online = download(src, Path(workspace_root), report=say,
                              quality=want_q, kind=want_kind, cancel=cancel)
            src = online["path"]
            replace_source = True
        elif hit is not None:
            existing_src, reuse_meta = hit
            existing_dir = existing_src.parent
            say(100, f"沿用既有工作區的來源檔：{existing_src.parent.name}")
            src = existing_src
        else:
            say(0, f"下載線上影片（{label(want_key)}）")
            online = download(src, Path(workspace_root), report=say,
                              quality=want_q, kind=want_kind, cancel=cancel)
            src = online["path"]

    src = Path(src)
    if not src.exists():
        raise FileNotFoundError(src)
    if src.suffix.lower() not in AUDIO_EXT | VIDEO_EXT:
        raise ValueError(f"不支援的副檔名：{src.suffix}")

    sha = sha256_of(src)
    # ★先認來源、再看名字★（2026-09-25，見 find_existing_workspace 的方框）
    #   本機檔案、以及原始檔已被清掉而重新下載的線上影片，都在這裡認出來。
    #   認出來就沿用那個工作區**確認過的歌手歌名**（第 0 層）—— 否則本機檔案
    #   每重送一次，使用者改正過的歌名就又被檔名推測蓋回去。
    if existing_dir is None:
        found = find_existing_workspace(Path(workspace_root), sha, src_key)
        if found is not None:
            existing_dir, reuse_meta = found
    meta = SongMeta(source_sha256=sha, source_file=str(src), source_key=src_key)

    # ★第 0 層：沿用既有工作區已經定好的中繼資料★（2026-09-14）
    #   走到這裡表示 src 是工作區裡的 `source.mkv` —— 拿它去做檔名解析
    #   只會得到「source」這種沒有意義的結果。而既有的 meta.json 不只有
    #   當初從 yt-dlp 拿到的正確歌手歌名，還可能包含**使用者在 Web UI
    #   手動修正過**的內容，那更不能被覆蓋掉。
    tags = {} if reuse_meta is not None else read_embedded_tags(src)
    if reuse_meta is not None:
        for k in ("title", "artist", "album", "lyricist", "composer",
                  "language", "meta_source", "meta_confidence", "download_quality",
                  "download_kind"):
            if (v := reuse_meta.get(k)) is not None:
                setattr(meta, k, v)
        meta.warnings = list(reuse_meta.get("warnings", []))
        meta.needs_manual_meta = bool(reuse_meta.get("needs_manual_meta", False))
    elif tags.get("title"):
        # 第 1 層：內嵌標籤
        for k, v in tags.items():
            setattr(meta, k, v)
        meta.meta_source = "embedded_tags"
    elif online and online["meta"]["title"]:
        # ★第 2 層：yt-dlp 的 info.json★（§4.2）
        #   線上來源才有這一層，而且它比從檔名猜準確得多 —— YouTube Music
        #   之類會直接給 track／artist 欄位。
        om = online["meta"]
        meta.title = str(om["title"])
        meta.artist = str(om["artist"])
        meta.album = str(om["album"])
        meta.meta_source = f"yt-dlp:{om['extractor']}" if om["extractor"] else "yt-dlp"
        # 有 track 欄位才算高信心；純靠影片標題拆出來的仍要人確認
        meta.meta_confidence = "high" if online["info"].get("track") else "low"
        if meta.meta_confidence == "low":
            meta.warnings.append(
                f"歌手／歌名取自影片標題（{om['title']}），"
                f"平台沒有提供結構化的曲目資訊，請確認是否正確")
    else:
        # 第 3 層：檔名解析
        artist, title, conf, rule = parse_filename_ex(src.stem)
        meta.artist, meta.title = artist, title
        meta.meta_source = "filename"
        meta.meta_confidence = conf
        if conf == "low":
            meta.warnings.append(
                # ★訊息要講清楚「猜了什麼」與「去哪改」★
                #   原文只說「請於 Web UI 確認」，但當時 Web UI 根本沒有可以
                #   確認的地方，而且沒說它究竟猜成哪個是歌手（2026-09-06 回報）。
                # ★原因要照實際用的規則講★（2026-10-02）舊版一律講「底線兩邊」，
                #   檔名裡根本沒有底線時也這樣講
                f"歌手／歌名是由檔名「{src.stem}」推測的：目前判定"
                f"歌手＝{meta.artist or '（空白）'}、歌名＝{meta.title}。"
                f"{_FILENAME_RULE_NOTE.get(rule, '')}"
                f"{'，並已去掉畫質標記與「完整版」「MV」之類的字樣' if filename_trimmed(src.stem, artist, title) else ''}"
                f"，若不對請在製作頁的進度區下方修正")

    # ★使用者確認過的優先於一切推測★（§4.2 第 4 層）
    #   放在三層推測之後、其餘流程之前 —— song_id、歌詞查詢、資訊卡、
    #   輸出檔名全都在下面，這一步蓋掉之後每一個都會拿到正確的值。
    if meta_title or meta_artist:
        if meta_title:
            meta.title = meta_title.strip()
        if meta_artist is not None:
            meta.artist = meta_artist.strip()
        meta.meta_source = "user_confirmed"
        meta.meta_confidence = "high"
        meta.needs_manual_meta = False
        # 那幾層推測留下的「請確認」警告，前提已經不成立了
        meta.warnings = [w for w in meta.warnings
                         if not is_meta_confirm_warning(w)]

    if not meta.title:
        meta.needs_manual_meta = True

    # ★名字跟這個工作區原本的不一樣了嗎★（2026-10-11）
    #   製作頁重送一首做過的歌、並在已選清單改了歌手／歌名時，上面那段會把
    #   meta.json 改成新名字 —— 但資訊卡（S7）、成品檔名（S8）、依名字查來的
    #   封面（S2）都已經做完，不重設的話**成品照舊是舊名字**而且不報錯。
    #   `meta_title` 不能登記在 PARAM_AFFECTS_STAGE：spec 裡的值與 meta.json
    #   可能不同步（`/api/jobs/{id}/meta` 只改 meta.json），拿 spec 比會誤判。
    #   ★以 meta.json 實際的前後值為準★，由 runner 照 `/meta` 端點同一套規則重設。
    names_changed = reuse_meta is not None and (
        (str(reuse_meta.get("title") or ""), str(reuse_meta.get("artist") or ""))
        != (meta.title or "", meta.artist or ""))

    meta.duration_ms = probe_duration_ms(src)

    if existing_dir is not None:
        # 認出來的工作區直接沿用 —— 目錄名（song_id）維持原樣，即使歌名改過：
        # 與 `/api/jobs/{id}/meta` 同一個規則，改歌名不搬目錄
        work_dir, reused = existing_dir, True
    else:
        song_id = make_song_id(meta, sha)
        work_dir, reused = resolve_workspace(workspace_root, song_id, sha, src_key)
    work_dir.mkdir(parents=True, exist_ok=True)

    # 這一次真的下載了 → 記下是哪個畫質（沿用工作區的來源檔時，上面第 0 層已經
    #   把原本的紀錄抄過來了；舊工作區沒有紀錄就維持空白 ＝ LEGACY_QUALITY）
    if online is not None:
        meta.download_quality = online.get("quality") or want_q
        meta.download_kind = online.get("kind") or want_kind

    # source.*：原檔複製，不轉碼
    source_copy = work_dir / f"source{src.suffix.lower()}"
    if replace_source:
        # ★先刪舊的再複製★ 新舊副檔名可能不同（webm→mkv），只覆寫同名檔的話
        #   舊的 source.webm 會留著，_ingest_from_workspace 之後可能撿到它。
        #   這是工作區裡的來源複本、剛下載的新檔就在暫存區 —— 直接刪不走回收桶。
        for old in work_dir.glob("source.*"):
            if old.suffix.lower() in MEDIA_EXT and old.suffix.lower() != ".wav":
                old.unlink()
    if not source_copy.exists():
        shutil.copy2(src, source_copy)
    vinfo = video_stream_info(source_copy)
    meta.video_codec = vinfo.get("codec", "")
    meta.video_height = vinfo.get("height", 0)

    # source.wav：供 S3／S4 使用
    wav = work_dir / "source.wav"
    if not wav.exists():
        extract_audio(source_copy, wav)

    (work_dir / "meta.json").write_text(
        json.dumps(asdict(meta), ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "online": bool(online),
        "song_id": work_dir.name,
        "work_dir": str(work_dir),
        "source": str(source_copy),
        "wav": str(wav),
        "has_video": has_video_stream(source_copy),
        "reused_workspace": reused,
        "names_changed": names_changed,
        "meta": asdict(meta),
    }
