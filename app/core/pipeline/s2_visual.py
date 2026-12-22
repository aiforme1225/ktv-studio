"""S2｜畫面層處理（規格書 §4.3）。

不使用 GPU，在父行程直接執行即可。

兩種來源，兩種行為：

  **有影像的來源** —— 16:9 畫布濾鏡依實際輸出解析度計算，那是 S8 的事
  （`--resolution` 可以在不重跑 AI 的前提下改，見 §4.1 續跑規則），
  本階段只登記「畫面來自來源視訊」，不產生任何圖。

  **純音訊來源** —— 抓封面（四層降級）產出 `cover.jpg`，登記背景模式。
  實際的背景畫面在 S8 依解析度合成。

產出：
  cover.jpg    封面原圖（純音訊來源才有）
  visual.json  背景決策，供 S8 讀取

──────────────────────────────────────────────────────────────────────────
★為什麼背景要「預合成成一張靜態圖」再讓 S8 循環播★（2026-09-04 實測）

  照 §4.3.2 的 filtergraph 直接寫，`gblur=sigma=40` 會對**每一幀**重算一次
  —— 但輸入是一張不會變的靜態圖，7500 幀算的是同一個結果。

  實測 30 秒片段：

  | 作法 | 耗時 |
  |---|---|
  | 每幀重算 gblur（照規格書字面） | 10 秒 |
  | 預合成 ＋ zoompan ＋ vignette | 7 秒 |
  | 預合成 ＋ 只有 vignette | 6 秒 |
  | **預合成 ＋ 只有 zoompan（暗角烘進靜態圖）** | **3 秒** |
  | static（兩者皆無） | 3 秒 |

  ★貴的是 vignette 不是 zoompan★ —— 這與直覺相反（zoompan 聽起來才像
  重活）。把暗角一起烘進預合成的靜態圖之後，**motion 模式的成本等於
  static**，呼吸動態變成免費的。

  代價：暗角會跟著畫面一起呼吸，而不是固定在畫框上。縮放範圍只有
  1.00–1.04，肉眼看不出來，換 2.3 倍的速度非常划算。
──────────────────────────────────────────────────────────────────────────
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Callable

from app.core import config
from app.core.bg_styles import is_style
from app.core.fsutil import atomic_write_text

# §4.3.2 的預設值都以 1080p 為基準，實際使用時依輸出高度等比縮放。
# 理由與 §4.3.1 的 blur_sigma 相同：這些量的單位是像素。
DEFAULTS: dict[str, Any] = {
    "fps": 25,
    "cover_blur_sigma": 40.0,     # 背景層高斯模糊（§4.3.2 A 步驟 2）
    # ★−0.18 不是規格書的 −0.25★（2026-09-04 實測回填）
    #   實測封面（平均亮度 101）套 −0.25 之後背景中段只剩 13/255，
    #   邊緣直接是 0 —— 那張 sigma=40 的高斯模糊等於白算，肉眼看到的
    #   就是一塊黑底。−0.18 讓背景維持 75，與封面的 119 有清楚層次，
    #   又不會亮到跟字幕搶。
    "cover_brightness": -0.18,
    "cover_saturation": 0.6,
    "cover_art_ratio": 2 / 3,     # 正方形封面邊長佔畫面高度的比例（1080p → 720）
    # ★封面必須往上讓開字幕帶，不能真的置中★（2026-09-04 實測回填）
    #   規格書 §4.3.2 A 步驟 3 寫「正方形置中疊上」，照做的結果是
    #   封面下緣（1080p 時 y=900）**直接切過上面那行歌詞**：
    #     KTV_LineA 的 MarginV=174、字級 72 → 文字佔 y≈820–906
    #     KTV_LineB 的 MarginV=90            → 文字佔 y≈904–990
    #   重疊 80px，看起來像圖層疊錯而不是設計。往上位移 120px 之後
    #   封面落在 y=60–780，與字幕帶留 40px 淨空，版面才是「圖在上、
    #   詞在下」。負值＝往上，同樣以 1080p 為基準等比縮放。
    "cover_art_offset_y": -120.0,
    # ★24 不是規格書的 8★（2026-09-04 實測回填）
    #   8px 在 720x720 的封面上佔 1.1%，放大四倍才勉強看得出來 ——
    #   等於寫了圓角但實際上是直角。24px 清楚可辨又不會像手機 App 圖示。
    "cover_corner_radius": 24.0,
    "cover_shadow": True,
    "cover_shadow_offset": 10.0,
    "cover_shadow_blur": 12.0,
    # ★預設關閉，與規格書 §4.3.2 A 步驟 5 相反★（2026-09-04 實測回填）
    #   vignette 在 16:9 上會拉出一個明顯的橢圓聚光，看起來像打光失誤
    #   而不是氛圍；而且四角一律被壓到 0（連 brightness=0 都一樣），
    #   背景在角落完全消失。留著設定讓想要的人開，但不當預設。
    "vignette": False,
    "breathe_period_s": 12.0,     # §4.3.2 A 步驟 4：12 秒一個呼吸週期
    "breathe_amount": 0.04,       # scale 1.00 ↔ 1.04
    # ★「呼吸（明顯）」★（2026-10-04 使用者回報「選了呼吸微動態沒有動態的感覺」）
    #   上面那組是「呼吸（輕）」：畫面邊緣每秒只動約 6px，盯著看才察覺得到。
    #   實測同一張封面相隔 3 秒的畫面差：輕 ≈ 2、明顯 ≈ 6.7（0–255 的平均差）。
    "breathe_strong_period_s": 8.0,
    "breathe_strong_amount": 0.10,
}

# 內建預設底圖（§4.3.3 第 4 層）。中性深藍紫漸層，不搶字幕。
DEFAULT_BACKDROP_NAME = "預設底圖.jpg"
DEFAULT_BACKDROP_SIZE = 1440          # 正方形，夠 4K 的 1440px 封面框用
DEFAULT_BACKDROP_C0 = "0x232946"
DEFAULT_BACKDROP_C1 = "0x121629"

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts", ".flv", ".m4v"}


def cover_follows_names(work_dir: Path) -> bool:
    """這首的背景封面是不是依歌手／歌名查來的（改名字就該重查，2026-10-03）。

    ★只有「查來的」或「預設底圖」才算★ 內嵌封面、自訂背景、有影像的來源
    都跟名字無關，重跑 S2 只是白做。改名字的兩條路（`/api/jobs/{id}/meta`
    與製作頁重送時帶新名字）共用這一支，判準只有一份。
    """
    try:
        vis = json.loads((work_dir / "visual.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return vis.get("kind") == "cover" and vis.get("cover_source") in ("musicbrainz", "default")


def opts_of(section: dict[str, Any] | None) -> dict[str, Any]:
    """把 `config.yaml` 的 `visual` 區塊疊到內建預設上。傳的是**區塊本身**。"""
    return {**DEFAULTS, **(section or {})}


def _run_ffmpeg(args: list[str], what: str) -> None:
    """跑 ffmpeg，失敗時給看得懂的錯誤。

    ★encoding="utf-8" 不可省★（Phase 1 鐵則）
    Windows 預設 cp950，ffmpeg 的輸出含非 cp950 字元時會在讀 stderr 這一步
    就炸掉，而且錯誤訊息完全看不出跟 ffmpeg 有關。
    """
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", *args],
                          capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"{what} 失敗：\n{proc.stderr[-1200:]}")


# ── 封面取得：§4.3.3 的四層降級 ──────────────────────────────────────────
def has_attached_pic(path: Path) -> bool:
    """來源是否帶內嵌封面（ID3 APIC、FLAC PICTURE、MP4 covr…）。"""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v",
         "-show_entries", "stream_disposition=attached_pic",
         "-of", "csv=p=0", path.as_posix()],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout
    return "1" in out


def extract_embedded_cover(source: Path, dst: Path) -> bool:
    """第 1 層：檔案內嵌封面。

    ★用 ffmpeg 而不是規格書寫的 mutagen★（2026-09-04 決定，已回填規格書）
      mutagen 每種容器的封面欄位都不一樣（ID3 是 APIC、FLAC 是 pictures、
      MP4 是 covr、Ogg 是 base64 塞在 comment 裡），要寫四段各自的解析。
      ffmpeg 把它們一律呈現為 `attached_pic` 視訊串流，一行指令通吃，
      而且 ffmpeg 本來就是硬相依。mutagen 仍用於 S1 讀文字標籤。
    """
    if not has_attached_pic(source):
        return False
    try:
        _run_ffmpeg(["-i", source.as_posix(), "-map", "0:v:0",
                     "-frames:v", "1", dst.as_posix()], "抽出內嵌封面")
    except RuntimeError:
        return False
    return dst.exists() and dst.stat().st_size > 0


def fetch_online_cover(meta: dict[str, Any], cfg: dict, dst: Path) -> bool:
    """第 2 層：MusicBrainz ＋ Cover Art Archive。

    可用 `config.yaml` 的 `metadata.musicbrainz_lookup: false` 整個關掉
    （純離線環境不該為了它等網路逾時）。
    """
    md = cfg.get("metadata", {})
    if not md.get("musicbrainz_lookup", True):
        return False

    from app.core.lyrics.base import ascii_header  # noqa: PLC0415
    from app.core.musicbrainz import fetch_cover, lookup_recording  # noqa: PLC0415

    ua = ascii_header(md.get("user_agent", ""),
                      "ktv-studio/1.0 (https://github.com/aiforme1225/ktv-studio)")
    match = lookup_recording(
        title=meta.get("title", ""), artist=meta.get("artist", ""),
        duration_ms=meta.get("duration_ms", 0),
        user_agent=ua, timeout_s=md.get("lookup_timeout_s", 5))
    if match is None or not match.release_id:
        return False

    data = fetch_cover(match.release_id, user_agent=ua)
    if not data:
        return False
    dst.write_bytes(data)
    return True


def ensure_default_backdrop(themes_dir: Path, opts: dict[str, Any]) -> Path:
    """第 4 層：內建預設底圖。不存在就用 ffmpeg 生一張並留著。

    ★做成「生成後留檔」而不是每次即時生★ 它要進 git（規格書說「專案內附」），
      但一張漸層圖不值得把二進位檔背進版本歷史 —— 生成規則寫在程式碼裡，
      任何一台電腦第一次跑就會有，且結果完全一致。
    """
    path = themes_dir / DEFAULT_BACKDROP_NAME
    if path.exists():
        return path
    themes_dir.mkdir(parents=True, exist_ok=True)
    s = DEFAULT_BACKDROP_SIZE
    # gradients 是無限來源，靠 -frames:v 1 收尾（與 s8 的 make_feather_mask 同理）
    _run_ffmpeg(
        ["-f", "lavfi", "-i",
         f"gradients=s={s}x{s}:c0={DEFAULT_BACKDROP_C0}:c1={DEFAULT_BACKDROP_C1}"
         f":x0=0:y0=0:x1={s}:y1={s}:nb_colors=2",
         "-frames:v", "1", "-q:v", "3", path.as_posix()],
        "生成內建預設底圖")
    return path


def resolve_cover(work_dir: Path, source: Path, meta: dict[str, Any], cfg: dict,
                  opts: dict[str, Any],
                  report: Callable[[float, str], None]) -> tuple[Path, str]:
    """§4.3.3 的四層降級鏈。回傳 (封面路徑, 來源標籤)。

    第 3 層（歌詞來源附帶的封面 URL）目前**必然落空**，原因有兩個，
    都不是這裡能解決的：
      1. S2 在 STAGE_ORDER 排在 S5 之前，第一次跑時根本還沒有 lyrics.json
      2. 唯一實作的歌詞來源 LRCLIB 不提供封面；會提供的魔鏡／KKBOX／
         網易雲都還沒實作，`LyricsSource` 也還沒有封面欄位
    等那些來源接上、且 `LyricsSource` 加了 cover_url 之後再補這一層。
    """
    cover = work_dir / "cover.jpg"

    report(20, "讀取內嵌封面")
    if extract_embedded_cover(source, cover):
        return cover, "embedded"

    report(40, "查詢 MusicBrainz 封面")
    try:
        if fetch_online_cover(meta, cfg, cover):
            return cover, "musicbrainz"
    except Exception:  # noqa: BLE001 — 線上查詢失敗只是降級，不該中斷流程
        pass

    report(70, "使用內建預設底圖")
    return ensure_default_backdrop(config.path_of("themes_dir"), opts), "default"


# ── 背景畫面合成（由 S8 在知道解析度後呼叫）─────────────────────────────
def make_rounded_mask(path: Path, size: int, radius: float) -> Path:
    """正方形圓角遮罩（白＝不透明）。只算一次，之後每幀只做便宜的 alphamerge。

    ★不可改成在 filtergraph 裡逐幀用 geq★ 理由與 s8 的 make_feather_mask
    完全相同：geq 是逐像素解譯運算式，單張就要幾十毫秒，乘上 7500 幀
    等於白白多花十分鐘算一張每幀都一樣的圖。

    圓角矩形的標準距離場：先把座標摺到第一象限並扣掉直邊長度，
    剩下的就是「到圓角圓心的距離」，超過半徑即在角落外。
    `+0.5` 與 `clip` 是為了讓邊緣有一個像素的漸變，避免鋸齒。
    """
    half = size / 2
    r = max(radius, 0.5)
    inner = half - r
    expr = (f"255*clip({r}-sqrt("
            f"pow(max(0,abs(X-{half:.1f})-{inner:.1f}),2)"
            f"+pow(max(0,abs(Y-{half:.1f})-{inner:.1f}),2)"
            f")+0.5,0,1)")
    _run_ffmpeg(["-f", "lavfi", "-i", f"color=black:s={size}x{size}",
                 "-vf", f"geq=lum='{expr}':cb=128:cr=128,format=gray",
                 "-frames:v", "1", path.as_posix()],
                "生成封面圓角遮罩")
    return path


def _scaled(value: float, th: int) -> float:
    """把 1080p 基準的像素量換算到實際輸出高度（§4.3.1）。"""
    return value * (th / 1080)


def _backdrop_chain(tw: int, th: int, opts: dict[str, Any]) -> str:
    """封面襯底的濾鏡串：鋪滿 → 高斯模糊 → 壓暗 → 降飽和（§4.3.2 A 步驟 1–2）。

    `build_background_still` 與 `build_backdrop` 共用 —— 「封面模糊」靜態圖裡的
    襯底，與其他背景樣式（背景推移、黑膠、頻譜、散景）墊在底下的那層必須一模一樣。
    """
    bg_sigma = _scaled(opts["cover_blur_sigma"], th)
    return (f"scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th},"
            f"gblur=sigma={bg_sigma:.1f},"
            f"eq=brightness={opts['cover_brightness']}:saturation={opts['cover_saturation']}")


def build_backdrop(image: Path, work_dir: Path, tw: int, th: int,
                   opts: dict[str, Any], *, style: str = "cover") -> Path:
    """只有襯底、不疊正方形封面的背景圖（2026-10-04，背景樣式與「不顯示封面」用）。

    `style="cover"` 是模糊壓暗的封面；`style="fill"` 是內建預設底圖（漸層，
    直接鋪滿，理由見 build_background_still）。尺寸可以不是 16:9 ——「背景推移」
    要一張比畫面大 12% 的圖來平移。
    """
    out = work_dir / f"backdrop_{style}_{tw}x{th}.png"
    chain = (_backdrop_chain(tw, th, opts) if style == "cover" else
             f"scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th}")
    vignette = ",vignette=PI/4" if opts.get("vignette", False) else ""
    # setsar=1 的理由見 build_background_still 的說明框（不加成品會被拉伸）
    _run_ffmpeg(["-i", image.as_posix(), "-filter_complex",
                 f"[0:v]setsar=1,{chain}{vignette}[out]",
                 "-map", "[out]", "-frames:v", "1", out.as_posix()],
                "合成背景襯底")
    return out


def build_background_still(image: Path, work_dir: Path, tw: int, th: int,
                           opts: dict[str, Any], *, style: str = "cover") -> Path:
    """把來源圖合成為一張完整的 16:9 靜態背景。

    產物依解析度命名（`background_1920x1080.png`），換解析度會另外生一張，
    不會互相覆蓋 —— `--resolution` 只重設 S8，不該連帶重跑 S3 的人聲分離。
    每次呼叫都重新合成（約 1 秒），改設定值一定會生效。

    ★三種風格，差別在「這張圖是襯底還是主角」★（2026-09-04 修正）
      一開始只分「要不要疊正方形封面」兩種，結果 `--background <圖片>`
      走到跟封面一樣的路徑，使用者指定的背景圖被 `gblur=sigma=40` 整張
      糊掉又壓暗 —— 那張圖等於白給。

      cover   專輯封面。圖本身當襯底：放大鋪滿→高斯模糊→壓暗，再把
              原圖以正方形置中疊上（§4.3.2 A）。模糊的是襯底不是主角。
      canvas  使用者自訂的背景圖。**主角，必須看得清楚**：原圖等比縮放
              完整放進畫面（不裁切不變形），只有letterbox 的空白處用
              模糊放大版填滿（§4.3.1）。
      fill    內建預設底圖。純漸層沒有內容要保留，直接放大裁切鋪滿，
              不模糊也不壓暗 —— 顏色是挑過的，再壓一次只會變成爛泥。
    """
    out = work_dir / f"background_{tw}x{th}.png"

    bg = _backdrop_chain(tw, th, opts)
    vignette = ",vignette=PI/4" if opts.get("vignette", False) else ""

    inputs = ["-i", image.as_posix()]

    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ 必須先把 SAR 正規化為 1:1，否則成品在播放器裡會被拉伸 ★★      ║
    # ║                                    （2026-09-04 實測踩到）        ║
    # ║                                                                  ║
    # ║ `scale` 濾鏡預設會**調整 SAR 來保留原始的顯示比例** —— 這是它的   ║
    # ║ 正常行為，但對我們是災難：任何經過縮放產生的封面（例如從 16:9    ║
    # ║ 影片截一張圖存成 900x900）都會帶著 SAR 16:9。那個值一路傳下去：  ║
    # ║                                                                  ║
    # ║   cover.jpg 900x900 SAR 16:9                                     ║
    # ║     → background_1920x1080.png SAR 16:9、DAR **256:81**          ║
    # ║       → 成品 MKV DAR 256:81 —— 1920x1080 的畫面被播放器拉成      ║
    # ║         3413x1080，整個橫向壓扁                                   ║
    # ║                                                                  ║
    # ║ ★這個 bug 在截圖裡看不出來★ 用 ffmpeg 取幀或用看圖軟體開 PNG 都  ║
    # ║ 會忽略 SAR，畫面完全正常；只有真正遵守 DAR 的播放器（瀏覽器、    ║
    # ║ VLC、PotPlayer）才會顯示成拉伸的。是瀏覽器回報 videoWidth=1517   ║
    # ║ （854 的畫面）才抓到。                                            ║
    # ║                                                                  ║
    # ║ 放在**所有 scale 之前**，讓後續的裁切幾何也都以方形像素計算。    ║
    # ╚══════════════════════════════════════════════════════════════════╝
    src = "[0:v]setsar=1,"

    if style == "fill":
        _run_ffmpeg([*inputs, "-filter_complex",
                     f"{src}scale={tw}:{th}:force_original_aspect_ratio=increase,"
                     f"crop={tw}:{th}{vignette}[out]",
                     "-map", "[out]", "-frames:v", "1", out.as_posix()],
                    "合成背景畫面")
        return out

    if style == "canvas":
        # §4.3.1：原始畫面 100% 完整保留，空白處以自己的模糊放大版填滿。
        # 這裡的模糊只作用在填充的邊條，中間的原圖不受影響。
        _run_ffmpeg([*inputs, "-filter_complex",
                     f"{src}{bg}[pad];"
                     f"{src}scale={tw}:{th}:force_original_aspect_ratio=decrease[fg];"
                     f"[pad][fg]overlay=(W-w)/2:(H-h)/2{vignette}[out]",
                     "-map", "[out]", "-frames:v", "1", out.as_posix()],
                    "合成背景畫面")
        return out

    art = int(round(th * opts["cover_art_ratio"] / 2)) * 2  # 取偶數，避開色度平面對齊問題
    mask = make_rounded_mask(work_dir / f"cover_mask_{art}.png", art,
                             _scaled(opts["cover_corner_radius"], th))
    inputs += ["-i", mask.as_posix()]

    square = (f"scale={art}:{art}:force_original_aspect_ratio=increase,crop={art}:{art}")

    # 封面的垂直位置。往上讓開字幕帶（見 DEFAULTS 的 cover_art_offset_y）。
    # 寫成 ffmpeg 運算式的加項，正負號直接吃設定值。
    dy = int(round(_scaled(opts["cover_art_offset_y"], th)))
    art_y = f"(H-h)/2{dy:+d}"

    if opts.get("cover_shadow", True):
        offset = int(round(_scaled(opts["cover_shadow_offset"], th)))
        blur = _scaled(opts["cover_shadow_blur"], th)
        # ★陰影的黑色方塊必須從封面本身派生，不能用 color= 產生★
        #   color= 是無限來源，在合成單張圖時靠 -frames:v 1 還收得掉，但這段
        #   filtergraph 日後若被搬去逐幀使用就會變成永不 EOF 的分支（§4.3.5 坑二）。
        #   從已經有限的封面串流 drawbox 成全黑，沒有這個風險。
        graph = (
            f"{src}split=3[c1][c2][c3];"
            f"[c1]{bg}[bg];"
            f"[c2]{square}[art];"
            f"[c3]{square},drawbox=color=black@1:t=fill[shade];"
            f"[1:v]format=gray,split=2[m1][m2];"
            f"[m2]gblur=sigma={blur:.1f}[msh];"
            f"[shade][msh]alphamerge[shadow];"
            f"[art][m1]alphamerge[artr];"
            f"[bg][shadow]overlay=(W-w)/2:{art_y}+{offset}[bg2];"
            f"[bg2][artr]overlay=(W-w)/2:{art_y}{vignette}[out]"
        )
    else:
        graph = (
            f"{src}split=2[c1][c2];"
            f"[c1]{bg}[bg];"
            f"[c2]{square}[art];"
            f"[art][1:v]alphamerge[artr];"
            f"[bg][artr]overlay=(W-w)/2:{art_y}{vignette}[out]"
        )

    _run_ffmpeg([*inputs, "-filter_complex", graph, "-map", "[out]",
                 "-frames:v", "1", out.as_posix()],
                "合成背景畫面")
    return out


def build_breathe_filter(src: str, dst: str, tw: int, th: int,
                         opts: dict[str, Any], *, strong: bool = False) -> str:
    """呼吸微動態（§4.3.2 A 步驟 4）。正弦緩慢縮放。

    `strong=False` 是「呼吸（輕）」（12 秒、1.00↔1.04），`True` 是
    「呼吸（明顯）」（8 秒、1.00↔1.10，2026-10-04 新增）。

    ★x／y 必須明寫置中★（規格書 §4.3.2 原本沒寫，已回填）
      zoompan 的 x／y 預設是 0，放大時會往**左上角**縮，看起來像畫面
      在往角落飄，而不是規格書要的「呼吸」。要置中就得自己算：
      `iw/2-(iw/zoom/2)`。
    """
    fps = opts["fps"]
    key = "breathe_strong_" if strong else "breathe_"
    period = max(int(round(opts[f"{key}period_s"] * fps)), 1)
    amount = opts[f"{key}amount"]
    z = f"1.0+{amount}*(1+sin(2*PI*on/{period}))/2"
    return (f"{src}zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d=1:s={tw}x{th}:fps={fps}{dst}")


# ── 階段進入點 ────────────────────────────────────────────────────────────
def run(work_dir: Path, source: Path, meta: dict[str, Any], cfg: dict, *,
        has_video: bool, background: str = "motion",
        report: Callable[[float, str], None] | None = None) -> dict[str, Any]:
    """執行 S2，產出 `visual.json`（純音訊來源另產 `cover.jpg`）。

    ★有影像的來源也要寫 visual.json★
      這樣 S8 的輸入相依（STAGE_REQUIRES）才能一律要求它，不必分兩種
      情況判斷。對有影像的來源它只是一張「畫面來自來源視訊」的字條，
      寫入成本接近零。
    """
    work_dir, source = Path(work_dir), Path(source)
    say = report or (lambda p, m: None)
    opts = opts_of(cfg.get("visual"))

    if has_video:
        say(100, "來源含影像，畫布濾鏡於 S8 依解析度計算")
        info: dict[str, Any] = {"kind": "video_source"}
    elif is_style(background):
        # 內建的背景樣式（2026-10-04 起 13 款，見 app/core/bg_styles.py）一律先備好
        # 封面：模糊襯底、封面卡、黑膠標籤、配色都從它來；不需要封面的樣式（星空、
        # 霓虹）也照抓 —— 使用者勾了「顯示專輯封面」時要疊在上面。
        cover, origin = (_reuse_cover(work_dir, meta)
                         or resolve_cover(work_dir, source, meta, cfg, opts, say))
        info = {
            "kind": "cover",
            "background": background,
            # 內建預設底圖不在 work_dir 裡，存絕對路徑；封面存相對路徑，
            # 工作區整個搬到另一台電腦仍然可用（§9.5 雙機可攜）
            "background_file": cover.name if cover.parent == work_dir else cover.as_posix(),
            "cover_source": origin,
            # 預設底圖是挑過顏色的漸層，直接鋪滿就好；再模糊壓暗一次
            # 只會變成爛泥，也不該在上面疊一個一模一樣的正方形
            "style": "fill" if origin == "default" else "cover",
            # 這張封面是拿哪組歌名／歌手查到的 —— 下次重跑 S2 時名字沒變就直接沿用
            # （見 _reuse_cover）
            "cover_query": _cover_query(meta),
        }
        say(100, f"封面來源：{origin}")
    else:
        # C：自訂本機背景（§4.3.2 C）
        custom = Path(background)
        if not custom.is_absolute():
            custom = config.ROOT / custom
        if not custom.exists():
            raise FileNotFoundError(
                f"「背景」選的自訂檔案不存在：{background}（CLI：--background）")
        ext = custom.suffix.lower()
        if ext in VIDEO_EXT:
            kind = "custom_video"
        elif ext in IMAGE_EXT:
            kind = "custom_image"
        else:
            raise ValueError(
                f"「背景」的自訂檔案只支援圖片（{'／'.join(sorted(IMAGE_EXT))}）"
                f"或影片（{'／'.join(sorted(VIDEO_EXT))}），收到：{ext or '無副檔名'}"
                f"（CLI：--background）")
        # 自訂背景圖是使用者挑的，必須看得清楚 —— canvas 風格只模糊填充
        # 用的邊條，中間的原圖完整保留（§4.3.1）
        info = {"kind": kind, "background": background,
                "background_file": custom.as_posix(), "style": "canvas"}
        say(100, f"自訂背景：{custom.name}")

    info["duration_ms"] = meta.get("duration_ms", 0)
    info["fps"] = opts["fps"]

    out = work_dir / "visual.json"
    atomic_write_text(out, json.dumps(info, ensure_ascii=False, indent=2))   # 換名撞上佔用會重試（fsutil）

    artifacts = ["visual.json"]
    if info.get("background_file") == "cover.jpg":
        artifacts.append("cover.jpg")
    return {"artifacts": artifacts, "meta": info}


def _cover_query(meta: dict[str, Any]) -> list[str]:
    return [str(meta.get("title") or ""), str(meta.get("artist") or "")]


def _reuse_cover(work_dir: Path, meta: dict[str, Any]) -> tuple[Path, str] | None:
    """上次已經抓到封面、而且歌名／歌手沒變 → 直接沿用，不再問 MusicBrainz。

    ★換背景樣式會重跑 S2★（background 對應 S2_visual），但封面跟樣式無關 ——
      實測重問一次 MusicBrainz 要 19 秒（每秒一次的速率限制＋兩次請求），換個
      背景就要白等。名字改過（製作頁修正歌手／歌名）時查詢條件不同，照常重查。
    ★預設底圖不沿用★ 上次查不到可能是網路斷了，或名字剛改對 —— 再問一次。
    """
    prev = load(work_dir)
    cover = Path(work_dir) / "cover.jpg"
    if (prev and prev.get("kind") == "cover"
            and prev.get("cover_source") in ("embedded", "musicbrainz")
            and prev.get("cover_query") == _cover_query(meta) and cover.exists()):
        return cover, prev["cover_source"]
    return None


def load(work_dir: Path) -> dict[str, Any] | None:
    """讀回 S2 的決策。S8 用它決定畫面怎麼來。"""
    p = Path(work_dir) / "visual.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))
