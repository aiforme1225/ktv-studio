"""入口 A：命令列（規格書 §3.1）。

Skill 內部呼叫的就是這支：`uv run python -m app.cli ...`

★父行程鐵則★（§9.1.2）
本模組**永遠不得 import torch，也不得載入任何模型**。父行程一旦建立
CUDA context，那 300–600 MB 就常駐到程式關閉為止，子行程隔離機制的
全部價值當場歸零。GPU 工作一律經 gpu_worker 派到子行程。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

# ★必須在任何 print 之前★（§3.1）
# Windows 主控台預設 cp950，印不出許多常用符號 —— 實測光是 U+2212（−）
# 就會拋 UnicodeEncodeError 直接中斷程式，而且往往是在跑完幾分鐘的
# AI 運算之後才炸在最後一行輸出。ktv-studio.bat 的 chcp 65001 只保護 Web UI
# 路徑，使用者直接下 `uv run python -m app.cli` 完全繞過它。
for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

from app.core import config
from app.core.jobstore import awaiting_tap  # noqa: E402
from app.core.lyrics.manual import SIDECAR_EXT, find_sidecar
from app.core.pipeline.s1_ingest import collect_inputs  # noqa: E402
from app.core.models import (  # noqa: E402
    FAST_MODE_SKIPPED, STAGE_ORDER, JobSpec, StageStatus, merge_spec)

# `--dry-run` 用的階段中文說明。★純顯示用★ 實際會跑哪些階段由 runner
# 依相依閉包決定，這裡只是讓使用者看得懂 S1–S9 各是什麼。
_STAGE_LABELS: dict[str, str] = {
    "S1_ingest": "匯入來源（線上連結先下載）",
    "S2_visual": "背景視覺（純音訊才需要）",
    "S3_separate": "人聲分離（GPU，最耗時）",
    "S4_loudness": "響度處理",
    "S5_lyrics": "取得歌詞",
    "S6_align": "逐字對齊（GPU）",
    "S7_ass": "產生 ASS 字幕",
    "S8_render": "壓制輸出",
    "S9_cleanup": "清理收尾",
}
from app.core.ass.themes import DEFAULT_THEME  # noqa: E402
from app.core.bg_styles import DEFAULT_STYLE as DEFAULT_BACKGROUND  # noqa: E402
from app.core.bg_styles import PALETTES as BG_PALETTES  # noqa: E402
from app.core.bg_styles import STYLES as BG_STYLES  # noqa: E402
from app.core.pipeline.runner import Pipeline  # noqa: E402

def _theme_choices() -> list[str]:
    """內建 ＋ 使用者自訂的主題 id。

    自訂主題檔壞掉或不存在時只回內建的，不要讓 `--help` 都跑不起來。
    """
    try:
        from app.core.ass.themes import all_themes  # noqa: PLC0415
        return list(all_themes())
    except Exception:  # noqa: BLE001
        return [DEFAULT_THEME, "classic", "karaoke_blue", "minimal", "neon"]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ktv", description="KTV 卡拉OK 影片自動產生工具",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--input", action="append", metavar="PATH|URL",
                   help="檔案、資料夾或線上影片連結，可重複指定")
    p.add_argument("--mode", choices=["fast", "full"], default="full",
                   help="fast=極速雙音軌（不燒字幕）／full=完整 KTV")
    p.add_argument("--profile", choices=["speed", "balanced", "flagship"], default="balanced")
    p.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto",
                   help="運算裝置：auto=有 GPU 就用（預設）／"
                        "cuda=強制 GPU，沒有就報錯／cpu=強制 CPU（慢很多，但不吃顯存）")
    p.add_argument("--output", default=None, metavar="DIR")
    p.add_argument("--container", choices=["mkv", "mp4"], default="mkv")
    # ★預設 None 而不是 instrumental_first★ 與 --word-bridge 同一個理由：
    #   內建值只寫在 JobSpec 一處，這裡不抄第二份。
    p.add_argument("--track-order", choices=["instrumental_first", "original_first"],
                   default=None,
                   help="成品兩條音軌誰在前：instrumental_first=第一條純伴奏（內建）／"
                        "original_first=第一條原始音軌。第一條會設為預設播放")
    # ★預設 None★ 內建值（source＝跟原片一樣）只寫在 JobSpec 一處
    p.add_argument("--resolution", choices=["source", "720p", "1080p", "1440p", "4k"], default=None,
                   help="成品解析度：source=跟原片一樣（內建；完整 KTV 至少 1080p、最高 4K；"
                        "純音訊來源 1080p）。超過 1080p 的成品壓成 HEVC（4K 電視的標準格式）")
    # 線上影片的下載畫質（2026-10-08）。★預設 None★ 內建值只寫在 JobSpec 一處
    #   （1080）。CLI 不讀設定頁的「預設下載畫質」—— 與停在預覽同一個理由：
    #   自動化不該被一個看不見的偏好檔左右。
    p.add_argument("--download-kind", choices=["video", "audio"], default=None,
                   help="線上影片下載什麼：video=影片（內建）／audio=只下載音樂"
                        "（畫面改用背景樣式合成，與 mp3 相同）")
    p.add_argument("--download-quality",
                   choices=["best", "2160", "1440", "1080", "720", "480", "360"], default=None,
                   help="線上影片的下載畫質：best=影片最高畫質；數字=不超過這個高度的最高畫質"
                        "（內建 1080）。1080 以下拿得到 H.264；更高的 YouTube 影片只有 VP9，"
                        "模式一（影像直通）的成品在電視、手機上可能播不出來。"
                        "做過的連結換畫質只重抓影片、不重跑 AI")
    p.add_argument("--lyrics-source", choices=["auto", "manual", "asr"], default="auto")
    p.add_argument("--lyrics-file", default=None)
    # 與 --infocard 同一種寫法（on/off）。預設開 —— 沒有標記的歌完全不受影響
    p.add_argument("--auto-singer", choices=["on", "off"], default="on",
                   help="合唱歌曲自動標記聲部：歌詞寫了「男：」「(女)」「合：」的，"
                        "照標記標好聲部並從字幕移除標記（預設 on；off＝歌詞原樣不動）")
    # ★預設 off★ 聲音判斷不出「是不是合唱歌」，由使用者指定（§6.4.15）
    p.add_argument("--singer-from-audio", choices=["on", "off"], default="off",
                   help="這首是合唱歌：歌詞沒有標記的行，依聲音判斷男聲／女聲／合唱"
                        "（用聲紋挑出這首歌較準的男女聲分離模型來判斷，約八到九成準；每首約多 3.5 分鐘，"
                        "模型共約 1 GB，要先在設定頁下載）。需要 --auto-singer on")
    p.add_argument("--language", choices=["auto", "zh", "nan", "yue", "en", "ja", "ko"],
                   default="auto", help="nan=台語。auto 偵測不到台語，見規格書 §6.3.1")
    # ★choices 要含自訂主題★ 寫死五個內建的話，使用者在樣式設定頁存好的主題
    #   從 CLI 就叫不出來（argparse 會直接拒絕，訊息還看不出原因）。
    p.add_argument("--theme", default=DEFAULT_THEME,
                   choices=_theme_choices(),
                   help="karaoke_blue=傳統卡拉OK 白字藍邊；自訂主題見 主題/自訂主題.yaml")
    p.add_argument("--countdown", choices=["dots", "number", "off"], default="dots")
    p.add_argument("--countdown-lead", type=int, default=None, metavar="0-5000",
                   help="倒數數完之後，再過幾毫秒才進歌（預設 0 ＝ 數完就唱）。"
                        "覺得「倒數完來不及反應」時調大，例如 800")
    # ★預設 None 而不是 200★ 沒給就交給 JobSpec 的預設值（唯一來源），
    #   `--render-only` 時也才分得出「沒給」與「給了 200」。
    p.add_argument("--word-bridge", type=int, default=None, metavar="0-1000",
                   help="同一行裡，兩個字之間的空白短於這個長度（毫秒）時，掃字直接"
                        "接過去不停頓（預設 200；0 ＝ 關閉，每個縫都停）。"
                        "掃字看起來斷斷續續時調大，真的換氣也被接起來時調小")
    p.add_argument("--infocard", choices=["on", "off"], default="on")
    # ★預設 None 而不是 bottom★ 位置現在是**主題**的欄位（見 themes.Theme），
    #   給了預設值的話，沒指定這個旗標時也會覆寫掉主題自己設的位置。
    p.add_argument("--infocard-pos", choices=["top", "middle", "bottom", "top_left", "top_right"],
                   default=None,
                   help="前奏資訊卡放哪裡（不指定＝用主題的設定，內建主題是 "
                        "bottom）。middle 是舊行為，會蓋住 MV 主體；top_left／top_right "
                        "放左上／右上角（前奏短、要跟歌詞同時出現時用）")
    # 前奏太短也照樣顯示資訊卡（2026-10-12）。★預設 None★ 理由同 --infocard-pos：它是主題的欄位
    p.add_argument("--infocard-always", choices=["on", "off"], default=None,
                   help="前奏太短（扣掉倒數燈不到 2.5 秒）時也照樣顯示資訊卡：從開頭顯示"
                        "「最長顯示」那麼久，會跟歌詞同時出現，建議搭配 --infocard-pos top_left")
    # 樣式名單只在 app/core/bg_styles.py 定義一次，說明文字由它組出來（2026-10-04 起 13 款）
    p.add_argument("--background", default=DEFAULT_BACKGROUND,
                   help="純音訊來源的背景：內建樣式 "
                        + "、".join(f"{s['id']}（{s['label']}）" for s in BG_STYLES)
                        + f"，或自訂圖片／影片的路徑（預設 {DEFAULT_BACKGROUND}）")
    p.add_argument("--bg-colors", default=None, metavar="色1,色2[,色3]|預設組",
                   help="背景配色：2–3 個 #rrggbb（逗號分隔，漸層的色 1→色 3），或預設配色組 "
                        + "、".join(f"{x['id']}（{x['label']}）" for x in BG_PALETTES)
                        + "；auto＝自動（取自封面的用封面的顏色）。不指定＝沿用這首的設定")
    # ★新的歌預設 off★（2026-10-11 使用者要求，與製作頁一致）。做過的歌沒給這個參數時沿用
    #   它自己存的值（explicit_options／merge_spec），不受這個預設影響。JobSpec 的預設仍是顯示 ——
    #   2026-10-04 之前的 job.json 沒有這個欄位，讀進來要維持當時的畫面。
    p.add_argument("--show-cover", choices=["on", "off"], default="off",
                   help="畫面上要不要出現專輯封面（預設 off；on＝畫面中間疊一張正方形封面，"
                        "部分背景也取自封面；做過的歌不指定＝沿用這首的設定）")
    p.add_argument("--hardsub", choices=["keep", "band", "region", "full"], default="keep",
                   help="原片燒死的字幕怎麼處理："
                        "keep=原樣不動（預設）；"
                        "band=只模糊底部字幕帶，畫面主體保持清晰（推薦）；"
                        "region=只模糊指定的矩形，見 --hardsub-region；"
                        "full=整格模糊，KTV 傳統背景")
    # ★字幕位置因片而異，所以這個要能逐首調★（2026-09-14）
    #   實測老 KTV 帶的字幕在畫面高度 69.6%–90%，全域預設 0.30 遮不到。
    p.add_argument("--hardsub-band", type=float, default=None, metavar="0.05-1.0",
                   help="band 模式模糊畫面底部的比例（預設讀 config.yaml 的 "
                        "hardsub_band_ratio）。字幕位置偏高的老 KTV 帶要調大，"
                        "例如 0.45；只影響 S8，重壓約 90 秒")
    # ★強度與羽化原本只有 Web UI 調得到★（2026-09-19 補）樣式設定頁在
    #   v3.24 就開放這兩個了，CLI 這側一直沒有 —— 實測《屋頂》這種老 KTV 帶
    #   的紅色描邊字，內建 sigma 24 糊完仍留下一條明顯的橘紅色塊。
    p.add_argument("--hardsub-sigma", type=float, default=None, metavar="1-100",
                   help="模糊強度（1080p 基準的高斯 sigma，預設讀 config.yaml 的 "
                        "hardsub_blur_sigma＝24）。老帶子的字又粗又艷，"
                        "糊不掉就加到 35–45")
    p.add_argument("--hardsub-feather", type=float, default=None, metavar="0-0.9",
                   help="邊緣羽化佔該邊長度的比例（預設 0.40）。"
                        "★一定要留★ 設 0 會在畫面中間拉出一條硬邊")
    # ★有些片的字根本不在底部★（2026-09-19）實測〈可惜沒如果〉官方 MV
    #   把歌詞直排在畫面左側，底部橫帶怎麼調都碰不到。
    p.add_argument("--hardsub-region", action="append", default=None,
                   metavar="x,y,w,h[@開始-結束]",
                   help="region 模式要模糊的矩形，座標以 1920x1080 為基準"
                        "（實際輸出會等比縮放）。可重複指定多個，例如左側直排"
                        "歌詞：--hardsub-region 0,0,320,1080。加 @開始-結束 只在那段時間"
                        "模糊（秒或 分:秒，可只寫一邊），例如 --hardsub-region 0,800,1920,280@1:05-1:20")
    # ★兩個入口要對等★（CLI／Web UI）Web UI 的這個開關在設定頁（會記住），
    #   CLI 則是每次明講 —— 自動化腳本不該被一個看不見的偏好檔左右。
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 一定要有反向旗標，不能只有 --stop-at-preview ★★（2026-09-19）     ║
    # ║                                                                      ║
    # ║ `--render-only` 會沿用工作區既有的 spec（見 main() 的方框），而      ║
    # ║ `stop_at_preview` 也在沿用清單裡 —— 於是一首「停在預覽」的歌，      ║
    # ║ 用 CLI **永遠出不了片**：不給旗標會被還原成 True，給了更是 True。    ║
    # ║ 症狀是「按了重壓卻只是又產一次預覽底片」。                           ║
    # ║                                                                      ║
    # ║ 兩個 action 共用同一個 dest，所以 `explicit_options()`（看 dest）    ║
    # ║ 認得出「使用者明確給了 --render-final」，不會再去還原既有的值。      ║
    # ║ Web UI 那邊對應的是「產生成品」按鈕（render 端點的 final:true）。    ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    sp = p.add_mutually_exclusive_group()
    sp.add_argument("--stop-at-preview", dest="stop_at_preview",
                    action="store_true", default=False,
                    help="做到「可以預覽」就停：只產 854x480 的預覽底片"
                         "（不燒字幕、不套原片字幕模糊），不壓成品。"
                         "調完字幕樣式與時間軸後，再用 --render-only --render-final 出片。"
                         "純音訊來源與模式一沒有優化空間，會自動照常跑完")
    sp.add_argument("--render-final", dest="stop_at_preview", action="store_false",
                    help="產生成品：把這首的「停在預覽」關掉並壓出可播的檔案。"
                         "多半與 --render-only 一起用")
    p.add_argument("--separator-model", default=None)
    # 主唱／和聲再分離（§4.4.3）。與 --auto-singer 同一種寫法（on/off）。
    #   兩個都要先在設定頁下載「主唱／和聲分離」模型（約 900 MB）
    p.add_argument("--keep-backing", choices=["on", "off"], default="off",
                   help="伴奏保留和聲（台灣 KTV 伴奏的常見做法；預設 off＝伴奏不含任何人聲）。"
                        "改了只重做伴奏，歌詞與時間不動")
    p.add_argument("--backing-mute", default=None, metavar="起-訖,起-訖",
                   help="和聲要靜音的時段（秒），例如 30.5-35,80-82；只在 --keep-backing on 時生效。"
                        "給空字串清掉全部")
    p.add_argument("--align-on-lead", choices=["on", "off"], default="off",
                   help="對齊時只聽主唱，不被和聲騙（改了會重新對齊，時間軸頁手動調過的會被蓋掉）")
    p.add_argument("--asr-model", default=None)
    p.add_argument("--aligner-model", default=None)
    p.add_argument("--extras", default="lrc", help="附加輸出，逗號分隔：mp3,lrc,ass")

    dual = p.add_mutually_exclusive_group()
    dual.add_argument("--dual-line", dest="dual_line", action="store_true", default=True)
    dual.add_argument("--single-line", dest="dual_line", action="store_false")

    res = p.add_mutually_exclusive_group()
    res.add_argument("--resume", dest="resume", action="store_true", default=True,
                     help="從斷點續跑（預設）")
    res.add_argument("--no-resume", dest="resume", action="store_false",
                     help="忽略既有狀態，整首重跑")

    p.add_argument("--overwrite", action="store_true", help="覆蓋既有輸出（預設跳過）")
    p.add_argument("--render-only", metavar="SONG_ID", default=None,
                   help="只重壓，跳過所有 AI 階段。值為工作區目錄名")
    p.add_argument("--dry-run", action="store_true", help="只印出將執行的階段，不實際執行")
    return p


def label_of(ref: str) -> str:
    """批次進度行要顯示的名稱。URL 太長，只留最後一段。"""
    from app.core.pipeline.download import is_url  # noqa: PLC0415
    return ref if not is_url(ref) else (ref[:70] + "…" if len(ref) > 70 else ref)


def log_failure(src: Path, message: str) -> None:
    """把批次中的失敗記到全域日誌（§9.3）。

    每行一筆 JSON，方便日後 Web UI 的批次佇列頁直接讀取列表。
    寫日誌本身失敗不該影響批次，所以吞掉例外。
    """
    import json
    from datetime import datetime
    try:
        logs = config.path_of("logs_dir")
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / "failures.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(
                {"time": datetime.now().isoformat(timespec="seconds"),
                 "source": str(src), "error": message}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def resolve_lyrics_file(a: argparse.Namespace, media: Path,
                        batch: bool) -> tuple[str | None, str | None]:
    """決定這一首要用哪份歌詞檔。回傳 (路徑, 要印給使用者看的說明)。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 批次不可整批共用同一個 --lyrics-file ★★（2026-09-05 修正）        ║
    ║                                                                      ║
    ║ 原本 `spec_from_args()` 一律把 `a.lyrics_file` 塞進每一首的 JobSpec  ║
    ║ —— 丟十首歌進去，十首都拿同一份歌詞。而且**不會報錯**：對齊器會      ║
    ║ 硬把 A 首的歌詞貼到 B 首的人聲上，產出一支看起來正常、字卻全錯的     ║
    ║ 成品。批次模式的核心用途（丟一整個資料夾隔天回來收）因此形同虛設。  ║
    ║                                                                      ║
    ║ 正解是**同名配對**：`某首歌.mp4` 配 `某首歌.lrc`（見                 ║
    ║ `manual.find_sidecar`）。`--lyrics-file` 保留給單首使用。            ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    if a.lyrics_source != "manual":
        return None, None
    if a.lyrics_file:
        return a.lyrics_file, None

    side = find_sidecar(media)
    if side is None:
        raise ValueError(
            f"找不到「{media.stem}」的歌詞檔。請在同一個資料夾放一份同名的 "
            f"{'／'.join(SIDECAR_EXT)}，或改用 --lyrics-source auto（線上搜尋）"
            f"／--lyrics-source asr（AI 聽寫）")
    return str(side), f"歌詞檔：{side.name}"


def explicit_options(argv: list[str] | None) -> set[str]:
    """回傳使用者在命令列上**明確指定**的選項（dest 名稱的集合）。

    ★為什麼不能直接看 args 的值★ argparse 填完預設值之後，
    「使用者沒給」與「使用者剛好給了跟預設值一樣的東西」長得一模一樣。
    這裡另外用一個把 default 全設成 SUPPRESS 的 parser 解析一次 ——
    沒出現在結果裡的，就是使用者沒給的。

    兩條路都需要這個資訊，都是為了「沿用工作區既有的設定，而不是被命令列
    的預設值覆蓋」：`--render-only`（見 main() 的說明），以及對已經有
    工作區的歌**一般重跑**（2026-09-25，見 spec_fields_from_args）。
    """
    aux = build_parser()
    for action in aux._actions:
        action.default = argparse.SUPPRESS
    try:
        return set(vars(aux.parse_args(argv)))
    except SystemExit:          # 理論上到不了 —— 外層已經成功解析過一次
        return set()


def _hardsub_regions_from(a: argparse.Namespace) -> list[dict[str, float]] | None:
    """`--hardsub-region x,y,w,h`（可重複）→ JobSpec 的矩形清單。

    ★格式錯就直接停，不要安靜忽略★ 這一族設定「調了卻沒反應」已經是本
    專案反覆出現的錯（符號只打一個、顏色勾了跟隨卻去動色票）。少一個數字
    就整條吞掉的話，使用者只會看到成品完全沒模糊，卻沒有任何線索。
    """
    raw_list = getattr(a, "hardsub_region", None)
    if not raw_list:
        return None
    out: list[dict[str, float]] = []
    for raw in raw_list:
        # 「x,y,w,h@開始-結束」：@ 後面是時段（2026-10-09），沒有 @ ＝ 整首
        rect, _, window = str(raw).partition("@")
        parts = [p.strip() for p in rect.split(",")]
        if len(parts) != 4:
            raise SystemExit(
                f"--hardsub-region 需要四個數字 x,y,w,h（1920x1080 基準），"
                f"收到的是「{raw}」")
        try:
            x, y, w, h = (float(p) for p in parts)
        except ValueError:
            raise SystemExit(
                f"--hardsub-region 的四個值都必須是數字，收到的是「{raw}」") from None
        if w <= 0 or h <= 0:
            raise SystemExit(f"--hardsub-region 的寬高必須大於 0，收到的是「{raw}」")
        item: dict[str, float] = {"x": x, "y": y, "w": w, "h": h}
        if window.strip():
            start, end = _parse_window(window, raw)
            if start is not None:
                item["start"] = start
            if end is not None:
                item["end"] = end
        out.append(item)
    return out


def _parse_time(text: str) -> float:
    """「75」「75.5」「1:15」「1:15.5」→ 秒。"""
    text = text.strip()
    if ":" in text:
        m, _, sec = text.partition(":")
        return int(m) * 60 + float(sec)
    return float(text)


def _parse_window(window: str, raw: str) -> tuple[float | None, float | None]:
    """「開始-結束」，可只寫一邊（「1:05-」＝從 1:05 到結尾、「-1:20」＝從開頭到 1:20）。"""
    left, sep, right = window.partition("-")
    if not sep:
        raise SystemExit(f"--hardsub-region 的時段要寫成「開始-結束」，收到的是「{raw}」")
    try:
        start = _parse_time(left) if left.strip() else None
        end = _parse_time(right) if right.strip() else None
    except ValueError:
        raise SystemExit(f"--hardsub-region 的時段看不懂（秒或 分:秒），收到的是「{raw}」") from None
    if start is not None and end is not None and end <= start:
        raise SystemExit(f"--hardsub-region 的結束時間要晚於開始時間，收到的是「{raw}」")
    return start, end


def _backing_mute_from(a: argparse.Namespace) -> list[dict[str, int]] | None:
    """`--backing-mute 30.5-35,80-82` → JobSpec 的靜音時段清單（毫秒）。沒給回 None。

    ★格式錯就直接停★ 與 --hardsub-region 同一個理由：吞掉的話成品聽起來像沒作用。
    """
    raw = getattr(a, "backing_mute", None)
    if raw is None:
        return None
    out: list[dict[str, int]] = []
    for part in [x.strip() for x in str(raw).split(",") if x.strip()]:
        lo, sep, hi = part.partition("-")
        try:
            if not sep:
                raise ValueError
            s_ms, e_ms = round(float(lo) * 1000), round(float(hi) * 1000)
        except ValueError:
            raise SystemExit(f"✗ --backing-mute 的「{part}」看不懂，要寫成 起秒-訖秒（例如 30.5-35）")
        if e_ms <= s_ms:
            raise SystemExit(f"✗ --backing-mute 的「{part}」結束要晚於開始")
        out.append({"start_ms": s_ms, "end_ms": e_ms})
    return out


def _backing_mute_arg(mutes: list[Any]) -> str:
    """BackingMute 清單 → 命令列字串（--render-only 沿用既有設定時要轉回去）。"""
    return ",".join(f"{m.start_ms / 1000:g}-{m.end_ms / 1000:g}" for m in mutes)


def _region_arg(r: Any) -> str:
    """HardsubRegion → 命令列字串（--render-only 沿用既有設定時要轉回去）。"""
    s = f"{r.x:g},{r.y:g},{r.w:g},{r.h:g}"
    if r.start is not None or r.end is not None:
        s += "@" + ("" if r.start is None else f"{r.start:g}") + "-" + ("" if r.end is None else f"{r.end:g}")
    return s


def _theme_overrides_from(a: argparse.Namespace) -> dict[str, Any] | None:
    """組出要疊在主題上的覆寫值。

    來源有兩個：`--render-only` 塞回來的既有覆寫（見 spec_from_args 的方框），
    以及 `--infocard-pos`。★資訊卡位置屬於主題★ 所以走這條路而不是自己在
    JobSpec 佔一個欄位 —— 否則樣式設定頁的「資訊卡」區塊裡會出現「有些隨
    主題、有些不隨」的混淆。
    """
    out = dict(getattr(a, "theme_overrides", None) or {})
    if getattr(a, "infocard_pos", None):     # 沒指定就不動主題自己的設定
        out["infocard_pos"] = a.infocard_pos
    if getattr(a, "infocard_always", None):  # 同上（2026-10-12）
        out["infocard_always"] = a.infocard_always == "on"
    return out or None


def spec_from_args(a: argparse.Namespace, input_ref: str,
                   lyrics_file: str | None = None) -> JobSpec:
    return JobSpec(
        input_ref=input_ref, mode=a.mode, profile=a.profile, device=a.device,
        output_dir=a.output or str(config.path_of("output_dir")),
        container=a.container,
        **({"resolution": a.resolution} if getattr(a, "resolution", None) is not None else {}),
        # 沒給就不傳，讓 JobSpec 的預設值生效
        **({"track_order": a.track_order}
           if getattr(a, "track_order", None) is not None else {}),
        **({"download_quality": a.download_quality}
           if getattr(a, "download_quality", None) is not None else {}),
        **({"download_kind": a.download_kind}
           if getattr(a, "download_kind", None) is not None else {}),
        lyrics_source=a.lyrics_source,
        lyrics_file=lyrics_file if lyrics_file is not None else a.lyrics_file,
        auto_singer=(a.auto_singer == "on"),
        singer_from_audio=(a.singer_from_audio == "on"),
        language=a.language, theme=a.theme, countdown=a.countdown,
        # 沒給就用 JobSpec 的預設 0（＝數完就進歌）
        countdown_lead_ms=(a.countdown_lead if a.countdown_lead is not None else 0),
        # 沒給就不傳，讓 JobSpec 的預設值生效（不在這裡抄第二份 200）
        **({"word_bridge_ms": a.word_bridge}
           if getattr(a, "word_bridge", None) is not None else {}),
        infocard=(a.infocard == "on"), dual_line=a.dual_line,
        # ╔══════════════════════════════════════════════════════════════════╗
        # ║ ★★ theme_overrides 一定要沿用既有的 ★★（2026-09-14 發現的既有缺陷）║
        # ║                                                                  ║
        # ║ 這個欄位原本在 cli.py 裡**完全沒有出現**，於是 `--render-only`   ║
        # ║ 重建 spec 時就是預設的 None —— **樣式設定頁的字型、字級、顏色、  ║
        # ║ 描邊全部被清光**，只要沒存成主題就再也回不來。Web UI 的「套用並  ║
        # ║ 重壓」直接用 `store.job.spec` 所以沒事，只有 CLI 這條路會中。    ║
        # ║ main() 會把既有 spec 的值塞回 args（見那張 args↔spec 對照表）。  ║
        # ╚══════════════════════════════════════════════════════════════════╝
        theme_overrides=_theme_overrides_from(a),
        background=a.background, show_cover=(a.show_cover == "on"),
        bg_colors=(None if a.bg_colors in (None, "auto") else a.bg_colors),
        hardsub=a.hardsub,
        hardsub_band_ratio=a.hardsub_band,
        hardsub_blur_sigma=a.hardsub_sigma,
        hardsub_feather_ratio=a.hardsub_feather,
        hardsub_regions=_hardsub_regions_from(a),
        stop_at_preview=a.stop_at_preview,
        separator_model=a.separator_model,
        keep_backing=(a.keep_backing == "on"),
        **({"backing_mute": m} if (m := _backing_mute_from(a)) is not None else {}),
        align_on_lead=(a.align_on_lead == "on"),
        asr_model=a.asr_model, aligner_model=a.aligner_model,
        extras=[e.strip() for e in a.extras.split(",") if e.strip()],
        overwrite=a.overwrite,
    )


# (args 的欄位, spec 的欄位) —— 命令列參數與 JobSpec 欄位的對應，兩邊同名的居多。
# `--render-only` 用它做兩件事：沒給的參數從工作區填回 args（畫面顯示與
# spec_from_args 才拿得到正確的值），給了的參數才准覆寫工作區（見 merge_render_only）。
# ★名字是歷史★ 2026-09-25 起一般重跑也靠這兩張表判斷「命令列給了哪些欄位」
#   （spec_fields_from_args）—— 漏登記的參數在兩條路上都會被**安靜忽略**。
RENDER_ONLY_ARG_FIELDS: tuple[tuple[str, str], ...] = (
    ("mode", "mode"), ("profile", "profile"), ("device", "device"),
    ("output", "output_dir"), ("container", "container"),
    ("track_order", "track_order"),
    ("download_quality", "download_quality"),
    ("download_kind", "download_kind"),
    ("resolution", "resolution"), ("lyrics_source", "lyrics_source"),
    ("lyrics_file", "lyrics_file"), ("language", "language"),
    ("theme", "theme"), ("countdown", "countdown"),
    ("countdown_lead", "countdown_lead_ms"),
    ("word_bridge", "word_bridge_ms"),
    ("background", "background"), ("hardsub", "hardsub"),
    # ★新增的命令列參數要登記在這張表裡★ 漏了的話，`--render-only` 時那個
    #   參數會被**安靜忽略**（merge_render_only 只認表上的欄位）。
    #   2026-09-23 之前漏登記的後果更糟 —— 會用命令列預設值蓋掉工作區設定，
    #   正是 2026-09-12 那個「--render-only 觸發完整重跑」的同一種錯。
    ("hardsub_band", "hardsub_band_ratio"),
    ("hardsub_sigma", "hardsub_blur_sigma"),
    ("hardsub_feather", "hardsub_feather_ratio"),
    # ★沒登記的話，--render-only 會把「停在預覽」悄悄關掉★
    #   （命令列預設是 False）—— 使用者只是想重生預覽底片，
    #   卻換來一次 96 秒的成品壓製。
    ("stop_at_preview", "stop_at_preview"),
    # ★這個沒有對應的命令列旗標，但一定要列★ 它不在 `given` 裡，
    #   所以一定會走「從既有 spec 還原」那條 —— 正是我們要的：
    #   樣式設定頁存的樣式覆寫不能被 --render-only 清掉。
    ("theme_overrides", "theme_overrides"),
    ("separator_model", "separator_model"),
    ("asr_model", "asr_model"), ("aligner_model", "aligner_model"),
    ("dual_line", "dual_line"),
)

# 型別與命令列不同、在 main() 另外轉換的那幾個：(args 的欄位, spec 的欄位)
RENDER_ONLY_CONVERTED: tuple[tuple[str, str], ...] = (
    ("infocard", "infocard"),              # "on"/"off" ↔ bool
    ("auto_singer", "auto_singer"),        # "on"/"off" ↔ bool
    ("singer_from_audio", "singer_from_audio"),  # "on"/"off" ↔ bool
    ("keep_backing", "keep_backing"),      # "on"/"off" ↔ bool
    ("backing_mute", "backing_mute"),      # "30-35,80-82" ↔ BackingMute 清單
    ("align_on_lead", "align_on_lead"),    # "on"/"off" ↔ bool
    ("show_cover", "show_cover"),          # "on"/"off" ↔ bool
    ("bg_colors", "bg_colors"),            # "色1,色2" 或預設組 ↔ ["#rrggbb", …]
    ("extras", "extras"),                  # "lrc,mp3" ↔ list
    ("hardsub_region", "hardsub_regions"),  # ["x,y,w,h"] ↔ HardsubRegion 清單
    ("infocard_pos", "theme_overrides"),   # 併進 theme_overrides（見 _theme_overrides_from）
    ("infocard_always", "theme_overrides"),  # 同上
)


def spec_fields_from_args(given: set[str]) -> set[str]:
    """命令列上明確給了的參數（`explicit_options()` 的 dest）→ 對應的 JobSpec 欄位。

    `--infocard-pos` 對應到 `theme_overrides` —— 那一欄在 `merge_spec` 裡是
    **逐鍵合併**，所以只會加上 `infocard_pos` 這一個鍵，不會洗掉其他覆寫。
    """
    fields = {spec_name for arg_name, spec_name in RENDER_ONLY_ARG_FIELDS
              if arg_name in given}
    fields |= {spec_name for arg_name, spec_name in RENDER_ONLY_CONVERTED
               if arg_name in given}
    return fields


def merge_render_only(base: JobSpec, built: JobSpec, given: set[str]) -> JobSpec:
    """`--render-only`：以工作區既有的 spec 為底，只換掉命令列**明確指定**的欄位。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼要多這一步 ★★（2026-09-23 實測抓到）                        ║
    ║                                                                      ║
    ║ 舊做法是「把工作區的值填回 args，再用 spec_from_args() 重建一份」。  ║
    ║ 問題是 JobSpec 上**沒有對應命令列參數的欄位**根本不會被填回去，      ║
    ║ 重建時就變回預設值 —— 而且完全不報錯：                              ║
    ║                                                                      ║
    ║   · `lyrics_text`（網頁上「直接貼上歌詞」存的）→ 變成 None。          ║
    ║     實測〈知否知否〉`--render-only` 當場失敗：「找不到歌詞檔」       ║
    ║     —— 網頁上做的歌大多是這樣存歌詞的，等於 Skill 入口重壓不了。    ║
    ║   · `karaoke_tag`／`fade_in_ms`／`fade_out_ms`（樣式設定頁調的）→   ║
    ║     被默默改回 kf／300／300，成品跟預覽不一樣。                      ║
    ║   · `meta_title`／`meta_artist`（製作前確認過的歌手歌名）→ 清掉。    ║
    ║                                                                      ║
    ║ 反過來做就沒有這一整類問題：**底是工作區的 spec，只有命令列給了的   ║
    ║ 參數才換**。之後 JobSpec 再加欄位，沒有命令列參數的會自動沿用，      ║
    ║ 不必記得回來登記。                                                    ║
    ╚══════════════════════════════════════════════════════════════════════╝

    ★`overwrite` 一律取這次的命令列★ 它是「這一次准不准覆蓋既有成品」，
      不是這首歌的屬性 —— 沿用上次的值等於替使用者做了決定。

    ★2026-09-25 起規則本身搬到 `models.merge_spec()`★ 製作頁重送既有的歌、
      CLI 一般重跑踩的是同一類錯，三條路共用一份規則，才不會各自演化
      （`overwrite` 由它的 PER_RUN_FIELDS 處理；另含歌詞內容兩欄一起換、
      `theme_overrides` 逐鍵合併兩個例外，見那邊的方框）。
    """
    return merge_spec(base, built, spec_fields_from_args(given))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    # --render-only 走既有工作區，不需要 --input
    # ★這個變數一定要傳到 pipeline.run()★ 見下方 ║ 的說明。
    render_work: Path | None = None
    # --render-only 時：工作區既有的 spec，以及命令列上明確指定了哪些參數
    render_base: JobSpec | None = None
    render_given: set[str] = set()
    if args.render_only:
        work = config.path_of("workspace_dir") / args.render_only
        render_work = work
        if not work.exists():
            print(f"✗ 找不到工作區：{work}")
            return 1
        from app.core.jobstore import JobStore
        store = JobStore.load(work)
        if store is None:
            print(f"✗ {work} 沒有可用的 job.json，無法重壓")
            return 1
        args.input = [store.job.spec.input_ref]

        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★ --render-only 必須沿用工作區既有的 spec ★★（2026-09-12）  ║
        # ║                                                              ║
        # ║ 它的語意是「只重壓，跳過所有 AI 階段」，但原本只取回          ║
        # ║ `input_ref`，其餘欄位仍由 `spec_from_args()` 用**命令列預設   ║
        # ║ 值**重建。於是只要沒把原本的參數逐一重打一遍，新舊 spec 就會  ║
        # ║ 有差異，`apply_spec_change()` 依 PARAM_AFFECTS_STAGE 重設階段 ║
        # ║ —— 結果是**整條管線重跑**，跟「只重壓」正好相反。             ║
        # ║                                                              ║
        # ║ 實測踩到：`--render-only <歌>` 不帶其他參數，卻重跑了         ║
        # ║ S3/S4/S5/S6（S5 從 2.3s 變 5s），還在 S6 撞上 GPU 崩潰。      ║
        # ║                                                              ║
        # ║ 改為：**以既有 spec 為底，只覆寫使用者明確指定的參數**。      ║
        # ║ 「明確指定」不能看值（填完預設值後分不出來），要靠             ║
        # ║ `explicit_options()`。                                        ║
        # ╚══════════════════════════════════════════════════════════════╝
        given = explicit_options(argv)
        base = store.job.spec
        render_base, render_given = base, given
        # 沒給的參數從工作區填回 args —— 畫面上印的模式、檔位才會是真的，
        # spec_from_args 也才拿得到正確的值。★但這一步救不了沒有命令列參數
        # 的欄位★（例如貼上的歌詞），那些交給迴圈裡的 merge_render_only()。
        for arg_name, spec_name in RENDER_ONLY_ARG_FIELDS:
            if arg_name not in given:
                setattr(args, arg_name, getattr(base, spec_name))
        # 這幾個在 spec 裡的型別與命令列不同，要轉回去
        # （所以它們不能列在上面那張表裡 —— setattr 會把型別也一起搬過去）
        if "infocard" not in given:
            args.infocard = "on" if base.infocard else "off"
        if "auto_singer" not in given:
            args.auto_singer = "on" if base.auto_singer else "off"
        if "singer_from_audio" not in given:
            args.singer_from_audio = "on" if base.singer_from_audio else "off"
        if "keep_backing" not in given:
            args.keep_backing = "on" if base.keep_backing else "off"
        if "backing_mute" not in given:
            args.backing_mute = _backing_mute_arg(base.backing_mute)
        if "align_on_lead" not in given:
            args.align_on_lead = "on" if base.align_on_lead else "off"
        if "show_cover" not in given:
            args.show_cover = "on" if base.show_cover else "off"
        if "bg_colors" not in given:
            args.bg_colors = ",".join(base.bg_colors) if base.bg_colors else None
        if "extras" not in given:
            args.extras = ",".join(base.extras)
        # 命令列是 ["x,y,w,h", ...] 字串，spec 裡是 HardsubRegion 物件清單
        if "hardsub_region" not in given:
            args.hardsub_region = (
                [_region_arg(r) for r in base.hardsub_regions]
                if base.hardsub_regions else None)

    if not args.input:
        print("✗ 需要 --input 或 --render-only")
        return 1

    files, skipped = collect_inputs(args.input)
    for s in skipped:
        print(f"⚠ 略過：{s}")
    if not files:
        print("✗ 沒有可處理的檔案")
        return 1

    # ★誤用防護要在跑之前一次擋下，不要每首噴一遍同樣的訊息★
    #   多首 ＋ 指定單一歌詞檔 = 幾乎必然是誤用（見 resolve_lyrics_file）
    if len(files) > 1 and args.lyrics_source == "manual" and args.lyrics_file:
        print("✗ 批次模式不可使用 --lyrics-file —— 那會讓每一首都套用同一份歌詞，"
              "而且不會報錯，只會產出字全錯的成品。")
        print("  請把歌詞檔與媒體檔**同名放在同一個資料夾**，本工具會自動配對：")
        print("    某首歌.mp4  配  某首歌.lrc（或 .srt／.txt）")
        print(f"  優先序 {'／'.join(SIDECAR_EXT)} —— .lrc 有行級時間戳，逐字對齊準確度最高。")
        return 1

    # 音軌順序只在「不是內建順序」時才印 —— 大部分人不會動它，
    #   每次都印一句「第一條純伴奏」只是雜訊
    order_note = ("　音軌 原始音軌在前"
                  if getattr(args, "track_order", None) == "original_first" else "")
    print(f"共 {len(files)} 首　模式 {args.mode}　檔位 {args.profile}"
          f"　容器 {args.container}{order_note}")
    if args.dry_run:
        # ★用 label_of 而不是 f.name★ collect_inputs() 回傳的是**字串**清單
        #   （可能是本機路徑，也可能是線上影片連結），字串沒有 .name ——
        #   舊寫法讓 --dry-run 必定拋 AttributeError，而這個參數的存在意義
        #   正是「先看會做什麼、不實際執行」，等於整條路徑從來沒被走過。
        #   下面正式執行時用的就是 label_of()，兩邊顯示保持一致。
        for f in files:
            print(f"  · {label_of(f)}")
        # ★--help 說的是「只印出將執行的階段」，那就要真的印出來★（2026-09-14）
        #   舊版只列來源清單，跟參數說明與 SKILL.md 的描述對不上 ——
        #   使用者想先確認「這次會不會又跑人聲分離」，正是靠這幾行。
        skipped = FAST_MODE_SKIPPED if args.mode == "fast" else set()
        print("\n  將執行的階段：")
        for n in STAGE_ORDER:
            label = _STAGE_LABELS.get(n, n)
            if n in skipped:
                print(f"    –  {n:12}{label:22}← 模式一不燒字幕，略過")
            else:
                print(f"    →  {n:12}{label}")
        print("\n  ★已完成的階段會自動沿用★ 實際執行時，既有工作區裡已經跑完"
              "且參數沒變動的階段不會重算，摘要會標成「↺」。")
        print("\n（--dry-run，未實際執行）")
        return 0

    def progress(stage: str, percent: float, message: str) -> None:
        prefix = f"    [{stage}]" if stage else "    "
        print(f"{prefix} {percent:5.1f}%  {message}", flush=True)

    pipeline = Pipeline(on_progress=progress)
    failed = 0

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 一般重跑也只換命令列明確給的參數 ★★（2026-09-25）                 ║
    # ║                                                                      ║
    # ║ 對已經有工作區的歌再下一次 `--input`（SKILL.md ② 教的「改了參數再   ║
    # ║ 跑」），原本是用 spec_from_args() 組出的整份 spec 取代工作區的設定 ——║
    # ║ 沒給的參數全被打回命令列預設值：網頁上貼歌詞做的歌 `lyrics_source`  ║
    # ║ 從 manual 變回 auto，S5 重查線上歌詞、S6 重對齊，**時間軸微調與樣式  ║
    # ║ 設定頁調的東西一起洗掉**。只是想換個容器格式而已。                   ║
    # ║                                                                      ║
    # ║ 跟 `--render-only` 同一個規則，差別只在**這裡還不知道是哪個工作區** ║
    # ║ （要等 S1）：所以只算出「給了哪些欄位」交給 runner，由它在找到既有   ║
    # ║ 工作區時疊上去；新的歌照舊用整份。要整份重來請用 --no-resume。       ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    cli_given = (spec_fields_from_args(explicit_options(argv))
                 if render_base is None else set())

    for i, f in enumerate(files, 1):
        print(f"\n[{i}/{len(files)}] {label_of(f)}")
        try:
            if render_base is not None and not ({"lyrics_source", "lyrics_file"}
                                                & render_given):
                # ★重壓時沿用工作區的歌詞設定，不去找同名歌詞檔★（2026-09-23）
                #   歌詞早在 S5 就處理完了。網頁上「直接貼上歌詞」的歌根本沒有
                #   歌詞檔（存在 lyrics_text 裡），而線上影片的「同名檔」是拿網址
                #   去找 —— 舊版在這裡直接報「找不到歌詞檔」，重壓一步都沒開始。
                lf, note = render_base.lyrics_file, None
            else:
                # 歌詞檔逐首解析 —— 批次時每首配自己的同名歌詞檔
                lf, note = resolve_lyrics_file(args, Path(f), batch=len(files) > 1)
            if note:
                print(f"    {note}")
            # ╔══════════════════════════════════════════════════════════════╗
            # ║ ★★ --render-only 一定要把工作區傳下去 ★★（2026-09-13）      ║
            # ║                                                              ║
            # ║ 少了 `work_dir`，runner 的續跑捷徑                            ║
            # ║ （`_ingest_from_workspace(work_dir) if work_dir else None`）  ║
            # ║ 直接拿到 None，於是它改用 `input_ref` 那個 URL 重跑 S1、      ║
            # ║ 重新算一次 song_id —— 算出來的目錄已經存在，就依「不同版本    ║
            # ║ 開 _2」的規則**新建一個工作區整首重跑**，連人聲分離都跑了。   ║
            # ║                                                              ║
            # ║ 實測踩到（2026-09-13）：`--render-only 七里香` 建出           ║
            # ║ `…_Orange_Jasmine_2`，跑掉 S3 36.6s／S6 15.4s，而原工作區的   ║
            # ║ S7/S8/S9 還停在 pending —— 跟「只重壓」正好相反。             ║
            # ║ ★上一輪修的是 spec 沿用，這裡漏的是工作區本身★ 兩者都要有。  ║
            # ╚══════════════════════════════════════════════════════════════╝
            spec = spec_from_args(args, f, lf)
            # None ＝ spec 已經是完整的一份（--render-only 在這裡就合併好了）
            run_given: set[str] | None = None
            if render_base is not None:
                spec = merge_render_only(render_base, spec, render_given)
            else:
                run_given = set(cli_given)
                # ★同名歌詞檔是這一次配對出來的，算「明確給了」★ 與製作頁同一個
                #   理由：不算的話，工作區裡上一次貼的歌詞會被沿用，而 S5 是
                #   「貼上的文字優先」—— 剛配到的歌詞檔就完全不會被讀。
                if lf is not None:
                    run_given.add("lyrics_file")
            store = pipeline.run(spec,
                                 render_only=bool(args.render_only),
                                 resume=args.resume,
                                 work_dir=render_work,
                                 given=run_given)
        except Exception as exc:  # noqa: BLE001
            # ★單一檔案失敗不中斷批次佇列★（§9.3 容錯原則 1）
            #
            # 這裡接的是「連工作區都還沒建立」的失敗（例如檔案根本讀不了），
            # 所以沒有 job.json 可寫 —— 必須另外記到全域日誌，否則批次跑完
            # 只剩主控台上一行字，關掉視窗就查不到是哪幾首出事。
            msg = str(exc) if isinstance(exc, (ValueError, FileNotFoundError)) \
                else f"{type(exc).__name__}: {exc}"
            print(f"  ✗ {msg}")
            log_failure(Path(f), msg)
            failed += 1
            continue

        print(f"  {store.summary()}")
        # ★符號要解釋一次★ 只在真的有沿用時才印，不佔平常的版面。
        #   沒有這行，`↺ S3(70s)` 的秒數看起來就像這次花掉的時間。
        if carried := store.carried_over:
            print(f"  ↺ 沿用上次結果、本次未重算：{'、'.join(carried)}")
        bad = [n for n in STAGE_ORDER
               if store.job.stages[n].status == StageStatus.FAILED]
        if bad:
            failed += 1
            for n in bad:
                print(f"  ✗ {n}：{store.job.stages[n].error}")
        elif store.job.output:
            print(f"  ✓ {store.job.output}")
        # ★打點對齊：下一步在 Web UI★（§6.4.18）管線停在 S6 之前，命令列沒辦法聽歌打點
        if not bad and awaiting_tap(store.job):
            from urllib.parse import quote  # noqa: PLC0415

            port = (config.load().get("web") or {}).get("port", 8756)
            print(f"  ⏸ 等待打點：請到 Web UI 的字幕時間軸頁打點，打完按「✅ 完成打點」"
                  f"就會接著對齊、產生字幕 —— "
                  f"http://127.0.0.1:{port}/timeline.html?song={quote(store.job.song_id)}&mode=tap")
        for w in store.job.warnings:
            print(f"  ⚠ {w.message}")

    print(f"\n完成 {len(files) - failed}／{len(files)}"
          + (f"，失敗 {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
