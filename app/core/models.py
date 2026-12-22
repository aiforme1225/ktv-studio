"""共用資料模型（規格書 §3.3、§4.1）。

★本模組會被父行程 import，不得引入 torch 或任何模型套件★
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# ★預設主題的單一來源★ 見 themes.DEFAULT_THEME 的說明。
# （themes 不 import models，沒有循環相依）
from app.core.ass.themes import DEFAULT_THEME
from app.core.bg_styles import DEFAULT_STYLE as DEFAULT_BACKGROUND


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class StageStatus(StrEnum):
    """階段狀態（§4.1）。"""
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


# 階段執行順序。索引即先後，用於「重設此階段與其後所有階段」。
STAGE_ORDER: list[str] = [
    "S1_ingest", "S2_visual", "S3_separate", "S4_loudness",
    "S5_lyrics", "S6_align", "S7_ass", "S8_render", "S9_cleanup",
]

# 模式一不執行的階段（§5.1）
FAST_MODE_SKIPPED: set[str] = {"S5_lyrics", "S6_align", "S7_ass"}

# ★階段的輸入檔相依★「階段 → [(需要的檔案, 產生它的階段)]」
#
# 為什麼需要這張表：S9 會刪除 `vocals.flac`（§4.10），而 S6 需要它。
# 模式二正常流程中 S6 在 S9 之前，沒問題；**但事後「換對齊器重跑 S6」
# 就會找不到輸入** —— 而 §4.1 規則 3 明訂改 `aligner_model` 要從 S6 重設。
# 沒有這張表，那條路會以「檔案不存在」的形式失敗，而且訊息完全看不出
# 該去重跑哪一階段。有了它，runner 會自動把產生該檔的階段一併重設。
STAGE_REQUIRES: dict[str, list[tuple[str, str]]] = {
    "S4_loudness": [("instrumental.flac", "S3_separate")],
    "S6_align": [("vocals.flac", "S3_separate")],
    # visual.json 是 S8 決定「畫面從哪來」的依據（§4.3）。★兩種來源都要有★
    # 有影像的來源它只是一張「畫面來自來源視訊」的字條，但一律要求它，
    # S8 就不必再自己分兩種情況猜，相依關係也只有一條規則。
    "S8_render": [("instrumental.flac", "S3_separate"), ("visual.json", "S2_visual")],
}

# ★階段產物的消費者★「階段 → 直接吃它產物的階段」
#
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 為什麼需要這張表：管線是 DAG，不是一條直線 ★★（2026-09-04）           ║
# ║                                                                          ║
# ║ §4.1 續跑規則第 3 條原本寫「該階段與其後**所有**階段一律重設」，實作就是 ║
# ║ `STAGE_ORDER[idx:]` 全部清掉。對大多數參數這是對的，但它假設「排在後面  ║
# ║ ＝依賴前面」—— 而這個假設是錯的：                                        ║
# ║                                                                          ║
# ║   · S5 歌詞取得**完全不吃** S3 的人聲分離結果，卻排在它後面              ║
# ║   · S3–S7 **完全不吃** S2 的背景圖，卻全部排在它後面                     ║
# ║                                                                          ║
# ║ 後果是換一張背景桌布（`--background`）會連帶重跑 57 秒的 GPU 人聲分離。  ║
# ║ 這在 S2 接線之前走不到，所以一直沒被發現。                               ║
# ║                                                                          ║
# ║ 改成依這張表算傳遞閉包之後：                                             ║
# ║   `--background`  S2 → {S2, S8, S9}      （原本 S2…S9 全清）             ║
# ║   `--profile`     S3 → {S3,S4,S6,S7,S8,S9}（S5 的歌詞保住了）           ║
# ╚══════════════════════════════════════════════════════════════════════════╝
#
# 每一條都對應程式碼裡真實的讀檔，不是照 STAGE_ORDER 推測的：
#   S1 → source.*／source.wav／meta.json：S2 讀封面與中繼資料、S3 讀 wav、
#        S4 讀 wav、S5 讀中繼資料、S7 讀 wav 測 BPM、S8 讀來源封裝
#   S2 → visual.json／cover.jpg：只有 S8 讀
#   S3 → vocals.flac（S6）、instrumental.flac（S4／S7 測 BPM／S8）
#   S4 → 就地覆寫 instrumental.flac 成電平回貼版：S7／S8 讀到的是它的結果
#   S5 → lyrics.json：S6 對齊、S7 排版
#   S6 → lyrics.json（補上逐字時間）／waveform.json：S7 讀
#   S7 → subtitle.ass：S8 燒錄
#   S8 → 成品：S9 清理
class JobCancelled(Exception):
    """使用者按下取消。

    ★不是錯誤，是使用者的決定★ 所以與 `failed` 分開成獨立狀態 ——
    佇列頁把它標成紅色的失敗、或在 job.json 留下一筆 error，都會讓人
    以為程式壞了。取消過的工作區保持原樣，之後照樣可以續跑。
    """


STAGE_CONSUMERS: dict[str, set[str]] = {
    "S1_ingest":   {"S2_visual", "S3_separate", "S4_loudness",
                    "S5_lyrics", "S7_ass", "S8_render"},
    "S2_visual":   {"S8_render"},
    # ★S5 也在這裡，是為了 ASR★ `--lyrics-source asr` 對 `vocals.flac`
    #   辨識，所以換了分離模型就該重新轉寫。auto／manual 兩條路其實不吃
    #   S3 的產物，但 `STAGE_CONSUMERS` 是靜態表、無法依 lyrics_source 分歧；
    #   保守列入的代價只是換分離模型時多跑一次歌詞查詢（0–8 秒），
    #   遠小於「用舊人聲的轉寫結果配新伴奏」這種錯得看不出來的成品。
    "S3_separate": {"S4_loudness", "S5_lyrics", "S6_align", "S7_ass", "S8_render"},
    "S4_loudness": {"S7_ass", "S8_render"},
    "S5_lyrics":   {"S6_align", "S7_ass"},
    "S6_align":    {"S7_ass"},
    "S7_ass":      {"S8_render"},
    "S8_render":   {"S9_cleanup"},
    "S9_cleanup":  set(),
}


def downstream_of(stage: str) -> list[str]:
    """該階段本身，加上所有直接或間接消費它產物的階段，依 STAGE_ORDER 排序。

    重設某階段時要一併重設的，就是這個集合 —— 不是「排在它後面的全部」。
    """
    seen = {stage}
    queue = [stage]
    while queue:
        for nxt in STAGE_CONSUMERS.get(queue.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return [s for s in STAGE_ORDER if s in seen]


# ★參數 → 最早受影響的階段★（§4.1 續跑規則第 3 條）
#
# 使用者改了某個參數時，該階段與其後所有階段一律重設為 pending。
# 沒有這張表就只能「全部重跑」或「憑感覺猜」——前者浪費幾分鐘的 AI 運算，
# 後者會產出與新參數不符的成品（例如換了主題卻沿用舊的 ASS）。
PARAM_AFFECTS_STAGE: dict[str, str | tuple[str, ...]] = {
    "background": "S2_visual",
    # 換下載畫質：S1 重抓影片換掉 source.*（音訊是同一條，AI 結果照用）。
    #   ★登記在 S7 而不是 S8★ 描邊跟著掃的切點對齊原片格率（§8.2.1），
    #   換畫質可能換格率（720p30 ↔ 1080p60），S7 要重算；S7 只要幾秒。
    "download_quality": "S7_ass",
    # 影片 ↔ 只有音樂：來源從「有影像」變「沒有影像」（或反過來）。
    #   ★兩條互不相依的鏈都要重設★ S2 要改合成背景（或改回用原片）、S7 的掃描
    #   格率跟著來源走 —— 所以這一項登記兩個階段（jobstore 取兩者閉包的聯集）。
    #   音訊是同一條串流，S3–S6 的 AI 結果照用。
    "download_kind": ("S2_visual", "S7_ass"),
    # 封面卡是 S8 合成背景時疊上去的，不必重抓封面（2026-10-04）
    "show_cover": "S8_render",
    # 配色只影響 S8 合成背景（封面不必重抓）
    "bg_colors": "S8_render",
    "hardsub": "S8_render",
    # 只影響 S8 的濾鏡，不必重跑任何 AI —— 調整模糊範圍約 90 秒重壓即可
    "hardsub_band_ratio": "S8_render",
    "hardsub_blur_sigma": "S8_render",
    "hardsub_feather_ratio": "S8_render",
    "hardsub_regions": "S8_render",
    # 「做到可預覽就停」↔「一路做到成品」。改了只需要重跑 S8（與 S9）——
    # 前面的 AI 階段與 ASS 都不受影響。
    "stop_at_preview": "S8_render",
    "profile": "S3_separate",
    "separator_model": "S3_separate",
    # 伴奏保留和聲：只換伴奏（S4 從 S3 的原始伴奏重新混＋電平回貼），不碰歌詞與時間
    "keep_backing": "S4_loudness",
    "backing_mute": "S4_loudness",
    # 用主唱對齊：重新對齊（S6）
    "align_on_lead": "S6_align",
    "lyrics_source": "S5_lyrics",
    "lyrics_file": "S5_lyrics",
    "lyrics_text": "S5_lyrics",
    # 改了要重跑 S5 —— 標記移除與聲部是在 S5 寫進 lyrics.json 的
    "auto_singer": "S5_lyrics",
    # ★S6 而不是 S5★ 判斷在 S6 之後做，結果記在 Line.singer_by_audio，開關兩個
    #   方向都清得乾淨；不必重查歌詞。男女聲分離的結果有快取，重跑只要幾秒
    "singer_from_audio": "S6_align",
    "language": "S5_lyrics",
    "asr_model": "S5_lyrics",
    "aligner_model": "S6_align",
    "theme": "S7_ass",
    "countdown": "S7_ass",
    # ★新參數一定要登記在這張表裡★ 漏了就不會觸發 S7 重跑，
    #   使用者改了設定卻看不到變化（而且不會有任何錯誤訊息）。
    "countdown_lead_ms": "S7_ass",
    "infocard": "S7_ass",
    "dual_line": "S7_ass",
    # 樣式設定頁（§7.3 區塊 A）的樣式覆寫——單首覆寫，不進全域主題清單
    "theme_overrides": "S7_ass",
    "karaoke_tag": "S7_ass",
    "fade_in_ms": "S7_ass",
    "fade_out_ms": "S7_ass",
    "word_bridge_ms": "S7_ass",
    "container": "S8_render",
    "resolution": "S8_render",
    # 兩條音軌誰在前。只是封裝時的 -map 順序，不碰任何 AI 結果
    "track_order": "S8_render",
    "extras": "S8_render",
    "output_dir": "S8_render",
    # mode 改變會整個換流程，另行處理（見 JobStore.apply_spec_change）
}

# ★刻意不登記在 PARAM_AFFECTS_STAGE 的 JobSpec 欄位，與不登記的理由★（2026-10-11）
#
# 上面那張表漏登記一個欄位，後果是「改了設定、成品沒變、也不報錯」。
# `scripts/test_spec_stage_coverage.py` 規定每個 JobSpec 欄位**必須**出現在
# 兩張表的其中一張 —— 新增欄位時忘了決定，測試就會失敗，逼你想清楚。
UNSTAGED_FIELDS: dict[str, str] = {
    "input_ref": "來源本身；換了來源 S1 會認成另一個工作區（或依 source_key 認回同一個）",
    "mode": "整條流程換掉，由 JobStore.apply_spec_change 另外處理（S5–S7 的 skipped↔pending）",
    "device": "只決定在哪裡算，不改變結果；換裝置不必重跑",
    "overwrite": "只決定 S8 撞到既有成品時要不要覆寫，不改變任何產物",
    "meta_title": "spec 的值與 meta.json 可能不同步（/meta 端點只改後者），"
                  "改看 S1 回報的 names_changed，由 runner 重設 S2／S7（見 runner.run）",
    "meta_artist": "同 meta_title",
}


class BackingMute(BaseModel):
    """和聲要靜音的一段時間（§4.4.3，2026-10-10；參考 karaoke-gen 的 MuteRegionEditor）。

    「伴奏保留和聲」時，有些段落的和聲其實是主唱的疊唱、或分離得不乾淨（聽得到
    主唱的影子）—— 那幾秒只把**和聲**消音，伴奏本身照常。只在 keep_backing 開著時生效。
    毫秒，與 Word 的時間同一個單位。
    """
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def _check(self) -> "BackingMute":
        # 反過來的時段什麼都不會靜音 —— 安靜收下只會讓使用者以為沒作用
        if self.end_ms <= self.start_ms:
            raise ValueError(f"和聲靜音的結束（{self.end_ms} ms）必須晚於開始（{self.start_ms} ms）")
        return self


class HardsubRegion(BaseModel):
    """要模糊掉的一塊矩形（`hardsub: region`，§4.3.5）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼底部帶不夠用 ★★（2026-09-19）                                ║
    ║                                                                      ║
    ║ `hardsub_band_ratio` 假設了「原片的字在底部、橫著排」。實測林俊傑     ║
    ║ 〈可惜沒如果〉官方 MV：歌詞**直排在畫面左側**（x 200–280，垂直置中）， ║
    ║ 底部橫帶再怎麼調都碰不到它；而 `full` 又會把整支有劇情的 MV 糊掉。   ║
    ║                                                                      ║
    ║ 所以要的是「指定位置」而不是「指定高度」。做成清單是因為有些片       ║
    ║ 左右兩側、或上下各有一條。                                           ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ★座標以 1920×1080 為基準★ 與 `hardsub_blur_sigma`、字幕的 `cdX`／`icX`
    同一套慣例：存基準值、套用時依實際輸出等比縮放，換解析度不必重設。
    """
    x: float = Field(ge=0, le=1920)
    y: float = Field(ge=0, le=1080)
    # 寬高不接受 0 —— 面積為零的框不是「停用」而是使用者拖壞了，
    # 安靜收下只會讓他對著沒反應的畫面猜半天（本專案反覆踩過的那種錯）。
    w: float = Field(gt=0, le=1920)
    h: float = Field(gt=0, le=1080)
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 只在某段時間模糊（2026-10-09 使用者要求）★★                        ║
    # ║                                                                      ║
    # ║ 有些 MV 只在幾秒內跳出字卡（中段的旁白、片尾工作人員名單），整首都   ║
    # ║ 模糊那一塊會白白糊掉其他時間的畫面。秒數，None ＝ 從頭／到尾。       ║
    # ║ 兩個都是 None ＝ 整首（改版前的行為，舊 job.json 照讀）。            ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _check_window(self) -> "HardsubRegion":
        # ★結束要晚於開始★ 反過來的時段一格畫面都不會模糊 —— 安靜收下只會讓
        #   使用者對著「框明明在、成品卻沒糊」猜半天
        if self.start is not None and self.end is not None and self.end <= self.start:
            raise ValueError(f"模糊區域的結束時間（{self.end:g} 秒）必須晚於開始時間（{self.start:g} 秒）")
        return self


class JobSpec(BaseModel):
    """入口層唯一被允許建立的物件（§3.3）。

    兩個入口（Skill／Web UI）都只負責把使用者參數轉成這個，丟給 pipeline。
    """
    input_ref: str
    mode: Literal["fast", "full"] = "full"
    profile: Literal["speed", "balanced", "flagship"] = "balanced"
    # 運算裝置。auto = 有 GPU 就用（預設）；cuda = 強制 GPU，沒有就明確報錯；
    # cpu = 強制 CPU（慢很多，但不吃顯存 —— 想同時做別的事時有用）
    device: Literal["auto", "cuda", "cpu"] = "auto"
    output_dir: str = "輸出"
    container: Literal["mkv", "mp4"] = "mkv"
    # 成品解析度。★內建 source（跟原片一樣）★（2026-10-08 使用者要求：下載選 2K／4K，
    #   成品就要是 2K／4K）。完整 KTV 至少 1080p（燒進去的字才不會糊）、最高 4K；
    #   純音訊來源一律 1080p。算法見 s8_render.target_size。
    #   ★舊的 job.json 不受影響★ 它們存的是當時的 "1080p"，照舊。
    resolution: Literal["source", "720p", "1080p", "1440p", "4k"] = "source"
    # 成品兩條音軌的先後順序（§4.9.2，2026-09-24 使用者要求可選）。
    #   instrumental_first  第一條＝純伴奏、第二條＝原始音軌（內建，KTV 慣例）
    #   original_first      第一條＝原始音軌、第二條＝純伴奏
    # ★第一條一律是 default 軌★ 播放器開檔時播的就是它 —— 有些點歌機／
    #   電視只認第一條、不能切軌，這個選項就是為那種播放環境留的。
    track_order: Literal["instrumental_first", "original_first"] = "instrumental_first"
    # 線上影片的下載畫質（2026-10-08 使用者要求，§4.2）。本機檔案用不到。
    #   best＝影片最高畫質；數字＝不超過這個高度的最高畫質（取不到就取最接近的）。
    #   ★內建 1080 ＝ 改版前的實際效果★（avc1 優先在 YouTube 上最高就是 1080p），
    #   舊的 job.json 讀進來不會被判成「畫質變了」。值與 download.QUALITIES 一致。
    #   製作頁的內建值來自設定頁的「預設下載畫質」（使用者偏好.yaml）。
    download_quality: Literal["best", "2160", "1440", "1080", "720", "480", "360"] = "1080"
    # 線上影片要下載影片（video，內建）還是只下載音樂（audio，2026-10-08 使用者要求）。
    #   只要音樂時走純音訊來源那條路：畫面由背景樣式合成，畫質用不到。
    download_kind: Literal["video", "audio"] = "video"
    lyrics_source: Literal["auto", "manual", "asr"] = "auto"
    lyrics_file: str | None = None
    # 直接貼上的歌詞（§4.6 B「支援貼上純文字」）。有值時優先於 lyrics_file。
    # ★存在 job.json 裡是刻意的★ 續跑與「改參數重做」都要拿得到原文；
    # 存成暫存檔的話，工作區搬到另一台電腦就失聯了。
    lyrics_text: str | None = None
    # ★合唱歌曲自動標記聲部★（2026-10-01 使用者要求，§6.4.14）歌詞裡寫了
    #   「男：」「(女)」「合：」的，S5 照標記標好聲部、把標記從字幕移除。
    #   ★預設開★ 沒有標記的歌（獨唱歌）完全不受影響，所以開著沒有代價；
    #   關掉時歌詞一個字都不動（等於 2026-10-01 之前的行為）。
    auto_singer: bool = True
    # ★這首是合唱歌：歌詞沒標記的地方依聲音判斷聲部★（2026-10-01，§6.4.15 情況二）
    #   ★預設關★ 「是不是合唱歌」用聲音判斷不出來（獨唱歌也會被判出兩種聲音），
    #   使用者定案只看手動指定；而且每首多約 3.5 分鐘 GPU。需要 auto_singer 也開著。
    singer_from_audio: bool = False
    language: Literal["auto", "zh", "nan", "yue", "en", "ja", "ko"] = "auto"
    # ★不可以用 Literal 把主題釘死★（2026-09-09 使用者回報）
    #   樣式設定頁的「另存為自訂主題」會產生 `custom_xxx` 這種動態 id，
    #   Literal 只認得五個內建主題，於是主題**存進 YAML 了、卻套用不上去**
    #   （`POST /style` 直接被 pydantic 擋下，錯誤訊息還很嚇人）。
    #   合法性改由端點對 `all_themes()` 檢查；真的填了不存在的主題，
    #   `get_theme()` 本來就會退回 classic，不會炸。
    # ★製作前就確認好的歌手／歌名★（2026-09-15 使用者要求）
    #   §4.2 的第 4 層（使用者確認）原本只能在**跑完之後**補，而歌手歌名
    #   會影響 S5 的歌詞查詢、S7 的資訊卡、S8 的輸出檔名 —— 跑完才改，
    #   那三個階段都得重跑一次。讓它在送出製作時就能帶進來，S1 直接採用，
    #   後面每一步從頭就是對的。
    meta_title: str | None = None
    meta_artist: str | None = None
    theme: str = DEFAULT_THEME
    countdown: Literal["dots", "number", "off"] = "dots"
    # ★倒數結束到進歌之間留多久（ms）★（2026-09-18 使用者要求）
    #   0 ＝ 數完就進歌（KTV 標準）。使用者回報「倒數完非常快就出現歌詞，
    #   有點來不及反應」，所以開放調整。上限 5 秒 —— 再長就不像倒數了，
    #   而且會把提示燈推到上一句還在唱的時候（plan_countdowns 會擋掉）。
    countdown_lead_ms: int = Field(default=0, ge=0, le=5000)
    infocard: bool = True
    dual_line: bool = True
    # 純音訊來源的背景：內建樣式 id（見 app/core/bg_styles.py）或自訂圖片／影片路徑。
    # ★新做的歌預設「呼吸（明顯）」★（2026-10-04）舊工作區存的 motion／static 照舊。
    background: str = DEFAULT_BACKGROUND
    # ★畫面上要不要出現專輯封面★（2026-10-04 使用者要求：有些人只要單純的動態或
    #   靜態背景）。False ＝ 完全不含封面的任何東西：封面卡、黑膠的封面標籤拿掉，
    #   模糊襯底與配色漸層改用內建預設背景（見 app/core/backgrounds.plan）。
    show_cover: bool = True
    # ★背景配色★（2026-10-04 使用者要求「這些背景都是紅紫色系，請提供調色盤」）
    #   None ＝ 自動（取自封面的用封面本身的顏色，其他用內建配色）；
    #   2–3 個 "#rrggbb" ＝ 漸層的色 1→色 3，每一款背景都照它畫（見 bg_styles.PALETTES）。
    bg_colors: list[str] | None = None
    # 原片硬字幕處理（§4.3.5）。與 background 是兩回事：
    #   background 決定「純音訊來源要顯示什麼畫面」，
    #   hardsub    決定「有畫面的來源，它燒死的字幕要不要遮掉」。
    hardsub: Literal["keep", "band", "region", "full"] = "keep"
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 模糊範圍必須能調，因為字幕位置本來就因片而異 ★★（2026-09-14）     ║
    # ║                                                                      ║
    # ║ 原本只有 `config.yaml` 的全域 `hardsub_band_ratio: 0.30`。實測翁立友 ║
    # ║ 〈我問天〉官方 KTV 版：原片是 640x480 的老帶子，字幕落在畫面高度的   ║
    # ║ **69.6%–90%**，而 0.30 的模糊帶（再扣掉 40% 羽化）全模糊區只從 82%  ║
    # ║ 開始 —— 字幕上半整個沒遮到，成品上兩層字疊在一起。                  ║
    # ║                                                                      ║
    # ║ 這不是「預設值調錯」而是「本來就不該只有一個值」：新式 MV 的字幕壓   ║
    # ║ 在最底部，老 KTV 帶的字幕位置高得多。做成每首可調，CLI 與 Web UI     ║
    # ║ 都給得出來。None＝沿用 config 的全域預設。                          ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    hardsub_band_ratio: float | None = Field(default=None, ge=0.05, le=1.0)
    # ── 模糊的「強度」與「羽化」也開放單首調整（2026-09-18 使用者要求）──
    # ★這兩個本來就讀得到，只是沒有入口★ `s8_render` 一直是用
    #   `ho.get("hardsub_blur_sigma", …)`／`ho.get("hardsub_feather_ratio", …)`
    #   取值，而 `ho` 只來自 `config.yaml` 的 `render` 區段 —— 等於使用者
    #   改不到。加進 JobSpec 之後，`runner` 會像 band_ratio 一樣疊上去。
    # `sigma` 是 1080p 基準值，實際會隨輸出解析度等比縮放（見 s8_render）。
    #   老 KTV 帶的字又粗又白，24 常常糊不掉，要往上加。
    hardsub_blur_sigma: float | None = Field(default=None, ge=1.0, le=100.0)
    # 模糊帶**上緣**的羽化高度（佔帶高的比例）。★上緣一定要羽化★
    #   直接硬切會在畫面中央拉出一條水平接縫，看起來像壞掉而不是設計。
    hardsub_feather_ratio: float | None = Field(default=None, ge=0.0, le=0.9)
    # ── `region` 模式要模糊的矩形（2026-09-19）───────────────────────────
    # ★羽化哪幾邊不存在這裡★ 由 `s8_render.feather_edges` 依「這一邊有沒有
    #   貼著畫面邊緣」現算。存下來就會與拖動後的實際位置漂移 —— 使用者把
    #   框從畫面中央拖到貼邊，羽化設定卻還留在中央那個版本。
    # 空清單與 None 一樣代表「沒有框」，此時 region 等同 keep（不會退回
    # 整格模糊：那是使用者從沒要求過的破壞性結果）。
    hardsub_regions: list[HardsubRegion] | None = None
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 做到「可以預覽」就停（2026-09-19 使用者要求）★★                   ║
    # ║                                                                      ║
    # ║ 燒字幕是逐幀重新編碼 —— 實測 12 分 04 秒的片要 96 秒。而第一次製作   ║
    # ║ 完成的當下，使用者根本還沒開始調字幕，那一次壓制幾乎一定會被下一次   ║
    # ║ 「套用並重壓」取代。                                                 ║
    # ║                                                                      ║
    # ║ `True` 時 S8 只產預覽底片（854×480、不燒字幕、不套模糊，實測 28.6s），║
    # ║ 使用者調完字幕樣式與時間軸後再按「產生成品」。                       ║
    # ║                                                                      ║
    # ║ ★這是每首歌自己的狀態，不是全域設定★ 全域的那個在設定頁（prefs），   ║
    # ║ 建立工作時帶進來；之後這首歌要不要出片是它自己的事，改它只重跑 S8。  ║
    # ║ 預設 False ＝ 與 2026-09-19 之前完全相同的行為。                     ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    stop_at_preview: bool = False
    separator_model: str | None = None
    # ── 主唱／和聲再分離（§4.4.3，2026-10-10，參考 karaoke-gen）────────────
    # 把 S3 的人聲軌再拆成主唱與和聲（pipeline/backing.py，結果快取兩邊共用）。
    # ★伴奏保留和聲★ 台灣 KTV 的伴奏通常留著和聲；S3 的伴奏把人聲全拿掉了。
    #   預設關 ＝ 與改版前完全相同的伴奏。改它只重跑 S4 之後（不碰任何對齊結果）。
    keep_backing: bool = False
    # 和聲要靜音的時段（時間軸頁設定）。只在 keep_backing 開著時生效；改了只重做伴奏
    backing_mute: list[BackingMute] = Field(default_factory=list)
    # ★用主唱對齊★ 對齊與人聲偵測只聽主唱，不被前奏、副歌的和聲騙（§4.4.3 的實測）。
    #   改它要重跑 S6 —— ★時間軸頁手動調過的時間會被重新對齊蓋掉★（與換對齊器相同）。
    align_on_lead: bool = False
    asr_model: str | None = None
    aligner_model: str | None = None
    extras: list[str] = Field(default_factory=lambda: ["lrc"])
    overwrite: bool = False
    # ── 樣式設定頁（§7.3 區塊 A）的單首樣式覆寫 ──────────────────────────
    # ★只覆寫這一首，不寫進全域主題清單★ 「另存為跨歌可重用的自訂主題」
    #   是另一個功能（1c），需要新的儲存位置與 /api/themes 改動。
    theme_overrides: dict[str, Any] | None = None
    karaoke_tag: Literal["kf", "k"] = "kf"
    fade_in_ms: int = 300
    fade_out_ms: int = 300
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 字縫接起來的門檻（ms）★★（2026-09-23 使用者回報「斷斷續續」）    ║
    # ║                                                                      ║
    # ║ 同一行裡，兩個字之間的空白短於這個值 → 掃字直接接過去、不停頓；     ║
    # ║ 等於或長於它 → 照舊停下來（那是真的換氣）。0 ＝ 關閉。              ║
    # ║                                                                      ║
    # ║ ★200 是量出來的★〈知否知否〉的字縫分成兩群：139 個短於 200ms        ║
    # ║   （中位數 60ms，對齊器留下的縫），12 個 ≥ 250ms（全是真的斷句）。    ║
    # ║   門檻落在 150–250 之間結果都一樣，取中間。                          ║
    # ║ ★這是每首歌自己的設定★ 慢歌的換氣可能更短、快歌的字縫可能更長，     ║
    # ║   所以跟掃字模式、淡入淡出一樣掛在 JobSpec，不進主題。               ║
    # ║ ★舊的 job.json 沒有這個欄位 → 讀進來就是 200★ 等於既有的歌下次跑 S7 ║
    # ║   就會自動套用 —— 這正是要的（使用者要的就是「不要再斷斷續續」）。   ║
    # ║                                                                      ║
    # ║ 上限 1000：再長就會把真的換氣也接起來，掃字拖著跨過一段沒人唱的空白 ║
    # ║ （karaoke.py 陷阱② 說的那種）。實作見 `build_karaoke_tokens`。       ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    word_bridge_ms: int = Field(default=200, ge=0, le=1000)

    @field_validator("bg_colors", mode="before")
    @classmethod
    def _normalize_bg_colors(cls, v: Any) -> Any:
        """背景配色一律整理成小寫的 "#rrggbb"（2–3 個），格式不對就擋下來。

        ★在 JobSpec 這一層檢查★ 製作頁、樣式設定頁、CLI 三條路都會經過這裡 ——
          亂寫的顏色若一路放到 S8，會在壓了一分鐘之後才炸。
        """
        from app.core.bg_styles import normalize_colors  # noqa: PLC0415
        return normalize_colors(v)


# ── 重新送出既有的歌：以工作區的 spec 為底（§4.1 續跑規則第 5 條）────────────
#
# 每一次送出都以「這一次」為準、不屬於這首歌的欄位。沿用舊值反而是錯的：
#   input_ref  S1 這一次實際吃進來的來源。本機檔案搬過家（同一個 SHA256，
#              所以落在同一個工作區）時舊路徑可能已經不存在 —— 記著舊的，
#              之後 `--render-only` 在展開輸入時就會「找不到」。
#   overwrite  「這一次准不准覆蓋既有成品」，不是歌的屬性。沿用上次的值
#              等於替使用者做了決定（與 cli.merge_render_only 同一個理由）。
PER_RUN_FIELDS: frozenset[str] = frozenset({"input_ref", "overwrite"})

# 歌詞「內容」的兩個欄位 —— 只要這一次給了其中一個，兩個就一起換。理由見
# merge_spec 的方框②。`lyrics_source` 刻意不在這一組裡（見同一個方框）。
LYRICS_CONTENT_FIELDS: frozenset[str] = frozenset({"lyrics_text", "lyrics_file"})


def merge_spec(base: JobSpec, built: JobSpec, given: Iterable[str]) -> JobSpec:
    """以既有工作區的 `base` 為底，只換上 `built` 裡「這一次明確給了」的欄位。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼需要這一步 ★★（2026-09-24 發現，2026-09-25 修正）           ║
    ║                                                                      ║
    ║ 入口（製作頁、CLI）組出來的 JobSpec 只填了**它自己有的欄位**，其餘   ║
    ║ 都是 JobSpec 的預設值。對一首新歌這完全正確；但對**已經有工作區的歌**║
    ║ 原本是 `apply_spec_change()` 把整份 spec 換掉 —— 於是入口沒有的欄位 ║
    ║ 全部被打回預設值，而且不報任何錯：                                   ║
    ║                                                                      ║
    ║   · `theme_overrides`（樣式設定頁調的字型、字級、顏色、描邊、資訊卡  ║
    ║     版面…）→ 變成 None，S7 跟著重設，**沒存成主題就永遠回不來**      ║
    ║   · `karaoke_tag`／`fade_*`／`word_bridge_ms`／`countdown_lead_ms`   ║
    ║   · `hardsub_band_ratio`／`_blur_sigma`／`_feather_ratio`／`_regions`║
    ║   · `meta_title`／`meta_artist`、貼上的 `lyrics_text`、              ║
    ║     `stop_at_preview`（產生過成品的歌又被改回「停在預覽」）          ║
    ║                                                                      ║
    ║ 觸發方式只是「在製作頁選了一首做過的歌、再按一次開始製作」。         ║
    ║ CLI 的 `--render-only` 早就踩過同一類錯（見 cli.merge_render_only），║
    ║ 這裡把那套規則抽成共用的：**底是工作區的 spec，只有給了的才換**。    ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 兩個不能逐欄照搬的例外 ★★                                         ║
    ║                                                                      ║
    ║ ① `theme_overrides` 逐鍵合併，不整份取代                             ║
    ║   它是一包「單首的樣式覆寫」。入口給的永遠只是其中幾個鍵（CLI 的     ║
    ║   `--infocard-pos` 只帶 `infocard_pos`）—— 整份取代的話，給一個鍵    ║
    ║   就把其他幾十個調好的值一起洗掉。★要清掉覆寫走樣式設定頁的         ║
    ║   「回復成預設」★（`/style` 端點寫的是完整 spec，不經過這裡）。      ║
    ║                                                                      ║
    ║ ② `lyrics_text`／`lyrics_file` 是一組，給了一個就兩個一起換          ║
    ║   S5 的規則是**貼上的文字優先於歌詞檔**。逐欄照搬的話：這一次選了    ║
    ║   新的歌詞檔（只給 lyrics_file），上一次貼的文字卻被沿用下來 ——      ║
    ║   **S5 會用舊文字、完全不看剛選的檔案**，而且不報錯。                ║
    ║   ★`lyrics_source` 不在這一組★ 只換來源（例如切到 AI 聽寫）時，     ║
    ║   舊的歌詞內容留著無害（auto／asr 根本不讀它），日後切回「自備」     ║
    ║   還用得到；清掉它反而是不可逆的損失。                                ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ★刻意不做「換了主題就清掉覆寫」★ 樣式設定頁點主題卡片時會清（那是
      使用者當場點的），但製作頁的主題欄是**表單目前的狀態** —— 分不出是
      刻意改的，還是頁面預設值剛好跟這首歌不同。留著可以回頭（在製作頁
      選回原主題即可），清掉就永遠回不來。

    `given` 是 JobSpec 的欄位名。打錯字直接拋 ValueError —— 靜靜忽略的話，
    那個欄位會被「沿用」，使用者改了卻沒有任何反應（本專案反覆踩過的那種錯）。
    """
    fields = set(given) | PER_RUN_FIELDS
    unknown = sorted(fields - set(JobSpec.model_fields))
    if unknown:
        raise ValueError(f"不是 JobSpec 的欄位：{unknown}")
    if fields & LYRICS_CONTENT_FIELDS:                     # 例外 ②
        fields |= LYRICS_CONTENT_FIELDS
    update = {f: getattr(built, f) for f in fields}
    if "theme_overrides" in fields:                        # 例外 ①
        merged = {**(base.theme_overrides or {}), **(built.theme_overrides or {})}
        update["theme_overrides"] = merged or None
    # ★deep=True★ 沿用下來的 dict／list（theme_overrides、hardsub_regions…）
    #   不可以跟工作區原本那份 spec 共用同一個物件 —— 共用的話，之後任何
    #   就地修改都會同時改到兩邊，apply_spec_change() 比對新舊時就看不出差異。
    return base.model_copy(update=update, deep=True)


class StageState(BaseModel):
    status: StageStatus = StageStatus.PENDING
    started_at: str | None = None
    finished_at: str | None = None
    elapsed_s: float | None = None
    artifacts: list[str] = Field(default_factory=list)
    error: str | None = None
    retry_count: int = 0
    meta: dict[str, Any] = Field(default_factory=dict)


class JobWarning(BaseModel):
    """一則整首層級的警告，連同「是哪個階段發的」一起記。

    ★為什麼要記來源階段★（2026-09-13 修正）
    重設階段時必須清掉**該階段**的舊警告，否則畫面上會同時掛著
    「40/315 信心度偏低」與「212/315 信心度偏低」兩則互相矛盾的訊息。
    但舊版是 `warnings = []` 一次全清，連不會重跑的階段一起清掉 ——
    改個字幕顏色只重設 S7–S9，S6 的對齊品質警告卻跟著消失，而 S6
    已經 done 不會再執行，那則警告**永遠回不來**。
    """
    stage: str = ""          # 產生它的階段；"" = 來源不明（舊 job.json）
    message: str


class Job(BaseModel):
    """`job.json` 的完整內容（§4.1）。"""
    schema_version: int = 1
    job_id: str
    song_id: str
    work_dir: str
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    spec: JobSpec
    current_stage: str | None = None
    stages: dict[str, StageState] = Field(default_factory=dict)
    warnings: list[JobWarning] = Field(default_factory=list)
    output: str | None = None
    # ★🎹 打點對齊：使用者按過「完成打點」了沒有★（2026-10-02，§6.4.18）
    #   選了打點對齊的歌，管線在 S6 之前停下來等打點；按下「完成打點」才設成 True、
    #   續跑 S6（AI 依打點對齊）→ S7 → S8。之後 S6 因為換模型等原因重跑時不會再停。
    #   ★S5 重設時一起清掉★（JobStore._reset）—— 歌詞換了，舊的打點就對不上了。
    #   放在 Job 不放在 JobSpec：它是這首歌的「進度」，不是設定（放進 spec 會讓
    #   merge_spec／apply_spec_change 把它當參數變更處理）。
    tap_done: bool = False

    @field_validator("warnings", mode="before")
    @classmethod
    def _accept_legacy_warnings(cls, v: Any) -> Any:
        """舊 job.json 的 warnings 是純字串陣列，載入時補成物件（來源標空）。

        ★既有工作區不能因為改了型別就載不進來★ 專案工作區裡有七首歌的
        job.json 是舊格式，硬改型別會讓它們全部 ValidationError 開不了。
        """
        if isinstance(v, list):
            return [{"stage": "", "message": w} if isinstance(w, str) else w
                    for w in v]
        return v

    def path(self) -> Path:
        return Path(self.work_dir) / "job.json"


# ── lyrics.json：逐字時間軸的唯一真實來源（§4.6.2）────────────────────────
#
# Web UI 編輯它、ASS 從它生成、重壓只讀它。整個專案的核心資料格式。


class Word(BaseModel):
    text: str
    start_ms: int = 0
    end_ms: int = 0
    # 對齊信心度 0–1。門檻見 config.yaml 的 alignment.low_confidence_threshold
    confidence: float = 0.0
    # ★使用者手動調整過的字。重跑對齊時必須保留，不得覆蓋★（§4.7）
    locked: bool = False
    singer: str | None = None   # 單字級聲部覆蓋（§8.5）


class SingerPart(BaseModel):
    """一行歌詞裡的一段，與它的聲部（`Line.singer_parts`）。"""
    text: str
    singer: str | None = None


class Line(BaseModel):
    index: int
    start_ms: int = 0
    end_ms: int = 0
    singer: str | None = None
    text: str
    words: list[Word] = Field(default_factory=list)
    # ★一行裡換人唱的段落★（2026-10-01，§6.4.14）歌詞寫成
    #   「(女)為何你不懂 (男)別說我不懂」時，S5 還沒有逐字，只能先記下「哪一段
    #   是誰」；S6 產生逐字後由 `singer_marks.apply_parts_to_words` 補上每個字的
    #   `word.singer`。整行同一個聲部時是空的（用 `singer` 就夠）。
    # ★時間軸頁手動標過聲部就清掉★ 否則重跑 S6 會把使用者標的蓋回去。
    singer_parts: list[SingerPart] = Field(default_factory=list)
    # ★這一行的聲部是「依聲音判斷」標上去的★（2026-10-01，§6.4.15 情況二）
    #   重跑 S6 時這種行會先清掉再重新判斷；使用者關掉這個功能時也靠它清乾淨。
    #   ★時間軸頁手動標過就改回 False★ 之後不會再被聲音判斷蓋掉。
    singer_by_audio: bool = False
    # ★逐句打點：使用者在這一句開頭按下的時間（已扣掉延遲補償）★（2026-10-02，§6.4.18）
    #   字幕時間軸頁的「🎹 打點模式」寫進來；S6 的打點對齊（或「對齊已打點的
    #   句子」）拿它當這一句的錨點，句子裡每個字的時間仍交給對齊模型。
    #   ★這個欄位是持久的約束★ 之後每次重跑 S6，跟打點差超過 0.3 秒的句子
    #   都會依它重對（不會被整首對齊蓋回去）；使用者指定「重打這一句」的才會
    #   連字一起鎖定（見 s6_align.run_taps）。None ＝ 這一句沒有逐句打點。
    tap_start_ms: int | None = None

    @property
    def has_timing(self) -> bool:
        return self.end_ms > self.start_ms


class Gap(BaseModel):
    """無人聲區間。S5 依行級錨點初判，S6 用 VAD refine（§4.7）。"""
    start_ms: int
    end_ms: int
    duration_ms: int
    type: Literal["intro", "interlude", "outro"]
    countdown: bool = False


class Singer(BaseModel):
    id: str
    label: str
    theme_style: str


class LyricsSource(BaseModel):
    type: str                       # lrclib | mojim | kkbox | netease | manual | asr
    matched_by: str | None = None
    opencc_applied: bool = False
    # ★有無行級時間錨點★ —— 這是 S6 對齊品質的最大槓桿（§6.4）
    had_line_anchors: bool = False
    had_word_anchors: bool = False  # 增強型 LRC，有的話可完全跳過 S6（§4.6 B）
    candidates_considered: int = 0


class SongInfo(BaseModel):
    title: str = ""
    artist: str = ""
    lyricist: str = ""              # 非必填（§4.2）
    composer: str = ""              # 非必填
    album: str = ""
    language: str = "auto"


class EditState(BaseModel):
    updated_at: str = Field(default_factory=now_iso)
    manual_edit_count: int = 0
    is_draft: bool = False


class LyricsDoc(BaseModel):
    """`lyrics.json` 的完整內容。"""
    schema_version: int = 1
    song: SongInfo = Field(default_factory=SongInfo)
    source: LyricsSource
    duration_ms: int = 0
    singers: list[Singer] = Field(default_factory=list)
    lines: list[Line] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)
    edit_state: EditState = Field(default_factory=EditState)

    @property
    def has_line_timing(self) -> bool:
        return any(l.has_timing for l in self.lines)

    @property
    def has_word_timing(self) -> bool:
        return any(w.end_ms > w.start_ms for l in self.lines for w in l.words)


DEFAULT_SINGERS: list[Singer] = [
    Singer(id="M", label="男聲", theme_style="singer_male"),
    Singer(id="F", label="女聲", theme_style="singer_female"),
    Singer(id="MF", label="合唱", theme_style="singer_duet"),
]
