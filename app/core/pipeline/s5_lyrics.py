"""S5｜歌詞取得（規格書 §4.6）。

不使用 GPU（ASR 來源除外，那條會派給子行程），在父行程直接執行。

三種來源由使用者選擇（`--lyrics-source`）：
  auto    自動線上搜尋 —— LRCLIB → 魔鏡／KKBOX／網易雲，依序降級
  manual  貼上文字或匯入 .lrc/.srt/.txt
  asr     AI 語音辨識（Phase 2 後段）

★降級鏈鐵則★：任一來源失敗（HTTP 錯誤、解析失敗、被擋、時長對不上）
**自動換下一個，不拖垮主流程**。全部失敗才落到 ASR。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from app.core.lyrics.base import LyricsProvider
from app.core.lyrics.lrclib import LrclibProvider
from app.core.lyrics.mojim import MojimProvider
from app.core.lyrics.qqmusic import QqMusicProvider
from app.core.lyrics.manual import ManualProvider
from app.core.models import Gap, LyricsDoc
from app.core.fsutil import atomic_write_text

# 間奏門檻。gap 達此長度才記入 gaps[] 並可顯示倒數提示燈（§4.7）
DEFAULT_MIN_GAP_MS = 5000


# config.yaml 沒寫 providers 時的預設順序。
# ★順序就是降級順序★ LRCLIB 有逐行時間戳且合規，永遠排第一；
#   QQ 音樂多半也有時間戳；魔鏡只有純文字，排最後。
SCRAPER_IDS = ("qqmusic", "mojim")       # 爬蟲來源：要使用者在設定頁自己打開（prefs.lyrics_scrapers）
DEFAULT_PROVIDERS = [{"id": "lrclib", "enabled": True},
                     {"id": "qqmusic", "enabled": True},
                     {"id": "mojim", "enabled": True}]

def build_providers(cfg: dict, source: str) -> list[LyricsProvider]:
    """依設定組出這次要用的來源清單（依序嘗試）。"""
    ly = cfg.get("lyrics", {})
    opencc_mode = ly.get("opencc_mode", "s2tw")
    ua = cfg.get("metadata", {}).get(
        "user_agent", "ktv-studio/1.0 (https://github.com/aiforme1225/ktv-studio)")

    if source == "manual":
        return [ManualProvider(opencc_mode=opencc_mode)]
    if source == "asr":
        return []  # ASR 另走 GPU 子行程，不在此清單

    registry: dict[str, Callable[[dict], LyricsProvider]] = {
        "lrclib": lambda e: LrclibProvider(
            user_agent=ua, timeout_s=e.get("timeout_s", 8),
            duration_tolerance_s=ly.get("duration_tolerance_s", 3),
            opencc_mode=opencc_mode),
        # ★以下兩個是爬蟲來源（§4.6 合規聲明）★ 使用者已知悉服務條款的
        #   限制並選擇啟用；對方改版就會失效，失效時回 None 自動降級，
        #   不讓整條管線失敗。
        "qqmusic": lambda e: QqMusicProvider(
            timeout_s=e.get("timeout_s", 10),
            duration_tolerance_s=ly.get("duration_tolerance_s", 3),
            request_interval_s=ly.get("request_interval_s", 1),
            opencc_mode=opencc_mode),
        "mojim": lambda e: MojimProvider(
            timeout_s=e.get("timeout_s", 12),
            request_interval_s=ly.get("request_interval_s", 1),
            opencc_mode=opencc_mode),
    }
    # ★爬蟲來源要使用者自己打開★（2026-10-19，公開版）：config 的 enabled 只代表「這個來源可以用」，
    #   真的要不要去爬看設定頁的開關（prefs.lyrics_scrapers，預設關）。LRCLIB 不是爬蟲，不受影響。
    from app.core import prefs  # noqa: PLC0415

    scrapers_on = bool(prefs.load().get("lyrics_scrapers"))
    out: list[LyricsProvider] = []
    for entry in ly.get("providers", DEFAULT_PROVIDERS):
        if not entry.get("enabled", True):
            continue
        if entry.get("id") in SCRAPER_IDS and not scrapers_on:
            continue
        factory = registry.get(entry.get("id"))
        if factory:
            out.append(factory(entry))
    return out


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 歌詞裡看不見的字元（2026-10-02 使用者回報〈若月亮沒來〉）★★          ║
# ║                                                                          ║
# ║ 從歌詞網站複製的歌詞夾著：U+2002 之類的 Unicode 空白（舊版切成一個「字」，║
# ║ 打點面板多一個空格子）、U+2800 點字空白（網站拿它假裝空行，整行變成一句  ║
# ║ 「只有一個看不見的字」的歌詞，還不能刪）、零寬字元。                      ║
# ║ 這裡在源頭清乾淨：零寬字元拿掉；各種空白與填充字元換成一般空白（全形空白 ║
# ║ U+3000 是中文歌詞常見的排版，保留）；清完沒有任何字的行整行拿掉。        ║
# ║ ★斷詞那一關（s6_align.is_separator）也擋★ 舊工作區的歌詞不會重跑 S5。     ║
# ╚══════════════════════════════════════════════════════════════════════════╝
_ZERO_WIDTH = set("\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e")
_BLANK_FILLERS = set("\u2800\u3164\u115f\u1160")


def clean_line_text(text: str) -> str:
    """一行歌詞的看不見字元清乾淨（見上面的方框）。"""
    out: list[str] = []
    for ch in text:
        if ch in _ZERO_WIDTH:
            continue
        if ch == "\u3000":
            out.append(ch)
        elif ch in _BLANK_FILLERS or ch.isspace():
            out.append(" ")
        else:
            out.append(ch)
    s = "".join(out)
    while "  " in s:
        s = s.replace("  ", " ")
    return s.strip()


def drop_blank_lines(doc: LyricsDoc) -> int:
    """清掉每行的看不見字元，並拿掉沒有任何字的行。回傳拿掉幾行（就地修改）。

    ★在 S5 重新編號是安全的★ 這裡是行的源頭，lyrics.s5.json 在這之後才寫。
    「沒有任何字」用 S6 的斷詞判斷（s6_align.tokenize）—— 跟對齊、字幕同一把尺：
    只剩標點或看不見字元的行，本來就不會顯示也不會對齊。
    """
    from app.core.pipeline.s6_align import tokenize  # noqa: PLC0415 — 只用到斷詞

    for line in doc.lines:
        line.text = clean_line_text(line.text)
    kept = [l for l in doc.lines if tokenize(l.text)]
    dropped = len(doc.lines) - len(kept)
    if dropped:
        for i, line in enumerate(kept):
            line.index = i
        doc.lines = kept
    return dropped


def compute_gaps(doc: LyricsDoc, min_gap_ms: int = DEFAULT_MIN_GAP_MS) -> list[Gap]:
    """從行級時間戳初判間奏（§4.7）。

    S6 會用 VAD 重算得更準；但只要有行級錨點，這裡先算一版是免費的，
    而且模式二在「增強型 LRC 已含逐字時間、可跳過 S6」時就只有這一版。

        gap = 下一行 start_ms − 上一行 end_ms
        （第一行的 gap = 第一行 start_ms − 0）
    """
    timed = [l for l in doc.lines if l.has_timing]
    if not timed:
        return []

    gaps: list[Gap] = []
    if timed[0].start_ms >= min_gap_ms:
        gaps.append(Gap(start_ms=0, end_ms=timed[0].start_ms,
                        duration_ms=timed[0].start_ms, type="intro", countdown=True))

    for cur, nxt in zip(timed, timed[1:]):
        d = nxt.start_ms - cur.end_ms
        if d >= min_gap_ms:
            gaps.append(Gap(start_ms=cur.end_ms, end_ms=nxt.start_ms,
                            duration_ms=d, type="interlude", countdown=True))

    if doc.duration_ms:
        d = doc.duration_ms - timed[-1].end_ms
        if d >= min_gap_ms:
            # outro 不顯示倒數 —— 後面沒有歌詞了，提示進歌沒有意義
            gaps.append(Gap(start_ms=timed[-1].end_ms, end_ms=doc.duration_ms,
                            duration_ms=d, type="outro", countdown=False))
    return gaps


def run(work_dir: Path, meta: dict[str, Any], cfg: dict,
        *, source: str = "auto", lyrics_file: str | None = None,
        lyrics_text: str | None = None,
        language: str = "auto",
        auto_singer: bool = True,
        report: Callable[[float, str], None] | None = None) -> dict[str, Any]:
    """執行 S5，產出 `lyrics.json`。

    `auto_singer`：合唱歌照歌詞裡的「男：」「(女)」「合：」自動標聲部、並把標記
    從字幕移除（§6.4.14，製作頁「合唱歌曲自動標記聲部」）。關掉時歌詞一個字都
    不動 —— 只統計有沒有標記，讓 runner 提醒使用者可以打開。
    """
    work_dir = Path(work_dir)
    say = report or (lambda p, m: None)

    providers = build_providers(cfg, source)
    if not providers:
        raise NotImplementedError(
            "ASR 歌詞來源尚未實作（§4.6 C，Phase 2 後段）"
            if source == "asr" else "沒有可用的歌詞來源，請檢查 config.yaml 的 lyrics.providers")
    if source == "manual" and not lyrics_text and not lyrics_file:
        raise ValueError(
            "選了「自備歌詞檔」但沒有提供歌詞 —— 請貼上歌詞，"
            "或在媒體檔旁邊放一份同名的 .lrc／.srt／.txt")

    title, artist = meta.get("title", ""), meta.get("artist", "")
    album, duration_ms = meta.get("album", ""), meta.get("duration_ms", 0)
    interval = cfg.get("lyrics", {}).get("request_interval_s", 2)

    doc: LyricsDoc | None = None
    # 純文字的保底：找到有時間軸的就丟掉它（見下面迴圈裡的說明）
    fallback_doc: LyricsDoc | None = None
    fallback_from = ""
    attempts: list[dict[str, Any]] = []

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 時長比對落空時要放寬再查一輪 ★★（2026-09-15 使用者回報）         ║
    # ║                                                                      ║
    # ║ 歌詞庫用「歌名＋歌手＋時長」比對，時長差太多就當成不同的曲目。而     ║
    # ║ **MV／KTV 版的長度本來就跟原曲對不上** —— 前奏、間奏、後奏都不同。   ║
    # ║ 實測〈曹操〉：帶影片時長（282.8 秒）三家全部查無，不帶時長 lrclib    ║
    # ║ 與 qqmusic 立刻命中。使用者續跑兩次都失敗，就是卡在這裡。            ║
    # ║                                                                      ║
    # ║ ★不是這一首的問題，是每一首 MV 來源都會中★ 所以不能靠使用者自己     ║
    # ║   去改歌名，要在這裡處理。                                           ║
    # ║                                                                      ║
    # ║ ★精確優先、放寬保底★ 第一輪照樣帶時長 —— 時長是很有用的判別依據，   ║
    # ║   同名歌、翻唱、現場版都靠它分開。全部落空了才放寬，而且放寬這件事   ║
    # ║   要記在 meta 裡，日後對齊品質有疑問時查得到。                       ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    relaxed_used = False

    for attempt_round, use_duration in enumerate((True, False)):
        if attempt_round == 1:
            # 第一輪有結果（含純文字保底）就不必放寬；本來就沒帶時長也不必
            if doc is not None or fallback_doc is not None or not duration_ms:
                break
            relaxed_used = True
            say(70, "時長比對不上，放寬後再查一次")

        for i, p in enumerate(providers):
            round_tag = "" if use_duration else "（放寬時長）"
            say(10 + i * 20, f"查詢 {p.display_name}{round_tag}")
            t0 = time.perf_counter()
            try:
                # ★貼上的文字優先於歌詞檔★ 使用者剛貼完就按執行，卻拿到
                #   旁邊那個同名舊檔的內容，是最難察覺的那種錯。
                doc = p.fetch(title=title, artist=artist, album=album,
                              duration_ms=duration_ms if use_duration else 0,
                              source_path=None if lyrics_text else lyrics_file,
                              raw_text=lyrics_text or None)
                status = "hit" if doc else "miss"
                err = None
            except Exception as exc:  # noqa: BLE001 — 降級鏈的正常路徑，記錄後換下一個
                doc, status, err = None, "error", f"{type(exc).__name__}: {exc}"

            attempts.append({"provider": p.id + round_tag, "status": status,
                             "elapsed_s": round(time.perf_counter() - t0, 2),
                             "error": err})
            if doc is not None:
                # ╔══════════════════════════════════════════════════════════╗
                # ║ ★★ 拿到純文字先收著，繼續問下一家有沒有帶時間軸的 ★★     ║
                # ║                                                          ║
                # ║ 有沒有行級時間戳，是 S6 逐字對齊品質的最大分水嶺：有錨點 ║
                # ║ 就逐行對，沒有就整首一次對 —— 後者正是今天那批「孤兒字」 ║
                # ║ 與超長字幕的溫床。                                       ║
                # ║                                                          ║
                # ║ 實測《聽見下雨的聲音》：LRCLIB 只有 29 行純文字，而下一  ║
                # ║ 家有 41 行帶時間戳。第一家命中就停的話，等於主動選了比較 ║
                # ║ 差的那份。所以純文字只當「保底」，找到有時間軸的就換掉。 ║
                # ╚══════════════════════════════════════════════════════════╝
                if doc.source.had_line_anchors:
                    break
                if fallback_doc is None:
                    fallback_doc = doc
                    fallback_from = p.id + round_tag
                doc = None
                attempts[-1]["status"] = "hit(plain)"
            # 對同一站點的最小請求間隔（§4.6）—— 換下一個來源前先讓一下
            if p.requires_network and i < len(providers) - 1:
                time.sleep(interval)

        if doc is not None:
            break

    if doc is None and fallback_doc is not None:
        doc = fallback_doc          # 沒有人有時間軸 —— 用先前收著的純文字
        for a in attempts:
            if a["provider"] == fallback_from:
                a["status"] = "hit"

    if doc is None:
        # ╔══════════════════════════════════════════════════════════════════╗
        # ║ ★★ 「連不上」和「查無此歌」要講不一樣的話 ★★（2026-09-15 回報）  ║
        # ║                                                                  ║
        # ║ 舊訊息一律寫「所有歌詞來源都沒有找到」，但 attempts 裡的 error    ║
        # ║ （連線逾時、DNS 失敗）也會走到這裡。使用者看到「沒有找到」就會    ║
        # ║ 照建議去改用 AI 聽寫 —— 而其實只要網路回來、重試一次就好。       ║
        # ║ 實測〈曹操〉當時三家全滅，事後重查 lrclib 與 qqmusic 都命中，     ║
        # ║ 同一批次裡還有一筆 DownloadError：那整段時間就是網路不通。        ║
        # ║                                                                  ║
        # ║ ★每一家的結果要寫進訊息本身★ `JobStore.fail()` 只存 error 字串、 ║
        # ║   不存 meta，attempts 在這裡 raise 之後就沒了 —— 事後翻 job.json  ║
        # ║   完全看不出是哪一家、為什麼。訊息是唯一留得住的地方。            ║
        # ╚══════════════════════════════════════════════════════════════════╝
        def _why(a: dict[str, Any]) -> str:
            if a["status"] == "miss":
                return "查無"
            return (a["error"] or "").split(":")[0].strip() or "出錯"

        detail = "、".join(f"{a['provider']} {_why(a)}" for a in attempts)
        errored = [a for a in attempts if a["status"] == "error"]
        if errored:
            raise LookupError(
                f"歌詞來源都沒有給出結果（{detail}）。"
                f"★其中 {len(errored)} 家是連線失敗，不是查無★ —— "
                f"先確認網路再重試這一首。這種情況改用「AI 聽寫」是繞路，"
                f"多試幾次仍然如此才考慮改歌詞來源"
                f"（CLI：--lyrics-source manual／asr）")
        raise LookupError(
            f"所有歌詞來源都查無「{artist} - {title}」（{detail}）。"
            f"可到「歌詞來源」改選「自備歌詞檔」附上歌詞，或改選「AI 聽寫」"
            f"讓 AI 直接聽出來（CLI：--lyrics-source manual／asr）")

    # 中繼資料以 S1 為準 —— 那是使用者的檔案，歌詞庫只是補充
    if title:
        doc.song.title = title
    if artist:
        doc.song.artist = artist
    if album and not doc.song.album:
        doc.song.album = album
    doc.song.language = language
    if duration_ms:
        doc.duration_ms = duration_ms

    # ── 合唱歌的聲部標記（§6.4.14）────────────────────────────────────
    # ★要在算間奏之前★ 整行只有標記的那幾行（段落開頭的「【男】」）會被刪掉，
    #   間奏要用刪完的行來算。★也要在寫兩份檔案之前★ S6 從快照出發，
    #   快照裡的歌詞必須已經是去掉標記的（否則「男」會被當成一個字去對齊）。
    # ★看不見的字元與空白行在最前面清★（2026-10-02）聲部標記、間奏、兩份檔案都要用清過的
    blank_dropped = drop_blank_lines(doc)

    from app.core.lyrics import singer_marks  # noqa: PLC0415

    who = doc.song.artist or artist
    if auto_singer:
        singer = singer_marks.apply(doc, who)
    else:
        _, st = singer_marks.plan([l.text for l in doc.lines], who)
        singer = {**st, "applied": False, "disabled": True}

    min_gap = cfg.get("countdown", {}).get("min_gap_ms", DEFAULT_MIN_GAP_MS)
    doc.gaps = compute_gaps(doc, min_gap)

    out = work_dir / "lyrics.json"
    payload = doc.model_dump_json(indent=2)
    atomic_write_text(out, payload)   # 換名撞上佔用會重試（fsutil）

    # ★同時留一份唯讀快照給 S6★
    #   S6 讀寫同一個 lyrics.json，單獨重跑時會拿到自己上次的輸出當行錨點，
    #   一次比一次歪（詳見 s6_align._restore_anchors_from_s5 的說明）。
    #   這份快照是「S5 說這行在幾秒」的權威版本，S6 每次都從它出發。
    #   歌詞換了就要跟著換，所以放在這裡而不是只建立一次。
    (work_dir / "lyrics.s5.json").write_text(payload, encoding="utf-8")

    note = ""
    if singer.get("applied"):
        n = singer.get("lines") or {}
        note = "；已依標記標聲部（" + "、".join(
            f"{singer_marks.label_text(k) if k != 'mixed' else '一行換人'} {v} 行"
            for k, v in sorted(n.items(), key=lambda kv: (kv[0] == "mixed", singer_marks.label_order(kv[0])))) + "）"
    if blank_dropped:
        note += f"；拿掉 {blank_dropped} 行空白行（只有看不見的字元）"
    say(100, f"{doc.source.type} 命中，{len(doc.lines)} 行{note}")
    return {
        "source": doc.source.type,
        "matched_by": doc.source.matched_by,
        "line_count": len(doc.lines),
        "has_line_anchors": doc.source.had_line_anchors,
        "has_word_anchors": doc.source.had_word_anchors,
        "opencc_applied": doc.source.opencc_applied,
        "gap_count": len(doc.gaps),
        "attempts": attempts,
        # ★放寬過就要記下來★ 對齊品質有疑問時，第一個要問的就是
        #   「是不是抓到別的版本」。
        "relaxed_duration": relaxed_used,
        # 有逐字錨點就能完全跳過 S6（§4.6 B）
        "can_skip_align": doc.source.had_word_anchors,
        # 聲部標記的處理結果（runner 據此決定要不要提醒；見 _warn_singer_marks）
        "singer_marks": singer,
        # 拿掉幾行空白行（只有看不見的字元或標點，見 drop_blank_lines）
        "blank_lines_dropped": blank_dropped,
    }
