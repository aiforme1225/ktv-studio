"""ASS 檔組裝（規格書 §8）。

★本模組必須是純函數★（§4.8）
相同的 `lyrics.json` ＋ 相同的樣式設定 → 產生**完全相同**的 `.ass`。
這是「預覽即所見」與「重壓免重跑 AI」的技術前提 —— Web UI 預覽用的
`.ass` 與最終燒錄用的是同一份，不能有任何隨機或時間相關的成分。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.ass.color import hex_to_ass, inline_color
from app.core.ass.karaoke import (
    build_karaoke_tokens,
    ms_to_ass_time,
    render_tokens,
    sweep_spans,
)
from app.core.ass.overlays import (
    DEFAULT_INFOCARD,
    compute_infocard_window,
    countdown_frames,
    infocard_lines,
    plan_countdowns,
)
from app.core.ass.metrics import em_ratio
from app.core.ass.themes import DEFAULT_THEME, Theme, colors_for, get_theme
from app.core.ass.wrap import WrapConfig, fit_to_fontsize, plan_wrap
from app.core.models import Gap, Line, LyricsDoc
from app.core.pipeline.s6_align import tokenize

PLAY_RES_X, PLAY_RES_Y = 1920, 1080

# 淡入淡出（§8.2.2）
FADE_IN_MS = 300
FADE_OUT_MS = 300
LEAD_IN_MS = 300      # Dialogue 提前多久出現
TAIL_MS = 500         # 唱完後多久才淡出
# 當前行唱到這個比例時，下一行淡入。★這是預設值★ —— 實際取用的是
# `theme.next_line_at`（2026-09-21 起可在樣式設定頁調整），這個常數留著
# 當 Theme 的預設與說明的參照點。2026-09-25 使用者指定由 0.60 改為 0.30。
NEXT_LINE_AT = 0.30

# clip 掃描的時間解析度（見 `_sweep_events`）。40ms ＝ 25fps 的一幀，
# 再細下去畫面看不出差別，事件數卻等比例往上長。
SWEEP_STEP_MS = 40


@dataclass
class BuildOptions:
    theme: str = DEFAULT_THEME
    dual_line: bool = True
    countdown: str = "dots"          # dots | number | off
    infocard: bool = True
    # 註：資訊卡的位置／字型／字級都在 Theme 上（見 themes.Theme 的說明），
    #     所以這裡只留「要不要顯示」這個開關。
    karaoke_tag: str = "kf"          # kf = 平滑掃過；k = 整字跳變
    countdown_beats: int = 4
    countdown_beat_ms: int = 1000
    # 伴奏偵測到的每一拍（毫秒，2026-10-09）。None ＝ 沒有，倒數照舊等距。
    countdown_beat_grid: list[int] | None = None
    # ★倒數結束到進歌之間留多久（ms）★（2026-09-18 使用者要求）
    #   0 ＝ 數完就進歌（KTV 標準）。使用者回報「倒數完非常快就出現歌詞，
    #   有點來不及反應」，所以開放調整；見 overlays.plan_countdowns。
    countdown_lead_ms: int = 0
    min_gap_ms: int = 5000
    infocard_cfg: dict | None = None
    theme_overrides: dict | None = None
    wrap: WrapConfig | None = None
    # 樣式設定頁（§7.3 區塊 A「動畫」）可調的進出場淡入淡出時長
    fade_in_ms: int = FADE_IN_MS
    fade_out_ms: int = FADE_OUT_MS
    # 同一行裡短於這個長度的字縫，掃字直接接過去不停頓（見 karaoke.py 的方框）。
    # ★這裡的 0 是「不接」的中性值，不是產品預設★ 產品預設在
    #   `JobSpec.word_bridge_ms`（唯一來源），經 `s7_ass.build_options_from_spec`
    #   帶進來 —— S7 與即時預覽都走那一支，所以兩邊一定相同。直接建
    #   BuildOptions() 的只有單元測試，維持 0 才不會改變它們的預期值。
    word_bridge_ms: int = 0
    # ★成品畫面的格率，與第一格的時間（ms）★（2026-09-24，建議二）
    #   給描邊跟著掃的 clip 掃描「一格畫面一段」用（見 `_frame_steps`）。
    #   由 `s7_ass.frame_grid()` 從工作區取得 —— S7 與即時預覽都走那一支。
    #   None ＝ 不知道格率，退回固定 `SWEEP_STEP_MS` 一段（改動前的行為）。
    frame_rate: float | None = None
    frame_start_ms: float = 0.0


def build_ass(doc: LyricsDoc, opt: BuildOptions | None = None) -> str:
    """從 lyrics.json 產生完整的 .ass 內容。"""
    opt = opt or BuildOptions()
    theme = get_theme(opt.theme, dict(opt.theme_overrides or {}))
    # ★斷行寬度要跟著實際字級走★ 使用者在樣式設定頁把字級從 110 調到 140，
    #   一行能塞的字數就會變少；沿用固定值會讓長行直接衝出畫面兩側
    #   （`WrapStyle: 2` 之下 libass 完全不會自動換行）。
    wrap_cfg = fit_to_fontsize(opt.wrap or WrapConfig(),
                               theme.fontsize, theme.margin_h, PLAY_RES_X)

    head = _script_info()
    styles = _styles(theme, opt)
    events = _events(doc, theme, opt, wrap_cfg)
    return "\n".join([*head, "", *styles, "", *events, ""])


# ── [Script Info] ─────────────────────────────────────────────────────────
def _script_info() -> list[str]:
    return [
        "[Script Info]",
        "; 由 KTV影片製作工具產生（規格書 §8）",
        "ScriptType: v4.00+",
        f"PlayResX: {PLAY_RES_X}",
        f"PlayResY: {PLAY_RES_Y}",
        # ★WrapStyle: 2 = libass 完全不自動換行，只在 \\N 處斷★
        # 斷點由 app/core/ass/wrap.py 決定（§8.2.3）
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
    ]


# ── [V4+ Styles] ──────────────────────────────────────────────────────────
_STYLE_FMT = ("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
              "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
              "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
              "Alignment, MarginL, MarginR, MarginV, Encoding")


def _outline_w(theme: Theme, colors) -> float:  # noqa: ANN001
    """這一組配色實際要用的描邊粗細。★None／0 ＝ 沿用主題★（§8.5）

    ★只能有一個地方算★ Style 行與 clip 掃描的 `pad` 都要用它 ——
      兩處各算各的，聲部加粗之後相鄰字的描邊就會在交界被切掉一半。
    """
    return float(getattr(colors, "outline_width", None) or theme.outline)


def _style_row(name: str, theme: Theme, *, colors, fontsize: int,
               margin_v: int, alignment: int = 2, font: str = "",
               dx: int = 0) -> str:
    """★PrimaryColour 是「已唱過」的顏色，SecondaryColour 才是「未唱到」★

    這與直覺相反，是 ASS 最常被搞反的一點（§8.1）。

    `font` 留空＝沿用主題字型；資訊卡可以單獨換字型（§8.4）。
    描邊粗細取自 `colors`（聲部可以有自己的），沒設就沿用主題（§8.5）。

    `dx` 是這一行的水平微調（往右為正），靠不對稱的 MarginL／MarginR 做出來：
      · alignment 1（左下）  MarginL 決定起點        → ＋dx
      · alignment 3（右下）  MarginR 決定終點        → －dx
      · alignment 2（中下）  在 L 與 R 之間置中，中心＝(ML + PlayResX − MR)/2
                             → 兩邊反向移動同樣的量，中心就位移 dx
    ★這條路徑的位移量會被邊界夾住★ MarginL／MarginR 不能是負的，所以
      `dx` 的有效範圍是 ±`margin_h`。走 `\\pos` 的行（描邊跟著掃字換色的
      主題）沒有這個限制 —— 兩條路徑在合理範圍內一致，極端值才會分歧，
      面板的欄位上限就是照這個訂的。
    """
    ml = max(0, theme.margin_h + dx)
    mr = max(0, theme.margin_h - dx)
    return ",".join([
        f"Style: {name}", font or theme.font, str(fontsize),
        hex_to_ass(colors.sung),        # PrimaryColour   = 掃過後
        hex_to_ass(colors.unsung),      # SecondaryColour = 掃過前
        hex_to_ass(colors.outline),
        hex_to_ass(colors.shadow, alpha=0x80),
        "-1" if theme.bold else "0", "-1" if theme.italic else "0", "0", "0",
        # ScaleX, ScaleY, Spacing, Angle
        #   ★Spacing 就是字距★（2026-09-21）clip 掃描那條路徑要自己補上
        #   同樣的量，見 `karaoke.sweep_spans()` 的 `spacing` 參數。
        "100", "100", str(theme.letter_spacing), "0",
        "1", f"{_outline_w(theme, colors):g}", f"{theme.shadow:g}",
        str(alignment), str(ml), str(mr), str(margin_v), "1",
    ])


def _flat_unsung(cs):  # noqa: ANN001, ANN201
    """「還沒唱到」的純色配色：字芯、描邊、陰影全部是未唱狀態。

    ★Primary 與 Secondary 要設成同一色★ clip 掃描的兩層各自只代表一個
      狀態，不再有 `\\kf` 的漸變；沒有卡拉OK 標籤時 libass 畫的是
      **Primary**，兩個都填一樣的值，這一層無論如何都是純未唱色。
    """
    return type(cs)(unsung=cs.unsung, sung=cs.unsung,
                    outline=cs.outline, shadow=cs.shadow)


def _flat_sung(cs):  # noqa: ANN001, ANN201
    """「已經唱過」的純色配色：字芯、描邊、陰影全部是已唱狀態。

    ★陰影這次也跟著掃了★ 舊的 `\\ko` 方案只有描邊能跟（而且是整字跳變），
      陰影在 ASS 裡根本沒有對應的卡拉OK 標籤；改用 clip 之後整層一起切，
      陰影自然就跟上了 —— `shadow_sung` 從「近似不了」變成真的做得到。
    """
    return type(cs)(unsung=cs.sung, sung=cs.sung,
                    outline=(cs.outline_sung or cs.outline),
                    shadow=(cs.shadow_sung or cs.shadow))


def _styles(theme: Theme, opt: BuildOptions) -> list[str]:
    out = ["[V4+ Styles]", _STYLE_FMT]
    base = theme.colors
    # ★MarginV 與 dy 都是「往上為正」★（2026-09-20 起，使用者要求）
    #   兩者同向，所以這裡是**加**。`_row_layout()` 走的是畫面座標
    #   （y 往下為正），那邊必須是**減** —— 兩條路徑的符號相反是正常的，
    #   但算出來的位置必須一模一樣（見那邊的方框）。
    #   ★符號弄反的症狀是「拖上去、字往下跑」★
    lower = theme.margin_v + theme.line_b_dy
    upper = theme.margin_v + theme.line_gap + theme.line_a_dy

    # 雙行的水平排法（§8.2.2）。ASS 的 alignment 是小鍵盤配置：1=左下、
    # 2=中下、3=右下；MarginL／MarginR 已經是 margin_h，直接生效。
    # ★`alternate` 的上下兩行必須用不同的 Style★ 同一個 Style 只放得下一個
    #   alignment —— 這也是為什麼被切開的長行（單一事件、靠 `\N` 分行）
    #   在非 clip 路徑下錯不開，只能維持置中。
    alt = theme.line_align == "alternate"

    def add(name: str, cs, margin_v: int, alignment: int = 2,  # noqa: ANN001
            dx: int = 0) -> None:
        out.append(_style_row(name, theme, colors=cs, alignment=alignment,
                              fontsize=theme.fontsize, margin_v=margin_v, dx=dx))
        # 描邊要跟著掃字換色時，這一行改走 clip 掃描（見 `_sweep_events`）：
        # 未唱樣式整行畫一遍、已唱樣式再畫一遍，兩者都是**單一狀態的純色**
        # （沒有 `\kf` 的漸變），分界完全交給 `\clip` ——
        # 這樣字芯與描邊才會沿著同一條垂直線切開。
        if _needs_outline_layer(cs):
            for suffix, flat in (("U", _flat_unsung(cs)), ("S", _flat_sung(cs))):
                out.append(_style_row(f"{name}_{suffix}", theme, colors=flat,
                                      alignment=alignment,
                                      fontsize=theme.fontsize, margin_v=margin_v,
                                      dx=dx))

    a_align, b_align = (1, 3) if alt else (2, 2)
    adx, bdx = theme.line_a_dx, theme.line_b_dx
    add("KTV_LineA", base, upper, a_align, adx)
    add("KTV_LineB", base, lower, b_align, bdx)
    # 被切成兩行的長行成為「雙行顯示單元」，垂直置中於歌詞區（§8.2.3）
    # ★它同時佔住上下兩行，所以沿用下行的偏移★ 單一 Style 只放得下一組
    #   margin，而它的基準本來就是 lower；套上行的值會讓它整組往上跑。
    add("KTV_WrapUnit", base, lower, 2, bdx)
    for sid, cs in theme.singers.items():
        add(f"KTV_{sid}_A", cs, upper, a_align, adx)
        add(f"KTV_{sid}_B", cs, lower, b_align, bdx)
        add(f"KTV_{sid}_W", cs, lower, 2, bdx)

    info = type(base)(unsung=theme.infocard_color, sung=theme.infocard_color,
                      outline=base.outline, shadow=base.shadow)
    # 資訊卡可以單獨換字型與字級（§8.4）；留空／0 就沿用主歌詞的設定。
    # ★基準要與 `_infocard_events()` 的 inline \fs 一致★ 兩處各算各的，
    #   就會出現「Style 改了、畫面沒變」那種各說各話的狀況。
    # 註：三行各自的字型／字級／顏色全部靠 inline 覆寫（inline 優先權高於
    #     Style 行），這一行只是「三行都沒設時」的底。
    out.append(_style_row(
        "InfoCard", theme, colors=info,
        fontsize=int((theme.infocard_fontsize or theme.fontsize) * 0.9),
        margin_v=0, alignment=5, font=theme.infocard_font))
    # ★空＝沿用歌詞的「已唱色」★（2026-09-18 使用者要求「顏色與字幕一樣」）
    #   使用者要的是一個**關係**而不是某個特定 hex —— 寫死的話換主題就又不對。
    cd_color = theme.countdown_color or base.sung
    cd = type(base)(unsung=cd_color, sung=cd_color,
                    outline=base.outline, shadow=base.shadow)
    # ★字級與對齊都改成可調★（2026-09-18 使用者要求）0／沿用原本的算法。
    out.append(_style_row("Countdown", theme, colors=cd,
                          fontsize=int(theme.countdown_fontsize or theme.fontsize * 0.8),
                          margin_v=0, alignment=theme.countdown_align))
    return out


# ── [Events] ──────────────────────────────────────────────────────────────
_EVENT_FMT = ("Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
              "MarginV, Effect, Text")


def _dialogue(layer: int, start_ms: int, end_ms: int, style: str, text: str,
              name: str = "") -> str:
    return (f"Dialogue: {layer},{ms_to_ass_time(start_ms)},{ms_to_ass_time(end_ms)},"
            f"{style},{name},0,0,0,,{text}")


def _style_for(line: Line, slot: str, wrap_unit: bool) -> str:
    """依聲部與版位挑樣式。slot 是 'A'（上行）或 'B'（下行）。"""
    return _style_for_singer(line.singer, slot, wrap_unit)


def _style_for_singer(singer: str | None, slot: str, wrap_unit: bool) -> str:
    """同上，但直接給聲部代號 —— clip 掃描要**逐字**挑樣式時用它。"""
    suffix = "W" if wrap_unit else slot
    if singer:
        return f"KTV_{singer}_{suffix}"
    return {"A": "KTV_LineA", "B": "KTV_LineB", "W": "KTV_WrapUnit"}[suffix]


@dataclass
class _Row:
    """畫面上的「一排」—— 雙行輪流的最小單位（§8.2.2／§8.2.3）。

    一般的句子一句就是一排。★被切開的長句在雙行模式下拆成兩排★，各自
    走上下輪流（見 `_display_rows` 的方框）；單行模式下仍是一個 `\\N`
    斷行單元（`wrap_unit`）。
    """
    line: Line                   # 要畫的內容。拆開的長句是複本，只帶這一排的字
    wrap_unit: bool = False      # 只有單行模式才會是 True
    break_after: int | None = None
    fscx: int = 100
    fontsize_ratio: float = 1.0
    slot: str = "A"              # A 上排／B 下排（單行模式一律 A）
    ev_start: int = 0            # Dialogue 的起訖（含淡入提前與唱完後的停留）
    ev_end: int = 0


def _split_line(line: Line, break_after: int) -> tuple[Line, Line] | None:
    """把被切開的長句拆成兩排各自的 `Line` 複本。

    ★顯示文字從 `merge_fillers` 的結果切★ 它與 tokens 等長、索引一一對應，
    詞間空白與標點已經黏在前一個字後面 —— 在第 `break_after` 個字之後切，
    兩排的文字正好是原句的前後兩段，不必另外對字元位置。斷行處的空白
    用 strip 吃掉（`\\N` 時代由 `_trim_break_space` 做同一件事）。

    ★起訖取自這一排自己的字★ 不能沿用整句的 start／end —— 第二排還沒
    開唱就出現、第一排唱完還掛著，雙行輪流就排不出來。

    拆不出合理的兩排（某一排沒有有時間的字）時回 None，呼叫端退回斷行單元。
    """
    from app.core.ass.wrap import merge_fillers  # noqa: PLC0415 — 與 karaoke.py 同理

    words = line.words
    if not 0 <= break_after < len(words) - 1:
        return None
    display = merge_fillers([w.text for w in words], line.text)
    head_w, tail_w = words[:break_after + 1], words[break_after + 1:]
    head_t = [w for w in head_w if w.end_ms > w.start_ms]
    tail_t = [w for w in tail_w if w.end_ms > w.start_ms]
    if not head_t or not tail_t:
        return None
    head_end = max(w.end_ms for w in head_t)
    tail_start = min(w.start_ms for w in tail_t)
    head = line.model_copy(update={
        "text": "".join(display[:break_after + 1]).rstrip(" 　"),
        "words": head_w,
        "start_ms": min(line.start_ms, min(w.start_ms for w in head_t)),
        "end_ms": head_end})
    tail = line.model_copy(update={
        "text": "".join(display[break_after + 1:]).strip(" 　"),
        "words": tail_w,
        "start_ms": tail_start,
        "end_ms": max(line.end_ms, max(w.end_ms for w in tail_t))})
    if head.end_ms <= head.start_ms or tail.end_ms <= tail.start_ms:
        return None
    return head, tail


def _display_rows(timed: list[Line], opt: BuildOptions,
                  wrap_cfg: WrapConfig) -> list[_Row]:
    """把歌詞行展開成畫面上的「排」。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 被切開的長句：拆成兩排輪流換，不再佔滿上下兩個位置 ★★            ║
    ║                                     （2026-10-02 使用者回報〈蒲公英〉）║
    ║                                                                      ║
    ║ 舊設計是「斷行單元」：一句長歌詞用 `\\N` 折成兩排，同時佔住上下兩個   ║
    ║ 位置，此期間停用「下一句提前出現」。兩個問題：                       ║
    ║   ① ★畫面重疊★ 相鄰兩句頭尾相接時（貼上的歌詞整首對齊，幾乎都是），║
    ║     上一句唱完還要停 0.5 秒才淡出、下一句又提前 0.3 秒出現，兩句就   ║
    ║     疊在同一個位置上 —— 〈蒲公英〉175 個時刻疊字，使用者指出三處    ║
    ║   ② ★看不到下一句★ 整句唱完才整個換掉，下一句幾乎是開唱的瞬間才    ║
    ║     出現，唱的人來不及先看                                           ║
    ║                                                                      ║
    ║ 傳統 KTV 本來就是一排一排輪流：唱下排時，上排已經換成下一句。所以    ║
    ║ 長句的兩半各自當成一排，跟一般短句完全走同一套上下輪流與提前出現。   ║
    ║ ★兩排共用同一組壓縮與字級★（`plan_wrap` 依兩半裡較長的那一半算），  ║
    ║   同一句的上下兩排字才會一樣大。                                     ║
    ║ ★單行模式不受影響★ 只有一個位置可以放，長句照舊用 `\\N` 折成兩排。   ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    rows: list[_Row] = []
    for line in timed:
        plan = plan_wrap([w.text for w in line.words], line.text, wrap_cfg)
        if plan.is_wrap_unit and plan.break_after is not None:
            parts = _split_line(line, plan.break_after) if opt.dual_line else None
            if parts:
                rows += [_Row(p, fscx=plan.fscx, fontsize_ratio=plan.fontsize_ratio)
                         for p in parts]
                continue
            rows.append(_Row(line, wrap_unit=True, break_after=plan.break_after,
                             fscx=plan.fscx, fontsize_ratio=plan.fontsize_ratio))
            continue
        rows.append(_Row(line, fscx=plan.fscx, fontsize_ratio=plan.fontsize_ratio))
    return rows


def _resolve_slot_conflicts(rows: list[_Row]) -> None:
    """同一個位置上，前一排還沒淡出完，後一排不准進來（就地修改）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 這是總防線，不是只管「提前出現」那條路 ★★（2026-10-02）           ║
    ║                                                                      ║
    ║ 2026-09-25 加的 `slot_free` 只擋住「提前出現」：沒有提前的那一排     ║
    ║ （`start − LEAD_IN_MS`）照樣可能早於同一位置前一排的淡出 ——          ║
    ║ 前一排唱完還要停 `TAIL_MS`，兩者加起來 0.8 秒，中間那一排短於這個    ║
    ║ 長度就會疊。單行模式更是每一句交接都會疊（只有一個位置）。           ║
    ║                                                                      ║
    ║ 交接點 h 的取法，依序退讓：                                          ║
    ║   ① 後一排原本就打算在前一排唱完之後才出現 → 照它的時間，前一排的    ║
    ║      停留截到那裡                                                    ║
    ║   ② 否則等前一排唱完（`end_ms`）再換                                 ║
    ║   ③ 但不可晚於後一排的第一個字 —— 字開始變色時一定要已經在畫面上    ║
    ║ 兩個事件在 h 頭尾相接：前一排在 h 之前淡出完、後一排從 h 開始淡入，  ║
    ║ 同一個位置上永遠只有一排字。                                         ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    last: dict[str, _Row] = {}
    for r in rows:
        p = last.get(r.slot)
        if p is not None and p.ev_end > r.ev_start:
            h = min(max(r.ev_start, p.line.end_ms), r.line.start_ms)
            h = max(h, p.ev_start)            # 不讓前一排變成負長度
            p.ev_end = h
            r.ev_start = max(r.ev_start, h)
        last[r.slot] = r


def _events(doc: LyricsDoc, theme: Theme, opt: BuildOptions,
            wrap_cfg: WrapConfig) -> list[str]:
    out = ["[Events]", _EVENT_FMT]
    timed = [l for l in doc.lines if l.words and l.end_ms > l.start_ms]
    # ★一律以「排」為單位排版★ 被切開的長句在雙行模式下會變成兩排
    rows = _display_rows(timed, opt, wrap_cfg)

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 倒數要先排，歌詞行才排得出來 ★★（2026-09-18 使用者指定的畫面）   ║
    # ║                                                                      ║
    # ║ 傳統 KTV 的做法是：**歌詞先整行出現**（還沒唱、白字），提示燈就在   ║
    # ║ 那一行前幾個字的正上方一顆顆熄掉。所以歌詞行有兩件事依賴倒數：      ║
    # ║   ① 它要**提前到倒數起點**出現，不是自己的 start − 300ms            ║
    # ║   ② 燈的座標要對到**那一行實際排出來的位置**（左緣與上緣）          ║
    # ║ 兩者都得先知道倒數排在哪，所以順序不能反過來。                      ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    cd_plans = (plan_countdowns(doc.gaps,
                                # ★拍數以主題為優先★ 主題沒設（0）才用 config 的
                                beats=theme.countdown_beats or opt.countdown_beats,
                                beat_ms=opt.countdown_beat_ms,
                                min_gap_ms=opt.min_gap_ms,
                                lead_ms=opt.countdown_lead_ms,
                                beat_grid=opt.countdown_beat_grid)
                if opt.countdown != "off" else [])
    # 每個倒數對到「它領進來的那一排」。gaps 是 lines 的衍生資料，所以
    # `gap.end_ms` 通常正好等於下一行的 start_ms；用「第一個不早於它的排」
    # 比對，中間有幾毫秒誤差也吃得下。★對的是排不是行★ 長句拆成兩排後，
    # 燈要貼的是第一排（第一排的起點就是整句的起點，所以比對結果不變）。
    lead_into: dict[int, int] = {}          # 排索引 → cd_plans 的索引
    for pi, p in enumerate(cd_plans):
        li = next((i for i, r in enumerate(rows)
                   if r.line.start_ms >= p.gap.end_ms), None)
        if li is not None:
            lead_into[li] = pi
    # 燈的座標：由歌詞行那一圈填進來（只有 anchor=line 用得到）
    cd_anchor: dict[int, tuple[int, int]] = {}
    # 量字寬時的拉丁字母寬度比，與 `_sweep_events` 用同一個值
    latin_ratio = wrap_cfg.max_cjk_chars / max(wrap_cfg.max_latin_chars, 1)

    # ── 第一輪：每一排放哪個位置、何時出現、何時消失 ─────────────────────
    # ★時間要全部定案才能產生事件★ `_resolve_slot_conflicts` 可能回頭截短
    #   前面某一排的停留，而掃字的空白佔位（`build_karaoke_tokens`）是照
    #   事件起訖算的 —— 先產生事件再改時間，掃字就會整排錯位。
    # 每個位置（A 上行／B 下行）上一句的事件何時結束（含唱完後的淡出）。
    # 「下一句提前出現」不可以早於它，見下方 early 的說明。
    slot_free = {"A": 0, "B": 0}
    for i, row in enumerate(rows):
        line = row.line
        ev_start = max(line.start_ms - LEAD_IN_MS, 0)
        ev_end = line.end_ms + TAIL_MS

        # 這一排要放在哪個位置。★要在「提前出現」之前決定★ ——
        # 提前多少，得看這個位置上一句什麼時候才淡出完。
        # ★雙行模式一律上下輪流★ 斷行單元已不存在（長句拆成兩排了），
        #   所以不必再數「這一排佔幾個位置」。
        slot = "B" if (opt.dual_line and i % 2) else "A"

        if opt.dual_line and i > 0:
            prev = rows[i - 1].line
            gap = line.start_ms - prev.end_ms
            if gap < opt.min_gap_ms:
                span = prev.end_ms - prev.start_ms
                # ★用主題的值★（2026-09-21）比例愈小，下一句出現得愈早
                early = int(prev.start_ms + span * theme.next_line_at)
                # ╔══════════════════════════════════════════════════════════╗
                # ║ ★提前進場不可以壓到同一個位置上一句的淡出★（2026-09-25） ║
                # ║                                                          ║
                # ║ 這一句要進的位置，前前一句唱完後還會留 TAIL_MS 才淡出。  ║
                # ║ 前一句很短時，「唱到 N% 就進場」會早於它淡出完，兩句     ║
                # ║ 歌詞就在同一個位置交疊零點幾秒。內建值由 60% 改成 30%    ║
                # ║ 之後，觸發門檻從「前一句不到 0.8 秒」放寬到「不到 1.7    ║
                # ║ 秒」（實測：前一句 1.2 秒時交疊 0.14 秒）。              ║
                # ║                                                          ║
                # ║ ★只限制「提前」這條路★ 取 max 之後再與原本的進場時間    ║
                # ║   取 min —— 沒有提前的情況（時間本來就排得很擠）由       ║
                # ║   `_resolve_slot_conflicts` 統一處理（2026-10-02）。     ║
                # ╚══════════════════════════════════════════════════════════╝
                ev_start = min(ev_start, max(early, slot_free[slot]))

        # ★被倒數領進來的那一行，要跟燈一起出現★ 不提前的話，燈會在
        #   一片空白上面數 4 秒，數完歌詞才蹦出來 —— 那是改版前的樣子，
        #   使用者拿實際 KTV 畫面指出不對。`build_karaoke_tokens` 會自動
        #   在行首補一段空白佔位，所以提前多久都不會讓第一個字提早開始掃。
        if (i in lead_into and theme.countdown_with_line
                and theme.countdown_anchor == "line"):
            ev_start = min(ev_start, cd_plans[lead_into[i]].start_ms)

        # 記下這個位置什麼時候空出來
        slot_free[slot] = ev_end
        row.slot, row.ev_start, row.ev_end = slot, ev_start, ev_end

    # ── 同一個位置的交接：前一排淡出完，後一排才進來 ─────────────────────
    _resolve_slot_conflicts(rows)

    # ── 第二輪：產生事件 ──────────────────────────────────────────────
    for i, row in enumerate(rows):
        line, slot, wrap_unit = row.line, row.slot, row.wrap_unit
        ev_start, ev_end = row.ev_start, row.ev_end
        if ev_end <= ev_start:
            continue                    # 被交接截成零長度（極端資料才會有）

        style = _style_for(line, slot, wrap_unit)

        cset = colors_for(theme, line.singer)
        # ★算不出字寬就不准走 clip 掃描★ clip 是自己算座標的，字型不在
        #   `字型/` 裡時 libass 會 fallback 到系統字型，那支的 metrics 我們
        #   無從得知 —— 與其猜一個係數讓掃描位置錯得很隱晦，不如退回 `\kf`
        #   單層：描邊不跟著掃（功能降級），但位置一定是對的。
        em = em_ratio(theme.font)
        split = _needs_outline_layer(cset) and em is not None
        # ★兩條掃字路徑都吃這份 tokens★ 一般的 `\kf` 直接渲染它，描邊跟著掃
        #   的 clip 路徑經 `sweep_spans()` 換算座標 —— 接縫只要在這裡做一次。
        #   ★line_text 一定要傳★ 少了它，顯示文字會是對齊單元的純串接，
        #   英文整行黏成「Heygreedydontfret」（見 wrap.merge_fillers）。
        tokens = build_karaoke_tokens(line.words, ev_start, ev_end, opt.karaoke_tag,
                                      bridge_ms=opt.word_bridge_ms,
                                      line_text=line.text)
        # ★斷行處的行尾空白要吃掉★ `\N` 本身就是分隔，留著那個空白會讓
        #   置中與靠右的視覺行各偏半個字寬。★兩條路徑共用這份 tokens★，
        #   所以在這裡修整一次，`_insert_break` 與 `sweep_spans` 都會是對的。
        #   （雙行模式拆成兩排時，`_split_line` 已經把那個空白去掉了。）
        if row.break_after is not None:
            tokens = _trim_break_space(tokens, row.break_after)

        def _body() -> str:
            """該行的 karaoke 文字（`\\kf` 掃字芯）。"""
            if wrap_unit and row.break_after is not None:
                return _insert_break(tokens, row.break_after)
            return render_tokens(tokens)

        fontsize = int(theme.fontsize * row.fontsize_ratio)

        # 這一行被倒數領進來的話，順手把燈要貼的座標算出來。★一定要在
        # 這裡算★ 只有這一圈同時握有 slot、wrap_unit、fontsize 與 tokens，
        # 事後在別處重算一次就是「同一個值兩份」，遲早跟歌詞對不齊。
        if i in lead_into and theme.countdown_anchor == "line":
            anchor = _countdown_anchor(
                theme, tokens=tokens, fontsize=fontsize, em=em,
                fscx=row.fscx, latin_ratio=latin_ratio,
                slot=slot, wrap_unit=wrap_unit)
            if anchor:
                cd_anchor[lead_into[i]] = anchor

        shape = ""                      # 形狀類的覆寫，兩條路徑都要帶
        if row.fscx != 100:
            shape += f"\\fscx{row.fscx}"
        if row.fontsize_ratio != 1.0:
            shape += f"\\fs{fontsize}"
        if theme.blur:
            shape += f"\\blur{theme.blur:g}"
        overrides = f"\\fad({opt.fade_in_ms},{opt.fade_out_ms}){shape}"

        if not split:
            text = f"{{{overrides}}}{_body()}"
            # 單字級聲部覆蓋（§8.5）—— 三個顏色都要下
            text = _apply_word_singers(line, text, theme)
        else:
            # ── 描邊也要跟著掃：改走 clip 掃描（見 `_sweep_events`）────────
            out += _sweep_events(
                tokens, line=line, theme=theme,
                rows=_row_layout(theme, slot, wrap_unit), em_ratio=em,
                slot=slot, wrap_unit=wrap_unit, style=style,
                break_after=row.break_after if wrap_unit else None,
                ev_start=ev_start, ev_end=ev_end, shape=shape,
                fontsize=fontsize, fscx=row.fscx,
                latin_ratio=wrap_cfg.max_cjk_chars / max(wrap_cfg.max_latin_chars, 1),
                fade_in_ms=opt.fade_in_ms, fade_out_ms=opt.fade_out_ms,
                frame_rate=opt.frame_rate, frame_start_ms=opt.frame_start_ms)
            continue

        out.append(_dialogue(0, ev_start, ev_end, style, text))

    # ── 倒數提示燈（Layer 2，在歌詞之上）─────────────────────────────
    # `\an` 已經寫在 Countdown 的 Style 行上，這裡只給座標；貼行模式要
    # 連 `\an` 一起覆寫成 1（左下角），因為算出來的是那一行的左緣與上緣。
    fixed_pos = f"\\pos({theme.countdown_x},{theme.countdown_y})"
    for pi, p in enumerate(cd_plans):
        anchor = cd_anchor.get(pi)
        pos = (f"\\an1\\pos({anchor[0]},{anchor[1]})" if anchor else fixed_pos)
        frames = countdown_frames(p, opt.countdown, theme.countdown_symbols)
        for n, (s, e, txt) in enumerate(frames):
            fade = ("\\fad(200,0)" if n == 0 else
                    "\\fad(0,150)" if n == len(frames) - 1 else "")
            out.append(_dialogue(2, s, e, "Countdown", f"{{{pos}{fade}}}{txt}"))

    # ── 前奏資訊卡（Layer 1）──────────────────────────────────────────
    if opt.infocard:
        # 每一行一個事件（§8.4）—— `\pos` 是逐事件生效的，這是「歌名與
        # 歌手各自定位」唯一做得到的結構。
        out.extend(_infocard_events(doc, theme, opt))
    return out


def _needs_outline_layer(cs) -> bool:  # noqa: ANN001
    """描邊在掃過前後是否不同色 —— 是的話這一行要拆成兩個 Dialogue。

    ★相同就維持單層★ 那是預設情況（絕大多數主題）。無謂地把每一行都
      拆成兩個事件，只會讓 ASS 大一倍、libass 多畫一遍。
    """
    return bool(cs.outline_sung) and cs.outline_sung != cs.outline


def _insert_break(tokens: list[tuple[str, int, str]], break_after: int) -> str:
    """在第 `break_after` 個「有文字的」token 之後插入 `\\N`。

    ★必須跳過空白佔位才數得對★ —— tokens 裡混著 `\\k` 空白段，
    直接用索引會切在錯的位置。

    註：描邊要跟著掃的主題走的是 clip 掃描（`_sweep_events`），那條路徑
    自己把長行拆成兩個獨立的視覺行，不經過這裡。
    """
    parts: list[str] = []
    seen = -1
    for tag, cs, text in tokens:
        parts.append(f"{{\\{tag}{cs}}}{text}")
        if text:
            seen += 1
            if seen == break_after:
                parts.append("\\N")
    return "".join(parts)


def _trim_break_space(tokens: list[tuple[str, int, str]], break_after: int
                      ) -> list[tuple[str, int, str]]:
    """把斷行處那個 token 的**行尾空白**去掉。

    `merge_fillers()` 會把詞間空白黏在前一個字後面，而斷行剛好切在空白
    之後時（那正是切點優先序第二條在找的位置），第一個視覺行就會以一個
    空白結尾 —— `\\N` 已經是分隔，那個空白只會讓置中與靠右各偏半個字寬。

    ★只去空白，不動標點★ 中文標點留在行尾是正常排版（「…的情也真，」），
      去掉反而少了語氣。
    ★數的是「有文字的」token★ 與 `_insert_break` 同一套數法 —— tokens 裡
      混著 `\\k` 空白佔位，直接用索引會修到錯的那個。
    """
    out = list(tokens)
    seen = -1
    for i, (tag, cs, text) in enumerate(out):
        if not text:
            continue
        seen += 1
        if seen == break_after:
            out[i] = (tag, cs, text.rstrip(" \u3000"))
            break
    return out


def _row_layout(theme: Theme, slot: str, wrap_unit: bool
                ) -> list[tuple[int, str, str]]:
    """每個「視覺行」的 (定位 y, 水平對齊)，由上而下。

    y 是 `\\an1` 的基準點＝文字方塊底部。
    ★必須與 `_styles()` 的 upper／lower 算出同一個位置★ 那邊靠 Style 的
      MarginV ＋ alignment，這邊改用 `\\pos` —— 同一首歌裡走 clip 的行與
      沒走的行若差了一截，使用者一眼就看得出來。

    `alternate` 的判準是**位置不是順序**：上面那行靠左、下面那行靠右。
    斷行單元（只剩單行模式會有）同時佔住上下兩個位置，所以它自己就錯開了；
    雙行模式的長行已拆成兩排（`_display_rows`），各自照一般的上／下排定位。
    """
    lower = PLAY_RES_Y - theme.margin_v
    upper = lower - theme.line_gap
    alt = theme.line_align == "alternate"
    # ★用槽位而不是「y 等不等於 upper」來判斷是哪一行★ `line_gap` 調到 0 時
    #   兩個 y 會相等，值比較就分不出上下（而且分錯的症狀是兩行套到同一組
    #   偏移，看起來像偏移沒生效）。
    if wrap_unit:
        keys, ys = ["a", "b"], [upper, lower]
    elif slot == "A":
        keys, ys = ["a"], [upper]
    else:
        keys, ys = ["b"], [lower]
    out: list[tuple[int, str, str]] = []
    for k, y in zip(keys, ys):
        align = ("left" if k == "a" else "right") if alt else "center"
        # ★這裡的 y 是畫面座標（往下為正），而 dy 是「往上為正」★
        #   所以要減。走 Style／MarginV 的那條路徑符號相反（見 `_styles`）。
        out.append((y - (theme.line_a_dy if k == "a" else theme.line_b_dy),
                    align, k))
    return out


def _countdown_anchor(theme: Theme, *, tokens: list[tuple[str, int, str]],
                      fontsize: int, em: float | None, fscx: int,
                      latin_ratio: float, slot: str,
                      wrap_unit: bool) -> tuple[int, int] | None:
    """提示燈要貼的位置：那一行**最上面那個視覺行**的左緣正上方（§8.3）。

    回傳的是 `\\an1`（左下角）的座標 —— 燈的底部剛好落在歌詞的上緣，
    而 `●` 這種字元本來就不會填滿字框，所以自然會留出一點縫。
    不夠的話用 `countdown_dy` 往上挪。

    ★靠左的行不必量字寬★ 它永遠從 `margin_h` 開始。靠右與置中才要，
      而量寬度需要字型的 em 比例 —— 字型不在 `字型/` 裡時量不出來，
      這時回 None，呼叫端退回固定座標（功能降級，但位置一定不會亂跑）。
    """
    y, align, key = _row_layout(theme, slot, wrap_unit)[0]
    if align == "left":
        # 靠左的行不必量字寬，但**仍要走 _row_x**，否則這一行自己的水平
        # 位移不會反映到提示燈上 —— 燈與歌詞就對不齊了。
        x = _row_x(align, 0, theme, key)
    elif em is None:
        return None
    else:
        _total, spans = sweep_spans(tokens, fontsize, em_ratio=em,
                                    fscx=fscx, latin_ratio=latin_ratio,
                                    spacing=theme.letter_spacing, font=theme.font)
        if not spans:
            return None
        x = _row_x(align, spans[-1].x1 - spans[0].x0, theme, key)
    # `y` 是文字方塊的**底部**（見 `_row_layout`），往上讓一整個字高才是上緣
    # `countdown_dy` 往上為正，而 y 是畫面座標 —— 所以是減。
    return (x + theme.countdown_dx, y - fontsize - theme.countdown_dy)


def _row_x(align: str, width: float, theme: Theme, key: str = "a") -> int:
    """視覺行的左緣 x。`\\an1` 之下這就是文字真正的起點。

    `key` 是槽位（"a" ＝上行、"b" ＝下行），決定要疊哪一行自己的水平位移。
    ★三種對齊都是「算完位置再加 dx」★ 靠右的行不是「減」—— 位移的語意
    一律是畫面座標往右為正，不隨對齊方式反向，否則同一個數字在兩行上會
    往相反方向跑。
    """
    dx = theme.line_a_dx if key == "a" else theme.line_b_dx
    if align == "left":
        return theme.margin_h + dx
    if align == "right":
        return round(PLAY_RES_X - theme.margin_h - width) + dx
    return round((PLAY_RES_X - width) / 2) + dx


def _sweep_events(tokens: list[tuple[str, int, str]], *, line: Line, theme: Theme,
                  rows: list[tuple[int, str, str]], break_after: int | None,
                  ev_start: int, ev_end: int, shape: str, fontsize: int,
                  fscx: int, latin_ratio: float, em_ratio: float,
                  slot: str, wrap_unit: bool, style: str,
                  fade_in_ms: int, fade_out_ms: int,
                  frame_rate: float | None = None,
                  frame_start_ms: float = 0.0) -> list[str]:
    """描邊也要跟著掃時的渲染：未唱樣式整行畫一遍，已唱樣式用 `\\clip` 露出。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 掃描一律用「靜態 clip 的小段」做，不准用 `\\t` 動畫 ★★            ║
    ║ （2026-09-17 使用者回報「只有這個主題對不上人聲」，查了三輪才定案）  ║
    ║                                                                      ║
    ║ `\\t(\\clip(...))` 在 libass 上**不可靠**，變因測試的結果：           ║
    ║   · 起點寬度 0、且起點 x 與 `\\pos` 的 x 相同  → 正常漸變            ║
    ║   · 起點已經有寬度（「行首 → 前一個字」）      → **直接跳終值**      ║
    ║   · 起點寬度 0，但起點 x 落在行中間            → **整段不顯示**      ║
    ║ 與 `\\t` 的長度、`\\fad`、疊了幾層都無關。第二種正是使用者踩到的：   ║
    ║ 每唱到一個字整行就一次全變色，看起來像字幕遠遠跑在歌聲前面。         ║
    ║                                                                      ║
    ║ 靜態 clip 沒有這些問題 —— 把每個字切成 `SWEEP_STEP_MS` 的小段，一段  ║
    ║ 一個事件，畫面上就是平滑掃過。代價是事件變多（約 13 倍），換來的是   ║
    ║ **完全可預測**。                                                     ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ★淡入淡出只給「未唱層」與「唱完後的保持事件」★ 掃描中的小段只活
      幾十毫秒，帶上 `\\fad` 會讓每一段都在淡入淡出裡半透明地閃。
    """
    # ★要用「這一行的聲部」的描邊粗細★ 聲部可以單獨加粗（§8.5），
    #   沿用主題值的話，加粗過的聲部在相鄰字的交界會被切掉半圈描邊。
    pad = round(_outline_w(theme, colors_for(theme, line.singer)))
    # ★font 一定要傳★ 少了它就退回「半形一律 0.5 個全形」的舊估法 —— 空白、
    #   標點、英文字母的掃光位置會一路超前（2026-09-30，見 sweep_spans）
    _total, spans = sweep_spans(tokens, fontsize, em_ratio=em_ratio,
                                fscx=fscx, latin_ratio=latin_ratio,
                                spacing=theme.letter_spacing, font=theme.font)
    # ★分組時要記住起始索引★ 逐字挑聲部樣式時得對回 `line.words[i]`，
    #   而斷行後的第二個視覺行不是從第 0 個字開始。
    groups = ([(spans[:break_after + 1], 0),
               (spans[break_after + 1:], break_after + 1)]
              if break_after is not None else [(spans, 0)])

    out: list[str] = []
    for (row, base), (y, align, key) in zip(groups, rows):
        if not row:
            continue
        # 每個視覺行各自定位：x 要以「這一行的第一個字」為原點重新算
        off = row[0].x0
        x0 = _row_x(align, row[-1].x1 - off, theme, key)
        text = "".join(s.text for s in row)
        pos = f"\\an1\\pos({x0},{y})"
        # clip 的上下界放寬一點 —— 描邊與陰影會超出文字方塊，切到就露餡。
        # 只作用於本事件，涵蓋到上一行的位置也不影響別人。
        y0, y1 = y - theme.line_gap - 20, y + 20

        out.append(_dialogue(0, ev_start, ev_end, f"{style}_U",
                             f"{{{pos}{shape}\\fad({fade_in_ms},{fade_out_ms})}}{text}"))
        for i, s in enumerate(row):
            # spans 與 line.words 依序一對一（`sweep_spans` 只對有文字的
            # token 產生 span，而那些 token 正是照 words 的順序產生的）
            w = line.words[base + i] if base + i < len(line.words) else None
            singer = (w.singer if w and w.singer else line.singer)
            left = round(x0 + s.x0 - off)
            right = round(x0 + s.x1 - off)
            dur = max(s.t1 - s.t0, 1)
            # ★每個字用自己的聲部樣式★（2026-09-18 使用者回報）
            #   使用者把一行標成合唱、其中一個字標成女聲，畫面卻整行同色 ——
            #   因為 clip 掃描原本只看 `line.singer`（那一行混了兩個聲部，
            #   行級是空的）。這裡改成逐字選樣式，而每個字的 clip **只露出
            #   自己那一格**，所以同一行裡可以每個字不同色。
            sung_style = f"{_style_for_singer(singer, slot, wrap_unit)}_S"
            # ★左緣往左讓一個描邊★ 不讓的話，相鄰字的描邊會在交界被切掉
            #   一半；讓出去的那幾 px 由前一個字補畫，同聲部時完全看不出來。
            lo = left - pad
            # ── 掃描中：把這個字切成幾小段，每段一個**靜態** clip ──────
            if frame_rate:
                # ★知道格率就「一格畫面一段」★（見 `_frame_steps` 的方框）
                steps, done_at = _frame_steps(
                    ev_start + s.t0, ev_start + s.t1, left, right,
                    1000.0 / frame_rate, frame_start_ms)
                for a_ms, b_ms, edge in steps:
                    # ★不可超出這一排的事件★ 同一位置交接時，前一排的停留
                    #   可能被截短（`_resolve_slot_conflicts`）；已唱層若還
                    #   掛著，會在下一排的位置上多畫一截舊字。
                    if a_ms >= ev_end:
                        break
                    out.append(_dialogue(
                        1, a_ms, min(b_ms, ev_end), sung_style,
                        f"{{{pos}{shape}\\clip({lo},{y0},{edge},{y1})}}{text}"))
            else:
                # 不知道格率（例如來源探測失敗）：固定每 SWEEP_STEP_MS 一段
                steps_n = max(1, -(-dur // SWEEP_STEP_MS))          # ceil
                for k in range(1, steps_n + 1):
                    a = s.t0 + round(dur * (k - 1) / steps_n)
                    b = s.t0 + round(dur * k / steps_n)
                    edge = round(left + (right - left) * k / steps_n)
                    if ev_start + a >= ev_end:      # 同上：不可超出事件
                        break
                    out.append(_dialogue(
                        1, ev_start + a, min(ev_start + b, ev_end), sung_style,
                        f"{{{pos}{shape}\\clip({lo},{y0},{edge},{y1})}}{text}"))
                done_at = ev_start + s.t1
            # ── 唱完之後：一路留到行尾，讓已唱區不會在換氣的空檔消失 ──
            # （淡出設 0 時，對齊畫格後的起點可能落在行尾之後 —— 那一格本來就
            #   在消失，這個事件不寫，免得產生「起點晚於終點」的壞事件）
            if done_at < ev_end:
                out.append(_dialogue(
                    1, done_at, ev_end, sung_style,
                    f"{{{pos}{shape}\\fad(0,{fade_out_ms})"
                    f"\\clip({lo},{y0},{right},{y1})}}{text}"))
    return out


def _frame_steps(t0: float, t1: float, left: int, right: int,
                 frame_ms: float, phase_ms: float = 0.0
                 ) -> tuple[list[tuple[int, int, int]], int]:
    """把一個字的 clip 掃描切成「一格畫面一段」。

    回傳 `([(起 ms, 訖 ms, 露出到的 x), ...], 唱完事件的起點 ms)`，時間都是絕對值。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 固定 40ms 一段，對上 29.97fps 會每 6 格停一格 ★★（2026-09-24）  ║
    ║                                                                      ║
    ║ 影片每 33.4ms 換一格，掃描卻每 40ms 才前進一段 —— 兩個節奏對不上，  ║
    ║ 大約每 6 格就有 1 格「還沒走到下一段」，跟上一格一模一樣。           ║
    ║ 實測〈知否知否〉「縱飲朝霞半日暉」（字縫接起來之後）：演唱中 102 格   ║
    ║ 裡仍有 16 格停住，每次 1 格、一秒約 5 次 —— 很細的一頓一頓。        ║
    ║ `\\kf` 單層的主題沒有這個問題：那是 libass 每一格自己算掃到哪裡。     ║
    ║                                                                      ║
    ║ 所以改成照畫格切：                                                   ║
    ║   · ★切點放在兩格畫面的正中間★ 第 n 格在 phase + n×F 顯示，切點取  ║
    ║     phase + (n+½)×F，再取到 10ms（ASS 的時間單位是釐秒）。每一格都  ║
    ║     離切點至少 F/2 − 5ms（30fps 約 11.7ms、60fps 約 3.3ms），所以    ║
    ║     每一格恰好落在一段裡：不會兩格同一段，也不會有一段一格都沒露。   ║
    ║   · ★每一段露出到「那一格的時刻唱到哪裡」★ 與 `\\kf` 在那一格算出來  ║
    ║     的位置相同。舊寫法露出到「這一段結束時」的位置，會領先一小段。  ║
    ║   · 字唱得很慢、相鄰兩格露出的位置四捨五入後一樣時，併成同一段 ——    ║
    ║     畫面本來就沒動，少一個事件。                                     ║
    ║                                                                      ║
    ║ 代價：事件數約多 20%（40 ÷ 33.4）。字幕檔大一點，看不出差別。        ║
    ╚══════════════════════════════════════════════════════════════════════╝

    `phase_ms` 是第一格畫面的時間（來源的 start_time），通常是 0。
    """
    import math  # noqa: PLC0415 — 只有這條路徑用得到

    def first_frame_at_or_after(t: float) -> int:
        # 減一點點再取上整：剛好落在畫格上的時刻算「那一格」
        return math.ceil((t - phase_ms) / frame_ms - 1e-9)

    def cut(n: int) -> int:
        """第 n 格與第 n+1 格之間的切點，取到 10ms。"""
        return int(round((phase_ms + (n + 0.5) * frame_ms) / 10.0)) * 10

    n0 = first_frame_at_or_after(t0)
    n1 = first_frame_at_or_after(t1)          # 第一個「已經唱完」的畫格
    span = max(t1 - t0, 1)
    steps: list[tuple[int, int, int]] = []
    for n in range(n0, n1):
        p = (phase_ms + n * frame_ms - t0) / span
        edge = round(left + (right - left) * p)
        a, b = cut(n - 1), cut(n)
        if steps and steps[-1][2] == edge:
            steps[-1] = (steps[-1][0], b, edge)   # 這一格沒移動：併進上一段
        else:
            steps.append((a, b, edge))
    return steps, cut(n1 - 1)


def _apply_word_singers(line: Line, text: str, theme: Theme) -> str:
    """單字級聲部覆蓋。整行同一聲部時不需要（樣式已處理）。"""
    overrides = {i: w.singer for i, w in enumerate(line.words)
                 if w.singer and w.singer != line.singer}
    if not overrides:
        return text
    # 逐字重建（單字級覆蓋較罕見，正確性優先於效率）
    out, idx = [], -1
    for seg in text.split("{"):
        if not seg:
            continue
        tag, _, body = seg.partition("}")
        if body:
            idx += 1
            sid = overrides.get(idx)
            if sid:
                cs = colors_for(theme, sid)
                inline = (inline_color(1, cs.sung) + inline_color(2, cs.unsung)
                          + inline_color(3, cs.outline))
                out.append(f"{{{tag}{inline}}}{body}")
                continue
        out.append(f"{{{tag}}}{body}")
    return "".join(out)


# 三行各自的「自動字級倍率」與欄位前綴。★順序就是由上到下的排列順序★
# 倍率沿用改版前的 [1.15, 0.85, 0.62]，所以整組不動時畫面與以前一樣。
_INFOCARD_ROWS = ((1.15, "title"), (0.85, "artist"), (0.62, "credits"))


def _infocard_anchor(theme: Theme) -> tuple[int, int, int]:
    """卡片的錨點 `(an, x, y)`。

    沒勾「自訂座標」時沿用 `infocard_pos` 的三選一 —— 舊的主題檔與舊的
    job.json 一個字都不用改，這是新增位置欄位時唯一安全的相容做法。
    """
    if theme.infocard_manual_pos:
        an = theme.infocard_align if 1 <= theme.infocard_align <= 9 else 5
        return an, theme.infocard_x, theme.infocard_y

    # ★對齊點與座標要一起換★ `\an` 決定 `\pos` 指的是卡片的哪個點：
    #   an8＝上緣中央、an5＝正中央、an2＝下緣中央。只改座標不改對齊，
    #   多行資訊卡會從錨點往兩側長，上下都可能溢出畫面。
    # ★邊距沿用 theme.margin_v★ 與歌詞用同一個值，視覺上才對得齊。
    margin = max(int(theme.margin_v), 0)
    an, y = {
        "top": (8, margin),
        "middle": (5, PLAY_RES_Y // 2),
        "bottom": (2, PLAY_RES_Y - margin),
    }.get(theme.infocard_pos, (2, PLAY_RES_Y - margin))
    # 左上／右上角（2026-10-12）：前奏短、資訊卡得跟歌詞同時出現時，放角落才不會擋到歌詞。
    #   邊距左右用 margin_h、上面用 margin_v（與歌詞同一組值）
    corner = max(int(theme.margin_h), 0)
    if theme.infocard_pos == "top_left":
        return 7, corner, margin
    if theme.infocard_pos == "top_right":
        return 9, PLAY_RES_X - corner, margin
    return an, PLAY_RES_X // 2, y


def _infocard_events(doc: LyricsDoc, theme: Theme, opt: BuildOptions) -> list[str]:
    """前奏資訊卡 —— **每一行一個 Dialogue 事件**（§8.4）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼要拆成逐行事件 ★★（2026-09-18 使用者要求）                  ║
    ║                                                                      ║
    ║ 使用者要能「針對歌名與歌手個別調整位置」，而 **`\\pos` 是逐事件生效   ║
    ║ 的** —— 一個 Dialogue 只能有一個座標。改版前整張卡是一個事件、用     ║
    ║ `\\N` 分行，在那個結構下無論如何都做不到每行各自定位。               ║
    ║                                                                      ║
    ║ ★拆開的代價：垂直排版變成我們的責任★ 原本由 libass 依字級自動排     ║
    ║ 行距，現在要自己算每一行的中心 y。`infocard_line_gap`（預設 1.25）    ║
    ║ 就是那個行高倍率，實測最接近原本 libass 排出來的樣子。               ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    intro = next((g for g in doc.gaps if g.type == "intro"), None)
    if intro is None:
        # ★前奏太短到連「前奏」都不算★（2026-10-12〈BIRDS OF A FEATHER〉3.8 秒）S5／S6 只把夠長的
        #   無人聲區間記成 gap。勾了「前奏太短也照樣顯示」時，就拿「開頭到第一句」當前奏 ——
        #   下面算出來的視窗不夠，會走 infocard_always 那條路
        first = next((ln.start_ms for ln in doc.lines if ln.words), None)
        if not theme.infocard_always or first is None:
            return []
        intro = Gap(start_ms=0, end_ms=first, duration_ms=first, type="intro")

    # ★傳入實際算出的倒數長度，不可用預設值推算★（§8.4）
    # ★要把 lead 算進去★（2026-09-18）倒數提前結束時，它在前奏裡佔掉的
    #   是「倒數本身 ＋ 那段緩衝」—— 少算的話資訊卡會延後到倒數頭上。
    # ★拍數要跟 build_ass 裡排倒數時用的是同一個來源★ 主題可以覆寫拍數，
    #   這裡若還讀 opt 的值，主題設 8 拍時資訊卡會照 4 拍去避讓 ——
    #   正是本檔上面 `base_size` 那個註解警告過的「兩處各算各的」。
    beats = theme.countdown_beats or opt.countdown_beats
    countdown_ms = (beats * opt.countdown_beat_ms + opt.countdown_lead_ms
                    if opt.countdown != "off" else 0)
    # ★踩拍點時倒數實際長度不一定剛好 beats × beat_ms★（2026-10-09）
    #   用跟 build_ass 排倒數時同一套規則算出前奏那一次的起點，資訊卡才避得剛好
    if opt.countdown != "off" and opt.countdown_beat_grid:
        plans = plan_countdowns([intro], beats=beats, beat_ms=opt.countdown_beat_ms,
                                min_gap_ms=opt.min_gap_ms, lead_ms=opt.countdown_lead_ms,
                                beat_grid=opt.countdown_beat_grid)
        if plans:
            countdown_ms = intro.end_ms - plans[0].start_ms

    # ★出現時間也開放調整★（2026-09-18）0 一律代表沿用 DEFAULT_INFOCARD。
    #   這三個原本只在 config 裡，而 config 沒有 infocard 區段 —— 等於
    #   使用者根本調不到。放到 Theme 上才能在樣式設定頁邊看邊改。
    cfg = dict(opt.infocard_cfg or {})
    if theme.infocard_lead_in_ms:
        cfg["lead_in_ms"] = theme.infocard_lead_in_ms
    if theme.infocard_max_ms:
        cfg["max_duration_ms"] = theme.infocard_max_ms
    if theme.infocard_fade_ms:
        cfg["fade_ms"] = theme.infocard_fade_ms

    window = compute_infocard_window(intro.duration_ms, countdown_ms, cfg)
    if window is None and theme.infocard_always:
        # 前奏太短也照樣顯示（2026-10-12）：從 lead_in 起顯示「最長顯示」那麼久，
        #   不再閃避倒數燈與歌詞 —— 使用者自己選的，通常會放到角落
        c = {**DEFAULT_INFOCARD, **cfg}
        window = (c["lead_in_ms"], c["lead_in_ms"] + c["max_duration_ms"])
    if window is None:
        return []

    # 詞曲那行可以整行關掉：查不到詞曲是常態，有些人寧可版面乾淨
    credits = (doc.song.lyricist, doc.song.composer) \
        if theme.infocard_show_credits else ("", "")
    lines = infocard_lines(doc.song.title, doc.song.artist, *credits,
                           credits_lines=theme.infocard_credits_lines or 1)
    if not lines:
        return []

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 這裡的 inline \fs 會蓋掉 Style 行的字級 ★★（2026-09-14 修正）     ║
    # ║                                                                      ║
    # ║ 資訊卡的三行各自帶一個 `\fs` 標籤（歌名最大、其次歌手），**inline    ║
    # ║ 標籤的優先權高於 Style 行**。所以稍早加了 `infocard_fontsize` 卻只   ║
    # ║ 改 `_style_row()` 的 fontsize，畫面上完全沒反應 —— 使用者把字級調成  ║
    # ║ 50，看到的仍是 110×0.9 算出來的大小。                               ║
    # ║                                                                      ║
    # ║ ★兩處要用同一個基準★ Style 行與這裡的 inline 各算各的，就會再出現   ║
    # ║ 同一種錯。統一成 `base_size`：沒設就用歌詞字級（維持原本行為），     ║
    # ║ 設了就整組跟著縮放，三行之間的比例不變。                             ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    base_size = theme.infocard_fontsize or theme.fontsize
    # ★退路要指向 DEFAULT_INFOCARD，不可以再寫一次數字★ 這裡原本寫死 600，
    #   等於同一個內建值有兩份 —— 改其中一份就會漂移。本專案第五次踩到。
    fade = cfg.get("fade_ms", DEFAULT_INFOCARD["fade_ms"])

    # ── 先把三行各自的樣式算出來（字級要先有，才排得了垂直位置）──────
    rows = []
    # ★詞曲可以拆成兩行★（2026-09-22）`_INFOCARD_ROWS` 固定三筆，
    #   拆開後會多一行；直接 zip 的話那一行會被安靜地丟掉。
    #   多出來的沿用最後一筆（credits）的比例與樣式 —— 兩行詞曲本來就是
    #   同一個邏輯單元，各給一組設定只會讓使用者要調兩次。
    rows_def = list(_INFOCARD_ROWS)
    while len(rows_def) < len(lines):
        rows_def.append(_INFOCARD_ROWS[-1])
    for (ratio, key), text in zip(rows_def, lines):
        rows.append({
            "text": text,
            # 空字串／0 一律往上一層退：行 → 資訊卡 → 主歌詞
            "fs": getattr(theme, f"infocard_{key}_fontsize") or int(base_size * ratio),
            "fn": (getattr(theme, f"infocard_{key}_font")
                   or theme.infocard_font or theme.font),
            "color": (getattr(theme, f"infocard_{key}_color")
                      or theme.infocard_color),
            "dx": getattr(theme, f"infocard_{key}_dx"),
            "dy": getattr(theme, f"infocard_{key}_dy"),
            # ★每行各自的字距／粗斜體／外框★（2026-09-22 使用者要求）
            #   一律「0／-1／空 ＝ 跟著上一層」，與字型字級顏色同一套規則。
            "spacing": getattr(theme, f"infocard_{key}_spacing"),
            "bold": getattr(theme, f"infocard_{key}_bold"),
            "italic": getattr(theme, f"infocard_{key}_italic"),
            "bord": getattr(theme, f"infocard_{key}_outline"),
            "ocolor": getattr(theme, f"infocard_{key}_outline_color"),
        })

    # ── 垂直堆疊 ──────────────────────────────────────────────────────
    # ★用「卡片錨點 ＋ 每行位移」而不是每行絕對座標★（2026-09-18 使用者選擇）
    #   資訊卡的行數是浮動的（查不到詞曲就只有兩行）。絕對座標一遇到行數
    #   變動就整組偏掉，得重設一次；錨點制則是自動把現有行數居中排好，
    #   `dx`／`dy` 只負責微調，0 就是照自動排。
    gap = theme.infocard_line_gap if theme.infocard_line_gap > 0 else 1.25
    heights = [r["fs"] * gap for r in rows]
    total = sum(heights)

    an, cx, cy = _infocard_anchor(theme)
    # `\an` 九宮格：7 8 9 是上排、4 5 6 中排、1 2 3 下排；同一排由左到右
    vband, hband = (an - 1) // 3, (an - 1) % 3      # 0=下/左  1=中/中  2=上/右
    top = cy if vband == 2 else (cy - total / 2 if vband == 1 else cy - total)
    # ★每行一律用「垂直置中」的對齊點★（4／5／6）水平分量沿用卡片的，
    #   垂直則固定置中 —— 這樣算出來的 y 就是該行的中心，堆疊公式只有一條。
    line_an = 4 + hband

    out: list[str] = []
    y = top
    for r, h in zip(rows, heights):
        # ★這一行自己的字距優先，沒設才用三行共用的★
        spacing = r["spacing"] or theme.infocard_letter_spacing
        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★ libass 會在「最後一個字後面」也加一格字距 ★★              ║
        # ║                                   （2026-09-22 實測後修正）   ║
        # ║                                                              ║
        # ║ 使用者回報：調字距時「只有左邊那個字往左跑，右邊那個沒動」。 ║
        # ║ 實測（1920 寬、置中於 960、兩個字）：                        ║
        # ║   字距  0 → 左字中心 915.5、右字中心 1003.5、行中心 956.5    ║
        # ║   字距 54 → 左字中心 861.5、右字中心 1003.5、行中心 929.5    ║
        # ║ 右字**一格都沒動**，整行視覺中心左移 27（＝54/2）。          ║
        # ║                                                              ║
        # ║ 原因是 libass 算行寬時把最後一個字的字距也算進去，置中時      ║
        # ║ 那半格就變成往左的偏移。★這不是使用者要的★ —— 他預期的是     ║
        # ║ 「兩個字往兩邊對稱拉開」。                                    ║
        # ║                                                              ║
        # ║ 補償：置中補 +s/2、靠右補 +s、靠左不必補（起點本來就固定）。 ║
        # ╚══════════════════════════════════════════════════════════════╝
        shift = 0.0
        if spacing:
            shift = spacing / 2 if hband == 1 else (spacing if hband == 2 else 0)
        px = cx + r["dx"] + shift
        pos = f"\\pos({px:g},{int(y + h / 2) - r['dy']})"
        # ★字型／字級／顏色都下 inline★ 一個 InfoCard Style 行服務三行，
        #   差異全部靠 inline 覆寫 —— inline 的優先權高於 Style 行。
        style = f"\\fn{r['fn']}\\fs{r['fs']}{inline_color(1, r['color'])}"
        if spacing:
            style += f"\\fsp{spacing}"
        # ★粗體／斜體是三態★ -1＝跟著 Style 行（也就是主題的 bold／italic），
        #   這時**不下標籤**；0 與 1 才明確覆寫。下成 \\b0 與不下標籤是兩件
        #   不同的事 —— 主題本身是粗體時，前者會把它取消掉。
        if r["bold"] >= 0:
            style += f"\\b{1 if r['bold'] else 0}"
        if r["italic"] >= 0:
            style += f"\\i{1 if r['italic'] else 0}"
        bord = r["bord"] if r["bord"] >= 0 else theme.infocard_outline
        if bord >= 0:
            style += f"\\bord{bord:g}"
        # 外框色：這一行自己的 → 三行共用的（2026-10-05）→ 都空就不下標籤，
        #   沿用 Style 行（也就是歌詞的描邊色）。與上面外框粗細同一條退法。
        ocolor = r["ocolor"] or theme.infocard_outline_color
        if ocolor:
            style += inline_color(3, ocolor)
        out.append(_dialogue(1, window[0], window[1], "InfoCard",
                             f"{{{pos}\\an{line_an}\\fad({fade},{fade}){style}}}{r['text']}"))
        y += h
    return out
