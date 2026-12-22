"""卡拉OK 標籤序列生成（規格書 §8.2.1）。

ASS 的 `\\kf` 參數單位是**釐秒**（centisecond, 1/100 秒），而 `lyrics.json`
用毫秒。轉換有三個直覺寫法一定會漏掉的陷阱，見 `build_karaoke_tokens`。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.models import Word

# 空白佔位一律用 \k（整格跳變、不產生掃描動畫），不是 \kf ——
# 用 \kf 會讓「不存在的字」也在掃。
FILL_TAG = "k"



def _cs(ms: int) -> int:
    """毫秒 → 釐秒。下限 1 —— 0 會讓 libass 直接忽略該標籤。"""
    return max(round(ms / 10), 1)


def build_karaoke_tokens(words: list[Word], ev_start_ms: int, ev_end_ms: int,
                         tag: str = "kf", bridge_ms: int = 0,
                         line_text: str = "") -> list[tuple[str, int, str]]:
    """把逐字時間戳轉成 ASS 卡拉OK 標籤序列。

    回傳 [(tag, cs, text), ...]，串起來就是 Dialogue 的 Text 欄位。

    `line_text` 是這一行的**原始文字**，用來把 `tokenize()` 剝掉的空白與
    標點放回顯示文字（見 `wrap.merge_fillers`）。★一定要傳★ ——
    不傳就退回舊行為，英文會整行黏成一串。預設留空是為了讓只驗時間軸的
    測試不必每次都組一份原文。

    ★三個直覺寫法一定會漏掉的陷阱★

      ① Dialogue 的 Start 早於首字（因為有淡入提前量）
         → 前面必須補空白佔位，否則第一個字會在畫面出現的瞬間就開始掃，
           比實際演唱早了整個淡入時間。

      ② 字與字之間有空檔（句中換氣、樂句間隙）
         → 必須補空白佔位。若把空檔併進前一個字的 \\kf，
           那個字會拖著慢慢掃過一段沒人在唱的空白，非常顯眼。
         ★例外：短於 `bridge_ms` 的小縫要併進前一個字★（見下方方框）

      ③ 空白佔位用 \\k 不是 \\kf（見 FILL_TAG 說明）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 小縫接起來：陷阱② 是為「換氣」寫的，不是為「字縫」 ★★          ║
    ║                                  （2026-09-23 使用者回報「斷斷續續」）║
    ║                                                                      ║
    ║ CTC 對齊只抓每個字開口的瞬間，字與字之間天生會留下幾十 ms 的空白。   ║
    ║ 陷阱② 照單全收、每個縫都補佔位，掃字就在每個縫停一下 —— 〈知否知否〉 ║
    ║ 256 組相鄰字有 151 組有縫，其中 139 組短於 200ms（中位數 60ms），     ║
    ║ 「縱飲朝霞半日暉」3.4 秒內停了 5 次。看起來就是斷斷續續。            ║
    ║                                                                      ║
    ║ 而真正的換氣長得多：同一首剩下的 12 個縫全都 ≥ 250ms，而且全是真的   ║
    ║ 斷句（「知否｜知否」、「應是綠肥｜紅瘦」）。兩群之間有明顯的斷層，    ║
    ║ 所以用長度分：短於 `bridge_ms` 的縫讓前一個字一路掃到下一個字開口，  ║
    ║ 長的照舊停下來。                                                      ║
    ║                                                                      ║
    ║ ★延長前一個字，不提前下一個字★ 每個字「開始變色」的時刻就是對齊出來  ║
    ║   的開口點，動它就會變成字幕跑在人聲前面。前一個字只是掃得慢一點    ║
    ║   （「縱」240ms → 280ms），看不出來。                                ║
    ║ ★為什麼不在 S6 把資料裡的縫填掉★ 那會改到 lyrics.json：時間軸頁手動  ║
    ║   調過的字跟著被動、重跑對齊還會蓋掉沒鎖定的調整。這裡只改「怎麼畫」，║
    ║   資料一個位元組都不動；既有的歌重跑 S7（約 3 秒）就生效。           ║
    ║ ★為什麼長音補償（S6 的 stretch_sustained）補不起來★ 它只處理 100ms   ║
    ║   以上、而且縫裡還聽得到人聲的情況 —— 139 個縫裡 120 個不到 100ms，  ║
    ║   而子音開頭（半的 b、暉的 h）前面本來就會安靜一下。所以這件事只能  ║
    ║   看「縫多長」，不能看「縫裡有沒有聲音」。                           ║
    ║ ★行首的淡入空白（陷阱①）永遠不接★ 那段沒有「前一個字」，而且它存在  ║
    ║   的理由就是讓第一個字準時開始掃。                                    ║
    ║                                                                      ║
    ║ `bridge_ms` 0 ＝ 關閉（與改動前完全相同）。產品預設值在              ║
    ║ `JobSpec.word_bridge_ms`（唯一來源），這裡的 0 是給直接呼叫的中性值。║
    ╚══════════════════════════════════════════════════════════════════════╝

    累積誤差：不可對每個字獨立四捨五入後相加，否則整行結尾會漂移。
    做法是最後把差額補到尾端，確保總和精確等於事件長度。
    """
    # ★顯示文字要把空白與標點放回去★（2026-09-26）
    #   `words` 是對齊單元，串起來會是「Heygreedydontfret」。
    #   `line_text` 沒給時退回舊行為（純串接），供直接呼叫的測試使用。
    from app.core.ass.wrap import merge_fillers  # noqa: PLC0415 — 與下方 is_cjk 同理

    display = merge_fillers([w.text for w in words], line_text)

    out: list[tuple[str, int, str]] = []
    acc = ev_start_ms
    pos = 0                       # 目前為止所有 token 的釐秒總和（＝下一個 token 的起點）
    # 上一個「字」token 的起點（釐秒，從事件開頭算）。None ＝ 前面還沒有字 ——
    # 行首的空白佔位不可以被接（陷阱①）。
    word_pos: int | None = None

    for wi, w in enumerate(words):
        if w.start_ms > acc:
            gap = w.start_ms - acc
            if bridge_ms > 0 and gap < bridge_ms and word_pos is not None:
                # 小縫：上一個字一路掃到這個字開口為止，不停頓。
                # ★用絕對位置定錨，不要在原本的 cs 上加縫的 cs★ 那是兩次
                #   四捨五入，一行接好幾個縫時誤差會一路累積到後面的字
                #   （隨機 80000 例實測：88 例比舊演算法更偏）。改成讓這個字
                #   的起點直接落在「開口時刻四捨五入」的位置，前一個字的長度
                #   用減的 —— 被接起來的字，開始掃的時刻一格都不會偏。
                t, _, text = out[-1]
                target = round((w.start_ms - ev_start_ms) / 10)
                cs = max(target - word_pos, 1)
                out[-1] = (t, cs, text)
                pos = word_pos + cs
            else:                                 # ①②：補空白佔位
                cs = _cs(gap)
                out.append((FILL_TAG, cs, ""))
                pos += cs
            acc = w.start_ms
        word_pos = pos
        cs = _cs(max(w.end_ms - acc, 0))
        out.append((tag, cs, display[wi]))
        pos += cs
        acc = max(w.end_ms, acc)

    if ev_end_ms > acc:                           # 尾端淡出佔位
        out.append((FILL_TAG, _cs(ev_end_ms - acc), ""))

    if not out:
        return out

    total = _cs(ev_end_ms - ev_start_ms)
    diff = total - sum(cs for _, cs, _ in out)
    t, cs, text = out[-1]
    out[-1] = (t, max(cs + diff, 1), text)        # 誤差補到最後一段
    return out


def render_tokens(tokens: list[tuple[str, int, str]]) -> str:
    """[(tag, cs, text), ...] → `{\\k30}{\\kf60}你{\\kf54}問…`

    這是**字芯掃描**的一般路徑（`\\kf`），描邊維持單色。描邊也要跟著掃的
    主題不走這裡 —— 見 `sweep_spans()` 與 builder 的 `_sweep_events()`。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 描邊要跟著掃，`\\ko` 做不到 ★★（2026-09-17 推翻 09-09 的結論）    ║
    ║                                                                      ║
    ║ 當時定案用 `\\ko`（outline karaoke），以為它「與 `\\kf` 同一套掃描    ║
    ║ 位置」。實際上 libass 的 KO 是 **per-glyph 跳變**：整個字唱完描邊才  ║
    ║ 翻色。於是正在唱的那個字會是「左半已變色的字芯，配上還沒換的描邊」  ║
    ║ —— 使用者比對參考畫面時一眼就指出來了。                              ║
    ║                                                                      ║
    ║ 走過的三條錯路：                                                      ║
    ║  ① `\\t(字的起點, 字的終點)` —— `\\t` 是**時間**漸進（整個字一起變）， ║
    ║     連還沒唱到的右半也被染到。                                        ║
    ║  ② 「掃完才瞬間切換」—— 沒有中間色了，但正在唱的字左右不一致。        ║
    ║  ③ `\\ko` —— 同 ②，只是換 libass 幫忙跳變。                          ║
    ║                                                                      ║
    ║ ASS 裡能讓**字芯與描邊一起**沿同一條垂直線切開的，只有 `\\clip`。     ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    return "".join(f"{{\\{t}{cs}}}{text}" for t, cs, text in tokens)


@dataclass
class Span:
    """一個字在「時間」與「水平位置」上各佔的區間（都是相對值）。

    `t0`／`t1` 相對於 Dialogue 的 Start（毫秒），`x0`／`x1` 相對於行的左緣
    （像素）。給 `\\clip` 掃描用（見 builder 的 `_sweep_events`）。
    """
    t0: int
    t1: int
    x0: float
    x1: float
    text: str = ""


def sweep_spans(tokens: list[tuple[str, int, str]], fontsize: int,
                *, em_ratio: float, fscx: int = 100, latin_ratio: float = 0.5,
                spacing: int = 0, font: str | None = None) -> tuple[float, list[Span]]:
    """把卡拉OK token 序列換算成「每個字的時間區間 ＋ 水平區間」。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼描邊的掃描非得自己算座標不可 ★★（2026-09-17）              ║
    ║                                                                      ║
    ║ `\\kf` 只切字芯，`\\ko` 切描邊但**是整個字跳變**（libass 的 KO 是     ║
    ║ per-glyph，不是 per-pixel）—— 所以正在唱的那個字會是「左半已經變色   ║
    ║ 的字芯，配上還沒換的描邊」。使用者一眼就看出來：他要的是同一個字     ║
    ║ 左半「藍字白框」、右半「白字黑框」。                                  ║
    ║                                                                      ║
    ║ ASS 裡能讓**字芯與描邊一起**沿著一條垂直線切開的，只有 `\\clip`。     ║
    ║ 所以改成兩層疊：未唱樣式整行畫一遍，已唱樣式再畫一遍，用 clip 的     ║
    ║ 矩形決定「露出到哪裡」。而 clip 吃的是畫面座標，於是需要這個函式。   ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ★一個全形字的寬度**不等於字級**★（2026-09-17）
      ASS 的 Fontsize 是「字元格高度」，要乘上字型自己的
      `unitsPerEm ÷ (ascender − descender)` 才是 em 寬 —— 思源黑體只有 0.69，
      少乘這一下，clip 會比實際行寬多出 45%，整行一次全變色。
      詳見 `app/core/ass/metrics.py` 的說明。

    ★每個字元的寬度讀字型本身★（2026-09-30，給了 `font` 時）
      舊版一律「全形 1、半形 `latin_ratio`（0.5）」，而 jf 粉圓的空白其實只有
      **0.293**：每過一個空白，掃光就超前 20px（110 級）。使用者用 PotPlayer
      播成品指出「還沒唱『雖』就已經部分變色」—— 對齊時間是對的，錯在座標。
      讀不到（字型不在 `字型/`、或字型裡沒有這個字而由 libass 改用別的字型畫）
      才退回舊的估法，見 `metrics.advance_em()`。
    """
    from app.core.ass.metrics import advance_em  # noqa: PLC0415
    from app.core.ass.wrap import is_fullwidth  # noqa: PLC0415 — 避免循環匯入

    def width_em(ch: str) -> float:
        real = advance_em(font, ch) if font else None
        if real is not None:
            return real
        return 1.0 if is_fullwidth(ch) else latin_ratio

    scale = fscx / 100.0 * em_ratio
    spans: list[Span] = []
    t = 0.0
    x = 0.0
    for tag, cs, text in tokens:
        dur = cs * 10                       # 釐秒 → 毫秒
        if not text:                        # 空白佔位：吃掉時間，不佔寬度
            t += dur
            continue
        # ★逐字元算★ 合併填充物後一個 token 可能是「愛，」或「greedy, 」；
        #   舊寫法「長度不是 1 就整串乘 latin_ratio」會把「愛，」算成一個
        #   全形寬（實際兩個），clip 的切點就會一路往左偏。
        px = fontsize * scale

        def w_of(s: str) -> float:
            return sum(width_em(ch) for ch in s) * px

        w = w_of(text)
        # ★掃描區間只涵蓋看得到的字，前後的空白只算推進量★（2026-09-30）
        #   填充物會併進前一個 token（「短 」），舊版把空白一起算進 x1，後果兩個：
        #   ① 這個字在唱到約 77% 時就已整個變色（掃描被攤在「字＋空白」上）；
        #   ② 唱完時 clip 停在下一個字的起點，露出下一個字左緣的描邊一小條。
        #   與下面「字距算推進、不算寬度」是同一個道理。
        lead = w_of(text[:len(text) - len(text.lstrip())])
        ink = w_of(text.strip())
        spans.append(Span(round(t), round(t + dur), x + lead, x + lead + ink, text))
        t += dur
        # ★字距要加進推進量，但不算進這個字的寬度★（2026-09-21）
        #   Spacing 是「字與字之間」的距離 —— 算進 x1 的話，clip 會多露出
        #   一段空白，看起來像掃光跑在字的前面。
        x += w + spacing * (fscx / 100.0)
    return x, spans


def ms_to_ass_time(ms: int) -> str:
    """毫秒 → ASS 的 `H:MM:SS.cc` 格式（小時不補零、釐秒兩位）。"""
    ms = max(int(ms), 0)
    cs = round(ms / 10)
    s, cs = divmod(cs, 100)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"
