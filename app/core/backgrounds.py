"""純音訊來源的背景樣式：怎麼畫（規格書 §4.3.2.1，2026-10-04）。

樣式名單在 app/core/bg_styles.py；這裡負責把一款樣式變成 S8 的 ffmpeg 輸入與
濾鏡圖。S8 只呼叫 `plan()`，不認識任何一款樣式的細節。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 設計原則：貴的東西只做一次 ★★（延續 S2「背景預合成」的實測結論）     ║
║                                                                          ║
║ 逐幀跑 gblur／vignette 很貴，所以：                                      ║
║   · 模糊襯底、封面卡、唱片、配色漸層 —— 一首歌合成一次，存成 PNG         ║
║   · 散景／星空／霓虹 —— 與歌無關，第一次用到時預先算好一段無縫循環的    ║
║     短片（960×540），存在 主題/背景快取/，之後每首歌直接循環播放          ║
║   · 逐幀只剩 overlay／crop／rotate／zoompan 這類便宜的運算               ║
║ 實測 4 分鐘的歌（1080p 含燒字幕）：封面模糊約 50 秒，最貴的音樂頻譜約     ║
║ 85 秒（showfreqs 每幀做一次 FFT）。                                       ║
║                                                                          ║
║ ★「封面模糊」與「呼吸（輕）」沿用 S2 原本的合成程式★ 舊工作區（存的是     ║
║   static／motion）重壓出來與改版前一模一樣，不會因為換了一套畫法而變。    ║
║                                                                          ║
║ ★不顯示封面＝畫面上完全沒有封面的東西★（2026-10-04 使用者定案）        ║
║   不只拿掉正方形封面卡：模糊襯底、配色漸層、黑膠標籤原本都取自封面，     ║
║   一律改用內建預設背景（default_backdrop）。找不到封面時也是同一套。     ║
║   第一版只拿掉封面卡，取自封面的 9 款關掉後仍看得出封面 —— 使用者要的是  ║
║   「勾掉就完全看不到封面相關的圖案」。                                   ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import colorsys
import math
import os
import random
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from app.core import config, scenery
from app.core.bg_styles import style_of
from app.core.pipeline import s2_visual

# 循環短片的解析度與版本。★改了畫法要把 LOOP_VERSION 加一★ 否則各台電腦會
#   一直用舊的快取（檔名帶版本號，新版本自然會重新產生）。
LOOP_FPS = 25
# 2：2026-10-04 第二版畫法（使用者要求「有質感一點」，見 bg_art 的說明）
LOOP_VERSION = 3
# 縮圖與滑過預覽短片的版本（與循環短片分開：改了標籤、配色這類畫法時只要重做
# 縮圖，不必連 30 秒的散景循環一起重算）。也帶進縮圖網址，讓瀏覽器快取跟著換。
# 6：2026-10-05 音樂頻譜改用固定寬度分析（見 SPECTRUM_ANALYSIS_HALF），滑過預覽的柱子跟著變
# 7：2026-10-12 背景推移、星空閃爍改用 perspective 次像素平移（見 _pan_filter）
THUMB_VERSION = 7
# 個別樣式的畫法改版號：帶進工作區「背景預覽/」底片的快取鍵（s8_render._footage_key）。
#   ★只讓改了畫法的那幾款作廢★ 調 s8_render.BG_FOOTAGE_VERSION 會連沒改的十幾款一起重做。
#   2：2026-10-12 背景推移（含封面卡浮動）、星空閃爍改用 perspective 次像素平移
STYLE_REV: dict[str, int] = {"drift": 2, "starfield": 2}
CACHE_DIRNAME = "背景快取"
# 音樂頻譜的分析寬度（左右鏡像前的半邊）。★固定值、不跟著畫面解析度走★ ——
#   預覽底片（854×480）與成品（1920×1080）同一時刻的柱高才會一樣，見 plan() 的 spectrum
SPECTRUM_ANALYSIS_HALF = 960


@dataclass
class Plan:
    """S8 要的東西：接在既有輸入後面的 ffmpeg 輸入、濾鏡圖（產出 [vout]）、說明。"""
    inputs: list[str] = field(default_factory=list)
    graph: str = ""
    notes: list[str] = field(default_factory=list)
    still: Path | None = None       # 代表畫面（打點暫停時的預覽底片、縮圖）


def cache_dir() -> Path:
    """循環短片與縮圖的快取（不入庫，見 .gitignore；刪掉會自動重新產生）。"""
    d = config.path_of("themes_dir") / CACHE_DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    return d


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 快取檔只做一次，而且不可以被讀到一半 ★★（2026-10-04 使用者回報）      ║
# ║                                                                          ║
# ║ 製作頁一換配色，瀏覽器同時要 13 張縮圖；它們都要先做「這組配色的預設背景」║
# ║ —— 好幾個執行緒同時發現檔案不存在、同時開始寫，另一個執行緒的 ffmpeg 讀到 ║
# ║ 寫了一半的 PNG（"chunk too big"、"Invalid PNG signature"），那幾張縮圖就  ║
# ║ 變成破圖。實測 26 張並行做 6 輪，壞 6 張。                                ║
# ║                                                                          ║
# ║ 現在：同一個檔案一次只有一個執行緒在做（其他人排隊、做完直接拿），而且先 ║
# ║ 寫到暫存檔、寫完才改名 —— 任何人看到的都是完整的檔案。                    ║
# ╚══════════════════════════════════════════════════════════════════════════╝
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _path_lock(path: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(path), threading.Lock())


def _make_once(out: Path, make: Callable[[Path], Any]) -> Path:
    """`out` 不存在才呼叫 make(暫存路徑) 產生它；同一個檔案同時只做一次，寫完才改名。"""
    if out.exists() and out.stat().st_size > 0:
        return out
    with _path_lock(out):
        if out.exists() and out.stat().st_size > 0:      # 排隊時別人已經做好了
            return out
        out.parent.mkdir(parents=True, exist_ok=True)
        # 暫存檔保留原副檔名（PIL／ffmpeg 靠它判斷格式）
        tmp = out.with_name(f"{out.stem}.{os.getpid()}-{threading.get_ident()}.tmp{out.suffix}")
        try:
            make(tmp)
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
    return out


def _even(v: float) -> int:
    """取偶數 —— yuv420p 的色度平面要求寬高與座標對齊 2。"""
    return int(round(v / 2)) * 2


# ── 封面卡（與 S2 的正方形封面同一套幾何）──────────────────────────────────
def card_geometry(tw: int, th: int, opts: dict[str, Any]) -> tuple[int, int, int]:
    """正方形封面的邊長與左上角。數字與 s2_visual.build_background_still 相同：
    邊長 = 畫面高 × cover_art_ratio，往上讓開字幕帶 cover_art_offset_y。"""
    art = _even(th * opts["cover_art_ratio"])
    dy = int(round(opts["cover_art_offset_y"] * th / 1080))
    return art, (tw - art) // 2, (th - art) // 2 + dy


def make_card(cover: Path, out: Path, tw: int, th: int,
              opts: dict[str, Any]) -> tuple[Path, int, int]:
    """圓角封面卡＋陰影，存成透明 PNG。回傳 (檔案, 疊上去的 x, y)。"""
    from PIL import Image, ImageDraw, ImageFilter  # noqa: PLC0415

    art, x, y = card_geometry(tw, th, opts)
    s = th / 1080
    radius = opts["cover_corner_radius"] * s
    pad = int(round(40 * s))
    canvas = Image.new("RGBA", (art + pad * 2, art + pad * 2), (0, 0, 0, 0))
    if opts.get("cover_shadow", True):
        off = int(round(opts["cover_shadow_offset"] * s))
        m = Image.new("L", canvas.size, 0)
        ImageDraw.Draw(m).rounded_rectangle(
            (pad, pad + off, pad + art, pad + art + off), radius, fill=235)
        shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 255))
        shadow.putalpha(m.filter(ImageFilter.GaussianBlur(opts["cover_shadow_blur"] * s)))
        canvas = Image.alpha_composite(canvas, shadow)
    art_img = _fill(Image.open(cover).convert("RGB"), art, art).convert("RGBA")
    mask = Image.new("L", (art, art), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, art - 1, art - 1), radius, fill=255)
    art_img.putalpha(mask)
    canvas.alpha_composite(art_img, (pad, pad))
    canvas.save(out)
    return out, x - pad, y - pad


def _fill(img, w: int, h: int):
    """等比放大後置中裁切，鋪滿 w×h。"""
    from PIL import Image  # noqa: PLC0415

    sc = max(w / img.width, h / img.height)
    im = img.resize((max(w, math.ceil(img.width * sc)), max(h, math.ceil(img.height * sc))),
                    Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))


def _scenery_frame(src: Path, w: int, h: int, out: Path) -> None:
    """風景照 → 鋪滿 w×h、稍微壓暗的一張 JPEG（輪播的一格素材，見 plan 的風景輪播）。

    ★壓暗而不是加暗角★ 照片的主體常在畫面邊緣（海岸線、山稜），暗角會把它吃掉；
    整體壓暗 12% 讓白字黑邊在亮的天空上也清楚，照片本身的構圖不動。
    """
    from PIL import Image, ImageEnhance, ImageOps  # noqa: PLC0415

    # ★先照 EXIF 的方向轉正★（2026-10-19 加台灣那組時發現）：相機直接存的照片有些不旋轉像素，
    #   只在 EXIF 標「顯示時轉 180°」；PIL 開檔不會自己轉，不處理的話輪播裡那張是倒的
    #   （台灣 002 竹湖就是 orientation 3）。Commons 的檔案頁與縮圖會照 EXIF 轉，所以挑圖時看不出來。
    im = _fill(ImageOps.exif_transpose(Image.open(src)).convert("RGB"), w, h)
    ImageEnhance.Brightness(im).enhance(scenery.DIM).save(out, quality=92)


# ── 配色 ───────────────────────────────────────────────────────────────
def palette_colors(image: Path, n: int = 4) -> list[tuple[int, int, int]]:
    """封面的主要顏色，依面積排序，並調整成適合墊在字幕底下的亮度。

    ★亮度一律壓在 0.30–0.48★ 漸層是整個畫面的底，太亮會跟白色字幕搶。
    ★飽和度保底 0.22★ 灰色封面取出來全是灰，漸層會像壞掉的螢幕；保一點
      色相讓它看得出是「顏色」。
    """
    from PIL import Image  # noqa: PLC0415

    q = Image.open(image).convert("RGB").resize((128, 128)).quantize(colors=8, method=0)
    pal = q.getpalette()
    picked: list[tuple[int, int, int]] = []
    for _cnt, idx in sorted(q.getcolors(), reverse=True):
        r, g, b = pal[idx * 3: idx * 3 + 3]
        hue, sat, val = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        sat = min(max(sat, 0.22), 0.85)
        val = 0.30 + 0.18 * (len(picked) % 3) / 2
        rgb = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(hue, sat, val))
        if rgb not in picked:
            picked.append(rgb)                      # type: ignore[arg-type]
        if len(picked) >= n:
            break
    while len(picked) < n:                          # 封面只有一兩種顏色時補滿
        picked.append(picked[len(picked) % max(len(picked), 1)] if picked else (40, 44, 80))
    return picked


# ── 內建預設背景（不顯示封面、或找不到封面時用）────────────────────────────
DEFAULT_BG_VERSION = 2
# ★不用封面時的配色★ 從預設背景取色會拿到四個差不多的深藍紫，網格漸層、流動漸層
#   因此變成一整片暗靛色（第二版實測）。改用一組色相拉開的設計配色：靛、天藍、
#   洋紅、紫 —— 與預設背景同一個色系，但彼此分得開。
DEFAULT_PALETTE: list[tuple[int, int, int]] = [(110, 70, 210), (40, 130, 205),
                                               (185, 60, 150), (72, 46, 140)]


def default_backdrop(cols: Any = None) -> Path:
    """內建的預設背景（1920×1080）：極光霧面，見 bg_art.aurora_mist。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼不直接用 主題/預設底圖.jpg ★★（2026-10-04）                   ║
    ║                                                                      ║
    ║ 那張是平滑的兩色漸層。呼吸、背景推移這類「縮放平移」在上面沒有任何  ║
    ║ 紋理可以讓人看出在動（實測相隔 3 秒的畫面差 0.20）—— 這正是使用者    ║
    ║ 一開始回報「背景沒有動態的感覺」的那首歌的情況。這張有被雜訊扭曲過  ║
    ║ 的色霧與細小的微光，縮放平移都看得出來。                             ║
    ║ 程式產生、存在快取裡（不入庫），每台電腦第一次用到時做一次。          ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    from app.core import bg_art  # noqa: PLC0415

    if cols:
        # 自訂配色的預設背景：依配色另存一份（同一組配色、不同首歌共用）
        out = _palette_dir() / f"預設背景_{_key(cols)}_v{DEFAULT_BG_VERSION}.png"
        return _make_once(out, lambda t: bg_art.aurora_mist(1920, 1080, cols=cols).save(t))
    out = cache_dir() / f"預設背景_v{DEFAULT_BG_VERSION}.png"
    return _make_once(out, lambda t: bg_art.aurora_mist(1920, 1080).save(t))


def _key(obj: Any) -> str:
    """配色（或任何參數組）的短雜湊，用在快取檔名。"""
    import hashlib  # noqa: PLC0415
    return hashlib.md5(repr(obj).encode()).hexdigest()[:10]


def _palette_dir() -> Path:
    """自訂配色的快取（預設背景、循環短片）。同一組配色、不同首歌共用。"""
    d = cache_dir() / "自訂配色"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ── 循環短片（散景、星空閃爍、霓虹格線：與歌無關，全部的歌共用一份）──────────
# 名稱 → (產生一格的函式, 寬, 高, 循環秒數)
#   ★星空與霓虹用 1920×1080★ 細小的星點與格線放大後會糊（第二版要求「有質感」）；
#   散景本來就是模糊的光斑，960×540 放大看不出差別，循環又長（30 秒），省一點。
def _loops() -> dict[str, tuple[Callable[[int, int, float, Any], Any], int, int, float]]:
    from app.core import bg_art  # noqa: PLC0415
    return {
        "bokeh": (lambda w, h, p, c: bg_art.bokeh(w, h, p, c), 960, 540, 30.0),
        "starfield": (lambda w, h, p, c: bg_art.night_sky(w, h, p, c), 1920, 1080, 12.0),
        "neon": (lambda w, h, p, c: bg_art.synthwave(w, h, p, static=False, cols=c),
                 1920, 1080, 2.0),
    }


def _encode_frames(out: Path, frames: Iterator[Any], w: int, h: int, what: str) -> Path:
    """把一格格的 PIL 圖接成 H.264 短片（寫到暫存檔再改名，中斷不留壞檔）。"""
    tmp = out.with_suffix(".tmp.mp4")
    proc = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{w}x{h}", "-r", str(LOOP_FPS), "-i", "-",
         "-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p",
         tmp.as_posix()], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for im in frames:
            proc.stdin.write(im.convert("RGB").tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0:
            raise RuntimeError(f"產生背景循環「{what}」失敗：{err[-800:]}")
    except BaseException:
        proc.kill()
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(out)
    return out


def ensure_loop(name: str, report: Callable[[str], None] | None = None, *,
                cols: Any = None, size: tuple[int, int] | None = None) -> Path:
    """取得（必要時先產生）一段無縫循環的背景短片。

    ★與歌無關，所以只產生一次★ 存在 主題/背景快取/，全部的歌、全部的解析度都共用。
    第一次約 5–15 秒，之後直接用。
    """
    frame_of, w, h, seconds = _loops()[name]
    if size:                                   # 滑過預覽用的小尺寸
        w, h = size
    if cols is None and size is None:
        out = cache_dir() / f"{name}_v{LOOP_VERSION}.mp4"
    else:
        # ★自訂配色與小尺寸另外存★ 同一組配色（例如預設的「海洋藍綠」）不同首歌共用
        out = _palette_dir() / f"{name}_{_key((cols, w, h))}_v{LOOP_VERSION}.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out
    if report:
        report(f"第一次使用「{name}」背景，先產生循環畫面（之後不必再做）")
    n = int(round(seconds * LOOP_FPS))
    return _make_once(out, lambda t: _encode_frames(
        t, (frame_of(w, h, f / n, cols) for f in range(n)), w, h, name))


FLOW_W, FLOW_H, FLOW_SECONDS = 480, 270, 12.0


def ensure_flow_loop(work_dir: Path, cols: list[tuple[int, int, int]], exact: bool = False) -> Path:
    """流動漸層的循環短片（★每首歌一份★ 顏色取自這首的封面或預設背景）。

    網格漸層全是平滑的色塊，480×270 放大到 1080p 看不出差別；一格約 20ms，
    12 秒的循環約 6 秒做完。檔名帶顏色的雜湊：換封面、開關封面時自動重做。
    """
    import hashlib  # noqa: PLC0415

    from app.core import bg_art  # noqa: PLC0415

    key = hashlib.md5(repr((cols, exact, LOOP_VERSION)).encode()).hexdigest()[:10]
    out = Path(work_dir) / f"flow_loop_{key}.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out
    for old in Path(work_dir).glob("flow_loop_*.mp4"):      # 舊配色的那份沒用了
        # ★刪不掉就留著★ 樣式設定頁換配色時，上一組的那份可能正被另一個請求的
        #   ffmpeg 讀著（Windows 不讓刪開著的檔）—— 為了清舊檔讓這次失敗不划算
        try:
            old.unlink(missing_ok=True)
        except OSError:
            pass
    n = int(round(FLOW_SECONDS * LOOP_FPS))
    frames = (bg_art.mesh_gradient(FLOW_W, FLOW_H, cols, f / n, static=False, exact=exact)
              for f in range(n))
    return _make_once(out, lambda t: _encode_frames(t, frames, FLOW_W, FLOW_H, "流動漸層"))


def _accent(cols: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    """頻譜柱的主色：這組配色裡最鮮豔的那個顏色，提亮到接近滿。"""
    from app.core import bg_art  # noqa: PLC0415

    pal = bg_art.rich_palette(cols)
    best = max(pal, key=lambda c: float(c.max() - c.min()))
    hi = best * (240.0 / max(1.0, float(best.max())))
    return tuple(int(v) for v in hi)          # type: ignore[return-value]


# ── 組合 ───────────────────────────────────────────────────────────────
def _still_input(path: Path, fps: int, vdur: str) -> list[str]:
    # ★-t 一定要在 -i 之前★ -loop 1 是無限來源，濾鏡圖裡有一條永不結束的分支，
    #   ffmpeg 就不會收尾（§4.3.5 坑二，實測掛過 20 分鐘）
    return ["-loop", "1", "-framerate", str(fps), "-t", vdur, "-i", path.as_posix()]


def _pan_filter(zoom: float, fps: int, period_x: float, period_y: float) -> str:
    """整張畫面放大 zoom 倍、以次像素慢慢平移（背景推移、星空閃爍共用，2026-10-12）。

    取代原本的「先放大成 zoom 倍的大圖，再 `crop=x='…':y='…'` 取畫面大小的一塊」：
    crop 只能整數像素（yuv420p 的色度還是 2px 一跳），每格移不到 1px 時畫面會停幾格、
    跳一下（與風景輪播 v3.88 同一個問題）。perspective 以雙線性內插取樣，位移可以是小數。

    · ★放大與平移在同一步做，輸入輸出都是畫面大小★ 第一版是在放大後的大圖上平移再 crop，
      背景推移 4 分鐘的歌壓製多 66 秒；在畫面大小上做省掉放大那一步、運算的像素也少兩成
      （數字見 scripts/measure_bg_smoothness.py 與規格書 §4.3.2）
    · 取來源中 W/zoom × H/zoom 的一塊撐滿輸出；這一塊的左上角 (X, Y) 在 0～W−W/zoom 之間，
      x 是週期 period_x 秒的 sin、y 是 period_y 秒的 cos —— 軌跡與原本的 crop 相同
      （原本在大圖上移 0～(zoom−1)·W 像素，換回原圖的座標就是 0～W−W/zoom）
    · perspective 的運算式沒有 t，只有格數 `in` → 秒數＝in/fps（★輸入要是成品的 fps★）
    """
    x = f"((W-W/{zoom:g})/2*(1+sin(2*PI*in/{fps}/{period_x:g})))"
    y = f"((H-H/{zoom:g})/2*(1+cos(2*PI*in/{fps}/{period_y:g})))"
    return (f"perspective=x0='{x}':y0='{y}':x1='{x}+W/{zoom:g}':y1='{y}'"
            f":x2='{x}':y2='{y}+H/{zoom:g}':x3='{x}+W/{zoom:g}':y3='{y}+H/{zoom:g}'"
            ":interpolation=linear:eval=frame")


def _composite(base, layers: list[tuple[Path, int, int]], out: Path) -> Path:
    """把幾個透明 PNG 疊到底圖上，存成代表畫面。"""
    from PIL import Image  # noqa: PLC0415

    im = base.convert("RGBA")
    for p, x, y in layers:
        im.alpha_composite(Image.open(p).convert("RGBA"), (x, y))
    # ★先寫暫存再換上，換不上就等一下再試★（2026-10-11）
    #   同一個檔名每換一次樣式就重寫一次。直接覆寫時，前一次剛寫好的檔若正被
    #   防毒軟體掃描、或系統忙碌時尚未放開，Windows 會回 Errno 22／PermissionError
    #   （全套測試平行跑時實際出現過）。與 jobstore.save 同一套作法。
    tmp = out.with_name(f"{out.stem}.{os.getpid()}-{threading.get_ident()}.tmp{out.suffix}")
    try:
        im.convert("RGB").save(tmp)
        for attempt in range(10):
            try:
                tmp.replace(out)
                break
            except OSError:
                if attempt == 9:
                    raise
                time.sleep(0.2)
    finally:
        tmp.unlink(missing_ok=True)
    return out


def plan(style: str, *, work_dir: Path, image: Path, cover_real: bool,
         show_cover: bool, tw: int, th: int, fps: int, vdur: float, base_index: int,
         source: Path, opts: dict[str, Any],
         report: Callable[[str], None] | None = None,
         colors: Any = None, preview: bool = False,
         loop_dir: Path | None = None) -> Plan:
    """把一款背景樣式變成 S8 的輸入與濾鏡圖。

    `image`       封面（cover_real=True）或內建預設底圖（找不到封面時）
    `base_index`  這些輸入在 ffmpeg 指令裡的起始索引（S8 前面已有來源與伴奏）
    回傳的 graph 產出 `[vout]`，尺寸 tw×th、SAR 1:1。

    ★不顯示封面（或找不到封面）時，畫面上不可以有任何從封面來的東西★
    （2026-10-04 使用者定案）不只拿掉正方形封面卡 —— 模糊襯底、配色、黑膠標籤
    原本都取自封面，一律改用內建預設背景（default_backdrop）與它的配色。
    做法是在最前面把 `image` 換掉，後面每一款樣式都只認 `image`，不必逐款判斷。

    `colors`  使用者選的背景配色（2–3 個 (r, g, b)），None ＝ 自動。給了就**每一款都照它畫**：
              程式產生的畫面用這組顏色重畫，取自封面的模糊背景依明暗染成這組漸層。
    `preview` 滑過預覽用：循環短片做成小尺寸（第一次做也只要一兩秒）
    `loop_dir` 流動漸層的循環畫面放哪（沒給＝work_dir）。樣式設定頁的背景預覽把中間檔
              寫進每個請求自己的暫存資料夾，循環畫面若也跟著放進去，每次都要重做 6 秒；
              指到歌曲的工作區，就與成品（S8）共用同一份（2026-10-05）
    """
    from PIL import Image  # noqa: PLC0415

    work_dir = Path(work_dir)
    p = Plan()
    vd = f"{vdur:.3f}"
    idx = base_index

    def add_still(path: Path) -> int:
        nonlocal idx
        p.inputs += _still_input(path, fps, vd)
        idx += 1
        return idx - 1

    # ★這一行決定整首歌的畫面裡有沒有封面★ 有封面而且要顯示，才用封面；
    #   否則（使用者關掉、或根本沒找到）換成內建預設背景 —— 之後的襯底、配色、
    #   唱片標籤全都跟著 image 走，自然就不含封面的任何圖案或顏色。
    use_cover = show_cover and cover_real
    # 配色一律轉成 tuple —— 下游幾個畫面有 lru_cache，配色是快取鍵的一部分
    ct = tuple(tuple(int(v) for v in c) for c in colors) if colors else None
    if not use_cover:
        image = default_backdrop(ct)
    with_card = use_cover
    # 封面：模糊壓暗當襯底；預設背景：本身就是挑過的畫面，直接鋪滿（理由見
    # s2_visual.build_background_still 的 fill）
    bd_style = "cover" if use_cover else "fill"

    def backdrop(w: int = tw, h: int = th) -> Path:
        bp = s2_visual.build_backdrop(image, work_dir, w, h, opts, style=bd_style)
        if use_cover and ct:
            # 自訂配色＋封面：模糊封面依明暗染成使用者的漸層（保留光影、換掉顏色）
            from app.core import bg_art  # noqa: PLC0415
            out = work_dir / f"backdrop_tint_{w}x{h}.png"
            bg_art.tint(Image.open(bp), ct).save(out)
            return out
        return bp

    def card() -> tuple[Path, int, int] | None:
        if not with_card:
            return None
        return make_card(image, work_dir / f"cover_card_{tw}x{th}.png", tw, th, opts)

    def overlay_card(src: str, c: tuple[Path, int, int] | None, *, float_y: bool = False) -> str:
        """把封面卡疊上去（沒有卡就原樣通過），最後統一成 [vout]。

        `float_y`  封面卡輕輕上下浮動（背景推移用）。★浮動用 perspective 次像素平移，不改
                   overlay 的 y★（2026-10-12）overlay 的座標只能是整數（yuv420p 的色度還是
                   2px 一跳），振幅 6px、6 秒一週期，每格最多只移 0.25px —— 卡片停三四格才跳
                   一下（實測相鄰兩格差異的變異係數 3.41、49% 的格完全沒動）。改成：卡片上下
                   先補一圈透明邊（perspective 超出邊界時沿用最邊上那一排，邊上要是透明的），
                   在卡片自己的小圖層裡平移，overlay 的位置固定不動。
        """
        if c is None:
            return f"{src}setsar=1[vout]"
        ci = add_still(c[0])
        if not float_y:
            return f"{src}[{ci}:v]overlay=x={c[1]}:y={c[2]},setsar=1[vout]"
        amp = 6 * th / 1080
        m = math.ceil(amp) + 2                      # 上下各補 m 排透明，裝得下最大位移
        # 輸出第 y 排取自來源第 y−s 排 ＝ 整張往下移 s；`in` 是格數（perspective 沒有 t）
        s = f"({amp:.2f}*sin(2*PI*in/{fps}/6))"
        persp = (f"perspective=x0=0:y0='-{s}':x1=W:y1='-{s}':x2=0:y2='H-{s}':x3=W:y3='H-{s}'"
                 ":interpolation=linear:eval=frame")
        return (f"[{ci}:v]format=rgba,pad=iw:ih+{2 * m}:0:{m}:color=black@0,{persp}[vcf];"
                f"{src}[vcf]overlay=x={c[1]}:y={c[2] - m},setsar=1[vout]")

    def pal(n: int) -> list[tuple[int, int, int]]:
        """這首的配色：使用者選了就用它；否則用封面就取封面的主色，不用封面就用預設配色。"""
        if ct:
            return [ct[i % len(ct)] for i in range(n)]
        return palette_colors(image, n) if use_cover else DEFAULT_PALETTE[:n]

    stem = work_dir / f"bg_{style}_{tw}x{th}"
    label = style_of(style)["label"]

    if style in ("static", "motion", "breathe"):
        # ★沿用 S2 原本的合成★（說明見模組開頭）—— 有封面＋要顯示 → 封面模糊＋封面卡；
        #   有封面但不顯示 → 只有模糊襯底；沒封面 → 內建預設底圖鋪滿
        if with_card and ct:
            # 自訂配色＋封面卡：染過色的襯底再疊封面卡（原本那支合成一步到位、沒辦法染色）
            c = card()
            still = _composite(Image.open(backdrop()), [c] if c else [], stem.with_suffix(".png"))
        else:
            still = s2_visual.build_background_still(image, work_dir, tw, th, opts,
                                                     style="cover" if with_card else "fill")
        i = add_still(still)
        if style == "static":
            p.graph = f"[{i}:v]setsar=1[vout]"
        else:
            strong = style == "breathe"
            p.graph = s2_visual.build_breathe_filter(f"[{i}:v]", "[vbr]", tw, th, opts,
                                                     strong=strong) + ";[vbr]setsar=1[vout]"
            k = "breathe_strong_" if strong else "breathe_"
            p.notes.append(f"{label}（{opts[k + 'period_s']:g} 秒一次、幅度 "
                           f"{opts[k + 'amount']:.0%}，暗角已烘進靜態圖）")
        p.still = still

    elif scenery.region_of(style):
        # ╔══════════════════════════════════════════════════════════════════╗
        # ║ ★★ 世界風景照輪播（2026-10-11，app/core/scenery.py）★★           ║
        # ║                                                                  ║
        # ║ 每張停 SLIDE_S 秒、與下一張 FADE_S 秒淡入淡出（xfade），同時以畫面 ║
        # ║ 中心緩慢縮放 ZOOM（單數張放大、雙數張縮小，一路同方向會越來越近）。║
        # ║ ★縮放用 perspective（次像素內插），不用 crop／zoompan★ 兩者都只能 ║
        # ║ 整數像素移動，慢速時畫面停幾格跳一下（使用者回報「很像 lag」）。  ║
        # ║ ★先用 PIL 縮成畫面大小再交給 ffmpeg★ 原圖是                       ║
        # ║ 4K，`-loop 1` 會每一格都重新解碼一次，4K JPEG 一首歌要解七千多次。 ║
        # ║ ★背景配色不套★（使用者定案：照片維持原色）；封面卡照開關。         ║
        # ╚══════════════════════════════════════════════════════════════════╝
        region = scenery.region_of(style)
        # 起點取自「這首歌的工作區名稱」。★樣式設定頁的背景預覽在暫存資料夾裡合成★
        #   （work_dir＝每個請求一個的 _tmp_…，loop_dir 才是歌曲的工作區）—— 用 work_dir
        #   的名字的話，預覽與成品從不同的照片開始，預覽就不是成品的樣子（2026-10-11 實測抓到）
        seed = (loop_dir or work_dir).name if not preview else "preview"
        # ★滑過預覽只有 6 秒★ 照每張 10 秒放的話看不到換圖，認不出是輪播 ——
        #   預覽時每張縮成片長的一半（成品仍是 SLIDE_S）
        slide = min(scenery.SLIDE_S, vdur / 2) if preview else scenery.SLIDE_S
        photos = scenery.pick(region, vdur * scenery.SLIDE_S / slide, seed)
        c = card()
        if not photos:
            # 照片還沒下載：退回內建預設背景，照常壓得出來，並講清楚怎麼補
            still = _composite(Image.open(backdrop()), [c] if c else [], stem.with_suffix(".png"))
            i = add_still(still)
            p.graph = f"[{i}:v]setsar=1[vout]"
            p.still = still
            p.notes.append(f"⚠ {label}的照片還沒下載，暫用內建背景 —— "
                           "到「設定」頁的「環境檢查」下載後再重壓就會有")
        else:
            pw, ph = tw, th      # 縮放在畫面內做（放大最多 ZOOM），照片鋪滿畫面就好
            # 預覽的暫存資料夾收尾時只刪檔案、不刪子資料夾 → 預覽直接放在 work_dir
            cache = work_dir if preview else work_dir / "scenery"
            cache.mkdir(parents=True, exist_ok=True)
            fade = min(scenery.FADE_S, slide / 4)
            seg = slide + fade
            labels = []
            for k, src_p in enumerate(photos):
                out = cache / f"{src_p.stem}_{pw}x{ph}.jpg"
                _make_once(out, lambda t, s=src_p: _scenery_frame(s, pw, ph, t))
                # 最後一張留到歌曲結束（多給一段，最後再統一裁到 vdur）
                dur = seg if k < len(photos) - 1 else max(seg, vdur - k * slide + 1)
                p.inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}",
                             "-i", out.as_posix()]
                # z ＝ 這一格裁掉的比例（0 → ZOOM 是放大、ZOOM → 0 是縮小）；perspective 的
                #   時間只有格數 `in`（沒有 t），所以用格數換算。四個角往中心收 z/2，雙線性內插。
                #   ★縮放以「每張停留的時間」為準★ 最後一張多留的那段不要拉長縮放速度。
                nfr = max(1, round(seg * fps))
                prog = f"min(in/{nfr},1)"
                z = (f"({scenery.ZOOM}*{prog})" if k % 2 == 0
                     else f"({scenery.ZOOM}*(1-{prog}))")
                persp = (f"perspective=x0='W*{z}/2':y0='H*{z}/2':x1='W-W*{z}/2':y1='H*{z}/2'"
                         f":x2='W*{z}/2':y2='H-H*{z}/2':x3='W-W*{z}/2':y3='H-H*{z}/2'"
                         ":interpolation=linear:eval=frame")
                labels.append(f"[{idx}:v]format=yuv420p,{persp},"
                              f"fps={fps},setsar=1,settb=AVTB[sc{k}]")
                idx += 1
            chain, cur = [], "[sc0]"
            for k in range(1, len(photos)):
                nxt = f"[sx{k}]"
                chain.append(f"{cur}[sc{k}]xfade=transition=fade:duration={fade:g}"
                             f":offset={k * slide:.3f}{nxt}")
                cur = nxt
            p.graph = ";".join(labels + chain + [f"{cur}trim=duration={vd},setpts=PTS-STARTPTS[vsc]",
                                                  overlay_card("[vsc]", c)])
            first = cache / f"{photos[0].stem}_{pw}x{ph}.jpg"
            base = Image.open(first).convert("RGB")
            off = ((pw - tw) // 2, (ph - th) // 2)
            p.still = _composite(base.crop((off[0], off[1], off[0] + tw, off[1] + th)),
                                 [c] if c else [], stem.with_suffix(".png"))
            p.notes.append(f"{label}：{len(photos)} 張、每張 {scenery.SLIDE_S:g} 秒"
                           f"（這組共 {len(scenery.available(region))} 張，"
                           f"從第 {scenery.start_index(seed, len(scenery.available(region))) + 1} 張開始）")

    elif style in ("palette", "sunset", "stars"):
        from app.core import bg_art  # noqa: PLC0415
        if style == "palette":
            base = bg_art.mesh_gradient(tw, th, pal(4), exact=bool(ct))
        elif style == "sunset":
            base = bg_art.synthwave(tw, th, cols=ct)
        else:
            base = bg_art.night_sky(tw, th, cols=ct)
        c = card()
        still = _composite(base, [c] if c else [], stem.with_suffix(".png"))
        i = add_still(still)
        p.graph = f"[{i}:v]setsar=1[vout]"
        p.still = still

    elif style == "drift":
        # 背景圖放大 12%，慢慢平移（x、y 週期不同，軌跡不會一直重複）；
        # 封面卡另外輕輕上下浮動 —— 背景與前景動的方向不同，才有景深感
        # ★平移用 perspective（次像素），不用 crop★（2026-10-12）理由同風景輪播：crop 只能
        #   整數像素，正弦軌跡在兩端放慢時停幾格跳一下（實測變異係數 0.49、19% 的格沒動）
        #   ★先轉 yuv420p 再平移★ 底圖是 PNG（RGB），不轉的話 perspective 在三個全解析度
        #   平面上算，實測慢兩成
        i = add_still(backdrop())
        c = card()
        p.graph = (f"[{i}:v]format=yuv420p,{_pan_filter(1.12, fps, 20, 26)}[vd];"
                   + overlay_card("[vd]", c, float_y=True))
        p.still = _composite(Image.open(backdrop()), [c] if c else [], stem.with_suffix(".png"))

    elif style == "vinyl":
        art, _ax, ay = card_geometry(tw, th, opts)
        dd = _even(th * 0.70)
        dx, dy = (tw - dd) // 2, ay + art // 2 - dd // 2      # 與封面卡同一個中心
        from app.core import bg_art  # noqa: PLC0415
        label = (_fill(Image.open(image).convert("RGB"), 1024, 1024) if with_card else None)
        L = bg_art.vinyl_layers(dd, label, pal(1)[0], th)
        disc = work_dir / f"vinyl_disc_{dd}.png"
        L["disc"].save(disc)
        # 陰影烘進背景（不動）；反光與唱臂合成一張蓋在最上面（也不動）
        pad = L["shadow_pad"]
        base = Image.open(backdrop()).convert("RGBA")
        base.paste(L["shadow"], (dx - pad, dy - pad), L["shadow"])   # paste 才吃得了負座標
        base_p = work_dir / f"vinyl_base_{tw}x{th}.png"
        base.convert("RGB").save(base_p)
        top = Image.new("RGBA", L["tonearm"].size, (0, 0, 0, 0))
        top.alpha_composite(L["gloss"], (0, 0))
        top = Image.alpha_composite(top, L["tonearm"])              # 唱臂壓在反光上面
        top_p = work_dir / f"vinyl_top_{dd}.png"
        top.save(top_p)
        bi = add_still(base_p)
        di = add_still(disc)
        ti = add_still(top_p)
        p.graph = (f"[{di}:v]format=rgba,rotate=a='2*PI*t/8':c=none:ow={dd}:oh={dd}[vdisc];"
                   f"[{bi}:v][vdisc]overlay={dx}:{dy}[vv1];"
                   f"[vv1][{ti}:v]overlay={dx}:{dy},setsar=1[vout]")
        p.notes.append("黑膠唱片：8 秒轉一圈")
        p.still = _composite(Image.open(base_p), [(disc, dx, dy), (top_p, dx, dy)],
                             stem.with_suffix(".png"))

    elif style == "spectrum":
        art, _ax, ay = card_geometry(tw, th, opts)
        sh = _even(th * 0.39)
        sy = ay + art - sh                     # 柱子的底與封面卡的底切齊
        bi = add_still(backdrop())
        # 音訊另外再開一次來源 —— 不跟成品的原始音軌搶同一條串流
        p.inputs += ["-t", vd, "-i", source.as_posix()]
        ai = idx
        idx += 1
        c = card()
        # ★第二版：一根根獨立、帶漸層與光暈的柱子★ 第一版是一整片白色的頻譜剪影。
        #   ① showfreqs 出半寬 → 左右鏡像接起來（對稱）
        #   ② 橫向縮到 BARS 欄再用最近鄰放大回來 —— 每根柱子頂端是平的
        #   ③ 二值化後乘上梳狀遮罩切出柱與柱之間的縫
        #   ④ 拿它當透明度蓋在漸層色上，另外一份模糊當光暈
        #   有封面卡時低頻放兩側（最會跳的部分不要被封面擋住），沒有時放中間
        from app.core import bg_art  # noqa: PLC0415
        # ★頻譜分析的寬度固定 960，不跟著畫面解析度走★（2026-10-05）
        #   原本是 tw // 2：1080p 分析 960 欄、854×480 的預覽底片只有 427 欄 ——
        #   每根柱子平均到的頻率範圍不同，同一時刻的柱高就不一樣（實測抽格
        #   PSNR 只有 27–30 dB，肉眼看得出柱子起伏不同）。預覽底片要與成品一致，
        #   分析就得在同一個寬度做。960 正是 1080p 原本的值，所以成品一個像素都不變。
        bars, half = 64, SPECTRUM_ANALYSIS_HALF
        grad_p = work_dir / f"spec_grad_{tw}x{sh}.png"
        bg_art.spectrum_gradient(tw, sh, _accent(pal(4))).save(grad_p)
        comb_p = work_dir / f"spec_comb_{tw}x{sh}_{bars}.png"
        bg_art.comb_mask(tw, sh, bars).save(comb_p)
        gi = add_still(grad_p)
        ci = add_still(comb_p)
        stack = "[vsr][vsl2]" if c else "[vsl2][vsr]"
        sig = 9 * th / 1080
        p.graph = (f"[{ai}:a]showfreqs=s={half}x{sh}:mode=bar:ascale=log:fscale=log"
                   f":win_size=2048:colors=white:rate={fps},format=gray,split[vsr][vsl];"
                   f"[vsl]hflip[vsl2];{stack}hstack=inputs=2,"
                   f"scale={bars}:{sh}:flags=area,lut=c0='if(gt(val,90),255,0)',"
                   f"scale={tw}:{sh}:flags=neighbor[vsm];"
                   f"[{ci}:v]format=gray[vcomb];[vsm][vcomb]blend=all_mode=multiply[vsk];"
                   f"[{gi}:v][vsk]alphamerge,split[vsb0][vsg0];"
                   f"[vsb0]colorchannelmixer=aa=0.92[vsb];"
                   f"[vsg0]gblur=sigma={sig:.1f},colorchannelmixer=aa=0.8[vsg];"
                   f"[{bi}:v][vsg]overlay=0:{sy}:eof_action=pass[vs1];"
                   f"[vs1][vsb]overlay=0:{sy}:eof_action=pass[vs2];"
                   + overlay_card("[vs2]", c))
        p.still = _composite(Image.open(backdrop()), [c] if c else [], stem.with_suffix(".png"))

    elif style == "flow":
        # ★第二版：自己算的網格漸層循環★ 第一版用 ffmpeg 的 gradients，畫面是
        #   一道道斜的色帶在轉，看起來像螢幕保護程式。改成四個色點沿各自的橢圓
        #   軌道慢慢游動（bg_art.mesh_gradient），每首歌做一次循環短片。
        from app.core import bg_art  # noqa: PLC0415
        cols = pal(4)
        loop = ensure_flow_loop(loop_dir or work_dir, cols, exact=bool(ct))
        p.inputs += ["-stream_loop", "-1", "-t", vd, "-i", loop.as_posix()]
        gi = idx
        idx += 1
        c = card()
        p.graph = (f"[{gi}:v]scale={tw}:{th}:flags=bicubic,format=yuv420p[vg];"
                   + overlay_card("[vg]", c))
        p.still = _composite(bg_art.mesh_gradient(tw, th, cols, exact=bool(ct)), [c] if c else [],
                             stem.with_suffix(".png"))

    elif style in ("bokeh", "starfield", "neon"):
        loop = ensure_loop(style, report, cols=ct,
                           size=(THUMB_W, THUMB_H) if preview else None)
        c = card()
        if style == "bokeh":
            bi = add_still(backdrop())
            p.inputs += ["-stream_loop", "-1", "-t", vd, "-i", loop.as_posix()]
            li = idx
            idx += 1
            # ★screen 混合一定要在 RGB 做★ 在 yuv 上混合會把色度平面也「變亮」，
            #   整個畫面變成洋紅色（2026-10-04 做樣品時實際踩到）
            p.graph = (f"[{bi}:v]format=gbrp[vb0];[{li}:v]scale={tw}:{th},format=gbrp[vb1];"
                       f"[vb0][vb1]blend=all_mode=screen,format=yuv420p[vbk];"
                       + overlay_card("[vbk]", c))
            p.still = _composite(Image.open(backdrop()), [c] if c else [], stem.with_suffix(".png"))
        else:
            p.inputs += ["-stream_loop", "-1", "-t", vd, "-i", loop.as_posix()]
            li = idx
            idx += 1
            if style == "starfield":
                # ★星空整片緩緩平移★（與背景推移同一招：放大 8% 再慢慢移）
                #   只有閃爍的話太安靜，看起來像一張靜態圖；加上平移才看得出是動態背景
                #   ★平移用 perspective（次像素）★（2026-10-12）原本 crop 每格只移 0.6px 以下，
                #   實測 75% 的格完全沒動、變異係數 1.72。循環短片是 LOOP_FPS，先轉成成品的
                #   fps 再平移，`in` 換算成秒才對得上
                p.graph = (f"[{li}:v]scale={tw}:{th},fps={fps},{_pan_filter(1.08, fps, 30, 38)}[vlp];"
                           + overlay_card("[vlp]", c))
            else:
                p.graph = f"[{li}:v]scale={tw}:{th}[vlp];" + overlay_card("[vlp]", c)
            from app.core import bg_art  # noqa: PLC0415
            frame = (bg_art.night_sky(tw, th, cols=ct) if style == "starfield"
                     else bg_art.synthwave(tw, th, cols=ct))
            p.still = _composite(frame, [c] if c else [], stem.with_suffix(".png"))
    else:                                   # pragma: no cover — 名單與這裡要同步
        raise ValueError(f"不認得的背景樣式：{style}")

    if style not in ("motion", "breathe", "vinyl"):
        p.notes.append(f"背景樣式：{label}")
    if ct:
        p.notes.append("背景配色：自訂（" + "、".join("#%02x%02x%02x" % c for c in ct) + "）")
    if show_cover and not cover_real:
        p.notes.append("找不到專輯封面，改用內建預設背景")
    elif not show_cover:
        p.notes.append("不顯示專輯封面：畫面不含任何封面的圖案，背景改用內建預設背景")
    return p


# ── 縮圖（製作頁與樣式設定頁的選擇卡）──────────────────────────────────
THUMB_W, THUMB_H = 480, 270


def sample_cover() -> Path:
    """縮圖用的範例封面（程式產生的抽象圖，不用任何人的作品）。"""
    from PIL import Image, ImageDraw, ImageFilter  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    out = cache_dir() / f"範例封面_v{LOOP_VERSION}.png"
    if out.exists():
        return out
    return _make_once(out, _draw_sample_cover)


def _draw_sample_cover(dst: Path) -> None:
    from PIL import Image, ImageDraw, ImageFilter  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    s = 600
    yy, xx = np.mgrid[0:s, 0:s].astype(np.float32)
    t = ((xx + yy) / (2 * s))[..., None]
    px = np.array([255, 126, 95]) * (1 - t) + np.array([106, 48, 147]) * t
    im = Image.fromarray(px.astype(np.uint8))
    layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    rng = random.Random(11)
    for _ in range(7):
        r = rng.uniform(40, 150)
        x, y = rng.uniform(0, s), rng.uniform(0, s)
        d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, int(rng.uniform(30, 80))))
    im = Image.alpha_composite(im.convert("RGBA"), layer.filter(ImageFilter.GaussianBlur(6)))
    im.convert("RGB").save(dst)


def _cache_name(style: str, show_cover: bool, colors: Any) -> str:
    """縮圖與滑過預覽的快取檔名（不含副檔名）。風景輪播多帶「目前有幾張照片」（scenery.photo_count）。"""
    ck = f"_{_key(colors)}" if colors else ""
    n = scenery.photo_count(style)
    return f"{style}_{int(show_cover)}{ck}" + ("" if n is None else f"_n{n}") + f"_v{THUMB_VERSION}"


def thumbnail(style: str, show_cover: bool, colors: Any = None) -> Path:
    """樣式的縮圖（範例封面，480×270）。有快取：同一款、同一種開關、同一組配色只做一次。"""
    ck = f"_{_key(colors)}" if colors else ""
    out = cache_dir() / "縮圖" / f"{_cache_name(style, show_cover, colors)}.jpg"
    if out.exists():
        return out

    def make(dst: Path) -> None:
        from PIL import Image  # noqa: PLC0415
        tmp_dir = cache_dir() / "縮圖" / f"_tmp_{style}_{int(show_cover)}{ck}"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            # 星空／霓虹的縮圖直接畫一格，不必為了縮圖先產生整段循環短片
            pl = _thumb_plan(style, show_cover, tmp_dir, s2_visual.opts_of(None), colors)
            Image.open(pl).convert("RGB").resize((THUMB_W, THUMB_H)).save(dst, quality=88)
        finally:
            for f in tmp_dir.iterdir():
                f.unlink()
            tmp_dir.rmdir()
    _make_once(out, make)
    return out


def _thumb_plan(style: str, show_cover: bool, tmp_dir: Path, opts: dict[str, Any],
                colors: Any = None) -> Path:
    """縮圖用的代表畫面（以 960×540 合成再縮小，比例與成品一致）。"""
    w, h = 960, 540
    ct = tuple(tuple(int(v) for v in c) for c in colors) if colors else None
    if style == "flow":
        # ★縮圖不必為了一格畫面先做 12 秒的循環短片★（原本走 plan()，第一次要等 6 秒）
        from app.core import bg_art  # noqa: PLC0415
        cover = sample_cover()
        cols = (list(ct) if ct else palette_colors(cover, 4) if show_cover else DEFAULT_PALETTE)
        c = make_card(cover, tmp_dir / "card.png", w, h, opts) if show_cover else None
        return _composite(bg_art.mesh_gradient(w, h, cols, exact=bool(ct)), [c] if c else [],
                          tmp_dir / "thumb.png")
    if style in ("bokeh", "starfield", "neon"):
        from PIL import Image  # noqa: PLC0415

        cover = sample_cover()
        c = make_card(cover, tmp_dir / "card.png", w, h, opts) if show_cover else None
        from app.core import bg_art  # noqa: PLC0415
        if style == "bokeh":
            import numpy as np  # noqa: PLC0415
            # 不顯示封面時用內建預設背景（與 plan() 同一條規則）
            bd = Image.open(s2_visual.build_backdrop(cover, tmp_dir, w, h, opts) if show_cover
                            else s2_visual.build_backdrop(default_backdrop(ct), tmp_dir, w, h,
                                                          opts, style="fill"))
            if show_cover and ct:
                bd = bg_art.tint(bd, ct)
            bk = bg_art.bokeh(w, h, 0.0, ct)
            a, b = np.asarray(bd.convert("RGB"), np.float32), np.asarray(bk, np.float32)
            base = Image.fromarray((255 - (255 - a) * (255 - b) / 255).astype(np.uint8))
        elif style == "starfield":
            base = bg_art.night_sky(w, h, cols=ct)
        else:
            base = bg_art.synthwave(w, h, cols=ct)
        return _composite(base, [c] if c else [], tmp_dir / "thumb.png")
    pl = plan(style, work_dir=tmp_dir, image=sample_cover(), cover_real=True,
              show_cover=show_cover, tw=w, th=h, fps=25, vdur=1.0, base_index=0,
              source=sample_cover(), opts=opts, colors=ct, preview=True)
    return pl.still


CLIP_SECONDS = 6


def sample_audio() -> Path:
    """預覽短片用的範例聲音（程式合成：三個音高各自忽強忽弱 ＋ 一點雜訊）。

    只有「音樂頻譜」用得到 —— 它要有會變化的頻譜才看得出柱子在跳。
    """
    out = cache_dir() / f"範例音訊_v{LOOP_VERSION}.wav"
    if out.exists():
        return out
    return _make_once(out, _make_sample_audio)


def _make_sample_audio(dst: Path) -> None:
    expr = ("0.30*sin(2*PI*220*t)*abs(sin(2*PI*1.5*t))"
            "+0.22*sin(2*PI*660*t)*abs(sin(2*PI*2.3*t))"
            "+0.16*sin(2*PI*1760*t)*abs(sin(2*PI*3.1*t))"
            "+0.04*(random(0)-0.5)")
    subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"aevalsrc='{expr}':s=44100:d={CLIP_SECONDS + 1}", dst.as_posix()],
                   check=True)


def preview_clip(style: str, show_cover: bool, colors: Any = None) -> Path:
    """樣式的動態預覽短片（範例封面、480×270、6 秒、無聲）。滑鼠移到縮圖卡上時播放。

    ★走的是成品同一套 plan()★ 不另寫一份「預覽版」的畫法 —— 縮圖看到的動態
      必須就是成品的動態，否則又是「面板顯示 A、成品是 B」。有快取，只做一次。
    """
    ck = f"_{_key(colors)}" if colors else ""
    out = cache_dir() / "預覽" / f"{_cache_name(style, show_cover, colors)}.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out

    def make(dst: Path) -> None:
        tmp_dir = cache_dir() / "預覽" / f"_tmp_{style}_{int(show_cover)}{ck}"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            pl = plan(style, work_dir=tmp_dir, image=sample_cover(), cover_real=True,
                      show_cover=show_cover, tw=THUMB_W, th=THUMB_H, fps=25,
                      vdur=CLIP_SECONDS + 0.2, base_index=0, source=sample_audio(),
                      opts=s2_visual.opts_of(None), colors=colors, preview=True)
            proc = subprocess.run(
                ["ffmpeg", "-hide_banner", "-v", "error", "-y", *pl.inputs,
                 "-filter_complex", pl.graph, "-map", "[vout]", "-t", str(CLIP_SECONDS),
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
                 "-movflags", "+faststart", "-an", dst.as_posix()],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode != 0:
                raise RuntimeError(f"產生背景預覽「{style}」失敗：{proc.stderr[-800:]}")
        finally:
            for f in tmp_dir.iterdir():
                f.unlink()
            tmp_dir.rmdir()
    return _make_once(out, make)

