"""線上影片下載（規格書 §4.2）—— YouTube／Bilibili 等，經 yt-dlp。

★不使用 GPU，也不 import torch★

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要先下載到 staging 再搬進工作區 ★★                              ║
║                                                                          ║
║ 工作區的目錄名是 `song_id`，而 `song_id` 由歌手／歌名決定（§4.2）——      ║
║ 但那些中繼資料要**下載完**才知道。先有雞還是先有蛋。                     ║
║                                                                          ║
║ 解法：先下到 `專案工作區/_下載暫存/<url 雜湊>/`，讀完 `info.json` 決定    ║
║ `song_id` 之後，再由 S1 把檔案搬進正式工作區。暫存目錄以 URL 的雜湊命名， ║
║ 所以**同一個連結重跑不會重新下載** —— 這對「下載失敗後重試」很重要，     ║
║ 不然每次重試都要重抓幾十 MB。                                            ║
╚══════════════════════════════════════════════════════════════════════════╝

yt-dlp 走**外部指令**而不是 Python 套件，理由與 ffmpeg 相同：它更新得很快
（網站一改版就要跟著更新），讓使用者用 `pip install -U yt-dlp` 或
`winget upgrade` 自行更新，比釘在 `pyproject.toml` 裡實際得多。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

URL_RE = re.compile(r"^https?://", re.IGNORECASE)

STAGING_DIRNAME = "_下載暫存"

# 下載格式。先要最好的影片＋最好的音訊，取不到就退而求其次拿單一檔。
# ★不強制轉檔★ 合併成 mkv 只是容器層的動作，不重新編碼 —— 與本專案
# 「原始音軌無損直通」的定位一致。
#
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 優先要 h264，不要讓 AV1 進到模式一的成品 ★★（2026-09-14 實測）        ║
# ║                                                                          ║
# ║ 原本是 `bv*+ba/b`（單純要最好的畫質），YouTube 於是給 AV1。**模式二**   ║
# ║ 會為了燒字幕重新編碼成 h264 所以沒事，但**模式一是 `-c:v copy` 直接封裝**║
# ║ —— AV1 就這樣原封不動進了成品。實測〈還可以愛嗎〉的模式一成品是        ║
# ║ `V_AV1` ＋ Opus，這個組合在電視、手機、車機上大多播不出來，而模式一的   ║
# ║ 定位正是「拿去 KTV 直接播」。                                            ║
# ║                                                                          ║
# ║ 所以第一順位改成明確指定 avc1（h264）。取不到才依序退回「任意最佳畫質」  ║
# ║ 與「單一檔」—— ★退路一定要留★ 有些來源根本沒有 h264 版本，為了編碼器   ║
# ║ 而讓整個下載失敗是本末倒置。                                             ║
# ╚══════════════════════════════════════════════════════════════════════════╝
FORMAT = "bv*+ba/b"
MERGE_FORMAT = "mkv"

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 下載畫質可選（2026-10-08 使用者要求）★★                               ║
# ║                                                                          ║
# ║ 原本寫死上面那個「avc1 優先」的格式字串，等於永遠拿 H.264 能給的最高畫質 ║
# ║ —— YouTube 的 H.264 最高只到 1080p，4K MV 也只拿得到 1080p；反過來想省   ║
# ║ 空間、只要 720p 也做不到。                                               ║
# ║                                                                          ║
# ║ 改用 yt-dlp 的格式排序（-S）而不是在 -f 裡寫一長串條件：                 ║
# ║   res:N        挑「不超過 N 的最高解析度」；全都超過時挑最接近的那個      ║
# ║   res          不設上限，挑最高解析度（「影片最高畫質」）                ║
# ║   vcodec:h264  ★同一個解析度下優先 H.264★ —— 保住上面那個方框的用意：  ║
# ║                1080p 以下一律拿得到 H.264，模式一的成品才放得進電視。    ║
# ║                                                                          ║
# ║ 實測（2026-10-08）：1080p 的 MV 選 1080／720／480 各得到 avc1 的         ║
# ║ 137／136／135；4K 影片選「最高畫質」得到 2160p **VP9**（YouTube 1080p 以 ║
# ║ 上沒有 H.264）、選 1080p 得到 avc1。★音訊在每一檔都是同一條 251★ ——     ║
# ║ 換畫質不會換到聲音，所以已經做好的人聲分離與對齊可以照用。               ║
# ║                                                                          ║
# ║ ★改版前的格式＝現在的 "1080"★ avc1 優先在 YouTube 上的實際效果就是       ║
# ║   「1080p 以下的最高畫質」。沒有畫質紀錄的舊工作區一律當成 1080，        ║
# ║   否則升級後每一首線上來源都會被判成「畫質不同」而整支重抓。             ║
# ╚══════════════════════════════════════════════════════════════════════════╝
QUALITIES: tuple[str, ...] = ("best", "2160", "1440", "1080", "720", "480", "360")
DEFAULT_QUALITY = "1080"
LEGACY_QUALITY = "1080"          # 改版前（沒有畫質紀錄）的下載，實際效果等於 1080
QUALITY_LABEL: dict[str, str] = {
    "best": "影片最高畫質", "2160": "2160p（4K）", "1440": "1440p（2K）",
    "1080": "1080p", "720": "720p", "480": "480p", "360": "360p",
}
# 暫存目錄裡記錄「這份下載是哪個畫質」的檔案。★只在暫存目錄★ 下載完 S1 會把
#   畫質寫進工作區的 meta.json（download_quality），那才是長期的紀錄。
_QUALITY_MARK = "quality.txt"


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 下載影片，或只下載音樂（2026-10-08 使用者要求）★★                     ║
# ║                                                                          ║
# ║ 只要音樂時走「純音訊來源」那條路：畫面由背景樣式合成（與 mp3 相同）。    ║
# ║ ★-x 抽出音軌、不重新編碼★ 拿到的是 .opus／.m4a，保證沒有影像軌 ——       ║
# ║   只下 bestaudio 的話，少數網站沒有獨立音訊時會退回含影像的單一檔。      ║
# ║ ★音訊與下載影片時的是同一條串流★（YouTube 都是 251），所以換來換去       ║
# ║   人聲分離與對齊照用（見 s1_ingest.run 的換畫質方框）。                 ║
# ╚══════════════════════════════════════════════════════════════════════════╝
DOWNLOAD_KINDS: tuple[str, ...] = ("video", "audio")
DEFAULT_KIND = "video"


def staging_key(kind: str | None, quality: str | None) -> str:
    """暫存目錄裡記下的「這份下載是什麼」：只要音樂是 audio，影片是畫質。"""
    return "audio" if kind == "audio" else normalize_quality(quality)


def normalize_quality(q: str | None) -> str:
    """不認得的值（打錯、舊版前端送來的）一律回內建值，不讓下載因此失敗。"""
    return q if q in QUALITIES else DEFAULT_QUALITY


def quality_label(q: str | None) -> str:
    return QUALITY_LABEL.get(q or "", str(q or ""))


def format_args(quality: str | None, kind: str | None = None) -> list[str]:
    """要給 yt-dlp 的格式參數（見上面兩個方框）。只要音樂時畫質不用。"""
    if kind == "audio":
        return ["-f", "ba/b", "-x"]
    q = normalize_quality(quality)
    res = "res" if q == "best" else f"res:{q}"
    return ["-f", FORMAT, "-S", f"{res},vcodec:h264"]


def video_heights(info: dict[str, Any]) -> list[int]:
    """這支影片有哪些解析度可下載（高到低、不重複）。給製作頁標「最高 1080p」用。

    ★只算有影像的格式★ 音訊格式的 height 是 None，故事板（storyboard，
      YouTube 的縮圖網格）的 vcodec 是 "none" 但有 height —— 兩種都要排除，
      否則一支 360p 的影片會因為一張 1080 高的縮圖網格被標成「最高 1080p」。
    """
    hs = set()
    for f in info.get("formats") or []:
        h, vc = f.get("height"), f.get("vcodec")
        if isinstance(h, int) and h > 0 and vc and vc != "none":
            hs.add(h)
    if not hs and isinstance(info.get("height"), int):
        hs.add(info["height"])
    return sorted(hs, reverse=True)

# yt-dlp 的進度行：`[download]  45.2% of 12.34MiB at 1.23MiB/s ETA 00:05`
_PROGRESS_RE = re.compile(r"\[download\]\s+([\d.]+)%")

# 每開始下載一個串流，yt-dlp 會先印 `[download] Destination: <檔名>`。
# DASH 來源會有兩行（影片軌一行、音訊軌一行）——這是判斷「換軌了」的依據。
_DESTINATION_RE = re.compile(r"\[download\]\s+Destination:")

# 下載階段在 S1 裡佔的進度區間，剩下的留給合併與後續處理。
_DL_START, _DL_END = 5.0, 90.0


# 403 自動重試（見 download() 的方框）：總共最多 3 次，中間等 3、8 秒
DOWNLOAD_ATTEMPTS = 3
RETRY_WAIT_S = (3, 8)


def _is_transient_403(tail: list[str]) -> bool:
    """這次失敗是不是 YouTube 暫時拒絕（403）。★「不是機器人」驗證不算★ 那種重試只會更糟。"""
    text = "\n".join(tail).lower()
    return "http error 403" in text and "not a bot" not in text


class DownloadError(RuntimeError):
    """下載失敗。訊息要讓使用者看得懂，不是丟一整段 yt-dlp 的 stderr。"""


def is_url(ref: str) -> bool:
    return bool(URL_RE.match(ref.strip()))


# 任何 `scheme://` 開頭
_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.-]*)://", re.IGNORECASE)
# 省略協定時，`/` 或 `?` 之前那一段必須長得像主機名：
# 全 ASCII、至少一個點、點後面是 2 個字母以上的 TLD，可帶埠號。
_BARE_HOST_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9.\-]*\.[A-Za-z]{2,}(?::\d+)?$")


def coerce_url(raw: str) -> str | None:
    """把字串收斂成可用的網址；格式上不成立就回 None。

    ★這支只管「格式」，不管它是不是檔案★ 在混了本機路徑的輸入裡要不要
      當成網址，由 `looks_like_bare_url()` 決定 —— 見那邊的說明。

    ★重疊的協定前綴要清掉★ 實際遇過 `https://https://www.youtube.com/…`
      （2026-09-15 使用者的佇列裡就有一筆）。那種字串送進 yt-dlp 只會得到
      「連不上該網站」，看起來像網路問題，其實是網址壞了。
      剝的時候**只記住第一個協定** —— 使用者真正想去的是那個。
    """
    rest = (raw or "").strip()
    if not rest:
        return None
    scheme = ""
    while (m := _SCHEME_RE.match(rest)):
        if not scheme:
            scheme = m.group(1).lower()
        rest = rest[m.end():]
    rest = rest.lstrip("/")                  # 協定相對網址：//example.com/…
    if scheme and scheme not in ("http", "https"):
        return None
    if not rest:
        return None
    return f"{scheme or 'https'}://{rest}"


def looks_like_bare_url(ref: str) -> bool:
    """在「混了本機路徑的輸入」裡，判斷這是不是省略協定的網址。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 這裡的判準必須比前端嚴格 ★★（2026-09-15）                         ║
    ║                                                                      ║
    ║ 製作頁那個是**專用的網址輸入框** —— 使用者已經表態「我要貼網址」，   ║
    ║ 所以只要看起來有主機名就補協定。但 CLI 的 `--input` 與 Web UI 送來   ║
    ║ 的清單是**混合的**：同一個參數可能是檔案、資料夾或網址。             ║
    ║                                                                      ║
    ║ 在這裡用同樣寬鬆的判準會把檔名吃掉：`song.mp3` 也有點，打錯一個字母 ║
    ║ 讓檔案找不到，就會被「好心地」補成 `https://song.mp3` 拿去下載 ——   ║
    ║ 使用者看到的會是下載失敗，而不是「找不到這個檔案」。                 ║
    ║                                                                      ║
    ║ 所以要有兩個證據才算：                                               ║
    ║   ① 含 `/` 或 `?` —— 純 `song.mp3` 不算（真的網址都有路徑或查詢）    ║
    ║   ② 主機那一段長得像主機名（全 ASCII、有點、TLD 兩字母以上）         ║
    ║      —— `folder/song.mp3` 的 `folder` 沒有點，`D:/歌/x.mp3` 的       ║
    ║      `D:` 也沒有，中文資料夾名更不會通過。                           ║
    ║                                                                      ║
    ║ ★而且呼叫端要先確認檔案不存在才問這一題★ 見 `collect_inputs()`。     ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    rest = (ref or "").strip()
    if not rest or is_url(rest):
        return False
    if "\\" in rest:                          # 反斜線只可能是 Windows 路徑
        return False
    rest = rest.lstrip("/")
    if not rest:
        return False
    head, sep, _ = rest.partition("/")
    if not sep:
        head, sep, _ = rest.partition("?")
        if not sep:
            return False                     # 沒有路徑也沒有查詢 —— 證據不足
    return bool(_BARE_HOST_RE.match(head))


# 只是追蹤／播放情境用的查詢參數，與「這是哪一支影片」無關。
# 留著它們會讓同一支影片產生不同的快取鍵 —— 於是整支重抓一遍。
_TRACKING_PARAMS = frozenset({
    "list", "start_radio", "index", "t", "si", "pp", "feature", "ab_channel",
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "spm_id_from", "vd_source", "from", "seid", "share_source", "app",
})


def probe_online_meta(url: str, *, timeout_s: float = 25.0) -> dict[str, Any] | None:
    """只抓中繼資料，**不下載影片**。拿不到就回 None。

    給「送出製作之前先確認歌手／歌名」用（見 `/api/probe-meta`）。一支
    5 分鐘的 MV 下載要十幾秒，但 `--skip-download` 只拿 info 通常 1–3 秒。

    ★拿不到不是錯誤★ 私人影片、年齡限制、網路不通都會走到這裡。呼叫端
      要能接受「猜不出來」—— 那時就讓使用者自己填，而不是擋住製作。
    """
    exe = _resolve_yt_dlp()
    cmd = [exe, "--no-playlist", "--no-warnings", "--skip-download",
           "--dump-single-json", url.strip()]
    try:
        # ★encoding="utf-8" 不可省★（Phase 1 鐵則）標題常含中文與 emoji
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=timeout_s)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return None
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return {"info": info, "meta": meta_from_info(info), "heights": video_heights(info)}


def normalize_url(url: str) -> str:
    """把網址收斂成「同一支影片＝同一個字串」。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 快取鍵不可以是使用者貼進來的原始網址 ★★（2026-09-07 實測）         ║
    ║                                                                      ║
    ║ 暫存目錄原本用 `sha256(原始網址)` 當名字。但同一支影片的網址有無數    ║
    ║ 種寫法 —— 從播放清單點進去會多 `&list=RD…&start_radio=1`、分享連結    ║
    ║ 是 `youtu.be/<id>?si=…`。雜湊全都不同。                               ║
    ║                                                                      ║
    ║ 實測結果：`_下載暫存` 裡有兩個目錄，`info.json` 的 `webpage_url`      ║
    ║ 完全一樣（`watch?v=L229QDxDakU`）—— **同一支影片被整個抓了兩次**。    ║
    ║                                                                      ║
    ║ 這裡把 youtu.be 短網址還原成 watch?v=、去掉追蹤參數、其餘參數排序，   ║
    ║ 讓「同一支影片」穩定對到同一個鍵。認不出來的網址就原樣沿用 ——        ║
    ║ 正規化失敗頂多是多抓一次，不該讓下載本身失敗。                        ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit  # noqa: PLC0415

    try:
        u = urlsplit(url.strip())
        if not u.scheme or not u.netloc:
            return url.strip()
        host = u.netloc.lower()
        host = host[4:] if host.startswith("www.") else host
        path = u.path

        if host in ("youtu.be", "m.youtu.be") and path.strip("/"):
            # 分享短網址 → 正規的 watch?v=
            host, path, query = "youtube.com", "/watch", [("v", path.strip("/"))]
        else:
            if host in ("m.youtube.com", "music.youtube.com"):
                host = "youtube.com"
            query = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=False)
                     if k not in _TRACKING_PARAMS]
            path = path.rstrip("/") or "/"

        query.sort()
        return urlunsplit(("https", host, path, urlencode(query), ""))
    except Exception:  # noqa: BLE001 — 認不出來就原樣用，不要讓下載失敗
        return url.strip()


def source_key(url: str) -> str:
    """線上來源的**穩定身分**。同一支影片永遠是同一個鍵。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 線上來源的身分不可以用「下載檔的 SHA256」★★（2026-09-14 實測）    ║
    ║                                                                      ║
    ║ `resolve_workspace()` 原本拿 `sha256_of(下載檔)` 判斷「是不是同一    ║
    ║ 首」。對本機檔案沒問題，但對線上影片**永遠成立不了**：yt-dlp 用      ║
    ║ ffmpeg 把影音軌合併成 mkv 時，SegmentUID 與 TrackUID 都是**隨機**    ║
    ║ 生成的。                                                             ║
    ║                                                                      ║
    ║ 實測同一支影片下載兩次：檔案都是 39,123,741 bytes，只有 **60 個      ║
    ║ byte 不同，全部落在 offset 221–817**（就是那幾個 UID），影音資料     ║
    ║ 一個位元組都沒差 —— 但 SHA256 完全不同。                             ║
    ║                                                                      ║
    ║ 後果：S9 會清掉下載暫存（省空間），於是同一個連結跑第二次要重抓，    ║
    ║ 重抓的檔案雜湊必然不同 → 判定成「不同版本」→ 開 `_2`、`_3`…         ║
    ║ **每次都重跑全部 AI**。實測白燒 93 秒 GPU、多佔 100 MB。            ║
    ║                                                                      ║
    ║ 正規化後的網址才是穩定的身分。這個鍵同時也是暫存目錄名，兩邊共用    ║
    ║ 同一個定義，不會各算各的。                                           ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()[:16]


def staging_dir(workspace_root: Path, url: str) -> Path:
    """這個影片專屬的暫存目錄。同一支影片永遠對到同一個目錄。"""
    return Path(workspace_root) / STAGING_DIRNAME / source_key(url)


def staging_root(workspace_root: Path) -> Path:
    return Path(workspace_root) / STAGING_DIRNAME


def scan_staging(workspace_root: Path, busy_keys: set[str] | None = None) -> list[dict[str, Any]]:
    """列出暫存區裡的每個目錄：影片標題、大小、以及它屬於哪一類。

    ★「還有沒有人要用它」的判準是工作區裡有沒有 `source.*`★
      有的話這份暫存就是純粹的重複（S1 是**複製**不是搬移），
      刪掉不會有任何損失。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 三類，不是兩類 ★★（2026-10-13 使用者回報「工作區只有 13 個，    ║
    ║                         卻顯示 33 個仍在用；清理按鈕按不下去」）       ║
    ║                                                                      ║
    ║ 舊版只分「重複（可清）」與「其他（一律當仍在用）」。實際上那 33 個    ║
    ║ **一個都沒有工作區在用** —— 工作區刪掉了的歌（〈青花瓷〉〈後來〉…）、  ║
    ║ 對齊評估跑完就刪的歌（台語、粵語那幾批）。它們是 yt-dlp 的下載，     ║
    ║ 隨時可以重新下載，卻永遠清不掉，1.2 GB 一直卡在那裡。                 ║
    ║   · 「已在工作區」  工作區有自己的 source.* 複本 → 重複，直接刪       ║
    ║   · 「needed」     ★真的還有人要用★：某個工作區的 source.* 被清掉了、 ║
    ║                   只剩這份（重壓要靠它）；或排隊中／製作中的工作要   ║
    ║                   用它（`busy_keys`，由呼叫端從佇列算）→ 不清         ║
    ║   · 「orphan」     沒有任何工作區在用 → 可以清（送資源回收桶，        ║
    ║                   之後要用會重新下載）                                ║
    ║ 判斷靠 meta.json 的 `source_key`（＝暫存目錄名，見 staging_dir）與     ║
    ║ `source_file`，不比檔名或大小。                                        ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    root = staging_root(workspace_root)
    if not root.is_dir():
        return []

    # ★用 meta.json 的 `source_file` 比對，不要比大小★
    #   S1 會把「這份工作是從哪個檔案來的」寫進 meta.json，線上來源那個
    #   路徑就指向暫存目錄。比大小看似可行，但同一支影片的不同畫質、
    #   或剛好同大小的兩支片都會誤判 —— 而誤判的代價是刪掉還在用的東西。
    #   ★而且工作區必須真的還有 `source.*`★ 光有 meta.json 不算：
    #   使用者可能刪過檔案，那時暫存這份就是唯一的副本，不可以清掉。
    claimed: set[str] = set()
    needed_keys: set[str] = set(busy_keys or ())
    needed_paths: set[str] = set()
    for d in Path(workspace_root).iterdir():
        if not d.is_dir() or d.name == STAGING_DIRNAME:
            continue
        mf = d / "meta.json"
        if not mf.is_file():
            continue
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        src = meta.get("source_file") or ""
        if any(f.suffix != ".wav" for f in d.glob("source.*")):
            if src:
                claimed.add(str(Path(src).resolve()).lower())
        else:
            # 正本不在了 → 暫存那份是這個工作區唯一的來源，還有用
            if meta.get("source_key"):
                needed_keys.add(meta["source_key"])
            if src:
                needed_paths.add(str(Path(src).resolve()).lower())

    out: list[dict[str, Any]] = []
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        files = [f for f in d.rglob("*") if f.is_file()]
        size = sum(f.stat().st_size for f in files)
        media = _find_media(d)
        title = ""
        info = next(iter(d.glob("*.info.json")), None)
        if info is not None:
            try:
                title = json.loads(info.read_text(encoding="utf-8")).get("title", "")
            except Exception:  # noqa: BLE001
                title = ""
        mpath = str(media.resolve()).lower() if media else ""
        dup = bool(media) and mpath in claimed
        needed = not dup and bool(files) and (d.name in needed_keys or mpath in needed_paths)
        out.append({
            "key": d.name,
            "title": title or (media.stem if media else ""),
            "bytes": size,
            "files": len(files),
            "empty": not files,
            "已在工作區": dup,
            "needed": needed,
            "orphan": bool(files) and not dup and not needed,
        })
    return out


def purge_staging(workspace_root: Path, keys: list[str] | None = None) -> dict[str, Any]:
    """刪除暫存目錄。`keys=None` 表示全部。回傳刪了幾個、釋出多少。"""
    root = staging_root(workspace_root)
    if not root.is_dir():
        return {"removed": [], "freed_bytes": 0}
    removed: list[str] = []
    freed = 0
    for d in sorted(root.iterdir()):
        if not d.is_dir() or (keys is not None and d.name not in keys):
            continue
        freed += sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        shutil.rmtree(d, ignore_errors=True)
        if not d.exists():
            removed.append(d.name)
    return {"removed": removed, "freed_bytes": freed}


def _find_media(d: Path) -> Path | None:
    """在暫存目錄裡找下載好的媒體檔（排除 .info.json 之類的附屬檔）。"""
    skip = {".json", ".txt", ".part", ".ytdl", ".webp", ".jpg", ".png", ".description"}
    files = [p for p in d.iterdir()
             if p.is_file() and p.suffix.lower() not in skip
             and not p.name.endswith(".info.json")]
    return max(files, key=lambda p: p.stat().st_size) if files else None


def _resolve_yt_dlp() -> str:
    exe = shutil.which("yt-dlp")
    if exe:
        return exe
    raise DownloadError(
        "找不到 yt-dlp —— 線上影片連結需要它。\n"
        "  安裝方式：pip install -U yt-dlp　或　winget install yt-dlp\n"
        "  裝好之後重新啟動本工具即可。")


# ── 影片標題清理（§4.2 第 2 層）────────────────────────────────────────────
#
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 影片標題直接拿去查歌詞一定查不到 ★★（2026-09-07 使用者回報）           ║
# ║                                                                          ║
# ║ 實測 `周杰倫 Jay Chou【一路向北 All the Way North】-Official Music Video`  ║
# ║ 這種再常見不過的華語 MV 標題，原本會原封不動被當成歌名，歌手則直接用      ║
# ║ 頻道名 —— 於是 LRCLIB 查詢變成                                            ║
# ║   track_name=「周杰倫 Jay Chou【一路向北…】-Official Music Video」        ║
# ║   artist_name=「周杰倫 Jay Chou」                                         ║
# ║ 一筆都搜不到，而那首歌在 LRCLIB 上明明存在（且有逐行時間戳）。            ║
# ║                                                                          ║
# ║ 實測各組合的搜尋結果：                                                    ║
# ║   一路向北 All the Way North ＋ 任何歌手 →  0 筆                          ║
# ║   一路向北 ＋ 周杰倫 Jay Chou            →  1 筆（時長還對不上）          ║
# ║   一路向北 ＋ 周杰倫                     → 20 筆，10 筆時長吻合 ✓         ║
# ║                                                                          ║
# ║ 所以兩件事都得做：**抓出括號裡的歌名**、**把「中文 English」拆開**。      ║
# ╚══════════════════════════════════════════════════════════════════════════╝

# 影片標題裡與曲目無關的字樣。順序無所謂，會整批移除。
_TITLE_NOISE = re.compile(
    r"(?:official\s*)?(?:music\s*video|lyric\s*video|visualizer|audio)"
    # ★單純的 official video 原本漏掉了★（2026-09-19）上一行要求後面接
    #   music／lyric video，所以 `(Official Video Karaoke)` 只會被清掉
    #   Karaoke，留下 `(Official Video)` 繼續污染查詢字串。
    r"|official\s*video"
    r"|official\s*mv|\bmv\b|\bhd\b|\b4k\b|\b1080p\b"
    r"|官方(?:完整)?(?:版|音樂錄影帶|mv)?|完整版|高清|高畫質|中文字幕|歌詞版"
    r"|動態歌詞|純享版|live\s*version",
    re.IGNORECASE)

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ KTV 版的標記：只在「括號裡」才清 ★★（2026-09-19）                     ║
# ║                                                                          ║
# ║ 這個工具的使用情境**就是做 KTV**，來源大量是「KTV 版」影片，而這些標記   ║
# ║ 原本一個都沒被清掉：                                                     ║
# ║   張遠 - 嘉賓 （繁體KTV字幕）  → 整串拿去查歌詞，三個來源全查無          ║
# ║   翁立友-堅持(官方KTV版)       → 只吃掉「官方」，留下 (KTV版)            ║
# ║                                                                          ║
# ║ ★但它不能放進 `_TITLE_NOISE`★ 那個是對整個標題做的全域替換 ——           ║
# ║   實測 `KTV之王 (官方MV)` 會被清成 `之王`，**把歌名吃掉了**。            ║
# ║   中文沒有詞邊界可用（`\b` 對中文無效），所以改成限定在括號內清：        ║
# ║   這類標記幾乎總是寫在括號裡，而括號內容被清空後本來就會整組移除。      ║
# ║                                                                          ║
# ║ ★寫成一整組而不是拆成「繁體」「KTV」「字幕」三個詞★ 逐詞比對會吃掉      ║
# ║   中間一段、留下孤兒字 —— 與 2026-09-13「高畫質版」留下「版」是同一種錯。║
# ╚══════════════════════════════════════════════════════════════════════════╝
_KTV_NOISE = re.compile(
    # ★「導唱」必須寫在同一組裡★ 舊寫法對 `KTV導唱字幕` 只吃掉 `KTV`，留下
    #   孤兒的「導唱字幕」撐住括號，整組就被當成歌名 —— 實測
    #   `楊哲-傷心醉歸暝【KTV導唱字幕】1080p HD` 的歌名變成「KTV導唱字幕」。
    #   這正是本區塊上面記過的「逐詞比對留下孤兒字」，與「高畫質版」留下
    #   「版」是同一種錯。
    r"(?:繁體|繁体|简体|簡體|中文)?\s*(?:ktv|卡拉\s*ok|karaoke)"
    r"\s*(?:導唱)?\s*(?:字幕|版本?)?"
    r"|伴奏版|消音版|導唱版|導唱字幕"
    # ★`MV首播` 也要整組吃掉★ `_TITLE_NOISE` 的 `\bmv\b` 對中文無效：
    #   `\b` 是依 `\w` 判定的，而中文字算 `\w`，所以 `V` 與「首」之間
    #   **不是**詞邊界 —— `【MV首播】` 一個字都沒被清掉，整組成了歌名
    #   （實測 `【MV首播】楊哲-若是有一天(官方完整版MV)HD`）。
    #   ★只清一半都不夠★ 單清 `MV` 會剩「首播」、單清「首播」會剩 `MV`，
    #   兩者都足以讓 `_is_hollow` 判定「這組括號還有內容」而整組保留。
    r"|(?:mv|官方)?\s*(?:首播|搶先聽|先聽)",
    re.IGNORECASE)

# 華語 MV 慣用【歌名】把歌名括起來；也收 []、《》、「」
_BRACKET = re.compile(r"[【\[《「]([^】\]》」]+)[】\]》」]")

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 『…』整組移除：那是宣傳標語，不是曲目資訊 ★★（2026-09-20）           ║
# ║                                                                          ║
# ║ 華語 MV 很愛在標題塞一句歌詞當標語：                                     ║
# ║   王宇宙Leto⧸喬浚丞『若是晨風還沒來，晚風也可吹入懷』【動態歌詞】        ║
# ║ 這一段帶進查詢字串，六種歌詞來源全部查無。                               ║
# ║                                                                          ║
# ║ ★為什麼敢整組刪，而 `「」` 不行★ `「」` 是華語 MV 標歌名的慣用括號       ║
# ║   （已收在 `_BRACKET` 裡）；`『』` 是它的內層引號，用來標歌名的情況      ║
# ║   極少，幾乎清一色是標語。                                               ║
# ╚══════════════════════════════════════════════════════════════════════════╝
_SLOGAN = re.compile(r"『[^』]*』")

# 「歌名 - 歌手」／「歌手 - 歌名」的破折號。
# ★兩側必須有空白★ 否則 `Jay-Z`、`X-JAPAN`、`Re:Zero-` 都會被切開。
_DASH_SPLIT = re.compile(r"\s+[-–—]\s+")

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 不帶空白的連字號：只在「兩側都是漢字」時才拆 ★★（2026-09-29）        ║
# ║                                                                          ║
# ║ 華語唱片公司的頻道大量使用 `歌手-歌名` 這種不帶空白的寫法（實測豪記      ║
# ║ 唱片整個頻道都是），而 `_DASH_SPLIT` 刻意要求兩側有空白，所以這種標題    ║
# ║ 從來沒被拆開 —— 歌名變成「楊哲-若是有一天」，歌手退回頻道名。            ║
# ║                                                                          ║
# ║ ★限定兩側皆為漢字，就不會誤傷 `Jay-Z`、`X-JAPAN`、`R-指定`★              ║
# ║   那正是 `_DASH_SPLIT` 當初要求空白的原因。這裡用「漢字」條件取代        ║
# ║   「空白」條件，兩條規則互不干擾 —— 帶空白的照舊優先處理。               ║
# ╚══════════════════════════════════════════════════════════════════════════╝
_CJK_DASH = re.compile(r"(?<=[㐀-鿿])\s*[-–—]\s*(?=[㐀-鿿])")

# 多位歌手的分隔符 —— 只會出現在「歌手」那一側。
# ★不要收逗號★ 歌名本身就可能有：`愛我別走 Love me,don't go`。
_ARTIST_HINT = re.compile(r"[/⧸&、]|\bfeat\.?|\bft\.?", re.IGNORECASE)


def _split_by_dash(left: str, right: str) -> tuple[str, str]:
    """破折號兩側，判斷哪邊是歌名。回傳 (歌名, 歌手)。

    ★字面上分不出「歌名 - 歌手」與「歌手 - 歌名」★ 兩種在華語 YouTube 都
    很常見，所以先找線索、都沒有才用預設，並一律維持 `meta_confidence: low`
    交給使用者確認（§4.2）。
    """
    # ① 多位歌手的分隔符只會在歌手那側
    l_art, r_art = bool(_ARTIST_HINT.search(left)), bool(_ARTIST_HINT.search(right))
    if r_art != l_art:
        return (left, right) if r_art else (right, left)

    # ② 括號別名只會在歌名那側（`若月亮沒來 (若是月亮還沒來)`）
    l_alias = bool(_BRACKET_PAIR.search(left))
    r_alias = bool(_BRACKET_PAIR.search(right))
    if l_alias != r_alias:
        return (left, right) if l_alias else (right, left)

    # ③ 沒有線索 → 預設「歌手 - 歌名」（`張遠 - 嘉賓`、`Jay-Z - 99 Problems`）
    return right, left

# 兩側常見的分隔／殘留符號
_TRIM = " -–—_|·・~〜/\\"

# 一組括號（含內容）。用來判斷雜訊清完後這組括號還剩不剩東西。
_BRACKET_PAIR = re.compile(r"[（(\[【]([^）)\]】]*)[）)\]】]")

# 括號內部的分隔與標點 —— 判斷「還剩什麼」時不算數。
_INNER_PUNCT = re.compile(r"[\s\-–—_|·・~〜/\\.,，、:：]")

# ★雜訊詞被移除後留下的「孤兒字」★
#   `_TITLE_NOISE` 是逐詞比對，遇到「高畫質版」只吃掉「高畫質」，「版」會留下來。
#   這些字單獨存在時不帶任何曲目資訊，卻足以讓括號不再是空殼。
#   ★只收「單獨出現才沒意義」的字★ 像「國」「粵」「現」「場」都不放進來——
#   `(國語版)`、`(現場版)` 是真的有資訊的，誤刪會讓不同版本混為一談。
_ORPHAN_CHARS = set("版片本中文字幕歌詞完整官方高清畫質")


def _is_hollow(inner: str) -> bool:
    """這組括號在雜訊清完後，是不是已經沒有實質內容了。

    空字串算空殼（維持舊行為），只剩孤兒字也算 —— 例如 `( 版 )`。
    只要出現任何一個不在 `_ORPHAN_CHARS` 裡的字元（數字、英文、其他中文），
    就視為有資訊、整組保留。
    """
    core = _INNER_PUNCT.sub("", inner)
    return all(ch in _ORPHAN_CHARS for ch in core)      # 空字串 → all() 為 True


def _inner_noise(inner: str) -> str:
    """括號**內部**才清的雜訊。回傳清理後的內容。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼要獨立成函式 ★★（2026-09-29）                               ║
    ║                                                                      ║
    ║ 這組規則原本只寫在 `_tidy()` 的 lambda 裡，靠 `_BRACKET_PAIR` 找到    ║
    ║ 括號才會套用。但 `clean_video_title` 步驟 ② 傳給 `_tidy()` 的是       ║
    ║ **括號內容本身** —— 括號已經被 `_BRACKET` 剝掉了，於是那條路上        ║
    ║ `_KTV_NOISE` **從來沒有生效過**。                                    ║
    ║                                                                      ║
    ║ 實測後果：`【KTV導唱字幕】`、`【MV首播】` 整組被當成歌名，歌手則退    ║
    ║ 回頻道名。`張遠 - 嘉賓（繁體KTV字幕）` 之所以一直是對的，只是因為     ║
    ║ 它走的是步驟 ③（`_tidy(title)`，括號還在字串裡）。                   ║
    ║                                                                      ║
    ║ ★括號內可以連 `_TITLE_NOISE` 一起套★ 括號裡是附註、不是歌名；而       ║
    ║   `\\bmv\\b` 這類帶詞邊界的規則在整串裡碰到中文就失效（中文字算       ║
    ║   `\\w`，所以 `版MV`、`MV首播` 都不成立），單獨對括號內容套一次才     ║
    ║   抓得到。`(國語版)`、`(若是月亮還沒來)` 不含雜訊詞，原樣保留。       ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    return _TITLE_NOISE.sub("", _KTV_NOISE.sub("", inner))


def _tidy(s: str) -> str:
    """移除雜訊詞，並收掉因此留下的空括號與多餘空白。"""
    s = _TITLE_NOISE.sub("", s)
    # ★空括號的判準不能只看「內容全是空白」★
    #   `(官方完整 HD 高畫質版 MV)` 清掉雜訊後剩下 `( 版 )`，舊判準要求括號內
    #   全是空白，於是這組括號被原樣保留、污染了查歌詞用的字串。
    #   2026-09-13 實測：帶著 `( 版 )` 去 LRCLIB 查〈那些你很冒險的夢〉→ 查無；
    #   把這組括號拿掉 → 28 行。整首歌就卡在 S5 做不完。
    # KTV 版的標記只在括號內清（見 _KTV_NOISE 的方框）—— 清完若整組空了，
    # 下面的 _is_hollow 會把括號一起收掉。
    s = _BRACKET_PAIR.sub(
        lambda m: m.group(0).replace(m.group(1), _inner_noise(m.group(1))), s)
    s = _BRACKET_PAIR.sub(lambda m: "" if _is_hollow(m.group(1)) else m.group(0), s)
    return re.sub(r"\s{2,}", " ", s).strip(_TRIM)


def tidy_name(s: str) -> str:
    r"""去掉雜訊詞（完整版、MV、官方、高畫質…）與因此留下的空括號。給「本機檔名」用。

    ★重複到不再變為止★（2026-10-02 使用者回報〈愛笑的眼睛〉）`_TITLE_NOISE` 的
      `mv` 在中文後面不成立（中文字算 `\w`，「版」與「M」之間不是詞邊界），
      所以「完整版MV」一次只清得掉「完整版」；拿掉之後「MV」前面變成空白，
      第二次才清得掉。括號裡的「(官方完整版MV)」同理。
    ★底線當成空白★ 下載工具常拿底線代替空白；它又算 `\w`，留著的話 `_MV` 的
      詞邊界一樣不成立。
    """
    s = s.replace("_", " ")
    for _ in range(4):
        t = _tidy(s)
        if t == s:
            break
        s = t
    return s


def clean_video_title(title: str, uploader: str = "") -> tuple[str, str]:
    """把影片標題拆成 (歌名, 歌手)。拆不出來就原樣回傳。

    只做「一定安全」的清理 —— 拆錯了比不拆更糟，所以括號抓不到就不硬猜，
    留給後面的候選重試（見 `lrclib._search`）與使用者確認（§4.2）。
    """
    # ① 先拿掉宣傳標語 —— 它會擋在歌名與歌手中間，讓下面每一步都判錯
    title = _SLOGAN.sub(" ", title).strip(_TRIM)

    # ② 括號內是歌名，括號前通常是歌手（沒有就退回頻道名）
    #    ★要遍歷所有括號，不能只看第一組★（2026-09-20）
    #      `… 『…』【動態歌詞】` 的第一組是 **【動態歌詞】** —— 清完是空的，
    #      舊寫法就這樣把空字串當歌名，然後退回**沒清理過**的整串標題。
    for m in _BRACKET.finditer(title):
        # ★括號已被剝掉，所以要自己套括號內的規則★（見 _inner_noise）
        song = _tidy(_inner_noise(m.group(1)))
        if not song or _is_hollow(song):
            continue                    # 整組都是雜訊，換下一組
        who = _tidy(title[:m.start()]) or _tidy(uploader)
        return song.strip(), who.strip()

    # ③ 沒有可用的括號 —— 先整體清乾淨，再試「歌名 - 歌手」
    body = _tidy(title)
    parts = _DASH_SPLIT.split(body, maxsplit=1)
    if len(parts) == 2 and all(p.strip(_TRIM) for p in parts):
        # ★拆開本身就比黏成一串好得多★ `lrclib._variants()` 只拆
        #   「中文 English」，不會處理破折號 —— 黏著歌手的歌名一定查無。
        song, who = _split_by_dash(parts[0].strip(_TRIM), parts[1].strip(_TRIM))
        return song, who

    # ④ 還是沒拆開 —— 試不帶空白的「歌手-歌名」（見 _CJK_DASH）
    #    ★排在帶空白的版本之後★ 有空白時語意更明確，不該被這條搶走。
    parts = _CJK_DASH.split(body, maxsplit=1)
    if len(parts) == 2 and all(p.strip(_TRIM) for p in parts):
        return _split_by_dash(parts[0].strip(_TRIM), parts[1].strip(_TRIM))

    return (body or title).strip(_TRIM), _tidy(uploader).strip()


def meta_from_info(info: dict[str, Any]) -> dict[str, str | int]:
    """把 yt-dlp 的 info.json 對映成本專案的中繼資料（§4.2 第 2 層）。

    ★`track`／`artist` 優先於 `title`／`uploader`★
      YouTube Music 與部分平台會提供結構化的曲目資訊，那比從影片標題猜
      準確得多。一般影片沒有這些欄位，才退回標題與上傳者。
    """
    title = (info.get("track") or info.get("title") or "").strip()
    artist = (info.get("artist") or info.get("creator")
              or info.get("uploader") or "").strip()
    # 「歌手 - 歌名」形式的標題，在沒有 track 欄位時拆開會準一些
    if not info.get("track") and " - " in title:
        left, right = title.split(" - ", 1)
        if not info.get("artist"):
            artist, title = left.strip(), right.strip()
    # ★沒有結構化曲目資訊時，標題要清過才能拿去查歌詞★（見 clean_video_title）
    if not info.get("track"):
        title, artist = clean_video_title(title, artist)
    return {
        "title": title,
        "artist": artist,
        "album": (info.get("album") or "").strip(),
        "duration_ms": int(float(info.get("duration") or 0) * 1000),
        "webpage_url": info.get("webpage_url") or "",
        "extractor": info.get("extractor_key") or info.get("extractor") or "",
    }


def _staged_quality(d: Path) -> str:
    """暫存目錄裡那份下載是什麼（audio 或畫質）。沒有紀錄（改版前下載的）當成 LEGACY_QUALITY。"""
    try:
        q = (d / _QUALITY_MARK).read_text(encoding="utf-8").strip()
    except OSError:
        return LEGACY_QUALITY
    return q if q in QUALITIES or q == "audio" else LEGACY_QUALITY


def _staged_label(key: str) -> str:
    return "只有音樂" if key == "audio" else quality_label(key)


def _clear_staged(d: Path) -> None:
    """清掉暫存目錄裡上一份下載（換畫質重抓之前）。

    ★這裡是快取，不是使用者的資料★ 暫存目錄本來就會被 S9 清掉、隨時能重抓，
      所以直接刪、不走資源回收桶（與 purge_staging 同一個判準，見 trash.py）。
      工作區裡的 source.* 不在這裡，不會被碰到。
    """
    for p in list(d.iterdir()):
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass        # 刪不掉的（被別的程式開著）留著，yt-dlp 會另取檔名


def download(url: str, workspace_root: Path,
             report: Callable[[float, str], None] | None = None,
             *, quality: str | None = None, kind: str | None = None,
             cancel: Any = None) -> dict[str, Any]:
    """下載 `url`。回傳 {path, info, meta, reused, quality, kind}。

    `cancel`：threading.Event（runner 的取消旗標）。設了就停掉 yt-dlp、丟 JobCancelled ——
    ★403 自動重試的等待也要能被打斷★（2026-10-22 code-review）原本是 time.sleep，按了取消
    還要等完 3／8 秒、再多跑一輪下載才停。

    `kind` 是 "video"（內建）或 "audio"（只下載音樂，見 DOWNLOAD_KINDS 的方框）。

    `quality` 是 QUALITIES 之一（None／不認得的 ＝ DEFAULT_QUALITY），見 format_args。
    已經下載過、而且**是同一個畫質**就直接沿用，不重抓；畫質不同就清掉重抓 ——
    只看「有沒有檔案」的話，換了畫質拿到的還是上一次那份，畫面上卻寫著新的畫質。
    """
    say = report or (lambda p, m: None)
    url = url.strip()
    quality = normalize_quality(quality)
    kind = kind if kind in DOWNLOAD_KINDS else DEFAULT_KIND
    want = staging_key(kind, quality)
    d = staging_dir(workspace_root, url)
    d.mkdir(parents=True, exist_ok=True)

    info_path = next(iter(d.glob("*.info.json")), None)
    existing = _find_media(d)
    if existing and info_path:
        if _staged_quality(d) == want:
            say(100, f"沿用已下載的檔案：{existing.name}")
            info = json.loads(info_path.read_text(encoding="utf-8"))
            return {"path": existing, "info": info, "meta": meta_from_info(info),
                    "reused": True, "quality": quality, "kind": kind}
        say(1, f"暫存的下載是 {_staged_label(_staged_quality(d))}，"
               f"改抓 {_staged_label(want)}")
        _clear_staged(d)
    elif existing or info_path:
        # 只剩一半（上次中斷）：清掉重來，免得 _find_media 撿到殘缺的檔案
        _clear_staged(d)

    exe = _resolve_yt_dlp()
    say(2, f"解析連結（{_staged_label(want)}）")
    cmd = [
        exe, "--no-playlist", "--no-warnings", "--newline",
        "--write-info-json",
        *format_args(quality, kind),
        # 合併影音軌才需要指定容器；只要音樂時是 -x 抽出音軌，不合併
        *([] if kind == "audio" else ["--merge-output-format", MERGE_FORMAT]),
        "-o", str(d / "%(title).150B.%(ext)s"),
        url,
    ]
    # ★encoding="utf-8" 不可省★（Phase 1 鐵則）影片標題常含中文與 emoji，
    #   在 cp950 的 Windows 上讀 stdout 會直接拋 UnicodeDecodeError。
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 403 自動重試（2026-10-20 使用者回報）★★                           ║
    # ║                                                                      ║
    # ║ YouTube 偶爾會拒絕一次下載（HTTP 403），隔幾秒再抓就好 —— 同一批的    ║
    # ║ 另一首照常下載；失敗的那支在暫存區用同一個指令重抓也成功了。yt-dlp    ║
    # ║ 已經是最新穩定版，原本的訊息叫人「更新 yt-dlp」是錯的方向。          ║
    # ║ 所以 403 自動重試（等 3、8 秒，總共最多 3 次）：重跑會重新解析網頁、   ║
    # ║ 拿新的串流網址；已下載一半的 .part 檔 yt-dlp 會接著續傳。             ║
    # ║ ★進度不倒退★ 重試時進度停在原處（say 取最高值），只換說明文字。      ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    high = [0.0]
    orig_say = say

    def say(p: float, m: str) -> None:  # noqa: F811 — 包一層：進度只升不降
        high[0] = max(high[0], p)
        orig_say(high[0], m)

    def _run_ytdlp() -> tuple[int, list[str]]:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", bufsize=1)
        tail: list[str] = []
        assert proc.stdout is not None

        # ╔══════════════════════════════════════════════════════════════════════╗
        # ║ ★★ 進度必須單調遞增 ★★（2026-09-14 實測）                            ║
        # ║                                                                      ║
        # ║ DASH 來源的影片軌與音訊軌是**分開下載**的，yt-dlp 對**每一軌**都從   ║
        # ║ 0% 印到 100%。原本直接把百分比映射到 5–90%，於是使用者看到進度條跑   ║
        # ║ 到 90% 之後**倒退回 5%** 再跑一次 —— 看起來像卡住重來。              ║
        # ║                                                                      ║
        # ║ 改成把 5–90% 這段切成兩半分給兩軌：第 1 軌 5→47.5%、第 2 軌          ║
        # ║ 47.5→90%。第 3 軌以後（罕見）沿用第 2 軌的區間，寧可停著不動也      ║
        # ║ **絕不倒退**。只有一軌時（`/b` 退路）會停在 47.5% 再跳到完成，       ║
        # ║ 那是可接受的跳躍 —— 倒退才是會讓人以為壞掉的那種。                   ║
        # ╚══════════════════════════════════════════════════════════════════════╝
        span = (_DL_END - _DL_START) / 2
        track = 0                               # 已經看到幾個串流

        for line in proc.stdout:
            if cancel is not None and cancel.is_set():
                proc.kill()
                proc.wait()
                raise JobCancelled("使用者已取消")
            line = line.rstrip()
            tail.append(line)
            del tail[:-40]                      # 只留最後 40 行供錯誤回報
            if _DESTINATION_RE.search(line):
                track += 1
                continue
            m = _PROGRESS_RE.search(line)
            if m:
                # 第 N 軌吃第 N 段區間；夾在 1 以內讓第 3 軌以後不會衝出 90%
                base = _DL_START + min(max(track - 1, 0), 1) * span
                say(base + float(m.group(1)) / 100 * span, "下載中")
            elif line.startswith("[Merger]"):
                say(92, "合併影音軌")
            elif line.startswith("[info]"):
                say(4, "取得影片資訊")
        proc.wait()
        return proc.returncode, tail

    from app.core.models import JobCancelled  # noqa: PLC0415  （避免頂層循環匯入）

    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        rc, tail = _run_ytdlp()
        if rc == 0:
            break
        if attempt < DOWNLOAD_ATTEMPTS and _is_transient_403(tail):
            wait = RETRY_WAIT_S[attempt - 1]
            say(high[0], f"YouTube 暫時拒絕下載（403），{wait} 秒後自動重試"
                         f"（第 {attempt + 1}／{DOWNLOAD_ATTEMPTS} 次）")
            # cancel.wait 會在按下取消的那一刻就回來（回 True）
            if cancel is not None and cancel.wait(wait):
                raise JobCancelled("使用者已取消")
            if cancel is None:
                time.sleep(wait)
            continue
        raise DownloadError(_friendly_error(url, tail, attempts=attempt))

    media = _find_media(d)
    info_path = next(iter(d.glob("*.info.json")), None)
    if media is None or info_path is None:
        raise DownloadError(
            f"yt-dlp 回報成功，但在 {d} 找不到下載結果。\n"
            f"  這通常代表該連結沒有可下載的影音串流。")

    info = json.loads(info_path.read_text(encoding="utf-8"))
    # ★下載成功之後才寫★ 寫在前面的話，中途失敗會留下「這是 720p」的紀錄
    #   配上上一份的檔案（或什麼都沒有）
    try:
        (d / _QUALITY_MARK).write_text(want, encoding="utf-8")
    except OSError:
        pass        # 寫不進去只是下次會重抓，不影響這一次
    say(95, f"下載完成：{media.name}")
    return {"path": media, "info": info, "meta": meta_from_info(info), "reused": False,
            "quality": quality, "kind": kind}


def _friendly_error(url: str, tail: list[str], attempts: int = 1) -> str:
    """把 yt-dlp 的輸出翻成使用者看得懂的一句話。

    ★不要直接把整段 stderr 丟給使用者★ 批次跑 20 個連結時，看到一整片
      yt-dlp 的內部訊息完全分不出是「影片被刪了」還是「網路斷了」。
    """
    text = "\n".join(tail)
    lowered = text.lower()
    # ★403 多半是 YouTube 暫時拒絕★（2026-10-20）download() 已經自動重試過；還是不行時
    #   講實話：隔一段時間再按「重試」，而不是叫人更新已經是最新版的 yt-dlp。
    #   （「不是機器人」那種 403 交給下面那條，訊息不同）
    if "http error 403" in lowered and "not a bot" not in lowered:
        tried = f"已經自動重試 {attempts} 次，" if attempts > 1 else ""
        return (f"YouTube 暫時拒絕下載（403）。這通常是暫時的：{tried}"
                f"隔幾分鐘再到批次佇列按「↻ 重試所有失敗」就好\n  連結：{url}"
                + _update_hint("如果每支影片都這樣、而且持續好幾天，才可能是 yt-dlp 需要更新"))
    hints = [
        ("private video", "這是私人影片，需要登入才能存取"),
        # ★「video unavailable」配不到 YouTube 最常見的那句★（2026-09-14 實測）
        #   yt-dlp 實際輸出的是「This video **is** unavailable」——中間多一個
        #   is，子字串比對永遠不成立。於是「影片被刪掉」這個最常見的情況一路
        #   掉到最後的泛用訊息，反過來建議使用者「更新 yt-dlp 通常就能解決」，
        #   把人帶往完全錯誤的方向。兩種寫法都列，新舊版 yt-dlp 都吃得到。
        ("video is unavailable", "影片無法觀看（可能已刪除或被設為私人）"),
        ("video unavailable", "影片無法觀看（可能已刪除或被設為私人）"),
        ("no longer available", "這支影片已經不存在了"),
        ("has been removed", "這支影片已被移除"),
        ("account associated with this video has been terminated",
         "上傳者的帳號已被停權，影片跟著下架了"),
        ("members-only", "這是會員限定影片"),
        ("sign in to confirm your age", "這是年齡限制影片，需要登入"),
        # ★「不是機器人」要排在「sign in to confirm」前面★ YouTube 的原文是
        #   「Sign in to confirm you're not a bot」—— 讓上一條先配到的話，會把
        #   「短時間抓太多次被擋」講成「要登入」，使用者就往錯的方向去處理。
        ("not a bot", "YouTube 要求驗證「不是機器人」（通常是短時間下載太多次）。"
                      "先更新 yt-dlp；仍不行就隔一段時間再試", True),
        ("sign in to confirm", "平台要求登入驗證才能下載"),
        ("unsupported url", "yt-dlp 不支援這個網站的連結"),
        ("is not a valid url", "這不是有效的網址"),
        ("http error 404", "連結指向的內容不存在（404）"),
        ("unable to download webpage", "連不上該網站，請檢查網路"),
        # ★以下幾種幾乎都是「yt-dlp 太舊」★（2026-09-24）YouTube 幾週就改一次播放器，
        #   舊版解不開新的簽章、找不到格式。這時最有效的一步就是更新。
        ("nsig extraction failed", "yt-dlp 太舊了，解不開 YouTube 新版的播放簽章", True),
        ("signature extraction failed", "yt-dlp 太舊了，解不開 YouTube 新版的播放簽章", True),
        ("requested format is not available", "找不到指定的影音格式（網站改版、yt-dlp 可能太舊）", True),
        ("no video formats found", "找不到可下載的影音串流（網站改版、yt-dlp 可能太舊）", True),
        ("unable to extract", "yt-dlp 解析不了這個網頁（網站改版、yt-dlp 可能太舊）", True),
        ("geo restricted", "此影片有地區限制"),
    ]
    for needle, msg, *outdated in hints:
        if needle in lowered:
            return f"{msg}\n  連結：{url}" + (_update_hint() if outdated else "")
    last = next((l for l in reversed(tail) if l.strip().startswith("ERROR")), "")
    return (f"下載失敗：{url}\n"
            f"  {last or (tail[-1] if tail else 'yt-dlp 沒有提供原因')}"
            + _update_hint("若是網站改版導致，更新 yt-dlp 通常就能解決"))


def _update_hint(lead: str = "先更新 yt-dlp 再試") -> str:
    """更新 yt-dlp 的建議 —— 兩個入口都講：Web UI 的按鈕、與可以直接貼的指令。

    ★指令依「實際在用的那一份是怎麼裝的」給★（見 ytdlp_tool）。寫死
      `pip install -U yt-dlp` 的話，對 winget 或官方執行檔的使用者是錯的，
      對「有兩個 Python」的人則會更新到沒在用的那一份。
    """
    from app.core import ytdlp_tool  # noqa: PLC0415 — 只在出錯時才需要

    try:
        cmd = ytdlp_tool.active_manual_command()
    except Exception:  # noqa: BLE001 — 給建議的地方不能再拋一次錯
        cmd = "pip install -U yt-dlp"
    return (f"\n  → {lead}：到「設定」頁的 yt-dlp 區塊按「檢查新版」，"
            f"或在終端機執行 {cmd}")
