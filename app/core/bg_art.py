"""背景樣式的「美術」：程式產生的畫面（規格書 §4.3.2.1，2026-10-04 第二版）。

只負責「畫出一張圖」，不碰 ffmpeg、不碰快取 —— 那些在 app/core/backgrounds.py。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 第二版：使用者要求「做得有質感一點」★★（2026-10-04）                ║
║                                                                          ║
║ 第一版是「能動就好」：平面漸層、等大的圓點星星、硬邊的霓虹格線、白色的  ║
║ 頻譜柱、一張素面的唱片。看起來像佔位圖。這一版補上幾個做影像的基本功：  ║
║                                                                          ║
║   · 光：亮的東西要有光暈（bloom），邊角稍微壓暗（暗角）把視線帶回中間    ║
║   · 層次：前景／中景／遠景分開（山的剪影、遠近不同模糊程度的散景）      ║
║   · 有機：色塊用雜訊扭曲過的形狀，不是正圓或直線漸層                     ║
║   · 質地：極輕的顆粒，壓住漸層在 H.264 壓縮後的色帶（banding）           ║
║                                                                          ║
║ ★顆粒只加在「靜態圖」★ 循環短片若也帶顆粒，每格都不一樣的雜訊會讓整支 ║
║   成品的位元率暴增，壓縮後反而糊成一片。                                 ║
║ ★亮度一律壓在中低段★ 背景是給白字墊底的，再漂亮也不能跟字幕搶。         ║
╚══════════════════════════════════════════════════════════════════════════╝

所有座標與尺寸都以畫面比例或「畫面高 / 1080」縮放，任何解析度畫出來比例相同。
"""

from __future__ import annotations

import math
import random
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

# ── 基本功 ─────────────────────────────────────────────────────────────────


def smooth_noise(w: int, h: int, cell: int, seed: int) -> np.ndarray:
    """平滑的值雜訊（0–1）：隨機格點以雙三次放大。cell 是格點間距（像素）。"""
    rng = np.random.default_rng(seed)
    gw, gh = w // cell + 3, h // cell + 3
    g = Image.fromarray(rng.random((gh, gw)).astype(np.float32), mode="F")
    big = g.resize((gw * cell, gh * cell), Image.BICUBIC)
    a = np.asarray(big, np.float32)[cell:cell + h, cell:cell + w]
    return np.clip(a, 0, 1)


def fbm(w: int, h: int, cell: int, seed: int, octaves: int = 4) -> np.ndarray:
    """多層雜訊疊加（雲霧、星河的紋理），正規化到 0–1。"""
    out = np.zeros((h, w), np.float32)
    amp, total = 1.0, 0.0
    for i in range(octaves):
        c = max(2, cell >> i)
        out += smooth_noise(w, h, c, seed + i * 101) * amp
        total += amp
        amp *= 0.5
    out /= total
    return (out - out.min()) / max(1e-6, out.max() - out.min())


@lru_cache(maxsize=16)
def vignette(w: int, h: int, strength: float = 0.3) -> np.ndarray:
    """暗角倍率（中間 1，邊角往下壓）。★很輕★ 重的暗角會拉出橢圓聚光（S2 試過）。"""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    r = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 * 0.85 + ((yy - h / 2) / (h / 2)) ** 2)
    t = np.clip((r - 0.45) / 0.95, 0, 1)
    return (1 - strength * t * t * (3 - 2 * t))[..., None]


def finish(px: np.ndarray, *, vig: float = 0.28, grain: float = 2.0, seed: int = 0) -> Image.Image:
    """收尾：暗角＋顆粒（只給靜態圖用，見模組說明）。"""
    h, w = px.shape[:2]
    out = px * vignette(w, h, vig)
    if grain:
        rng = np.random.default_rng(seed + 7)
        out = out + rng.normal(0, grain, (h, w, 1)).astype(np.float32)
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


def bloom(px: np.ndarray, threshold: float, radius: float, k: float) -> np.ndarray:
    """光暈：把超過門檻的亮部模糊後加回去。"""
    bright = np.clip(px - threshold, 0, 255).astype(np.uint8)
    blur = np.asarray(Image.fromarray(bright).filter(ImageFilter.GaussianBlur(radius)), np.float32)
    return px + blur * k


def _grid(w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    return xx, yy


# ── 使用者選的背景配色（2026-10-04）──────────────────────────────────────────
# 每個場景都接受 `cols`：None ＝ 用場景自己設計好的內建配色（與加入調色盤之前一模一樣）；
# 給了就是 2–3 個 (r, g, b)，漸層的色 1→色 3。★一定要是 tuple★ 好幾個場景的底圖有
# lru_cache，配色是快取鍵的一部分（list 不能當鍵）。
Cols = tuple[tuple[int, int, int], ...] | None


def _p3(cols: Cols) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """2–3 個顏色 → 固定三個（只給兩個時中間補兩者的混色）。"""
    P = [np.array(c, np.float32) for c in cols]          # type: ignore[union-attr]
    if len(P) == 2:
        P = [P[0], (P[0] + P[1]) / 2, P[1]]
    return P[0], P[1], P[2]


def _light(c: np.ndarray, k: float) -> np.ndarray:
    """往白色推 k（0–1）。"""
    return c + (255 - c) * k


def _vivid(c: np.ndarray, target: float = 230) -> np.ndarray:
    """等比提亮到最亮的頻道約 target —— 當光源用的顏色（太陽、格線、光霧）要夠亮。"""
    return c * (target / max(1.0, float(c.max())))


def tint(img: Image.Image, cols: Cols, strength: float = 0.75) -> Image.Image:
    """把一張圖（模糊的封面）依明暗染成這組漸層：暗處色 1、中間色 2、亮處色 3。

    ★保留原圖的明暗★ 先用漸層取色、再把亮度拉回原圖的亮度 —— 封面的光影還在，
      只是顏色換成使用者選的。strength 是染色的比例，留一點原色才不會像濾鏡。
    """
    c1, c2, c3 = _p3(cols)
    px = np.asarray(img.convert("RGB"), np.float32)
    lum = (px @ np.array([0.299, 0.587, 0.114], np.float32))[..., None] / 255
    t = np.clip(lum * 1.6, 0, 1)                          # 模糊封面偏暗，拉開一點才用得到色 3
    grad = np.where(t < 0.5, c1 * (1 - t * 2) + c2 * (t * 2),
                    c2 * (1 - (t - 0.5) * 2) + c3 * ((t - 0.5) * 2))
    glum = (grad @ np.array([0.299, 0.587, 0.114], np.float32))[..., None]
    colored = grad * (lum * 255 / np.maximum(glum, 1.0))
    out = px * (1 - strength) + np.clip(colored, 0, 255) * strength
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


# ── 內建預設背景：極光霧面 ─────────────────────────────────────────────────
def aurora_mist(w: int, h: int, *, static: bool = True, cols: Cols = None) -> Image.Image:
    """深藍底、幾片被雜訊扭曲過的柔和色霧、稀疏的細小微光。

    不顯示封面、找不到封面時，取自封面的樣式都墊這一張 —— 所以它要「有紋理」：
    色霧的邊緣讓呼吸看得出在放大縮小，微光讓推移看得出在滑動。
    """
    xx, yy = _grid(w, h)
    t = (xx / w * 0.5 + yy / h * 0.5)[..., None]
    if cols is None:
        top, bottom = np.array([24, 28, 58], np.float32), np.array([9, 10, 26], np.float32)
        blobs = ((112, 72, 210), (36, 128, 205), (170, 58, 150), (40, 96, 170), (98, 58, 180))
        amps = (0.62, 0.55, 0.48, 0.45, 0.42)
    else:
        # 自訂配色：底色是色 1、色 3 壓得很暗；五團色霧輪流用三個顏色與它們的混色
        c1, c2, c3 = _p3(cols)
        top, bottom = c1 * 0.16 + 6, c3 * 0.07 + 4
        blobs = (c1, c2, c3, (c1 + c2) / 2, (c2 + c3) / 2)
        amps = (0.70, 0.62, 0.55, 0.50, 0.46)
    px = top * (1 - t) + bottom * t
    # 扭曲場：讓色霧不是正圓，而是像霧一樣有流動的邊
    wx = (fbm(w, h, max(8, h // 5), 11) - 0.5) * w * 0.22
    wy = (fbm(w, h, max(8, h // 5), 23) - 0.5) * h * 0.22
    for (cx, cy, r), col, a in zip(((0.20, 0.25, 0.30), (0.80, 0.22, 0.26), (0.58, 0.78, 0.34),
                                    (0.08, 0.86, 0.22), (0.94, 0.80, 0.22)), blobs, amps):
        d2 = ((xx + wx - cx * w) ** 2 + (yy + wy - cy * h) ** 2) / (r * w) ** 2
        px += np.exp(-d2 * 2.4)[..., None] * np.array(col, np.float32) * a
    # 雲霧質感：大尺度雜訊輕輕調亮度
    px *= (0.86 + 0.28 * fbm(w, h, max(8, h // 3), 37))[..., None]
    # 微光：大小不一、很淡，亮的幾顆有光暈
    layer = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(layer)
    rng = random.Random(21)
    s = h / 1080
    for _ in range(140):
        x, y = rng.uniform(0, w), rng.uniform(0, h)
        r = rng.choice([1.0, 1.4, 1.4, 2.0, 2.8]) * s
        v = int(rng.uniform(60, 170))
        d.ellipse((x - r, y - r, x + r, y + r), fill=(v, v, min(255, v + 35)))
    dots = np.asarray(layer, np.float32)
    px = px + dots * 0.85 + np.asarray(layer.filter(ImageFilter.GaussianBlur(4 * s)), np.float32) * 1.4
    return finish(px, vig=0.30, grain=2.0 if static else 0)


# ── 配色網格漸層（封面配色漸層／流動漸層）──────────────────────────────────
def rich_palette(cols: list[tuple[int, int, int]]) -> list[np.ndarray]:
    """把封面取出的顏色調成適合「網格漸層」的濃度：飽和度與明度都拉高一點。"""
    import colorsys  # noqa: PLC0415

    out = []
    for i, c in enumerate(cols):
        hh, ss, vv = colorsys.rgb_to_hsv(*(v / 255 for v in c))
        ss = min(0.85, max(0.40, ss * 1.35))
        vv = (0.42, 0.58, 0.50, 0.34)[i % 4]
        out.append(np.array([v * 255 for v in colorsys.hsv_to_rgb(hh, ss, vv)], np.float32))
    return out


@lru_cache(maxsize=4)
def _mesh_field(w: int, h: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """網格漸層的座標與扭曲場（動畫每一格都一樣，只算一次 —— 否則一格 70ms 全花在這）。"""
    xx, yy = _grid(w, h)
    wx = (fbm(w, h, max(8, h // 4), 5) - 0.5) * w * 0.18
    wy = (fbm(w, h, max(8, h // 4), 9) - 0.5) * h * 0.18
    return xx, yy, wx, wy


def user_palette(cols: list[tuple[int, int, int]]) -> list[np.ndarray]:
    """使用者選的顏色：色相、飽和度照舊，只把明度夾在 0.22–0.72 ——
    太亮的漸層會跟白色字幕搶，太暗的看不出顏色。不像 rich_palette 那樣重設明度。"""
    import colorsys  # noqa: PLC0415

    out = []
    for c in cols:
        hh, ss, vv = colorsys.rgb_to_hsv(*(v / 255 for v in c))
        vv = min(0.72, max(0.22, vv))
        out.append(np.array([v * 255 for v in colorsys.hsv_to_rgb(hh, ss, vv)], np.float32))
    while len(out) < 4:
        out.append(out[len(out) % max(1, len(cols))])
    return out


def mesh_gradient(w: int, h: int, cols: list[tuple[int, int, int]], phase: float | None = None,
                  *, static: bool = True, exact: bool = False) -> Image.Image:
    """網格漸層：四個色點各自畫柔和的影響範圍，再依權重混色（像 Apple 桌布那種）。

    `phase` 給值就是動畫的一格（0→1 一個循環，無縫）：四個色點沿各自的橢圓軌道走，
    週期都整除循環長度。
    """
    # exact：使用者自己選的配色（不重設明度）；否則是取自封面的顏色（調成網格漸層用的濃度）
    pal = user_palette(cols) if exact else rich_palette(cols)
    xx, yy, wx, wy = _mesh_field(w, h)
    anchors = ((0.18, 0.22, 0.10, 0.08, 1), (0.82, 0.30, 0.08, 0.10, 1),
               (0.70, 0.82, 0.12, 0.07, 2), (0.20, 0.80, 0.09, 0.09, 1))
    num = np.zeros((h, w, 3), np.float32)
    den = np.zeros((h, w, 1), np.float32)
    base = min(pal, key=lambda c: c.sum()) * 0.55
    num += base * 0.35
    den += 0.35
    for i, (cx, cy, ax, ay, k) in enumerate(anchors):
        if phase is not None:
            ang = 2 * math.pi * (k * phase + i * 0.25)
            cx, cy = cx + ax * math.cos(ang), cy + ay * math.sin(ang)
        d2 = ((xx + wx - cx * w) ** 2 + (yy + wy - cy * h) ** 2) / (0.38 * w) ** 2
        wgt = np.exp(-d2 * 2.0)[..., None]
        num += pal[i % len(pal)] * wgt
        den += wgt
    px = num / den
    # 一點點柔光：中上方稍亮，讓畫面有光源感
    px *= (0.92 + 0.16 * np.exp(-(((xx - w * 0.5) / (w * 0.6)) ** 2 + ((yy - h * 0.3) / (h * 0.7)) ** 2)))[..., None]
    return finish(px, vig=0.32, grain=2.0 if static else 0)


# ── 夜空（星空／星空閃爍）──────────────────────────────────────────────────
@lru_cache(maxsize=8)
def _sky_base(w: int, h: int, cols: Cols = None) -> np.ndarray:
    """夜空的底：漸層＋斜跨畫面的星河（雲霧＋暗帶），一個尺寸只算一次。"""
    xx, yy = _grid(w, h)
    t = (yy / h)[..., None]
    if cols is None:
        sky_top, sky_bottom = np.array([4, 6, 16], np.float32), np.array([22, 14, 40], np.float32)
        dust_a, dust_b = np.array([70, 62, 120], np.float32), np.array([60, 30, 50], np.float32)
    else:
        # 天空用色 1、色 3 壓到很暗；銀河的雲霧用色 1／色 2 的混色，暗帶邊緣帶一點色 3
        c1, c2, c3 = _p3(cols)
        sky_top, sky_bottom = c3 * 0.04 + 3, c1 * 0.14 + 4
        dust_a = _vivid((c1 + c2) / 2, 120)
        dust_b = _vivid(c3, 70)
    px = sky_top * (1 - t) + sky_bottom * t
    # 星河：沿一條斜線的帶狀，寬度與亮度都由雜訊調變
    nx, ny = 0.55, -0.83                                  # 帶的法向量（帶從左下到右上）
    dist = ((xx - w * 0.5) * nx + (yy - h * 0.55) * ny) / h
    band = np.exp(-(dist / 0.20) ** 2)
    cloud = fbm(w, h, max(8, h // 6), 41)
    fine = fbm(w, h, max(4, h // 30), 43, octaves=3)
    dust = band * (0.35 + 0.85 * cloud) * (0.7 + 0.6 * fine)
    lanes = band * np.clip(fbm(w, h, max(8, h // 10), 47) - 0.55, 0, 1) * 1.6   # 暗帶
    glow = np.clip(dust - lanes, 0, None)[..., None]
    px += glow * (dust_a + dust_b * cloud[..., None])
    return px


@lru_cache(maxsize=4)
def _stars(w: int, h: int, seed: int = 7) -> tuple:
    """星星的位置、大小、顏色、閃爍參數（固定種子）。越靠近星河越密。"""
    rng = random.Random(seed)
    s = h / 1080
    nx, ny = 0.55, -0.83
    out = []
    temps = [(190, 210, 255), (225, 232, 255), (255, 250, 240), (255, 228, 196)]
    while len(out) < 1100:
        x, y = rng.uniform(0, w), rng.uniform(0, h)
        dist = abs(((x - w * 0.5) * nx + (y - h * 0.55) * ny) / h)
        if rng.random() > 0.35 + 0.65 * math.exp(-(dist / 0.25) ** 2):
            continue
        u = rng.random()
        size = (0.55 if u < 0.80 else 1.0 if u < 0.96 else 1.7 if u < 0.995 else 2.6) * s
        out.append((x, y, size, rng.choice(temps), rng.uniform(0.35, 1.0),
                    rng.choice([1, 2, 3]), rng.random()))
    return tuple(out)


@lru_cache(maxsize=64)
def _star_sprite(size: float, col: tuple[int, int, int], s: float) -> np.ndarray:
    """一顆亮星的貼圖：核心＋光暈，最亮的加十字星芒。"""
    r = size * s
    span = int(r * 16 + 8)
    im = Image.new("RGB", (span, span))
    d = ImageDraw.Draw(im)
    c = span / 2
    d.ellipse((c - r, c - r, c + r, c + r), fill=col)
    if size > 2.0:                                     # 十字星芒
        L = r * 7
        half = tuple(v // 2 for v in col)
        d.line((c - L, c, c + L, c), fill=half, width=max(1, int(s)))
        d.line((c, c - L, c, c + L), fill=half, width=max(1, int(s)))
    core = np.asarray(im, np.float32)
    glow = np.asarray(im.filter(ImageFilter.GaussianBlur(5 * s)), np.float32)
    soft = np.asarray(im.filter(ImageFilter.GaussianBlur(1.2 * s)), np.float32)
    return core + glow * 2.2 + soft


def night_sky(w: int, h: int, phase: float | None = None, cols: Cols = None) -> Image.Image:
    """夜空：星河＋大小與色溫不一的星星，亮星有光暈與十字星芒。

    `phase` 給值＝動畫的一格（0→1 無縫）：中大型的星星閃爍；循環中段有一道流星劃過。
    """
    px = _sky_base(w, h, cols).copy()
    layer = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(layer)
    s = h / 1080
    bright = []
    for x, y, size, col, bri, cyc, ph in _stars(w, h):
        b = bri
        if phase is not None:
            # ★每一顆都會閃★ 第一版只閃中大型的星（約兩成），1.3 秒內的畫面差只有
            #   0.15，看起來像一張靜態圖。小星閃得淺一點，免得整片在抖
            depth = 0.45 if size > 0.9 * s else 0.30
            b *= 1 - depth + depth * math.sin(2 * math.pi * (cyc * phase + ph))
        if size > 1.5 * s:
            bright.append((x, y, size, col, b))       # 亮星另外用貼圖畫（光暈＋星芒）
            continue
        c = tuple(int(v * b) for v in col)
        d.ellipse((x - size, y - size, x + size, y + size), fill=c)
    px += np.asarray(layer, np.float32)
    # ★亮星的光暈用快取的小貼圖★ 原本每格把整張圖模糊兩次（1080p 一格 0.64 秒，
    #   8 秒的循環要做兩分鐘）；貼圖只算一次，之後每格只是加法
    for x, y, size, col, b in bright:
        spr = _star_sprite(round(size / s, 1), col, s)
        sh_, sw_ = spr.shape[:2]
        xa, ya = int(x - sw_ / 2), int(y - sh_ / 2)
        xs0, ys0 = max(0, -xa), max(0, -ya)
        xe, ye = min(sw_, w - xa), min(sh_, h - ya)
        if xe > xs0 and ye > ys0:
            px[ya + ys0:ya + ye, xa + xs0:xa + xe] += spr[ys0:ye, xs0:xe] * b
    # 流星：一個循環兩道（位置、方向不同），各佔循環的 8%，劃過時由淡轉亮再消失
    if phase is not None:
        for start, x0, y0, dxr, dyr in ((0.18, 0.86, 0.10, -0.42, 0.20),
                                        (0.64, 0.30, 0.06, 0.38, 0.22)):
            if not start <= phase <= start + 0.08:
                continue
            p = (phase - start) / 0.08
            mx, my = w * (x0 + dxr * p), h * (y0 + dyr * p)
            ux, uy = -dxr * w, -dyr * h                      # 尾巴朝來的方向
            norm = math.hypot(ux, uy)
            ux, uy = ux / norm * w * 0.12, uy / norm * w * 0.12
            tail = Image.new("L", (w, h), 0)
            td = ImageDraw.Draw(tail)
            for i in range(28):
                f = i / 28
                td.line((mx + f * ux, my + f * uy, mx + (f + 0.04) * ux, my + (f + 0.04) * uy),
                        fill=int(255 * (1 - f) ** 1.5 * math.sin(math.pi * p)),
                        width=max(1, int(2.4 * s)))
            tl = np.asarray(tail.filter(ImageFilter.GaussianBlur(1.1 * s)), np.float32)[..., None]
            gl = np.asarray(tail.filter(ImageFilter.GaussianBlur(5 * s)), np.float32)[..., None]
            px = px + (tl + gl * 0.8) * np.array([0.92, 0.96, 1.0], np.float32)
    return finish(px, vig=0.35, grain=1.5 if phase is None else 0)


# ── 霓虹夕陽／霓虹格線 ──────────────────────────────────────────────────────
@lru_cache(maxsize=8)
def _synth_scheme(cols: Cols) -> dict[str, np.ndarray]:
    """霓虹場景的各個角色色。None ＝ 內建的紫粉夕陽。"""
    if cols is None:
        raw = {"top": (10, 6, 34), "mid": (62, 18, 92), "low": (196, 62, 118),
               "sun_top": (255, 224, 120), "sun_bottom": (255, 72, 150), "sun_glow": (255, 90, 150),
               "far": (54, 22, 84), "far_rim": (150, 60, 160), "near": (22, 8, 40),
               "near_rim": (90, 30, 110), "floor_top": (30, 8, 48), "floor_bottom": (8, 2, 18),
               "haze": (255, 80, 190), "grid": (255, 70, 210), "refl": (255, 110, 160)}
        return {k: np.array(v, np.float32) for k, v in raw.items()}
    c1, c2, c3 = _p3(cols)
    glow = _vivid(c2, 240)
    return {"top": c1 * 0.10 + 4, "mid": c1 * 0.40 + 8, "low": _vivid(c2, 200),
            "sun_top": _light(_vivid(c3, 255), 0.55), "sun_bottom": _vivid(c2, 250),
            "sun_glow": glow, "far": c1 * 0.30 + 8, "far_rim": _vivid(c2, 170),
            "near": c1 * 0.12 + 3, "near_rim": _vivid(c2, 110), "floor_top": c1 * 0.20 + 4,
            "floor_bottom": c1 * 0.05 + 2, "haze": glow, "grid": _light(glow, 0.12),
            "refl": _light(glow, 0.2)}


@lru_cache(maxsize=8)
def _synth_sky(w: int, h: int, cols: Cols = None) -> np.ndarray:
    """天空、太陽（含光暈）、兩層山的剪影、地平線的霧光。一個尺寸只算一次。"""
    xx, yy = _grid(w, h)
    horizon = h * 0.64
    t = np.clip(yy / horizon, 0, 1)[..., None]
    sc = _synth_scheme(cols)
    top, mid, low = sc["top"], sc["mid"], sc["low"]
    px = np.where(t < 0.6, top * (1 - t / 0.6) + mid * (t / 0.6),
                  mid * (1 - (t - 0.6) / 0.4) + low * ((t - 0.6) / 0.4))
    # 遠處的淡星
    rng = random.Random(5)
    stars = Image.new("L", (w, h), 0)
    sd = ImageDraw.Draw(stars)
    for _ in range(160):
        x, y = rng.uniform(0, w), rng.uniform(0, horizon * 0.55)
        r = rng.choice([0.8, 1.0, 1.4]) * h / 1080
        sd.ellipse((x - r, y - r, x + r, y + r), fill=int(rng.uniform(80, 200)))
    px += np.asarray(stars, np.float32)[..., None] * np.clip(1 - yy / (horizon * 0.6), 0, 1)[..., None]
    # 太陽：上黃下粉，下半部切出越往下越寬的橫紋
    # ★太陽往上抬★ 橫紋在太陽下半部，原本那半被山擋住，畫面上看不到條紋
    cx, cy, r = w * 0.5, horizon - h * 0.10, h * 0.22
    d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    inside = np.clip((r - d) / 1.5, 0, 1)
    sv = np.clip((yy - (cy - r)) / (2 * r), 0, 1)[..., None]
    sun_col = sc["sun_top"] * (1 - sv) + sc["sun_bottom"] * sv
    cut = np.ones_like(yy)
    for i in range(7):                                # 越往下越寬的橫縫
        y0 = cy - r * 0.30 + i * r * 0.15
        cut[(yy > y0) & (yy < y0 + r * (0.016 + i * 0.013))] = 0
    m = (inside * cut)[..., None]
    sun_glow = np.exp(-((d - r * 0.6) / (r * 0.9)).clip(0) ** 2)[..., None] * sc["sun_glow"] * 0.45
    px = px * (1 - m) + sun_col * m + sun_glow * (1 - m)
    # 兩層山：遠山偏紫、有一點亮邊；近山更暗，會擋住太陽下緣
    xs = np.arange(w, dtype=np.float32) / w

    def ridge(seed: int, base: float, amp: float) -> np.ndarray:
        rr = random.Random(seed)
        y = np.zeros_like(xs)
        for k in (2, 3, 5, 9, 17):
            y += rr.uniform(0.4, 1.0) / k ** 0.8 * np.sin(2 * math.pi * (k * xs + rr.random()))
        return horizon - h * (base + amp * (y - y.min()) / (y.max() - y.min()))
    for seed, base, amp, col, rim in ((3, 0.035, 0.10, sc["far"], sc["far_rim"]),
                                      (8, 0.0, 0.065, sc["near"], sc["near_rim"])):
        top_y = ridge(seed, base, amp)[None, :]
        mask = np.clip((yy - top_y) / 1.5, 0, 1) * (yy <= horizon + 1)
        edge = np.exp(-((yy - top_y) / (h * 0.004)) ** 2) * (yy >= top_y)
        px = px * (1 - mask[..., None]) + np.array(col, np.float32) * mask[..., None]
        px += edge[..., None] * np.array(rim, np.float32) * 0.35
    # 地面底色與地平線的霧光
    floor = yy > horizon
    ft = np.clip((yy - horizon) / (h - horizon), 0, 1)[..., None]
    px = np.where(floor[..., None], sc["floor_top"] * (1 - ft) + sc["floor_bottom"] * ft, px)
    haze = np.exp(-((yy - horizon) / (h * 0.018)) ** 2)[..., None]
    px += haze * sc["haze"] * 0.55
    return px


def synthwave(w: int, h: int, offset: float = 0.0, *, static: bool = True,
              cols: Cols = None) -> Image.Image:
    """霓虹夕陽：天空與山（快取）＋往前捲動的透視格線（越近越亮、帶光暈）。

    offset 0→1 讓橫線剛好往前移一格 —— 循環短片接得起來（見 bg_styles 的說明）。
    """
    px = _synth_sky(w, h, cols).copy()
    sc = _synth_scheme(cols)
    horizon = h * 0.64
    s = h / 1080
    grid = Image.new("L", (w, h), 0)
    gd = ImageDraw.Draw(grid)
    cx = w / 2
    lw = max(1, int(round(2.2 * s)))
    for i in range(-22, 23):
        gd.line((cx + i * w * 0.018, horizon, cx + i * w * 0.40, h), fill=255, width=lw)
    for k in range(-1, 15):
        z = (k + offset) / 14
        if 0 <= z <= 1:
            y = horizon + (h - horizon) * z ** 2.3
            gd.line((0, y, w, y), fill=255, width=lw)
    g = np.asarray(grid, np.float32) / 255
    yy = np.arange(h, dtype=np.float32)[:, None]
    fade = np.clip((yy - horizon) / (h - horizon), 0, 1) ** 0.7 * 0.85 + 0.15
    g = g * fade * (yy > horizon)
    gimg = Image.fromarray((g * 255).astype(np.uint8))
    glow = np.asarray(gimg.filter(ImageFilter.GaussianBlur(5 * s)), np.float32) / 255
    core = np.asarray(gimg.filter(ImageFilter.GaussianBlur(0.7 * s)), np.float32) / 255
    col = sc["grid"]
    px += (core[..., None] * col * 1.1 + glow[..., None] * col * 1.6)
    # 太陽在地面上的倒影（中間一道淡淡的光）
    xx = np.arange(w, dtype=np.float32)[None, :]
    refl = np.exp(-((xx - cx) / (w * 0.08)) ** 2) * np.clip(1 - (yy - horizon) / (h * 0.25), 0, 1) * (yy > horizon)
    px += refl[..., None] * sc["refl"] * 0.18
    return finish(px * 0.9, vig=0.30, grain=1.5 if static else 0)


# ── 散景光點（黑底，之後用 screen 疊在背景上）────────────────────────────────
@lru_cache(maxsize=64)
def _bokeh_sprite(r: int, col: tuple[int, int, int], blur: float) -> np.ndarray:
    """一顆散景：中間淡、邊緣一圈較亮（真的鏡頭光斑就長這樣），再依景深模糊。"""
    size = int(r * 2 + blur * 6 + 4)
    im = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(im)
    c = size / 2
    d.ellipse((c - r, c - r, c + r, c + r), fill=tuple(int(v * 0.55) for v in col))
    d.ellipse((c - r, c - r, c + r, c + r), outline=col, width=max(1, int(r * 0.10)))
    d.ellipse((c - r * 0.55, c - r * 0.75, c + r * 0.05, c - r * 0.2),
              fill=tuple(int(v * 0.70) for v in col))           # 一點偏心的反光
    return np.asarray(im.filter(ImageFilter.GaussianBlur(blur)), np.float32)


@lru_cache(maxsize=8)
def _bokeh_particles(w: int, h: int, pal: Cols = None, seed: int = 3) -> tuple:
    rng = random.Random(seed)
    s = h / 540
    if pal is None:
        cols = [(255, 214, 160), (255, 168, 196), (170, 214, 255), (210, 180, 255), (255, 236, 200)]
    else:
        # 自訂配色：光斑用三個顏色提亮成粉彩（光斑本來就是過曝的光，不會是深色）
        cols = [tuple(int(v) for v in _light(_vivid(c, 255), 0.35)) for c in _p3(pal)]
    out = []
    for _ in range(54):
        depth = rng.random()                              # 0 遠、1 近：近的大、糊、亮
        r = int((8 + 34 * depth ** 1.6) * s)
        out.append((rng.uniform(0, w), rng.uniform(0, h), r, rng.choice(cols),
                    0.18 + 0.30 * depth, (0.6 + 4.0 * depth) * s,
                    rng.choice([1, 1, 2]), rng.uniform(8, 34) * s, rng.choice([1, 2]), rng.random()))
    return tuple(out)


def bokeh(w: int, h: int, phase: float, cols: Cols = None) -> Image.Image:
    """散景光點的一格（phase 0→1 無縫：往上飄的距離是繞一圈長度的整數倍）。"""
    px = np.zeros((h, w, 3), np.float32)
    for x0, y0, r, col, alpha, blur, rise, sway, sway_k, ph in _bokeh_particles(w, h, cols):
        spr = _bokeh_sprite(r, col, round(blur, 1))
        sh, sw = spr.shape[:2]
        span = h + sh
        x = (x0 + sway * math.sin(2 * math.pi * (sway_k * phase + ph))) % w
        y = (y0 - rise * span * phase) % span - sh / 2
        pulse = 0.80 + 0.20 * math.sin(2 * math.pi * (phase * sway_k + ph))
        x0i, y0i = int(x - sw / 2), int(y - sh / 2)
        for dx in (0, -w, w):                             # 左右邊界繞回
            xa, ya = x0i + dx, y0i
            xs0, ys0 = max(0, -xa), max(0, -ya)
            xe, ye = min(sw, w - xa), min(sh, h - ya)
            if xe > xs0 and ye > ys0:
                px[ya + ys0:ya + ye, xa + xs0:xa + xe] += spr[ys0:ye, xs0:xe] * alpha * pulse
    return Image.fromarray(np.clip(px, 0, 255).astype(np.uint8))


# ── 黑膠唱片 ───────────────────────────────────────────────────────────────
def vinyl_layers(diameter: int, label: Image.Image | None, label_color: tuple[int, int, int],
                 frame_h: int) -> dict[str, Image.Image]:
    """黑膠唱片的四層：

    disc     會轉的那層（溝紋、標籤）。★標籤一定要不對稱★ 素色標籤全是同心圓的話，
             轉了也看不出來（第一版實測踩到）—— 封面標籤本身就不對稱，素色的畫印字橫條。
    gloss    不轉的反光（真的唱片轉的時候反光固定在原地）：兩道對角的扇形亮光
    shadow   唱片下方的陰影（疊在背景上）
    tonearm  唱臂（不轉，疊在最上面）—— 有了它，畫面一看就知道是一台唱機
    """
    D = diameter
    c = D / 2
    yy, xx = np.mgrid[0:D, 0:D].astype(np.float32)
    r = np.sqrt((xx - c) ** 2 + (yy - c) ** 2) / c         # 0 中心、1 外緣
    ang = np.arctan2(yy - c, xx - c)
    inside = np.clip((1 - r) * c / 1.2, 0, 1)
    # 溝紋：沿半徑的一維雜訊，形成細密的同心紋路；外緣一圈導入溝較亮
    rng = np.random.default_rng(13)
    ring = np.interp(r.ravel() * 600, np.arange(601), rng.normal(0, 1, 601)).reshape(r.shape)
    base = 14 + 5 * ring + 10 * np.exp(-((r - 0.97) / 0.015) ** 2) + 6 * np.exp(-((r - 0.45) / 0.01) ** 2)
    disc = np.stack([base, base, base * 1.06], -1)
    alpha = inside
    img = Image.fromarray(np.dstack([np.clip(disc, 0, 255), alpha * 255]).astype(np.uint8), "RGBA")
    # 標籤
    lab = int(D * 0.38) // 2 * 2
    if label is not None:
        lbl = label.convert("RGB").resize((lab, lab), Image.LANCZOS).convert("RGBA")
    else:
        lbl = Image.new("RGBA", (lab, lab), (*label_color, 255))
        ld = ImageDraw.Draw(lbl)
        light = tuple(min(255, v + 70) for v in label_color) + (255,)
        ld.ellipse((lab * 0.10, lab * 0.10, lab * 0.90, lab * 0.90), outline=light,
                   width=max(2, lab // 110))
        for x0, y0, x1, y1 in ((0.28, 0.24, 0.72, 0.30), (0.34, 0.34, 0.66, 0.38),
                               (0.40, 0.64, 0.60, 0.67), (0.30, 0.71, 0.48, 0.74)):
            ld.rounded_rectangle((lab * x0, lab * y0, lab * x1, lab * y1), radius=lab * 0.01, fill=light)
    m = Image.new("L", (lab, lab), 0)
    ImageDraw.Draw(m).ellipse((0, 0, lab - 1, lab - 1), fill=255)
    lbl.putalpha(m)
    img.alpha_composite(lbl, ((D - lab) // 2, (D - lab) // 2))
    hole = max(5, D // 70)
    hd = ImageDraw.Draw(img)
    hd.ellipse((c - hole * 1.6, c - hole * 1.6, c + hole * 1.6, c + hole * 1.6), fill=(150, 150, 158, 255))
    hd.ellipse((c - hole, c - hole, c + hole, c + hole), fill=(60, 60, 66, 255))
    # 反光：角度方向的兩道扇形（cos^n），只在溝紋區
    sheen = (np.clip(np.cos(2 * (ang - 0.75)), 0, 1) ** 10) * ((r > 0.42) & (r < 0.99))
    sheen = sheen * (0.55 + 0.45 * r)
    gloss = Image.fromarray(np.dstack([np.full_like(r, 255)] * 3 + [sheen * 70 * inside]).astype(np.uint8), "RGBA")
    gloss = gloss.filter(ImageFilter.GaussianBlur(D / 300))
    # 陰影：比唱片大一點、往下偏的模糊黑圓
    pad = int(D * 0.12)
    shadow = Image.new("RGBA", (D + pad * 2, D + pad * 2), (0, 0, 0, 0))
    sm = Image.new("L", shadow.size, 0)
    ImageDraw.Draw(sm).ellipse((pad, pad + D * 0.03, pad + D, pad + D * 1.03), fill=170)
    shadow.putalpha(sm.filter(ImageFilter.GaussianBlur(D * 0.035)))
    # 唱臂：右上方的支點、銀色長臂、唱頭停在外圈
    arm = Image.new("RGBA", (int(D * 1.5), int(D * 1.2)), (0, 0, 0, 0))
    ad = ImageDraw.Draw(arm)
    px0, py0 = D * 1.30, D * 0.12                            # 支點（相對於唱片左上角）
    hx, hy = D * 0.86, D * 0.66                              # 唱頭位置（落在外圈溝紋上）
    sw = max(3, int(D * 0.014))
    for off, col in ((int(D * 0.012), (0, 0, 0, 90)), (0, (196, 198, 206, 255))):  # 先畫陰影再畫本體
        ad.line((px0 + off, py0 + off, hx + off, hy + off), fill=col, width=sw)
        ad.ellipse((px0 - D * 0.06 + off, py0 - D * 0.06 + off, px0 + D * 0.06 + off, py0 + D * 0.06 + off),
                   fill=(col if off else (70, 72, 80, 255)))
        ad.rounded_rectangle((hx - D * 0.035 + off, hy - D * 0.02 + off, hx + D * 0.035 + off, hy + D * 0.055 + off),
                             radius=D * 0.008, fill=(col if off else (40, 40, 44, 255)))
    ad.ellipse((px0 - D * 0.03, py0 - D * 0.03, px0 + D * 0.03, py0 + D * 0.03), fill=(210, 212, 220, 255))
    ad.line((px0, py0, hx, hy), fill=(235, 236, 242, 255), width=max(1, sw // 3))   # 金屬高光
    return {"disc": img, "gloss": gloss, "shadow": shadow, "tonearm": arm, "shadow_pad": pad}


# ── 音樂頻譜的配色與梳狀遮罩 ───────────────────────────────────────────────
def spectrum_gradient(w: int, h: int, accent: tuple[int, int, int]) -> Image.Image:
    """頻譜柱的顏色：底部是主色、往上漸亮到接近白（之後用頻譜當透明度遮罩）。"""
    t = np.linspace(1, 0, h, dtype=np.float32)[:, None, None]
    a = np.array(accent, np.float32)
    top = a * 0.35 + 255 * 0.65
    px = a * (1 - t) + top * t
    return Image.fromarray(np.repeat(px, w, axis=1).clip(0, 255).astype(np.uint8))


def comb_mask(w: int, h: int, bars: int) -> Image.Image:
    """把連續的頻譜切成一根根獨立的柱子：白柱、黑縫（縫佔柱寬的 35%）。"""
    x = np.arange(w, dtype=np.float32)
    cell = w / bars
    on = ((x % cell) / cell) < 0.65
    return Image.fromarray(np.repeat((on * 255).astype(np.uint8)[None, :], h, axis=0), "L")


def save(img: Image.Image, path: Path) -> Path:
    img.save(path)
    return path
