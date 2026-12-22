"""字幕主題（規格書 §8.1、§8.5）。

★ASS 的顏色欄位語意與直覺相反★
  PrimaryColour   = **已唱過**的字色（掃過後）
  SecondaryColour = **未唱到**的字色（掃過前）
實作時最常搞反這一點。本模組的欄位名刻意用 `sung` / `unsung` 而非
primary / secondary，讓意圖無法被誤讀。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from pathlib import Path


@dataclass
class ColorSet:
    """一組字幕配色。

    ★描邊與陰影可以「掃過前後不同」★（2026-09-09 使用者要求）
      ASS 的 Style 行只放得下**一組** OutlineColour／BackColour，
      `\\kf` 掃字也只在 Primary／Secondary（字芯）之間漸變 —— 描邊與陰影
      在標準 `\\kf` 之下是不會變的。要讓它們跟著掃，得對每個字下
      `\\t()` 動畫（見 `karaoke.render_tokens`）。

      `outline_sung`／`shadow_sung` 為 None 代表「掃過後不變」，
      這也是既有主題與既有 job.json 的行為，向下相容。
    """
    unsung: str = "#FFFFFF"     # 掃過前的字芯
    sung: str = "#FFD700"       # 掃過後的字芯
    outline: str = "#202020"    # 掃過前的描邊
    shadow: str = "#000000"     # 掃過前的陰影
    outline_sung: str | None = None   # 掃過後的描邊（None = 同 outline）
    shadow_sung: str | None = None    # 掃過後的陰影（None = 同 shadow）
    # ★每個聲部可以有自己的描邊粗細★（2026-09-18 使用者要求）
    #   `None`／`0` ＝ 沿用主題的 `outline`。粗細與顏色本來就該擺在一起調：
    #   男聲換成深色描邊時往往也要加粗才壓得住底圖，只給顏色會調不出來。
    #   ★ASS 的 Outline 是逐 Style 行的★ 而每個聲部本來就有自己的 Style 行
    #  （`KTV_M_A` …），所以這件事不必動結構就做得到。
    outline_width: float | None = None


@dataclass
class Theme:
    id: str
    display_name: str
    font: str = "Noto Sans CJK TC"
    # ★字級以 PlayResY=1080 為基準★ 預設 110（2026-09-09 使用者指定）——
    #   原本的 72 在電視／投影上偏小，KTV 情境是「隔一段距離看」，
    #   字要夠大才讀得動。
    fontsize: int = 110
    # 字距：每個字之後多加的像素（ASS Style 的 Spacing 欄位）。
    # ★負值＝收緊★ 可以把太鬆的字型拉近；正值＝拉開。
    # ★兩條渲染路徑都要吃到★ Style 的 Spacing 由 libass 處理，而 clip 掃描
    #   路徑是 `karaoke.sweep_spans()` 自己算座標的 —— 少了它，掃光會與
    #   實際文字錯開，字距愈大錯愈多。
    letter_spacing: int = 0
    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ 下一句提前出現的時機：當前行唱到這個比例時，下一行淡入。          ║
    # ║                                                                  ║
    # ║ ★只在雙行顯示、且與上一句間隔很短時才用得到★ 間隔夠長的話下一句  ║
    # ║   本來就會照自己的 `start − LEAD_IN_MS` 進場，用不著提前。        ║
    # ║ ★被切開的長行也照常使用★（2026-10-02 起）長行拆成兩排各自輪流，  ║
    # ║   後半排在前半排唱到這個比例時出現（見 builder 的 `_display_rows`）。║
    # ║                                                                  ║
    # ║ ★預設 0.30★（2026-09-25 使用者指定，原為 0.60）讓唱的人早一點    ║
    # ║   看到下一句。改預設會動到所有「沒存過這個值」的主題與歌曲 ——     ║
    # ║   樣式設定頁存檔時會把面板上的每個欄位都寫進 `theme_overrides`，  ║
    # ║   所以**存過樣式的歌維持當時的值**（多半是舊的 0.60），不受影響。 ║
    # ║ ★提早進場不會壓到同一位置前一句的淡出★ builder 會等那個位置空出 ║
    # ║   來（見 builder 的 `slot_free`）—— 比例愈小，這一道愈常用得到。  ║
    # ╚══════════════════════════════════════════════════════════════════╝
    next_line_at: float = 0.30
    bold: bool = True
    italic: bool = False
    outline: float = 3.0
    shadow: float = 1.5
    blur: float = 0.0
    margin_v: int = 50          # 下行距畫面底部（2026-09-09 使用者指定 50）
    # ★行距要跟著字級走★ 字級 110 配原本的 84 會讓雙行**上下疊在一起**。
    #   取約 1.15 倍字級，是中文字幕不擠又不鬆的常見比例。
    line_gap: int = 126
    # 左右邊界：字幕文字距離畫面左右兩側的留白，太小會頂到邊緣，
    # 也是「一行最多排幾個字」的依據（見 app/core/ass/wrap.py 的斷行）
    margin_h: int = 80
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 兩行各自的微調位移（2026-09-19 使用者要求）★★                     ║
    # ║                                                                      ║
    # ║ `margin_v`／`margin_h`／`line_gap` 三個值是**兩行共用**的，改任何一個 ║
    # ║ 兩行都會一起動。使用者要的是「這一行再往左一點就好」——              ║
    # ║ 那是共用參數做不到的事。                                             ║
    # ║                                                                      ║
    # ║ ★A／B 是「上下兩個位置」，不是「第一句／第二句」★ 歌詞會輪流用這兩   ║
    # ║ 個槽位（見 builder._row_layout 的 slot），所以調的是位置不是某一句。 ║
    # ║                                                                      ║
    # ║ 面板上「直接拖」改的是共用的三個值（兩行連動），「Alt＋拖」才寫進     ║
    # ║ 這四個 —— ★同一個意圖只留一個入口★，兩種操作各自對應明確的語意。    ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    line_a_dx: int = 0          # 上行：往右為正
    line_a_dy: int = 0          # 上行：★往上為正★（與 dx 的往右為正同一套）
    line_b_dx: int = 0          # 下行：往右為正
    line_b_dy: int = 0          # 下行：★往上為正★
    # ── 雙行的水平排法（§8.2.2）──────────────────────────────────────
    # `center`    兩行都置中（大多數主題）
    # `alternate` **上行靠左、下行靠右** —— 傳統 KTV 的排法（2026-09-17
    #             使用者指定）。兩行錯開之後，即使上下都滿版也一眼分得出
    #             哪一行是哪一句，而且視線會跟著歌詞往右下走。
    line_align: str = "center"
    colors: ColorSet = field(default_factory=ColorSet)
    # 聲部配色（§8.5）。未指定聲部時用 colors
    singers: dict[str, ColorSet] = field(default_factory=dict)
    infocard_color: str = "#FFFFFF"
    # ── 前奏資訊卡的位置與文字樣式（§8.4）────────────────────────────
    # ★整組放在 Theme 而不是 JobSpec★（2026-09-14 調整）
    #   2026-09-14 稍早把 `infocard_pos` 做成 JobSpec 的欄位，但使用者接著
    #   要求「給資訊卡一個獨立區塊，位置與字型字級顏色一起調」—— 那個區塊
    #   在樣式設定頁，而那一頁的東西是**隨主題走**的。位置留在 JobSpec 的話，
    #   同一個區塊裡又會出現「有些隨主題、有些不隨」的混淆，正是使用者
    #   前一輪才抱怨過的。所以整組收進 Theme。
    # ★空字串／0 代表「沿用主歌詞的設定」★ 不用 None：這些要寫進 YAML，
    #   空值比 null 好讀，舊主題檔缺欄位時 dataclass 的預設值也會自動補上。
    infocard_pos: str = "bottom"    # top | middle | bottom | top_left | top_right（後兩個 2026-10-12）
    infocard_font: str = ""         # 空＝沿用 font
    infocard_fontsize: int = 0      # 0＝沿用 fontsize 的 0.9 倍
    # 資訊卡的字距（`\fsp`）。★與歌詞的 letter_spacing 各自獨立★ ——
    # 資訊卡多半只顯示幾秒、字級也不同，共用一個值反而難調。
    infocard_letter_spacing: int = 0

    # ── 資訊卡：卡片層級的位置與時間（§8.4，2026-09-18 使用者要求）────
    # ★`infocard_pos` 的三選一留著，當作「快捷」★ 不勾自訂座標就照它走，
    #   舊的主題檔與舊的 job.json 一個字都不用改。勾了才看下面三個欄位。
    #   ★不用「0 ＝ 自動」那招★ y=0 是合法座標（畫面最上緣），拿它當哨兵
    #   會讓「真的想貼齊上緣」變成調不到的死角。位置這組改用明確的開關。
    infocard_manual_pos: bool = False
    infocard_align: int = 5         # `\an` 九宮格，決定卡片的哪一點對到 X/Y
    infocard_x: int = 960
    infocard_y: int = 540
    # 行高倍率。★拆成逐行事件之後，垂直堆疊得自己算★ 原本整張卡是一個
    #   Dialogue、用 `\N` 分行，由 libass 自己排版；現在每行各有 `\pos`，
    #   行距就成了我們的責任。1.25 是實測最接近原本 libass 排出來的值。
    infocard_line_gap: float = 1.25
    # ── 資訊卡：出現時間（0 一律代表沿用 overlays.DEFAULT_INFOCARD）──
    infocard_lead_in_ms: int = 0    # 0＝800，前奏開始後多久才出現
    infocard_max_ms: int = 0        # 0＝6000，最長顯示幾毫秒
    infocard_fade_ms: int = 0       # 0＝1500，淡入與淡出各自的長度
    # ★前奏太短也照樣顯示★（2026-10-12 使用者要求：〈BIRDS OF A FEATHER〉前奏 3.8 秒，扣掉
    #   倒數燈不到 2.5 秒，資訊卡就不出現）。勾了之後前奏不夠時改成「開頭 lead_in 起顯示
    #   max_ms」，會跟歌詞、倒數燈同時出現 —— 所以建議搭配左上／右上角。前奏夠長時照舊。
    infocard_always: bool = False
    # 詞曲那一行要不要顯示。查不到詞曲是常態（華語老歌收錄率不高），
    # 有些使用者寧可只留歌名與歌手，版面乾淨。
    infocard_show_credits: bool = True
    # 詞曲要排成一行（詞：X　曲：Y）還是兩行（2026-09-22 使用者要求）。
    # ★兩行時第二行沿用 credits 的樣式與位移★ 它們是同一個邏輯單元，
    #   各給一組設定只會讓使用者要調兩次。
    infocard_credits_lines: int = 1
    # 描邊粗細。★-1＝沿用主歌詞的 outline★ 0 是合法值（＝完全不描邊），
    #   所以哨兵只能用負數。深色底圖上歌手那行常常糊掉，需要單獨加粗。
    infocard_outline: float = -1.0
    # 外框顏色（`\3c`）。★空字串＝沿用主歌詞的描邊色★（2026-10-05 使用者要求
    #   「三行共用也要能調外框粗細與顏色」）。原本只有每行各自能指定外框色，
    #   要三行一起換色就得勾三次、填三次。與 `infocard_outline` 同一層：
    #   每行自己的值優先，沒設才用這裡，這裡也沒設才用歌詞的描邊色。
    infocard_outline_color: str = ""

    # ── 資訊卡：歌名／歌手／詞曲三行各自的樣式（§8.4）────────────────
    # ★為什麼是扁平欄位而不是巢狀 dict★ `get_theme()` 用 `dataclasses.replace`
    #   合併覆寫，那是**淺層**的 —— 巢狀結構要像 `colors`／`singers` 那樣
    #   各寫一段特例合併程式碼，而且「使用者預設」的白名單也得跟著長出
    #   巢狀版本。扁平欄位讓三處（覆寫、預設、API 驗證）都維持同一套寫法。
    # ★空字串／0 ＝ 沿用上一層★ 字型往 `infocard_font` → `font` 退，
    #   字級往「`infocard_fontsize` × 固定比例」退，顏色往 `infocard_color` 退。
    #   所以整組不動時，畫面與改版前一模一樣。
    # `dx`／`dy` 是**相對自動排版位置的位移**，0 ＝ 照自動排。用位移而不是
    #   絕對座標的理由：資訊卡的行數是浮動的（查不到詞曲就只有兩行），
    #   絕對座標一遇到行數變動就整組偏掉，位移則永遠是對的。
    infocard_title_font: str = ""
    infocard_title_fontsize: int = 0     # 0＝基準字級 × 1.15
    infocard_title_color: str = ""
    infocard_title_dx: int = 0
    infocard_title_dy: int = 0      # ★往上為正★（三個資訊卡欄位同）
    # ★以下五項 2026-09-22 新增★ 空／0／-1 一律代表「跟著上一層」
    infocard_title_spacing: int = 0        # 0＝跟著 infocard_letter_spacing
    infocard_title_bold: int = -1          # -1 跟著主題／0 不粗／1 粗
    infocard_title_italic: int = -1        # -1 跟著主題／0 不斜／1 斜
    infocard_title_outline: float = -1.0   # -1＝跟著 infocard_outline
    infocard_title_outline_color: str = "" # 空＝跟著 infocard_outline_color

    infocard_artist_font: str = ""
    infocard_artist_fontsize: int = 0    # 0＝基準字級 × 0.85
    infocard_artist_color: str = ""
    infocard_artist_dx: int = 0
    infocard_artist_dy: int = 0
    # ★以下五項 2026-09-22 新增★ 空／0／-1 一律代表「跟著上一層」
    infocard_artist_spacing: int = 0        # 0＝跟著 infocard_letter_spacing
    infocard_artist_bold: int = -1          # -1 跟著主題／0 不粗／1 粗
    infocard_artist_italic: int = -1        # -1 跟著主題／0 不斜／1 斜
    infocard_artist_outline: float = -1.0   # -1＝跟著 infocard_outline
    infocard_artist_outline_color: str = "" # 空＝跟著 infocard_outline_color

    infocard_credits_font: str = ""
    infocard_credits_fontsize: int = 0   # 0＝基準字級 × 0.62
    infocard_credits_color: str = ""
    infocard_credits_dx: int = 0
    infocard_credits_dy: int = 0
    # ★以下五項 2026-09-22 新增★ 空／0／-1 一律代表「跟著上一層」
    infocard_credits_spacing: int = 0        # 0＝跟著 infocard_letter_spacing
    infocard_credits_bold: int = -1          # -1 跟著主題／0 不粗／1 粗
    infocard_credits_italic: int = -1        # -1 跟著主題／0 不斜／1 斜
    infocard_credits_outline: float = -1.0   # -1＝跟著 infocard_outline
    infocard_credits_outline_color: str = "" # 空＝跟著 infocard_outline_color

    # ★空字串＝沿用歌詞的「已唱色」（`colors.sung`）★（2026-09-18 使用者要求
    #   「倒數符號的顏色預設值請改成與字幕一樣」）。
    #   舊的預設是寫死的 `#FFD700`，於是 minimal／neon 這類主題的提示燈與自己
    #   的歌詞完全不同色 —— 而使用者要的是「跟著字幕」，那不是某一個特定的
    #   hex，是一個**關係**。寫死 hex 的話，換主題就又不對了。
    countdown_color: str = ""
    # ── 進歌倒數提示燈的外觀（§8.3）──────────────────────────────────
    # ★理由與資訊卡同一條★ 這一區也在樣式設定頁，而那一頁的東西隨主題走。
    #   原本位置與字級是**寫死**的（`\pos(960,840)`、`fontsize × 0.8`），
    #   使用者要求能調（2026-09-18）。
    # ★0／空字串＝沿用原本的算法★ 這樣舊主題檔不必改也不會變樣。
    countdown_fontsize: int = 0     # 0＝沿用 fontsize 的 0.8 倍

    # ── 提示燈貼著「它要領進來的那一行」（§8.3）──────────────────────
    # ★預設 line，這是傳統 KTV 的做法★（2026-09-18 使用者拿實際畫面指定）
    #   參考畫面裡：**歌詞先整行出現**（還沒唱、白字），提示燈就在那一行
    #   **前幾個字的正上方**，一顆一顆熄掉。燈與歌詞是同一個視覺單元。
    #
    #   `fixed` 是改版前的行為：燈固定在畫面某個座標（`countdown_x/y`），
    #   歌詞等燈數完才出現。想回到那樣就把這個改成 fixed。
    #
    # ★為什麼不是拿 countdown_x/y 當位移就好★ 同一個欄位兩種意義（絕對
    #   座標／相對位移）是最難查的那種設定 —— 切換模式時數字沒變、畫面
    #   卻跳到別的地方。所以位移另開 `countdown_dx/dy`。
    countdown_anchor: str = "line"  # line | fixed
    # 歌詞要不要跟著燈一起提前出現。只有 anchor=line 時才有意義 ——
    # 燈貼在歌詞上方，歌詞卻還沒出現的話，燈會浮在半空中。
    countdown_with_line: bool = True
    countdown_dx: int = 0           # anchor=line 時，相對那一行起點的位移
    countdown_dy: int = 0           # ★往上為正★＝往上挪（離歌詞遠一點）
    countdown_align: int = 5        # `\an` 的九宮格 1–9（5＝以中心點定位）
    countdown_x: int = 960          # anchor=fixed 時的畫面座標，PlayRes 1920×1080
    countdown_y: int = 840
    # 0＝沿用 config 的 `countdown.beats`（預設 4）。調大給使用者更多反應時間，
    # 與 JobSpec.countdown_lead_ms 是兩件事：那個是「數完再等多久」。
    countdown_beats: int = 0
    # 空＝`●○`。兩個字元：第一個是「還沒熄的」、第二個是「已熄的」。
    # 只有 dots 模式用得到；number 模式顯示的是數字。
    countdown_symbols: str = ""


# ★預設主題只准有一個來源★（2026-09-17）
#   改預設的時候才發現這個字串散在八個地方：CLI 的 `--theme` default、
#   `JobSpec.theme`、`BuildOptions.theme`、`get_theme()` 的退路、
#   「另存為自訂主題」的 base_theme、前端兩支 JS…… 各改各的遲早漏一個，
#   而漏掉的那個要等使用者做完一首歌才會發現樣式不對。
#   前端也不再寫死，改由 `/api/themes` 的 `default` 帶下去。
DEFAULT_THEME = "classic_ktv"


def _singer_defaults() -> dict[str, ColorSet]:
    """§8.5 的預設聲部配色。"""
    return {
        "M": ColorSet(unsung="#FFFFFF", sung="#4FC3F7", outline="#0D2A3D"),
        "F": ColorSet(unsung="#FFFFFF", sung="#FF80AB", outline="#3D0D22"),
        "MF": ColorSet(unsung="#FFFFFF", sung="#FFD54F", outline="#3D2E0D"),
    }


THEMES: dict[str, Theme] = {
    # ★這是使用者拿實際 KTV 畫面指定的那一款★（2026-09-17）
    #
    # 未唱是白字黑粗邊，掃過之後字芯轉藍紫、**描邊跟著轉白**。關鍵在
    # `outline_sung` —— 它會讓 builder 改走 clip 掃描（`_sweep_events`），
    # 字芯與描邊沿同一條垂直線切開，所以**正在唱的那個字**會是左半
    # 「藍字白框」、右半「白字黑框」。用 `\ko` 做不到這件事（整字跳變），
    # 那是 2026-09-17 被使用者比對參考畫面後推翻的舊結論。
    #
    # 三個關鍵參數，少一個就不像：
    #   · 特粗黑體 —— 參考畫面的字重明顯比 Bold 更重
    #   · outline 5.0 —— 傳統 KTV 字的辨識度就靠這圈厚邊
    #   · outline_sung 白 —— 沒有它就只是「白字換色」，不是 KTV 字
    "classic_ktv": Theme(
        id="classic_ktv", display_name="經典 KTV",
        # ★jf open 粉圓★（2026-09-17 使用者指定）圓體的筆畫本來就厚，
        #   配這圈白框比特粗黑體更接近參考畫面。它的全形字寬剛好＝字級
        #   （unitsPerEm 1024 ÷ (871+153) = 1.00），與思源的 0.69 差很多 ——
        #   clip 掃描的座標會自動跟著字型走，見 `app/core/ass/metrics.py`。
        font="jf-openhuninn-2.1", fontsize=110, bold=True,
        outline=5.0, shadow=1.5,
        line_align="alternate",          # 上行靠左、下行靠右
        colors=ColorSet(unsung="#FFFFFF", sung="#3A2FC8",
                        outline="#000000", shadow="#000000",
                        outline_sung="#FFFFFF"),
        # ★對唱只換字芯色，白框黑邊一律不動★（2026-09-17 使用者逐一指定）
        #   男＝藍紫、女＝紅、合唱＝綠，三個都是使用者拿實際 KTV 畫面比對過的。
        #   `_singer_defaults()` 那組（男藍女粉、描邊各自帶色）跟這個主題
        #   完全不搭 —— 它的識別度來自「白框 ＋ 黑外邊」，換掉框就不是它了。
        singers={
            "M": ColorSet(unsung="#FFFFFF", sung="#3A2FC8", outline="#000000",
                          shadow="#000000", outline_sung="#FFFFFF"),
            "F": ColorSet(unsung="#FFFFFF", sung="#E01F2D", outline="#000000",
                          shadow="#000000", outline_sung="#FFFFFF"),
            "MF": ColorSet(unsung="#FFFFFF", sung="#1FC42D", outline="#000000",
                           shadow="#000000", outline_sung="#FFFFFF"),
        },
    ),
    # ★id 維持 `classic`，只改顯示名★ 舊的 job.json 與使用者存過的自訂
    #   主題都寫著這個 id，改掉等於讓既有工作區指向不存在的主題。
    "classic": Theme(
        id="classic", display_name="經典金黃",
        font="Noto Sans CJK TC", fontsize=110, bold=True, outline=3.5, shadow=1.5,
        colors=ColorSet(unsung="#FFFFFF", sung="#FFD700", outline="#202020"),
        singers=_singer_defaults(),
    ),
    # ★傳統卡拉OK：白字藍邊★（2026-09-05 使用者要求）
    #
    # 這是華語卡拉OK 最經典的那一款 —— 錢櫃、好樂迪、以及各種「獨家伴唱」
    # 影片用的都是它：**白色字芯 ＋ 厚重的深藍描邊**，掃過之後整個字轉成
    # 亮藍色。辨識度極高，而且因為描邊夠厚，壓在任何畫面上都看得清楚。
    #
    # 三個關鍵參數，少一個就不像：
    #   · outline 5.0 —— 比其他主題都厚。傳統 KTV 字的辨識度就靠這圈邊
    #   · 描邊用**深藍**而不是黑色 —— 這是它跟「白字黑邊」最大的差別
    #   · shadow 2.0 配純黑 —— 讓字浮起來，在亮畫面上也不會糊掉
    "karaoke_blue": Theme(
        id="karaoke_blue", display_name="傳統卡拉OK（白字藍邊）",
        font="Noto Sans CJK TC", fontsize=110, bold=True, outline=5.0, shadow=2.0,
        colors=ColorSet(unsung="#FFFFFF", sung="#2E86FF",
                        outline="#00337A", shadow="#000000"),
        singers=_singer_defaults(),
    ),
    "minimal": Theme(
        id="minimal", display_name="現代簡約",
        font="Noto Sans CJK TC", fontsize=110, bold=False, outline=0.0, shadow=2.0,
        colors=ColorSet(unsung="#B0B0B0", sung="#FFFFFF", outline="#000000"),
        singers=_singer_defaults(),
    ),
    # ★內建主題「潔白風」（id `white`）已移除★（2026-09-18 使用者要求）
    #   它是唯一用思源宋體（Noto Serif CJK TC）的內建主題，但**字型本身留著**
    #   —— 樣式設定頁的字型下拉仍選得到，只是不再有內建主題預設使用它。
    #   ★既有 job.json 若還寫著 `white`，get_theme() 會安靜退回 DEFAULT_THEME★
    #   （見該函式的 `or THEMES[DEFAULT_THEME]`）—— 不會出錯，但樣式會換掉。
    "neon": Theme(
        id="neon", display_name="霓虹風",
        font="Noto Sans CJK TC", fontsize=110, bold=True, outline=4.0, shadow=0.0,
        blur=3.0,   # 外光暈
        colors=ColorSet(unsung="#E0F7FF", sung="#00E5FF", outline="#0A2A3A"),
        singers=_singer_defaults(),
    ),
}


# ── 使用者自訂主題（§7.3 區塊 A「另存為自訂主題」）─────────────────────
#
# ★存成 YAML 放在 `主題/自訂主題.yaml`★
#   不寫進 `config.yaml`：那是「工具怎麼跑」的設定，主題是「作品長什麼樣」
#   的素材，跟 `主題/預設底圖.jpg` 同一類，放在一起才找得到。
#   格式與 `Theme` 的欄位一對一，方便使用者直接手改或在兩台電腦間複製。
CUSTOM_FILE = "自訂主題.yaml"

_custom_cache: tuple[float, dict[str, Theme]] | None = None


def _custom_path() -> Path:
    from app.core import config  # noqa: PLC0415 — 避免模組載入期的循環相依
    return Path(config.path_of("themes_dir")) / CUSTOM_FILE


def _theme_from_dict(d: dict) -> Theme:
    """把 YAML／JSON 的一筆資料還原成 `Theme`。

    ★巢狀的 ColorSet 要自己轉★ 直接把 dict 塞進 `colors`／`singers`，
    `colors_for()` 拿到的就會是普通 dict 而不是 ColorSet —— 之後在渲染
    時才會炸，或更糟：安靜地畫出錯的顏色（與 `get_theme` 同一個坑）。
    """
    d = dict(d)
    colors = ColorSet(**(d.pop("colors", None) or {}))
    singers = {sid: ColorSet(**(cs or {})) for sid, cs in (d.pop("singers", None) or {}).items()}
    fields = {f for f in Theme.__dataclass_fields__ if f not in ("colors", "singers")}
    return Theme(colors=colors, singers=singers,
                 **{k: v for k, v in d.items() if k in fields})


def load_custom_themes() -> dict[str, Theme]:
    """讀取自訂主題。依檔案 mtime 快取，避免每次產生 ASS 都重讀。"""
    global _custom_cache
    p = _custom_path()
    if not p.exists():
        _custom_cache = None
        return {}
    mtime = p.stat().st_mtime
    if _custom_cache and _custom_cache[0] == mtime:
        return _custom_cache[1]

    import yaml  # noqa: PLC0415

    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        out: dict[str, Theme] = {}
        for item in data.get("themes", []) or []:
            if not item.get("id"):
                continue
            out[item["id"]] = _theme_from_dict(item)
    except Exception:  # noqa: BLE001 — 壞掉的自訂檔不該讓整個產生流程掛掉
        return {}
    _custom_cache = (mtime, out)
    return out


def all_themes() -> dict[str, Theme]:
    """內建 ＋ 自訂。自訂的排在後面，同 id 時以自訂為準。"""
    return {**THEMES, **load_custom_themes()}


# 自訂主題檔的檔頭說明。
# ★存檔與刪除都要寫★ 少了它，使用者就失去「這個檔可以直接手改、複製就能搬到
#   另一台電腦」這條線索 —— 而那是這個檔案唯一的自我說明。
_CUSTOM_HEADER = ("# 使用者自訂字幕主題（樣式設定頁的「另存為自訂主題」寫進來的）\n"
                  "# 欄位與 app/core/ass/themes.py 的 Theme 一一對應，可以直接手改。\n"
                  "# 想搬到另一台電腦，複製這個檔案即可。\n\n")


def _write_custom(p: Path, existing: dict[str, Theme]) -> None:
    """把整份自訂主題寫回檔案。

    ★一定要原子寫入★ 直接覆寫的話，中途失敗（斷電、磁碟滿、防毒軟體插手）
      會留下半個 YAML，使用者**所有**的自訂主題一起陪葬 —— 這個檔沒有備份。
    ★存檔與刪除共用同一條路徑★ 2026-09-13 修正前，刪除走的是另一套寫法，
      既沒有檔頭也不是原子寫入；只要刪過一次主題，檔頭說明就永久消失。
    """
    import yaml  # noqa: PLC0415

    payload = {"themes": [asdict(t) for t in existing.values()]}
    tmp = p.with_suffix(".yaml.tmp")
    tmp.write_text(
        _CUSTOM_HEADER + yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    tmp.replace(p)
    global _custom_cache
    _custom_cache = None


def save_custom_theme(theme: Theme) -> None:
    """新增或覆寫一個自訂主題。"""
    p = _custom_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    existing = load_custom_themes()
    existing[theme.id] = theme
    _write_custom(p, existing)


def rename_custom_theme(theme_id: str, display_name: str) -> bool:
    """只改自訂主題的顯示名稱，樣式一個欄位都不動。回傳是否真的找到這個主題。

    ★id 不變★（2026-10-12 使用者要求「讓使用者能修改主題名稱」）id 寫在每首歌的
      `job.json`（`spec.theme`），換了 id 那些歌就找不到主題、被退回預設；名稱只是
      顯示用，改了不影響任何一首歌。
    ★不走「💾 更新目前主題」★ 那條路會連同樣式設定頁目前的覆寫一起寫回主題 ——
      使用者只想改個名字，卻順手把正在試的樣式存進去了。
    """
    from dataclasses import replace  # noqa: PLC0415

    existing = load_custom_themes()
    if theme_id not in existing:
        return False
    existing[theme_id] = replace(existing[theme_id], display_name=display_name)
    _write_custom(_custom_path(), existing)
    return True


def delete_custom_theme(theme_id: str) -> bool:
    """刪除一個自訂主題。回傳是否真的有刪到。"""
    existing = load_custom_themes()
    if theme_id not in existing:
        return False
    del existing[theme_id]
    _write_custom(_custom_path(), existing)
    return True


# ── 倒數提示燈的「使用者預設」（§7.3，2026-09-18 使用者要求）────────────
#
# ★為什麼要獨立於主題★
#   倒數的外觀本來就掛在 Theme 上（跟資訊卡同一條理由：那一區在樣式設定頁）。
#   但使用者要的是「**之後的其他專案可以直接套用**」—— 那是跨主題的偏好，
#   而主題是隨時可切換的。所以在「主題的值」之上再疊一層使用者預設：
#
#       主題自己的值  →  使用者預設（這裡）  →  這首歌的 theme_overrides
#
#   三層都可以只覆寫其中幾個欄位，沒設的就往下一層拿。
#   「回復成主題預設」＝刪掉這個檔，中間那層就消失了。
COUNTDOWN_PRESET_FILE = "倒數預設.yaml"
INFOCARD_PRESET_FILE = "資訊卡預設.yaml"

# ★白名單★ 只有列出來的欄位屬於該組預設。不用「凡是 countdown_ 開頭」
#   去猜 —— 日後 Theme 加了同前綴但不該進預設的欄位就會被誤收。
COUNTDOWN_PRESET_FIELDS = (
    "countdown_color", "countdown_fontsize", "countdown_align",
    "countdown_x", "countdown_y", "countdown_beats", "countdown_symbols",
    "countdown_anchor", "countdown_with_line", "countdown_dx", "countdown_dy",
)

# 資訊卡：卡片層級 17 個 ＋ 三行各 10 個 ＝ 47 個
# ★`infocard_letter_spacing` 原本漏在這張表外面★（2026-10-05 修正）
#   前端「儲存為預設值」送的是整組面板值（含字距），而 PUT 端點會拒絕
#   不在白名單裡的欄位 —— 於是那顆按鈕自 2026-09-22 加了字距之後
#   **每按一次都回 400、一次都存不進去**。
INFOCARD_PRESET_FIELDS = (
    "infocard_pos", "infocard_font", "infocard_fontsize", "infocard_color",
    "infocard_manual_pos", "infocard_align", "infocard_x", "infocard_y",
    "infocard_line_gap", "infocard_lead_in_ms", "infocard_max_ms",
    "infocard_fade_ms", "infocard_show_credits", "infocard_outline",
    "infocard_outline_color", "infocard_letter_spacing",
    "infocard_credits_lines", "infocard_always",
    "infocard_title_font", "infocard_title_fontsize", "infocard_title_color",
    "infocard_title_dx", "infocard_title_dy",
    "infocard_title_spacing", "infocard_title_bold", "infocard_title_italic",
    "infocard_title_outline", "infocard_title_outline_color",
    "infocard_artist_font", "infocard_artist_fontsize", "infocard_artist_color",
    "infocard_artist_dx", "infocard_artist_dy",
    "infocard_artist_spacing", "infocard_artist_bold", "infocard_artist_italic",
    "infocard_artist_outline", "infocard_artist_outline_color",
    "infocard_credits_font", "infocard_credits_fontsize", "infocard_credits_color",
    "infocard_credits_dx", "infocard_credits_dy",
    "infocard_credits_spacing", "infocard_credits_bold", "infocard_credits_italic",
    "infocard_credits_outline", "infocard_credits_outline_color",
)


def _preset_dir() -> Path:
    """預設檔放哪。★抽成一支函式是為了讓測試能整組換到暫存目錄★
    兩組預設都經過這裡，測試只要換這一個地方就不會動到使用者的真檔。"""
    from app.core import config  # noqa: PLC0415 — 避免模組載入期的循環相依
    return Path(config.path_of("themes_dir"))


class _PresetFile:
    """一組「使用者預設」的讀／寫／刪。

    ★做成通用的，不要兩組各抄一份★ 倒數與資訊卡的邏輯一模一樣
      （白名單過濾、mtime 快取、原子寫入），抄第二份的結果一定是
      其中一份先修好、另一份留著同樣的 bug。
    """

    def __init__(self, filename: str, fields: tuple[str, ...], what: str) -> None:
        self.filename = filename
        self.fields = fields
        self.header = (
            f"# {what}的使用者預設（樣式設定頁的「儲存為預設值」寫進來的）\n"
            f"# 這一份會蓋過主題自己的設定，**所有歌、所有主題都套用**。\n"
            "# 想回到主題原本的樣子，把這個檔刪掉即可（UI 上是「回復成主題預設」）。\n"
            "# 欄位與 app/core/ass/themes.py 的 Theme 一一對應，可以直接手改。\n\n")
        self._cache: tuple[float, dict] | None = None

    def path(self) -> Path:
        return _preset_dir() / self.filename

    def load(self) -> dict:
        """讀使用者預設；沒有這個檔就回空 dict（＝完全照主題）。

        依 mtime 快取 —— `get_theme()` 在產生一份 ASS 的過程會被呼叫很多次。
        """
        p = self.path()
        if not p.exists():
            self._cache = None
            return {}
        mtime = p.stat().st_mtime
        if self._cache and self._cache[0] == mtime:
            return self._cache[1]

        import yaml  # noqa: PLC0415
        try:
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001 — 手改壞了不該讓整個製作流程掛掉
            return {}
        # ★只收白名單內的欄位★ 手改的檔什麼都可能出現
        out = {k: v for k, v in raw.items() if k in self.fields and v is not None}
        self._cache = (mtime, out)
        return out

    def save(self, values: dict) -> None:
        """存預設（只寫白名單內的欄位）。"""
        import yaml  # noqa: PLC0415

        payload = {k: values[k] for k in self.fields if k in values}
        p = self.path()
        p.parent.mkdir(parents=True, exist_ok=True)
        # 原子寫入，理由同 `_write_custom`
        tmp = p.with_suffix(".yaml.tmp")
        tmp.write_text(
            self.header + yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8")
        tmp.replace(p)
        self._cache = None

    def clear(self) -> bool:
        """刪掉預設（＝回復成主題自己的值）。回傳「本來是否存在」。"""
        p = self.path()
        existed = p.exists()
        if existed:
            p.unlink()
        self._cache = None
        return existed


COUNTDOWN_PRESET = _PresetFile(
    COUNTDOWN_PRESET_FILE, COUNTDOWN_PRESET_FIELDS, "進歌倒數提示燈")
INFOCARD_PRESET = _PresetFile(
    INFOCARD_PRESET_FILE, INFOCARD_PRESET_FIELDS, "前奏資訊卡")

# 具名包裝，讓呼叫端讀起來仍然是「載入倒數預設」而不是「載入某個預設物件」
def load_countdown_preset() -> dict: return COUNTDOWN_PRESET.load()
def save_countdown_preset(values: dict) -> None: COUNTDOWN_PRESET.save(values)
def clear_countdown_preset() -> bool: return COUNTDOWN_PRESET.clear()
def load_infocard_preset() -> dict: return INFOCARD_PRESET.load()
def save_infocard_preset(values: dict) -> None: INFOCARD_PRESET.save(values)
def clear_infocard_preset() -> bool: return INFOCARD_PRESET.clear()


def get_theme(theme_id: str, overrides: dict | None = None) -> Theme:
    """取得主題，可用 Web UI 的自訂值覆寫（§7.3 區塊 A）。

    三層，由下往上覆寫：
        主題自己的值  →  使用者預設（倒數、資訊卡）  →  這首歌的 `overrides`
    """
    base = all_themes().get(theme_id) or THEMES[DEFAULT_THEME]

    # ★使用者預設疊在主題之上、這首歌的覆寫之下★（2026-09-18）
    #   放中間層的理由：它是「所有歌通用」的偏好，但仍要讓單一首歌
    #   在樣式設定頁改得動 —— 改了只影響那首，不會回頭污染預設。
    # ★兩組預設互不相干★ 分成兩個檔而不是一個大檔：使用者可能只想固定
    #   倒數的樣子、資訊卡每首歌都重調（或反過來），「回復成主題預設」
    #   也才能各自按各自的。
    for preset in (load_countdown_preset(), load_infocard_preset()):
        if preset:
            base = replace(base, **preset)

    if not overrides:
        return base
    colors = overrides.pop("colors", None)
    singers = overrides.pop("singers", None)
    t = replace(base, **{k: v for k, v in overrides.items() if hasattr(base, k)})
    if colors:
        t = replace(t, colors=replace(t.colors, **colors))
    if singers:
        # ★不能直接把 JSON 傳來的 dict 塞進 singers★ `colors_for()` 需要
        #   的是 ColorSet 物件（有 .unsung/.sung 等屬性），不是普通 dict——
        #   直接塞會在渲染時才炸，或更糟：安靜地渲染出錯的顏色。
        #   每個聲部從既有設定（或主題預設色）出發，只覆寫送進來的欄位。
        merged = dict(t.singers)
        for sid, cs_over in singers.items():
            base_cs = merged.get(sid, t.colors)
            merged[sid] = replace(base_cs, **cs_over)
        t = replace(t, singers=merged)
    return t


def colors_for(theme: Theme, singer: str | None) -> ColorSet:
    """取得某聲部的配色；沒指定或該聲部未定義時退回主題預設。"""
    return theme.singers.get(singer or "", theme.colors)
