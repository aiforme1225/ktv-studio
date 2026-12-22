"""歌詞斷行規則（規格書 §8.2.3）。

★為什麼一定要有這個模組★
§8.1 訂了 `WrapStyle: 2` —— **libass 完全不做自動換行，只在 `\\N` 處斷**。
斷點必須由 builder 自行決定，沒有這套規則長行會直接衝出畫面兩側。

核心原則：**尊重來源斷行，超長才切。**
官方歌詞與 LRC 的原始換行通常就是演唱的自然斷句，比任何演算法切得都好。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, replace

from app.core.pipeline.s6_align import is_cjk

# 切點優先序（由高到低）
_BREAK_PUNCT = "，。、；：？！,.;:?!"
# 切完仍超長時，壓縮到這個程度以內（只橫向壓、不縮字級）就照標點／空白的切法；
# 壓得更扁或要縮字級，改挑兩段最平均的切點（見 plan_wrap，2026-10-11）
MILD_FSCX = 90


@dataclass
class WrapConfig:
    max_cjk_chars: int = 20        # 1080p / 72px / 左右各留 80px → 可用 1760px ≈ 24 全形字，取 20 留餘裕
    max_latin_chars: int = 40
    max_lines: int = 2
    min_fscx: int = 80             # 仍超長時的橫向壓縮下限（%）
    min_fontsize_ratio: float = 0.70
    no_punct_at_line_start: bool = True
    # ★上面那個 20 是綁死在「字級 72」這個前提上的★（2026-09-09）
    #   字級改成 110 之後，一行 20 個全形字要 2200px，**直接衝出 1920 的畫面**。
    #   所以除非使用者在 config.yaml 明確指定，否則一律依實際字級重算
    #   （見 `fit_to_fontsize()`），這個旗標就是「還沒被使用者釘死」的意思。
    auto_width: bool = True


def fit_to_fontsize(cfg: WrapConfig, fontsize: int, margin_h: int,
                    play_res_x: int) -> WrapConfig:
    """依實際字級算出一行放得下幾個全形字。

    中文是等寬的，一個全形字的寬度就約等於字級；扣掉左右邊界後除下去即可。
    再留 1 個字的餘裕吸收描邊與標點的寬度差 —— 寧可早一點斷行，
    也不要讓字貼著畫面邊緣。
    """
    if not cfg.auto_width:
        return cfg
    usable = max(play_res_x - 2 * margin_h, 1)
    fit = int(usable / max(fontsize, 1)) - 1
    cjk = max(6, fit)                      # 再怎麼大的字，一行至少排 6 個
    return replace(cfg, max_cjk_chars=cjk, max_latin_chars=cjk * 2)


@dataclass
class WrapResult:
    """一行歌詞的排版決定。"""
    break_after: int | None = None   # 在第幾個 token 之後插 \N（None = 不斷行）
    fscx: int = 100                  # 橫向壓縮百分比
    fontsize_ratio: float = 1.0      # 字級縮放
    is_wrap_unit: bool = False       # 是否成為佔滿上下兩行的「雙行顯示單元」


def is_fullwidth(ch: str) -> bool:
    """這個字元在畫面上是不是佔一個全形格。

    ★不能只用 `is_cjk()`★ 它認的是漢字碼位，而全形標點（，。！？：；
      「」（））與全形空白 U+3000 全都回 False —— 但它們在畫面上實實在在
      佔一個全形格。標點原本進不到寬度計算（`tokenize()` 剝掉了），是
      `merge_fillers()` 把它們放回顯示文字之後才需要分辨。

    `east_asian_width` 的 'A'（Ambiguous，如 … — ’）算半形：`don't` 的
    撇號常用 U+2019，算全形會高估整行寬度；而低估的後果只是字級被
    `fit_to_fontsize()` 多縮一點點，方向上安全得多。
    """
    return unicodedata.east_asian_width(ch) in ("W", "F")


def merge_fillers(tokens: list[str], original_text: str) -> list[str]:
    """把 `tokenize()` 剝掉的空白與標點放回去，得到**實際要顯示的文字**。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 對齊單元 ≠ 顯示文字 ★★（2026-09-26 使用者回報）                   ║
    ║                                                                      ║
    ║ `tokenize()` 剝掉空白與標點是對的 —— 它們不參與對齊、不佔時間格。    ║
    ║ 但 S7 一直把那串對齊單元**直接串接當成顯示文字**，於是               ║
    ║                                                                      ║
    ║     「Hey greedy,don't fret」→ 畫面上是「Heygreedydontfret」         ║
    ║                                                                      ║
    ║ 中文行同樣中招（「左左 左左 偏左」→「左左左左偏左」），只是中文本來  ║
    ║ 就連著寫，黏起來還讀得懂，所以擺了很久沒人發現 —— 英文一黏就不能讀。 ║
    ║                                                                      ║
    ║ `break_candidates()` 的 docstring 早就寫著「光看 tokens 永遠找不到   ║
    ║ 標點位置」，那裡為了斷行去比對原文；這裡是同一個根因的另一半。       ║
    ╚══════════════════════════════════════════════════════════════════════╝

    回傳的 list **與 tokens 等長、索引一一對應** —— 斷行的 `break_after`、
    clip 掃描的逐字聲部都靠索引對回 `line.words[i]`，長度一變就全錯位。

    ★填充物一律歸給前一個 token★ 排版慣例：`greedy,` 不拆成 `greedy` 與
      `,`，而掃到逗號時它跟著前一個詞一起變色也正是想要的。行首的填充物
      沒有「前一個」，歸給第一個 token。

    ★對不上就原樣退回★ 使用者在時間軸改過字、而 `line.text` 沒跟著更新時，
      逐字元比對會走不完 —— 那時寧可維持舊行為（黏在一起但字是對的），
      也不要拼出一串錯亂的文字。
    """
    if not tokens or not original_text:
        return list(tokens)

    out = list(tokens)
    fillers = [""] * len(tokens)
    prefix = ""
    ti = pos = 0
    for ch in original_text:
        if ti < len(tokens) and pos < len(tokens[ti]) and ch == tokens[ti][pos]:
            pos += 1
            if pos == len(tokens[ti]):
                ti += 1
                pos = 0
        elif pos:
            # token 內部對不上 —— 資料不一致，不要硬拼
            return list(tokens)
        elif ti == 0:
            prefix += ch                      # 行首（第一個 token 之前）
        else:
            fillers[ti - 1] += ch             # 歸給前一個 token
    if ti != len(tokens):                     # 有 token 沒在原文裡出現
        return list(tokens)

    for i, f in enumerate(fillers):
        if f:
            out[i] += f
    if prefix:
        out[0] = prefix + out[0]
    return out


def visual_width(tokens: list[str], cfg: WrapConfig) -> float:
    """以「全形字」為單位估算視覺寬度。

    中文一字算 1；英文單字以 `max_cjk_chars / max_latin_chars` 的比例換算
    （預設 20/40 = 0.5，即兩個拉丁字元約等於一個全形字）。

    ★逐字元算，不要看 token 的長度★ `merge_fillers()` 之後一個 token 可能
      是「愛，」或「greedy, 」這種混合內容 —— 舊寫法「長度不是 1 就整串
      乘 ratio」會把「愛，」算成 1.0（實際是 2.0）。對還沒合併填充物的
      tokens，兩種寫法結果完全相同（`tokenize()` 保證 CJK 一字一 token）。
    """
    ratio = cfg.max_cjk_chars / max(cfg.max_latin_chars, 1)
    return sum(1.0 if is_fullwidth(ch) else ratio
               for t in tokens for ch in t)


def break_candidates(tokens: list[str], original_text: str) -> tuple[set[int], set[int]]:
    """從**原始文字**找出優良切點，回傳 (標點後的 token 索引, 空白後的 token 索引)。

    ★為什麼需要原始文字★
      `tokenize()` 會剝除標點與空白（它們不參與對齊、不佔時間格），所以
      光看 tokens **永遠找不到標點位置** —— 「切點優先序第一條」會變成死碼，
      每次都掉到最後的「中點硬切」，切出「…有幾分我／的情也真…」這種
      把詞硬拆開的難看結果。
    """
    after_punct: set[int] = set()
    after_space: set[int] = set()
    ti = 0                       # 目前對到第幾個 token
    pos = 0                      # 在 token 內的字元位置
    pending_punct = pending_space = False

    for ch in original_text:
        if ti >= len(tokens):
            break
        tok = tokens[ti]
        if pos < len(tok) and ch == tok[pos]:
            if pending_punct:
                after_punct.add(ti - 1)
                pending_punct = False
            if pending_space:
                after_space.add(ti - 1)
                pending_space = False
            pos += 1
            if pos == len(tok):
                ti += 1
                pos = 0
        elif ch in _BREAK_PUNCT:
            pending_punct = True
        elif ch.isspace():
            pending_space = True
    return after_punct, after_space


def plan_wrap(tokens: list[str], original_text: str = "",
              cfg: WrapConfig | None = None) -> WrapResult:
    """決定這一行怎麼排。**不修改 tokens** —— 只回傳排版決定。

    切點優先序（找到即用）：
      1. 標點符號之後
      2. 空白之後
      3. 中英文交界處
      4. 最接近該行中點的位置硬切

    `original_text` 是斷行品質的關鍵 —— 沒有它，前兩條優先序都無從判斷。
    """
    cfg = cfg or WrapConfig()
    if not tokens:
        return WrapResult()

    # ★量的必須是「實際會渲染出來的文字」★ 空白與標點也佔畫面寬度；
    #   用剝乾淨的 tokens 量會低估，該斷的行不斷、字就跑出畫面。
    #   ★但切點判斷仍用原 tokens★ —— `break_candidates()` 要拿它去比對
    #   原文，`_is_boundary()` 判中英交界也是看對齊單元才準。
    #   兩者長度相同，索引可以互通。
    display = merge_fillers(tokens, original_text) if original_text else list(tokens)

    width = visual_width(display, cfg)
    if width <= cfg.max_cjk_chars:
        return WrapResult()                       # 沒超長，尊重來源斷行

    if cfg.max_lines < 2:
        return _shrink_only(width, cfg)

    mid = len(tokens) / 2
    last = len(tokens) - 1

    def pick(candidates) -> int | None:
        # 同一優先序內取最接近中點的，避免切出一長一短
        valid = [i for i in candidates if 0 <= i < last]
        return min(valid, key=lambda i: abs(i - mid)) if valid else None

    after_punct, after_space = break_candidates(tokens, original_text or "".join(tokens))

    best = pick(after_punct)                                   # ① 標點之後
    if best is None:
        best = pick(after_space)                               # ② 空白之後
    if best is None:                                           # ③ 中英文交界
        best = pick([i for i in range(last)
                     if _is_boundary(tokens[i], tokens[i + 1])])
    if best is None:                                           # ④ 中點硬切
        best = max(int(mid) - 1, 0)

    # ★英文單字不可從中間切斷★ —— tokens 已是完整單字，
    #   只要在 token 邊界切就自然滿足，不需額外處理。

    # 切完仍超長 → 降級：先壓縮、再縮字級
    # ★第一段的行尾空白要扣掉★ `\N` 已經是分隔，那個空白不會被渲染
    #   （見 builder 的 `_trim_break_space`）—— 算進去就與畫面不符。
    def half_of(i: int) -> float:
        head = list(display[:i + 1])
        head[-1] = head[-1].rstrip(" \u3000")
        return max(visual_width(head, cfg), visual_width(display[i + 1:], cfg))

    half = half_of(best)
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 標點優先，但不能優先到把字縮小 ★★（2026-10-11 使用者回報）        ║
    # ║                                                                      ║
    # ║ 〈Whatever You Want〉好幾行字特別小：「…that I was your heart, baby」  ║
    # ║ 唯一的逗號在最後一個字前面，照優先序切成「一大段＋baby」，大的那段   ║
    # ║ 還是塞不下，於是壓到 80% 寬、70% 字級。英文歌「…, baby」「…, yeah」  ║
    # ║ 這種結尾非常常見。                                                   ║
    # ║ ★只在「要縮字級、或壓得比 MILD_FSCX 還扁」時才換★ 稍微壓一點（93%）  ║
    # ║ 看不出來，而在標點斷句讀起來比較順 —— 那種情況維持原本的切法。       ║
    # ║ 換的時候挑「兩段裡較長那段最短」的切點（看實際寬度，不是 token 數）， ║
    # ║ 候選先看標點／空白／中英交界，都沒有才任一位置。                     ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    if half > cfg.max_cjk_chars:
        shrink = _shrink_only(half, cfg)
        if shrink.fontsize_ratio < 1.0 or shrink.fscx < MILD_FSCX:
            cands = ({i for i in after_punct | after_space if 0 <= i < last}
                     | {i for i in range(last) if _is_boundary(tokens[i], tokens[i + 1])})
            alt = min(cands or range(last), key=half_of)
            if half_of(alt) < half:
                best, half = alt, half_of(alt)

    res = WrapResult(break_after=best, is_wrap_unit=True)
    if half > cfg.max_cjk_chars:
        shrink = _shrink_only(half, cfg)
        res.fscx, res.fontsize_ratio = shrink.fscx, shrink.fontsize_ratio
    return res


def _is_boundary(a: str, b: str) -> bool:
    """中英文交界。"""
    return (len(a) == 1 and is_cjk(a)) != (len(b) == 1 and is_cjk(b))


def _shrink_only(width: float, cfg: WrapConfig) -> WrapResult:
    """不切行的降級：先橫向壓縮，不夠再縮字級。"""
    need = cfg.max_cjk_chars / width
    fscx = max(int(need * 100), cfg.min_fscx)
    ratio = 1.0
    if need * 100 < cfg.min_fscx:
        # 壓縮到下限還是塞不下，剩下的靠縮字級
        ratio = max(need / (cfg.min_fscx / 100), cfg.min_fontsize_ratio)
    return WrapResult(fscx=fscx, fontsize_ratio=round(ratio, 3))
