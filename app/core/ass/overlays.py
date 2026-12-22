"""進歌倒數提示燈與前奏資訊卡（規格書 §8.3、§8.4）。

這兩者必須互相避讓 —— 而**避讓演算法的正確性取決於一個容易搞錯的參數**：
倒數長度會隨 BPM 變動，不可用預設值推算（§8.3 的警語）。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.models import Gap

# §10 infocard 區段的預設值
DEFAULT_INFOCARD = {
    "min_duration_ms": 2500,
    "max_duration_ms": 6000,
    "lead_in_ms": 800,
    "gap_before_countdown_ms": 300,
    "allow_overlap_with_countdown": False,
    # ★淡入淡出的內建值★（2026-09-18 使用者指定 600 → 1500）
    #   進出場慢一點比較有「片頭」的感覺。注意這是**進與出各自**的長度：
    #   1500 表示整張卡的頭尾各花 1.5 秒漸變，顯示 6 秒的話中間只有 3 秒
    #   是全不透明的。想要它清楚一點就把「最長顯示」一起調大。
    "fade_ms": 1500,
}


@dataclass
class CountdownPlan:
    """一次倒數提示的時間安排。

    `bounds`：踩在真實拍點上時，每一顆燈的起訖（beats＋1 個時間點，最後一個
    就是進歌的那一刻）。None ＝ 等距（從 start_ms 起每 beat_ms 一拍）。
    """
    gap: Gap
    start_ms: int
    beat_ms: int
    beats: int
    bounds: tuple[int, ...] | None = None

    @property
    def total_ms(self) -> int:
        if self.bounds:
            return self.bounds[-1] - self.bounds[0]
        return self.beat_ms * self.beats

    def edges(self) -> list[int]:
        """每一顆燈的起訖時間點（beats＋1 個）。"""
        if self.bounds:
            return list(self.bounds)
        return [self.start_ms + i * self.beat_ms for i in range(self.beats + 1)]


def beat_interval_ms(bpm: float | None, fallback_ms: int = 1000) -> int:
    """每個倒數單位的時長。

    有 BPM 就用一拍的長度，讓倒數跟著音樂走；偵測不到才用固定值。
    """
    if bpm and 30 <= bpm <= 240:
        return int(round(60_000 / bpm))
    return fallback_ms


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 燈要在真正的拍點上熄（2026-10-09，參考 karaoke-video-maker）★★         ║
# ║                                                                          ║
# ║ 原本用整首的平均速度，從進歌那一刻往回**等距**排四拍。歌曲只要稍微快慢    ║
# ║ 不一、或拍子的相位沒對上，燈就跟音樂錯開 —— 演唱者跟著燈數，卻數不進拍。 ║
# ║ 改成用伴奏偵測到的每一拍（beat_track），燈的每一次變化落在實際的拍點上。 ║
# ║                                                                          ║
# ║ ★最後一個邊界仍然是進歌的那一刻★ 燈全熄＝開口，這個約定不變；前面幾顆    ║
# ║   才換成拍點。★拍點不可信就退回等距★：間隔忽大忽小（偵測失敗的典型樣子） ║
# ║   或放不進間奏，都照舊等距 —— 偵測是加分項，失敗不能讓倒數消失或亂跳。  ║
# ╚══════════════════════════════════════════════════════════════════════════╝
def snap_to_beats(entry_ms: int, beats: int, grid: list[int] | None, *,
                  beat_ms: int, earliest_ms: int) -> tuple[int, ...] | None:
    """在進歌點 `entry_ms` 之前挑 `beats` 個拍點當燈的邊界，最後補上 entry_ms。

    回傳 beats＋1 個時間點，或 None（拍點不可信，呼叫端改用等距）。
    """
    if not grid or beats < 1:
        return None
    # 離進歌點不到半拍的拍點不算 —— 那一拍就是開口的那一拍，留著會擠出一顆
    #   不到半拍、一閃而過的燈（最後一顆燈改成稍長，最多 1.5 拍，仍在下面的檢查內）
    prior = [b for b in grid if b < entry_ms - beat_ms * 0.5]
    if len(prior) < beats:
        return None
    picked = prior[-beats:]
    bounds = (*picked, entry_ms)
    if picked[0] < earliest_ms:
        return None                      # 放不進間奏（會壓到上一句還在唱的時候）
    gaps = [b - a for a, b in zip(bounds, bounds[1:])]
    # ★每一顆燈都要像一拍★ 太短或太長都代表偵測在這裡失準
    if any(g < beat_ms * 0.5 or g > beat_ms * 1.6 for g in gaps):
        return None
    return bounds


def plan_countdowns(gaps: list[Gap], *, beats: int = 4, beat_ms: int = 1000,
                    min_gap_ms: int = 5000,
                    lead_ms: int = 0,
                    beat_grid: list[int] | None = None) -> list[CountdownPlan]:
    """為每個夠長的間奏排一次倒數（§8.3 觸發規則）。

        gap.duration_ms >= min_gap_ms  且  gap.countdown  且  type != outro

    ★`lead_ms`：倒數結束到進歌之間留多久★（2026-09-18 使用者要求）
      預設 0 —— 最後一拍結束的那一刻正好進歌，這是 KTV 的標準做法。
      但使用者回報「倒數完非常快就出現歌詞，有點來不及反應」，
      所以開放調整：設 800 就是數完之後還有 0.8 秒才開唱。

      ★留緩衝會讓倒數與拍子脫鉤★ 這是使用者自己選的取捨（他要的是反應
      時間，不是對拍），預設值維持 0，不影響既有的歌。
    """
    out: list[CountdownPlan] = []
    for g in gaps:
        if g.type == "outro" or not g.countdown or g.duration_ms < min_gap_ms:
            continue
        total = beat_ms * beats
        # ★緩衝也要算進「塞不塞得下」★ 否則 lead 一大，倒數就會被推到
        #   間奏開始之前 —— 也就是上一句還在唱的時候就冒出提示燈。
        if total + lead_ms >= g.duration_ms:
            continue                    # 間奏塞不下整組倒數就不顯示
        entry = g.end_ms - lead_ms
        bounds = snap_to_beats(entry, beats, beat_grid, beat_ms=beat_ms,
                               earliest_ms=g.start_ms)
        out.append(CountdownPlan(gap=g, start_ms=bounds[0] if bounds else entry - total,
                                 beat_ms=beat_ms, beats=beats, bounds=bounds))
    return out


DEFAULT_COUNTDOWN_SYMBOLS = "●○"

# 「亮 → 暗」的常見配對（實心 → 同形狀的空心）。
#
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 只打一個符號要自動配對，不能默默忽略 ★★（2026-09-18 使用者回報）      ║
# ║                                                                          ║
# ║ 欄位標示的是「亮、暗各一」，但人的直覺是「我要星星」→ 打一個 `★` 就停。  ║
# ║ 舊版遇到長度不是 2 就整串忽略、退回 `●○` —— 使用者看到的是「我改了，     ║
# ║ 畫面完全沒反應」，而且沒有任何訊息可查。                                 ║
# ║                                                                          ║
# ║ 忽略本身是對的（亮暗同符號就看不出在倒數），錯的是「忽略而不講」。       ║
# ║ 認得的形狀直接配對，認不得的才退回預設 —— 這樣 `★` 就會如使用者預期的    ║
# ║ 變成 `★ ★ ★ ☆`。                                                        ║
# ╚══════════════════════════════════════════════════════════════════════════╝
DIM_COUNTERPART = {
    "●": "○", "★": "☆", "◆": "◇", "■": "□", "▲": "△", "♥": "♡",
    "⬤": "◯", "◉": "◎", "❤": "♡", "♦": "◇",
}


def resolve_symbols(symbols: str) -> tuple[str, str]:
    """把使用者填的符號解析成 (亮, 暗)。

    · 兩個字元 → 照用
    · 一個字元且認得它的空心版 → 自動配對
    · 其餘（空的、一個不認得的字元）→ 退回 `●○`
    """
    s = (symbols or "").strip()
    if len(s) == 2:
        return s[0], s[1]
    if len(s) == 1 and s in DIM_COUNTERPART:
        return s, DIM_COUNTERPART[s]
    return DEFAULT_COUNTDOWN_SYMBOLS[0], DEFAULT_COUNTDOWN_SYMBOLS[1]


def countdown_frames(plan: CountdownPlan, style: str = "dots",
                     symbols: str = "") -> list[tuple[int, int, str]]:
    """產生 [(start_ms, end_ms, 文字), ...]。

    dots  ：`● ● ● ●` → `● ● ● ○` → `● ● ○ ○` → `● ○ ○ ○` → 進歌
    number：`4` → `3` → `2` → `1`

    ★`symbols`：兩個字元，「還沒熄的」＋「已熄的」★（2026-09-18 使用者要求）
      空字串沿用 `●○`；只給一個字元時見 `resolve_symbols()` —— 認得的形狀
      會自動配對成空心版，認不得的才退回預設。★不可以亮暗同符號★ ——
      亮暗會變成同一個符號，畫面上完全看不出在倒數，而那種錯
      **使用者要等成品壓完才會發現**。
    """
    lit_ch, dim_ch = resolve_symbols(symbols)

    frames: list[tuple[int, int, str]] = []
    edges = plan.edges()                 # 踩拍點時每一拍長短不一，照邊界走
    for i in range(plan.beats):
        s, e = edges[i], edges[i + 1]
        if style == "number":
            text = str(plan.beats - i)
        else:
            lit = plan.beats - i
            text = " ".join([lit_ch] * lit + [dim_ch] * (plan.beats - lit))
        frames.append((s, e, text))
    return frames


def compute_infocard_window(intro_ms: int, countdown_ms: int,
                            cfg: dict | None = None) -> tuple[int, int] | None:
    """計算前奏資訊卡的顯示區間，確保與倒數提示燈不互相遮擋（§8.4）。

    ★`countdown_ms` 必須由呼叫端傳入「實際算出的倒數長度」★
      倒數長度隨 BPM 變動 —— BPM 50 的慢歌 4 拍是 4800ms 而非預設的 4000ms。
      在函數內用 fallback 值推算，慢歌的資訊卡尾巴會被倒數燈壓住，
      正好是這個演算法要防的事。

    回傳 (start_ms, end_ms)，或 None 表示前奏太短、不顯示。
    """
    c = {**DEFAULT_INFOCARD, **(cfg or {})}
    lead_in = c["lead_in_ms"]
    latest_end = intro_ms - countdown_ms - c["gap_before_countdown_ms"]
    available = latest_end - lead_in
    if available < c["min_duration_ms"]:
        return None
    return (lead_in, lead_in + min(available, c["max_duration_ms"]))


def infocard_lines(title: str, artist: str, lyricist: str = "",
                   composer: str = "", credits_lines: int = 1) -> list[str]:
    """資訊卡的行內容，依實際取得的欄位自動降級（§8.4）。

    詞曲由 MusicBrainz 查詢取得，**查不到是常態而非錯誤** ——
    華語老歌收錄率不高。版面必須依實際行數重排，不可寫死三行的座標，
    否則兩行版本會偏上、看起來像沒對齊。

    `credits_lines=2` 時詞與曲各佔一行（2026-09-22 使用者要求）：
    名字長的時候擠成一行會超出畫面，拆開比縮字級好看。
    ★只有一邊有值時仍然只會有一行★ —— 拆行是為了排版，不是為了
    硬湊出兩行，留一行空的只會讓卡片看起來壞掉。
    """
    lines = [l for l in (title, artist) if l]
    parts = [x for x in (f"詞：{lyricist}" if lyricist else "",
                         f"曲：{composer}" if composer else "") if x]
    if credits_lines >= 2:
        lines.extend(parts)
    elif parts:
        lines.append(" 　".join(parts))
    return lines
