"""樣式設定頁與字幕時間軸頁用的端點：字幕、預覽媒體、歌詞讀寫、樣式、背景預覽、打點對齊、即時預覽 ASS、缺字檢查（規格書 §7.3）。

2026-10-11 自 app/web/main.py 原樣搬出（3700 行的單檔拆成五個 router），
函式本體一字未改。對 `app.web.main` 的屬性賦值會同步到這裡（見 main.py 的
_MainModule），所以既有測試的 monkeypatch 照樣攔得到。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from app.core import config
from app.core.ass.builder import build_ass
from app.core.jobstore import JobStore, awaiting_tap
from app.core.models import JobSpec, LyricsDoc, now_iso
from app.core.pipeline import backing, s7_ass
# ★這支 import 不會把 torch 拉進父行程★（鐵則：父行程絕不可 import torch）
#   s6_align 與 app.core.audio 的模組層都只有標準庫與 models；
#   torch／torchaudio 一律在函式內 import（那些行都標著 noqa: PLC0415）。
from app.core.pipeline.s6_align import gaps_from_lines
from app.web.worker import require_found, store_of, worker, workspace_of
from app.core.fsutil import atomic_write_bytes

router = APIRouter()

# §7.3 區塊 A 的樣式欄位——樣式設定頁的 style／preview-ass 端點共用這張白名單，
# 避免使用者亂傳的鍵值混進 JobSpec 的其他欄位（例如意外改到 input_ref）。
STYLE_FIELDS = {"theme", "dual_line", "countdown", "countdown_lead_ms", "infocard",
                "theme_overrides", "karaoke_tag", "fade_in_ms", "fade_out_ms",
                # 字縫接起來的門檻（2026-09-23）—— 屬於 S7，即時預覽看得到
                "word_bridge_ms",
                # ★原片硬字幕的模糊參數也歸樣式設定頁★（2026-09-18 使用者要求）
                #   「要調成多少」是看畫面決定的，而那一頁才看得到畫面。
                #   ★這四個屬於 S8_render，不是 S7_ass★ 改了會 reset 重壓階段
                #   （見 models.PARAM_AFFECTS_STAGE），**即時預覽看不到差別** ——
                #   預覽底片是上一次重壓時分岔出來的，模糊早就烘進去了。
                # 伴奏保留和聲與和聲靜音時段（2026-10-10，§4.4.3）—— 時間軸頁的
                #   「🔇 和聲」視窗。★屬於 S4★ 改了要按「套用並重壓」才聽得到
                "keep_backing", "backing_mute",
                "hardsub", "hardsub_band_ratio",
                "hardsub_blur_sigma", "hardsub_feather_ratio",
                # region 模式的矩形清單（2026-09-19）。★不在這張白名單裡的欄位
                #   會被安靜丟掉★ —— 使用者在預覽上拖了半天框、按了套用，
                #   結果什麼都沒存到而且完全不報錯，是本專案反覆出現的那種錯。
                "hardsub_regions",
                # ★純音訊來源的背景與封面卡也能在樣式設定頁換★（2026-10-04）
                #   background 屬於 S2（重查封面約幾秒）、show_cover 屬於 S8；
                #   兩者都要「套用並重壓」才看得到 —— 預覽底片是壓制時一起產的。
                #   background 只收內建樣式 id（自訂檔案要用製作頁的檔案對話框），
                #   見 update_style 的檢查。
                "background", "show_cover",
                # 背景配色（2026-10-04）：None ＝ 自動、或 2–3 個 #rrggbb（JobSpec 會驗證）
                "bg_colors"}


# ── 字幕與媒體 ────────────────────────────────────────────────────────────
@router.get("/api/jobs/{song_id}/subtitle.ass")
async def get_subtitle(song_id: str) -> PlainTextResponse:
    """依當前 `lyrics.json` ＋ 樣式即時生成 ASS（給 JASSUB）。

    ★必須現生，不能直接回硬碟上那份★ 字幕時間軸頁改完時間軸後要立刻看到結果，
      而硬碟上的 `subtitle.ass` 是上一次壓制時的版本。
    """
    wd = require_found(workspace_of(song_id), song_id)
    store = JobStore.load(wd)
    if store is None or not (wd / "lyrics.json").exists():
        raise HTTPException(404, "這首歌還沒有歌詞資料（S5／S6 是否已完成？）")
    # ★還沒有任何逐字時間時回一份「沒有台詞的合法 ASS」★（2026-10-02，§6.4.18）
    #   🎹 打點對齊的歌停在 S6 之前，歌詞已經切成逐字、但一個字都還沒有時間 ——
    #   s7_ass.run 會當成「S6 沒做完」拋錯，製作頁的預覽就掛上「字幕疊不上去」。
    #   這是正常狀態，不是錯誤：字幕本來就還沒有。★不寫 subtitle.ass★（那是成品用的）
    doc = LyricsDoc.model_validate_json((wd / "lyrics.json").read_text(encoding="utf-8"))
    if not doc.has_word_timing:
        opt = s7_ass.build_options_from_spec(config.load(), store.job.spec,
                                             frame=s7_ass.frame_grid(wd),
                                             **_preview_beats(wd))
        return PlainTextResponse(build_ass(doc, opt), media_type="text/x-ssa; charset=utf-8")
    s7_ass.run(wd, config.load(), store.job.spec)
    return PlainTextResponse((wd / "subtitle.ass").read_text(encoding="utf-8"),
                             media_type="text/x-ssa; charset=utf-8")


def _media(song_id: str, name: str, media_type: str) -> FileResponse:
    wd = require_found(workspace_of(song_id), song_id)
    p = wd / name
    if not p.exists():
        raise HTTPException(404, f"{name} 不存在")
    # Starlette 1.6 的 FileResponse 原生支援 Range，seek 才跟得上
    return FileResponse(p, media_type=media_type)


@router.get("/api/media/{song_id}/preview.mp4")
async def media_preview(song_id: str) -> FileResponse:
    return _media(song_id, "preview.mp4", "video/mp4")


@router.get("/api/media/{song_id}/waveform.json")
async def media_waveform(song_id: str) -> FileResponse:
    return _media(song_id, "waveform.json", "application/json")


@router.get("/api/media/{song_id}/segments")
async def media_segments(song_id: str, threshold: float = 0.06) -> dict[str, Any]:
    """人聲的有聲區間，供字幕時間軸頁的「依人聲重新吸附」用（§7.3 批次操作）。

    ★沿用後端已驗證的能量法，不在前端重寫一份★（§4.7）
      `waveform.json` 的 peaks 前端也拿得到，看似可以自己算 —— 但門檻、
      最小間隔、最小區間這三個參數是實測調出來的（見 `s6_align` 的說明），
      兩份實作各自演化就會出現「吸附結果跟對齊階段不一致」這種
      查不出原因的問題。

    ★用的是分離後的人聲軌波形★ 所以「有能量＝有人在唱」；但分離不可能
      完美，殘留會讓前奏被算成有聲（§4.7 記過兩次），所以吸附只是輔助，
      使用者仍要用眼睛核對波形。
    """
    from app.core.audio import peaks_to_segments  # noqa: PLC0415

    wd = require_found(workspace_of(song_id), song_id)
    wf = wd / "waveform.json"
    if not wf.exists():
        raise HTTPException(404, "這首歌沒有 waveform.json（S6 是否已完成？）")
    data = json.loads(wf.read_text(encoding="utf-8"))
    segs = peaks_to_segments(data["peaks"], data["sample_rate"],
                             threshold=threshold, min_gap_ms=700, min_seg_ms=400)
    return {"segments": [{"start_ms": s, "end_ms": e} for s, e in segs],
            "count": len(segs), "threshold": threshold}


@router.get("/api/media/{song_id}/audio/{track}")
async def media_audio(song_id: str, track: str) -> FileResponse:
    """`track` = instrumental｜original｜vocals（§7.5）。

    ★原始音軌讀的是 `source.*` 而不是成品★ 成品裡的原始音軌是 bitstream
      copy，內容相同；但直接餵來源檔可以省掉一次解多工，也避免成品還沒
      產出時就播不了。

    ★vocals＝人聲分離出來的純人聲★（2026-10-02，打點模式用，§6.4.18）只聽人聲時，
      每個字的起音最清楚。預設會保留（config 的 retention.keep_vocals）；使用者
      把它關掉的話，壓完成品 S9 會清掉 —— 那時回 404，打點面板退回原始音軌並提示。
    """
    if track == "instrumental":
        return _media(song_id, "instrumental.flac", "audio/flac")
    if track == "vocals":
        return _media(song_id, "vocals.flac", "audio/flac")
    if track != "original":
        raise HTTPException(400, "track 只能是 instrumental、original 或 vocals")
    wd = require_found(workspace_of(song_id), song_id)
    src = next((p for p in wd.glob("source.*") if p.suffix != ".wav"), None)
    if src is None:
        raise HTTPException(404, "找不到來源音訊")
    # ★依副檔名給正確的 MIME★ 原本一律送 application/octet-stream ——
    #   `<audio>` 對未知型別可能直接拒播（來源是影片檔時尤其常見，
    #   瀏覽器要靠 MIME 才知道該去解多工取音訊軌）。
    import mimetypes  # noqa: PLC0415
    mime = mimetypes.guess_type(src.name)[0] or "application/octet-stream"
    return FileResponse(src, media_type=mime)


@router.get("/api/jobs/{song_id}/lyrics")
async def get_lyrics(song_id: str) -> JSONResponse:
    """取得 `lyrics.json`。**回應帶 ETag**（內容雜湊），供 §7.3 的衝突偵測。"""
    wd = workspace_of(song_id)
    if wd is None or not (wd / "lyrics.json").exists():
        raise HTTPException(404, "這首歌還沒有歌詞資料")
    raw = (wd / "lyrics.json").read_bytes()
    etag = hashlib.sha256(raw).hexdigest()[:32]
    return JSONResponse(json.loads(raw), headers={"ETag": etag})


@router.put("/api/jobs/{song_id}/lyrics")
async def put_lyrics(song_id: str, payload: dict[str, Any], request: Request,
                     is_draft: bool = True, force: bool = False) -> JSONResponse:
    """存回 `lyrics.json`（字幕時間軸頁草稿自動儲存／套用用，§7.3）。

    ★多分頁同時編輯的衝突處理★ Web UI 沒有登入機制，同一個人開兩個
      分頁編輯同一首歌是很容易發生的事——尤其自動存草稿會讓兩邊互相
      覆蓋而毫無察覺。用 `If-Match` 比對 `GET` 回應帶的 ETag，不符
      （且沒有 `force=true`）就回 409，前端顯示「另一個分頁已修改」。

    ★這裡不碰 `job.spec`、不重設任何階段★ 草稿存檔不等於套用；
      真正觸發重壓在編輯頁的「套用並重壓」，走既有的
      `POST /api/jobs/{song_id}/render`。
    """
    wd = require_found(workspace_of(song_id), song_id)
    path = wd / "lyrics.json"
    if not path.exists():
        raise HTTPException(404, "這首歌還沒有歌詞資料")

    current_raw = path.read_bytes()
    current_etag = hashlib.sha256(current_raw).hexdigest()[:32]
    if not force and request.headers.get("if-match") != current_etag:
        raise HTTPException(409, {
            "message": "另一個分頁已修改這首歌的字幕",
            "server": json.loads(current_raw),
            "server_etag": current_etag,
        })

    try:
        doc = LyricsDoc.model_validate(payload)
    except Exception as exc:  # noqa: BLE001 — 格式錯要講得清楚，不是 500
        raise HTTPException(400, f"歌詞格式不正確：{exc}") from exc

    if force:
        # ★覆蓋前先把現存版本另存★（§7.3）避免使用者誤按
        #   「以我這份覆蓋」造成不可逆的資料遺失。
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        (wd / f"lyrics.conflict.{ts}.json").write_bytes(current_raw)

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 歌詞時間改了，間奏一定要跟著重算 ★★（2026-09-18 使用者回報）      ║
    # ║                                                                      ║
    # ║ `doc.gaps` 原本只在 S6 對齊時算一次（`gaps_from_lines`）。使用者在    ║
    # ║ 時間軸頁把〈可惜沒如果〉的第一句從 02:27 拖回 03:38 之後，**間奏還是  ║
    # ║ 舊的** —— 而倒數提示燈是貼著間奏結束排的（見 `plan_countdowns`：     ║
    # ║ `start_ms = gap.end_ms - 總長`），於是倒數出現在歌曲早就開唱的地方。 ║
    # ║                                                                      ║
    # ║ ★間奏是「歌詞行的衍生資料」，不是獨立資料★ 它沒有自己的編輯介面，    ║
    # ║   所以每次歌詞時間變動都該重算 —— 留著舊值只會讓兩者越差越遠。       ║
    # ║   前奏資訊卡（§8.4）算的是同一份 gaps，一起受惠。                     ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    doc.gaps = gaps_from_lines(doc.lines, doc.duration_ms)

    doc.edit_state.updated_at = now_iso()
    doc.edit_state.manual_edit_count += 1
    doc.edit_state.is_draft = is_draft

    raw = doc.model_dump_json(indent=2).encode("utf-8")
    atomic_write_bytes(path, raw)   # 換名撞上佔用會重試（fsutil）

    return JSONResponse(
        {"ok": True, "manual_edit_count": doc.edit_state.manual_edit_count},
        headers={"ETag": hashlib.sha256(raw).hexdigest()[:32]})


@router.post("/api/jobs/{song_id}/style")
async def update_style(song_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """更新樣式參數（§7.3 區塊 A：主題／顏色／字型／版面／動畫）。

    ★複用既有的 `apply_spec_change`★ 不必另寫一套「這個欄位影響哪個
      階段」的比對邏輯——`PARAM_AFFECTS_STAGE` 已經把
      `theme`／`theme_overrides`／`karaoke_tag`／`fade_*` 都對應到
      `S7_ass`，改了就會連 S7 與下游一起重設為待重跑。
    """
    s = require_found(store_of(song_id), song_id)
    updates = {k: v for k, v in payload.items() if k in STYLE_FIELDS}
    # ★主題的合法性在這裡查★ `JobSpec.theme` 已改為 str（自訂主題的 id 是
    #   動態的，Literal 涵蓋不了），所以驗證改由端點負責。
    if "theme" in updates:
        from app.core.ass.themes import all_themes  # noqa: PLC0415
        if updates["theme"] not in all_themes():
            raise HTTPException(400, f"找不到這個主題：{updates['theme']}")
    # ★背景只收內建樣式★ 這支端點不經過檔案對話框；放任意字串進來，S2 就會
    #   把它當成本機路徑去開（自訂背景檔一律走製作頁的 🗂 選檔）
    if "background" in updates:
        from app.core.bg_styles import is_style  # noqa: PLC0415
        if not is_style(updates["background"]):
            raise HTTPException(400, f"不認得的背景樣式：{updates['background']}")
    try:
        new_spec = JobSpec.model_validate({**s.job.spec.model_dump(), **updates})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"樣式參數不正確：{exc}") from exc
    reset = s.apply_spec_change(new_spec)
    return {"ok": True, "reset_stages": reset}


# ── 背景樣式（純音訊來源，2026-10-04）──────────────────────────────────────
@router.get("/api/backgrounds")
async def list_backgrounds() -> dict[str, Any]:
    """背景樣式清單（製作頁與樣式設定頁的縮圖卡）。

    ★前端不寫死任何樣式★ 名單只在 app/core/bg_styles.py 定義一次。
    """
    from app.core import scenery  # noqa: PLC0415
    from app.core.backgrounds import THUMB_VERSION  # noqa: PLC0415
    from app.core.bg_styles import DEFAULT_STYLE, PALETTES, STYLES  # noqa: PLC0415
    # 世界風景照每組實際下載了幾張（2026-10-11）：卡片標「N 張」或「尚未下載」——
    # 照片不進 git，另一台電腦沒跑 fetch_scenery.py 時選了會退回內建背景，先讓人看得到
    sc = {r: {"have": len(scenery.available(r)), "total": len(lst)}
          for r, lst in scenery.manifest().items()}
    # version 帶進縮圖網址：縮圖有一天的瀏覽器快取，畫法改版時網址要跟著變；
    #   風景照下載了幾張也算在內（2026-12-23：下載完縮圖還是瀏覽器記住的替代背景）
    version = f"{THUMB_VERSION}-{sum(x['have'] for x in sc.values())}"
    return {"styles": STYLES, "default": DEFAULT_STYLE, "version": version,
            "palettes": PALETTES, "scenery": sc}


def _query_colors(colors: str) -> list[tuple[int, int, int]] | None:
    """縮圖／預覽網址的 colors 參數（逗號分隔、可省略 #）→ RGB；格式不對回 400。"""
    from app.core.bg_styles import colors_rgb, normalize_colors  # noqa: PLC0415
    if not colors:
        return None
    try:
        norm = normalize_colors([c if c.startswith("#") else "#" + c for c in colors.split(",")])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return colors_rgb(norm)


@router.get("/api/backgrounds/{style}/thumb")
def background_thumb(style: str, cover: int = 1, colors: str = "") -> FileResponse:
    """樣式縮圖（範例封面，480×270 JPEG）。第一次約 0.5 秒，之後走快取。

    ★寫成同步 def★ 第一次要跑 ffmpeg 合成，放在 async 裡會卡住事件迴圈。
    `style` 先比對名單才拿去組路徑 —— 不認得的一律 404。
    """
    from app.core import backgrounds  # noqa: PLC0415
    from app.core.bg_styles import is_style  # noqa: PLC0415
    if not is_style(style):
        raise HTTPException(404, f"不認得的背景樣式：{style}")
    path = backgrounds.thumbnail(style, bool(cover), _query_colors(colors))
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})


@router.get("/api/backgrounds/{style}/clip")
def background_clip(style: str, cover: int = 1, colors: str = "") -> FileResponse:
    """樣式的動態預覽短片（480×270、6 秒、無聲）。滑鼠移到縮圖卡上時播放。

    ★動態樣式光看縮圖分不出來★（2026-10-04）呼吸明顯／輕、背景推移、頻譜的靜態
      畫面幾乎一樣，差別就在「怎麼動」。第一次約 1–3 秒（散景等要先做循環畫面
      的會久一點），之後走快取。同步 def 的理由同縮圖。
    """
    from app.core import backgrounds  # noqa: PLC0415
    from app.core.bg_styles import is_style  # noqa: PLC0415
    if not is_style(style):
        raise HTTPException(404, f"不認得的背景樣式：{style}")
    path = backgrounds.preview_clip(style, bool(cover), _query_colors(colors))
    return FileResponse(path, media_type="video/mp4",
                        headers={"Cache-Control": "max-age=86400"})


# ── 樣式設定頁：點背景卡片，右邊預覽馬上換（2026-10-05 使用者要求）──────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ 純音訊來源的預覽底片本來就只有背景（字幕由 JASSUB 在前端疊），所以換背景  ║
# ║ 不必重壓：①先給一張這首歌自己的代表畫面（零點幾秒），②再給整首的動態    ║
# ║ 底片（6–25 秒），前端換上 <video> 就是這款背景實際的樣子。                ║
# ║ 兩者都在 `背景預覽/` 有快取，見 s8_render.background_footage 的說明框。   ║
# ║ ★不動 preview.mp4、不動任何階段狀態★ 只是「看看」；成品要按產生成品。    ║
# ╚══════════════════════════════════════════════════════════════════════════╝
def _hex_colors(colors: Any) -> list[str] | None:
    """配色（清單，或網址參數的逗號字串、可省略 #）→ 正規化的 "#rrggbb" 清單。"""
    from app.core.bg_styles import normalize_colors  # noqa: PLC0415
    if not colors:
        return None
    items = colors.split(",") if isinstance(colors, str) else list(colors)
    try:
        return normalize_colors([c if str(c).startswith("#") else "#" + str(c) for c in items])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _bg_live_args(song_id: str, style: Any) -> tuple[Path, dict[str, Any]]:
    """兩支端點共用的檢查：工作區存在、是內建樣式；回傳 (工作區, S8 用的 visual 參數)。"""
    from app.core.bg_styles import is_style  # noqa: PLC0415
    wd = require_found(workspace_of(song_id), song_id)
    if not is_style(style):
        # 自訂圖片／影片沒有「先看看」這一步 —— 它的畫面要 S2 處理過才知道
        raise HTTPException(400, "自訂的背景圖片或影片要按「套用並重壓」才看得到")
    # ★與 runner._visual_opts 同一組★ config 的 visual 區塊（模糊、壓暗、封面大小…）
    return wd, dict(config.load().get("visual", {}))


@router.post("/api/jobs/{song_id}/bg-footage")
def bg_footage(song_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """某一款背景的整首預覽底片（854×480）。做好（或本來就有）才回應。

    ★寫成同步 def★ 第一次要跑幾秒到二十幾秒的 ffmpeg，放在 async 裡會卡住事件迴圈。
    ★同一首歌只做最後點的那張★ 使用者快速點過好幾張卡時，舊的會被取消、回 409。
    """
    from urllib.parse import quote  # noqa: PLC0415

    from app.core.models import JobCancelled  # noqa: PLC0415
    from app.core.pipeline import s8_render  # noqa: PLC0415

    style = payload.get("background")
    wd, vopts = _bg_live_args(song_id, style)
    colors = _hex_colors(payload.get("bg_colors"))
    try:
        res = s8_render.background_footage(
            wd, style=style, show_cover=bool(payload.get("show_cover", True)),
            colors=colors, visual_opts=vopts, supersede=True)
    except JobCancelled as exc:
        raise HTTPException(409, "已改選別的背景，這一張不做了") from exc
    except FileNotFoundError as exc:
        raise HTTPException(400, str(exc)) from exc
    name = res["path"].name
    return {"url": f"/api/media/{quote(song_id)}/bg/{quote(name)}",
            "cached": res["cached"], "elapsed_s": res["elapsed_s"],
            "record": res["record"]}


@router.get("/api/jobs/{song_id}/bg-still")
def bg_still(song_id: str, background: str, cover: int = 1, colors: str = "") -> FileResponse:
    """某一款背景的代表畫面（854×480 PNG）—— 點卡片的當下先換上這張。"""
    from app.core.pipeline import s8_render  # noqa: PLC0415

    wd, vopts = _bg_live_args(song_id, background)
    try:
        path = s8_render.background_still(wd, style=background, show_cover=bool(cover),
                                          colors=_hex_colors(colors), visual_opts=vopts)
    except FileNotFoundError as exc:
        raise HTTPException(400, str(exc)) from exc
    return FileResponse(path, media_type="image/png")


@router.get("/api/jobs/{song_id}/bg-clip")
def bg_clip(song_id: str, background: str, cover: int = 1, colors: str = "",
            at: float = 0.0) -> FileResponse:
    """某一款背景的 10 秒短片（約 1 秒做好）—— 整首底片做好之前先循環播它。

    `at`：目前播放到第幾秒。只有音樂頻譜用得到（柱子要畫那一段音樂），見
    s8_render.background_clip 的說明框。同步 def 的理由同 bg-footage。
    """
    from app.core.pipeline import s8_render  # noqa: PLC0415

    wd, vopts = _bg_live_args(song_id, background)
    try:
        path = s8_render.background_clip(wd, style=background, show_cover=bool(cover),
                                         colors=_hex_colors(colors), at_s=at,
                                         visual_opts=vopts)
    except FileNotFoundError as exc:
        raise HTTPException(400, str(exc)) from exc
    return FileResponse(path, media_type="video/mp4")


_BG_MEDIA_NAME = re.compile(r"^[a-z_]+_[0-9a-f]{10}\.(mp4|png)$")


@router.get("/api/media/{song_id}/bg/{name}")
def media_bg(song_id: str, name: str) -> FileResponse:
    """背景預覽底片。★檔名先比對格式才拿去組路徑★ 擋掉 `../` 之類的穿越。"""
    from app.core.pipeline.s8_render import BG_FOOTAGE_DIR  # noqa: PLC0415
    if not _BG_MEDIA_NAME.match(name):
        raise HTTPException(404, "不是背景預覽的檔名")
    wd = workspace_of(song_id)
    p = (wd / BG_FOOTAGE_DIR / name) if wd is not None else None
    if p is None or not p.exists():
        raise HTTPException(404, f"{name} 不存在")
    # Starlette 的 FileResponse 原生支援 Range，拖時間軸才跟得上
    return FileResponse(p, media_type="video/mp4" if name.endswith(".mp4") else "image/png")


@router.post("/api/jobs/{song_id}/taps/align")
def align_taps(song_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """字幕時間軸頁「對齊已打點的句子」（§6.4.18）。

    payload：`doc`（頁面上的草稿）、`indices`（要對的句子）、`force`（強制重對並鎖定）。
    回傳 `lines`：重對過的那幾句（其他句子頁面維持原樣）、`kept`、`failed`。

    ★寫成同步 def★ 它要等 GPU 子行程跑完（約 10–20 秒），放在 async 裡會卡住
      整個事件迴圈 —— 進度推送、其他頁面的請求全部停住（同 /api/reveal）。
    ★不寫檔、不動階段狀態★ 結果交給頁面套進草稿（可以復原），存檔照舊走
      PUT /lyrics。打點本身存在 `line.tap_start_ms`，之後重跑 S6 也會照樣修正。
    """
    s = require_found(store_of(song_id), song_id)
    # ★這條是「修壞句」用的：AI 已經對齊過才有意義★ 等待打點的歌按的是「完成打點」
    #   （整首交給 S6），這裡只重對指定的幾句，跳過了整首對齊
    if s.job.stages["S6_align"].status != "done":
        raise HTTPException(409, "這首還沒做 AI 對齊 —— 請按「✅ 完成打點」，整首一起對齊")
    # ★背景有歌在做就先不跑★ 兩個 GPU 子行程同時載模型可能把顯存撐爆，
    #   而打點已經在草稿裡了，等一下再按不會遺失任何東西。
    if worker.is_running():
        raise HTTPException(409, "目前有歌正在製作中（會用到顯示卡），等它做完再按一次；"
                                 "打點已經存在草稿裡，不會不見")
    wd = Path(s.job.work_dir)
    vocals = wd / "vocals.flac"
    if not vocals.exists():
        raise HTTPException(409, "這首的人聲軌（vocals.flac）已經被清掉了，對齊需要它 —— "
                                 "請到製作頁把這首重新製作一次（會重跑人聲分離，約 1 分鐘；"
                                 "打點與鎖定的字都會保留）")
    doc = payload.get("doc")
    indices = [i for i in (payload.get("indices") or []) if isinstance(i, int)]
    if not isinstance(doc, dict) or not indices:
        raise HTTPException(400, "要給 doc（目前的草稿）與 indices（要對齊的句子）")
    try:
        LyricsDoc.model_validate(doc)
    except Exception as exc:  # noqa: BLE001 — 草稿格式壞了就講清楚，不要讓子行程去炸
        raise HTTPException(400, f"草稿格式不正確：{exc}") from exc
    # ★語言要用 S5 定案的那個★ 與 S6 相同（台語要走台羅），見 runner._effective_language
    spec = s.job.spec
    language = spec.language
    if language == "auto":
        language = (s.job.stages["S5_lyrics"].meta or {}).get("language_resolved") or language
    # ★與 S6 用同一條人聲★（§4.4.3）S6 用主唱對齊的歌，打點對齊也要聽主唱 ——
    #   否則同一首歌一半的句子對著主唱、一半對著含和聲的人聲
    if (s.job.stages["S6_align"].meta or {}).get("align_on_lead")             and (wd / backing.LEAD).exists():
        vocals = wd / backing.LEAD
    from app.core.gpu_worker import run_stage_isolated  # noqa: PLC0415 — 只有這裡用

    cfg = config.load()
    res = run_stage_isolated(
        "S6_taps",
        {"work_dir": str(wd), "vocals": str(vocals), "language": language,
         "doc": doc, "indices": indices, "force": bool(payload.get("force")),
         "waveform_pps": cfg.get("alignment", {}).get("waveform_points_per_second", 50)},
        timeout_s=cfg["hardware"]["subprocess_timeout_s"],
        device=spec.device,
    )
    if not res.get("ok"):
        raise HTTPException(500, f"對齊失敗：{res.get('error') or '子行程沒有回傳結果'}")
    return res["result"]


@router.post("/api/jobs/{song_id}/taps/finish")
def finish_taps(song_id: str) -> dict[str, Any]:
    """字幕時間軸頁「✅ 完成打點」：從 S6 接著跑下去（§6.4.18）。

    ★呼叫前頁面要先把草稿存回去★ S6 讀的是伺服器上的 lyrics.json（打點存在
      `line.tap_start_ms` 與鎖定的字裡），這裡不收 doc。
    ★就是續跑★ 設好 `tap_done` 之後排一張續跑票：S6（AI 依打點對齊）→ S7 → S8，
      S8 出預覽還是成品照這首原本的設定（不再強制停在預覽）。
    """
    s = require_found(store_of(song_id), song_id)
    if not awaiting_tap(s.job):
        raise HTTPException(409, "這首不在「等待打點」的狀態（可能已經按過完成打點，"
                                 "或還沒做到可以打點的那一步）")
    if worker.current_song_id() == song_id:
        raise HTTPException(409, "這首歌正在製作中")
    s.job.tap_done = True
    s.save()
    # ★work_dir 一定要傳★ 同 /resume：不傳的話 Pipeline 會重跑 S1（線上來源會整支重抓）
    t = worker.submit(s.job.spec, work_dir=s.job.work_dir)
    return {"ticket": t.to_dict()}


@router.post("/api/jobs/{song_id}/preview-ass")
async def preview_ass(song_id: str, payload: dict[str, Any]) -> PlainTextResponse:
    """依前端目前編輯中（可能尚未存檔）的歌詞與樣式即時產生 ASS（§7.3）。

    ★純預覽，不寫檔、不動任何階段狀態★ 讓拖曳時間軸或調樣式時都能
      立刻看到結果。刻意偏離規格書字面的「前端重生 ASS 樣式標頭」寫法，
      改用這個端點直接呼叫 `build_ass()` 純函數——本機來回約
      10–50ms，人眼感覺不到延遲，換來的是不必在 JS 另外重寫一份
      `builder.py` 的組裝邏輯（token／換行／顏色），避免兩份實作
      各自演化、只改到一邊的風險。
    """
    wd = require_found(workspace_of(song_id), song_id)
    lyrics_payload = payload.get("lyrics")
    if lyrics_payload is None:
        raise HTTPException(400, "缺少 lyrics")
    try:
        doc = LyricsDoc.model_validate(lyrics_payload)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"歌詞格式不正確：{exc}") from exc

    # ★間奏要用「前端現在這份 lines」重算★（2026-09-18 使用者回報）
    #   前端送來的 `gaps` 是**載入當下**那一份 —— 使用者在時間軸頁拖動歌詞
    #   之後它就過期了，而倒數提示燈是貼著 `gap.end_ms` 排的。不重算的話，
    #   使用者把第一句拖到正確位置、預覽裡的提示燈卻還停在原處。
    #   在這裡重算的好處是**不必存檔也不必重載頁面**，拖完立刻看得到。
    #   同樣的重算也在 s7_ass（產生成品）與 put_lyrics（存檔）各有一次。
    doc.gaps = gaps_from_lines(doc.lines, doc.duration_ms)

    store = JobStore.load(wd)
    if store is None:
        raise HTTPException(404, "這個工作區沒有 job.json")
    updates = {k: v for k, v in payload.items() if k in STYLE_FIELDS}
    try:
        spec = JobSpec.model_validate({**store.job.spec.model_dump(), **updates})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"樣式參數不正確：{exc}") from exc

    # ★格率也要跟 S7 一樣帶進去★ 否則預覽的掃描是 40ms 一段、成品是一格一段，
    #   「預覽即所見」就破了（frame_grid 有快取，不會每次都跑 ffprobe）
    opt = s7_ass.build_options_from_spec(config.load(), spec, frame=s7_ass.frame_grid(wd),
                                         **_preview_beats(wd))
    return PlainTextResponse(build_ass(doc, opt), media_type="text/x-ssa; charset=utf-8")


@router.post("/api/jobs/{song_id}/glyph-check")
async def glyph_check(song_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """樣式設定頁用：照「目前編輯中」的歌詞與樣式，列出選的字型缺哪些字（2026-10-09）。

    與 preview-ass 收同一份內容（lyrics＋樣式欄位），所以面板一改字型就能即時提醒；
    沒給 lyrics 就讀工作區的 lyrics.json。見 app/core/glyphcheck.py。
    """
    from app.core import glyphcheck  # noqa: PLC0415
    from app.core.ass.themes import get_theme  # noqa: PLC0415

    wd = require_found(workspace_of(song_id), song_id)
    store = JobStore.load(wd)
    if store is None:
        raise HTTPException(404, "這個工作區沒有 job.json")
    try:
        raw = payload.get("lyrics")
        doc = (LyricsDoc.model_validate(raw) if raw is not None else
               LyricsDoc.model_validate_json((wd / "lyrics.json").read_text(encoding="utf-8")))
        updates = {k: v for k, v in payload.items() if k in STYLE_FIELDS}
        spec = JobSpec.model_validate({**store.job.spec.model_dump(), **updates})
    except FileNotFoundError:
        return {"report": []}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"參數不正確：{exc}") from exc
    return {"report": glyphcheck.song_report(doc, get_theme(spec.theme, spec.theme_overrides))}


def _preview_beats(wd: Path) -> dict[str, Any]:
    """即時預覽的倒數節奏：讀 S7 存下的拍點快取（不重新偵測，即時預覽等不了）。

    ★改版前預覽一律用固定 1 秒一拍★ 跟成品（依歌曲速度、2026-10-09 起踩真實拍點）
      對不上 —— 預覽裡倒數的節奏與成品不同，「預覽即所見」破了。
    """
    from app.core.ass.overlays import beat_interval_ms  # noqa: PLC0415
    bpm, grid = s7_ass.cached_beat_grid(wd)
    if not grid:
        return {}
    return {"beat_ms": beat_interval_ms(bpm, config.load().get("countdown", {})
                                         .get("fallback_interval_ms", 1000)),
            "beat_grid": grid}
