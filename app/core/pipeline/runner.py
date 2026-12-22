"""管線總控（規格書 §4.1）。

`Pipeline.run(spec) -> JobStore` 是 core 唯一對外介面。兩個入口
（Skill／Web UI）都只負責把使用者參數轉成 `JobSpec` 丟進來。

★本模組會被父行程 import，不得引入 torch★
GPU 階段一律經 `gpu_worker.run_stage_isolated` 在子行程執行，共**三處**：
`_s3_separate`（人聲分離）、`_s5_asr`（ASR 語音辨識）、`_s6_align`（逐字對齊）。

★這份清單就是 Phase 5 的 GPU 鎖範圍★ 規格書 §7.4.1 原本只寫「S3／S6」，
漏掉 S5-C，照那份清單實作會讓兩個 GPU 子行程同時存在而 OOM（已於
2026-09-12 回填規格書）。**日後新增 GPU 階段，這裡與 §7.4.1 都要補。**
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.core import config, fonts
from app.core.gpu_worker import device_free_mb, run_stage_isolated
import json

from app.core.jobstore import JobStore
from app.core.audio import extract_waveform
from app.core.models import (
    STAGE_ORDER, STAGE_REQUIRES, JobCancelled, JobSpec, LyricsDoc, StageStatus, Word, merge_spec,
)
from app.core.pipeline import (
    backing, s1_ingest, s2_visual, s4_loudness, s5_asr, s5_lyrics, s6_align, s7_ass, s8_render,
    s9_cleanup)

# Windows 的 STATUS_HEAP_CORRUPTION（0xC0000374）。★這個退出碼與 CUDA 無關★
#   —— 是記憶體損毀，CPU 路徑一樣會發生，所以「改用 CPU 重跑」的退路救不了它。
#   2026-09-12 實測：ctc-forced-aligner 的 GPU 子行程以此碼崩潰後，CPU 重試
#   仍以同一個碼收場。見 _report_cpu_retry() 的說明。
HEAP_CORRUPTION_EXIT = 3221226356

# 低信心度到多少才值得多印幾行「你可以怎麼辦」（§6.4）。
# ★一般水準約一成★（實測：告白氣球 12.5%、蒲公英 23%），〈夢中的情話〉
#   是 43% —— 那時只報一個數字，使用者完全不知道下一步該做什麼。
LOW_CONF_HINT_RATIO = 0.30

ProgressFn = Callable[[str, float, str], None]


def _noop(stage: str, percent: float, message: str) -> None:
    pass


def _require_gpu(spec: JobSpec) -> None:
    """選了強制 GPU 就要當場驗，沒有顯示卡就明確報錯。

    ★不驗的話它會默默落到 CPU 跑二十分鐘★，使用者以為 GPU 壞了。
    這裡用 nvidia-smi 查（父行程不可 import torch）。

    ★要驗兩次★（2026-09-25）開跑前驗一次「這次指定的」；重新送出既有的歌
    時，沒指定的 `device` 會沿用工作區原本的值（見 models.merge_spec）——
    沿用來的 cuda 也得驗，否則就繞過了這道檢查。
    """
    if spec.device == "cuda" and device_free_mb() is None:
        raise RuntimeError(
            "指定了「強制 GPU」但偵測不到可用的 NVIDIA 顯示卡。\n"
            "  請確認驅動正常（在命令列執行 nvidia-smi 應該要有輸出），"
            "或把運算裝置改成「自動」或「CPU」。")


class StageNotImplemented(RuntimeError):
    """尚未實作的階段。與「執行失敗」區分開，訊息才不會誤導。"""


CRAMMED_REPEATED_MIN = 2   # 擠壓行裡至少這麼多行是重複句，才把原因講成「多寫」


def _mmss(ms: int) -> str:
    """警告裡的時間「3:05」。（2026-10-22 原本 runner 裡兩個函式各寫一份）"""
    return f"{int(ms // 60000)}:{int(ms % 60000 // 1000):02d}"


def _mmss_t(ms: int) -> str:
    """帶十分之一秒「0:29.5」—— 要拿去對播放位置、或按鈕上寫的時間。"""
    return f"{int(ms // 60000)}:{ms % 60000 / 1000:04.1f}"


def crammed_cause(crammed: list[dict]) -> str:
    """擠壓行警告的「原因」那一句（2026-09-30，§6.4.13）。

    ★擠壓行多半是重複句 → 講「可能多寫了一段重複」★ S6 標了 `repeated`。
    ★門檻取 2 行★ 只有 1 行時很可能是別的原因 —— 〈夢中的情話〉那一行是副歌，
      但擠壓的原因是前奏的和聲被當成人聲，不是多寫。
      實測八首「多寫一段重複」全部觸發擠壓警告，但原本的文字一律推測是前奏和聲，
      使用者會去找一個不存在的問題。
    """
    repeated = [x for x in crammed if x.get("repeated")]
    if len(repeated) >= CRAMMED_REPEATED_MIN:
        return (f"這幾行裡有 {len(repeated)} 行是**在歌詞裡重複出現過的句子** ——"
                f"多半是歌詞**多寫了一次重複的段落**（實際沒唱那麼多次），"
                f"多出來的句子只好擠在剩下的時間裡，附近幾行也會被拉錯。"
                f"請對照演唱刪掉多寫的那一段再製作一次；若確定沒有多寫，"
                f"也可能是前奏的和聲或分離殘留被當成人聲。")
    return ("多半是那一段音訊其實不是在唱這幾句（前奏的和聲、間奏裡的人聲"
            "分離殘留都可能），而歌詞沒有每一句的時間可以把句子釘回正確位置，"
            "**後面每一句會跟著往前錯一格**。")


def missing_repeat_warning(mr: dict | None) -> str | None:
    """「歌詞可能少寫了一段重複」的警告文字；沒有要警告的回 None（§6.4.13）。

    ★要講得出「少了哪一段」★ 把對得上的那幾句直接寫出來，使用者才知道要補什麼。
    """
    sus = (mr or {}).get("suspects") or []
    if not sus:
        return None

    rows = "；".join(f"{_mmss(x['start_ms'])}–{_mmss(x['end_ms'])} 聽起來像"
                    + "".join(f"「{t}」" for t in x["text"][:2]) for x in sus[:2])
    # ★不斷言是「少寫」★（2026-09-30 驗證時抓到）多寫一段時，多出來的句子會把
    #   真正的句子擠走，同樣留下「有人唱卻沒字幕」的洞 —— 兩者在音訊上長得一樣，
    #   分不可靠。講成「重複次數不一致」、標明最常見的是少寫，使用者對照演唱就知道。
    return (f"★有 {len(sus)} 段有人在唱、卻沒有對到任何歌詞★（{rows}）—— "
            f"歌詞的**重複次數可能和實際演唱不一致**，最常見的是**少寫了一次重複的"
            f"段落**（網路歌詞常省略重複的副歌），也可能是別處多寫了一段、把這幾句"
            f"擠走了；附近幾行的時間也可能因此被拉錯。請對照演唱把歌詞改成實際唱的"
            f"樣子，再製作一次（人聲分離會沿用）")


def voice_parts_warning(stats: dict | None) -> str | None:
    """依聲音判斷聲部之後的提醒（§6.4.15）；沒有判斷到任何行就回 None。

    ★順利標好也要講★ 與情況一（歌詞標記）不同：聲音判斷約八到九成準，使用者要知道
      顏色是「猜的」、該去哪裡檢查。★沒把握的行要講數字★ 那些行維持預設顏色，
      不講的話看起來像漏掉了。
    """
    s = stats or {}
    lab = s.get("labeled") or {}
    if not lab and not s.get("undecided"):
        return None
    names = {"M": "男聲", "F": "女聲", "MF": "合唱"}
    done = "、".join(f"{names[k]} {lab[k]} 行" for k in ("M", "F", "MF") if lab.get(k))
    msg = f"已依聲音判斷聲部（{done or '沒有判斷到任何一行'}）"
    if s.get("undecided"):
        msg += f"；另有 {s['undecided']} 行兩個模型判斷不一致，維持預設顏色"
    return (msg + "。★這是自動判斷，約八到九成準★ 請到「字幕時間軸」頁檢查"
            "（可多選行一次改；改過的行之後不會再被自動判斷蓋掉）")


class Pipeline:
    def __init__(self, on_progress: ProgressFn | None = None, cancel: Any | None = None):
        """`cancel` 是一個 `threading.Event`（或任何有 `is_set()` 的物件）。

        ★取消是合作式的★ 沒有安全的方法可以從外面硬砍一條正在跑的執行緒。
        作法是在**兩個地方**檢查這個旗標：
          1. 每個階段開始前 —— 短階段（S1／S2／S4／S7／S9 都在數秒內）
             靠這個就夠了
          2. 長時間的子行程等待迴圈裡 —— S3／S5／S6 的 GPU 子行程與 S8 的
             ffmpeg 各要一分鐘上下，只靠階段邊界的話使用者要等太久，
             所以那兩處會直接把子行程 terminate 掉
        """
        self.on_progress = on_progress or _noop
        self.cfg = config.load()
        self.cancel = cancel
        # ★工作區一建立就掛出來★ 呼叫端（Web UI 的佇列）要在**跑到一半**
        #   就知道這是哪一首 —— 否則清單上只能顯示一長串影片網址，
        #   而且沒有 song_id 就沒辦法點進去看它的結果（使用者實際回報）。
        self.store: JobStore | None = None

    def _check_cancel(self) -> None:
        """取消旗標已豎起就中止。在階段邊界呼叫。"""
        if self.cancel is not None and self.cancel.is_set():
            raise JobCancelled("使用者已取消")

    # ── 對外介面 ──────────────────────────────────────────────────────
    def _ingest_from_workspace(self, wd: Path) -> dict[str, Any] | None:
        """不碰網路、不複製檔案，直接從既有工作區重建 S1 的回傳值。

        任何一項湊不齊就回 None，讓呼叫端退回去正常跑 S1 —— 這個捷徑
        只是省事，不該變成新的失敗來源。

        重壓會用到的只有 `meta`（S7 的資訊卡、S8 的輸出檔名），其餘欄位
        仍然補齊，免得日後有人在 render_only 的路徑上多用一個欄位就踩雷。
        """
        store = JobStore.load(wd)
        if store is None or store.job.stages["S1_ingest"].status != StageStatus.DONE:
            return None
        meta_path = wd / "meta.json"
        src = next((f for f in wd.glob("source.*") if f.suffix.lower() != ".wav"), None)
        if not meta_path.exists() or src is None:
            return None
        s1_meta = store.job.stages["S1_ingest"].meta or {}
        return {
            "online": False,
            "song_id": wd.name,
            "work_dir": str(wd),
            "source": str(src),
            "wav": str(wd / "source.wav"),
            "has_video": bool(s1_meta.get("has_video", True)),
            "reused_workspace": True,
            "meta": json.loads(meta_path.read_text(encoding="utf-8")),
        }

    def run(self, spec: JobSpec, *, render_only: bool = False,
            resume: bool = True, work_dir: str | Path | None = None,
            given: Iterable[str] | None = None) -> JobStore:
        """跑一首歌。回傳它的 JobStore（階段狀態都在裡面）。

        `given` —— 入口「這一次明確給了」哪些 JobSpec 欄位：
          · None（預設）：`spec` 是**完整的一份**，直接整份取代工作區既有的
            設定。續跑、重壓、樣式端點走這條 —— 它們本來就是拿工作區的
            spec 改幾個欄位再送回來。
          · 一組欄位名：只有這幾個會換；落在既有工作區時，其餘沿用那首歌
            原本的設定（`models.merge_spec`）。製作頁（`POST /api/jobs`）與
            CLI 的一般重跑走這條 —— 它們組出來的 spec 裡，入口沒有的欄位
            全是預設值，整份取代會把樣式設定頁調的東西洗掉。
          新的歌沒有既有設定可沿用，兩種情況都照 `spec` 原樣建立。
        """
        # 開跑前先驗「這次指定的」裝置；沿用來的在下面合併後再驗一次
        _require_gpu(spec)
        # ★先收成 set★ 下面有兩處要讀它（S1 的畫質、merge_spec），
        #   呼叫端傳的若是產生器，第一次讀完第二次就是空的
        given = set(given) if given is not None else None

        workspace = config.path_of("workspace_dir")

        # S1 必須先跑才知道 work_dir（song_id 由中繼資料決定），
        # 所以它在狀態機之外先執行一次。它本身是冪等的：
        # 檔案已存在就不重複複製，只重新計算雜湊（38 MB 約 0.2 秒）。
        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★ 重壓時絕不可以再跑一次 S1 ★★（2026-09-11 使用者回報）      ║
        # ║                                                              ║
        # ║ 症狀：按「套用並重壓」，進度條卻停在「S1 輸入擷取 2%          ║
        # ║ 解析連結」—— 它正在**把整支 YouTube 影片重新下載一遍**。      ║
        # ║                                                              ║
        # ║ 成因是兩件事疊在一起：                                        ║
        # ║   1. S1 在狀態機之外，每次都跑（work_dir 要靠它算出來）。      ║
        # ║   2. 線上來源的 S1 一開頭就呼叫 download()。它有暫存快取，     ║
        # ║      但 `_下載暫存/` 被清掉之後就整支重抓。                    ║
        # ║                                                              ║
        # ║ 而重壓只跑 S7/S8/S9，它們要的只有 meta.json —— 工作區裡全都    ║
        # ║ 有。呼叫端（Web 的重壓端點）本來就知道是哪個工作區，把它傳     ║
        # ║ 進來，S1 那趟「找出這是哪一首」的工作就完全沒有必要。          ║
        # ║                                                              ║
        # ║ 後果不只是慢：網路不通或影片被下架時，明明檔案都在本機，       ║
        # ║ 重壓卻會直接失敗。                                            ║
        # ╚══════════════════════════════════════════════════════════════╝
        # ★條件是「有沒有給 work_dir」，不是「是不是重壓」★（2026-09-12）
        #   原本寫成 `render_only and work_dir`，於是續跑（/api/jobs/{id}/resume）
        #   照樣重跑 S1 去重抓影片 —— 跟上面那個重壓的 bug 是同一個，只是
        #   上一輪只堵了重壓那條路。呼叫端肯給 work_dir 就代表它已經知道是
        #   哪一首，S1 的辨識工作在任何路徑上都同樣多餘。
        #   安全性由 _ingest_from_workspace 自己把關：S1 未完成、meta.json
        #   或 source.* 不在，它一律回 None，退回正常跑 S1。
        ing = self._ingest_from_workspace(Path(work_dir)) if work_dir else None
        # S1 這次花的時間（2026-10-11）：工作日誌的總耗時是各階段加總，原本 S1 一律記 0.0，
        #   線上影片的下載與抽音軌（常常幾十秒）就從總耗時裡消失了。沿用工作區時是 None
        #   —— 這次沒做事，保留上一次記的值（見下方 store.done 那段）。
        s1_elapsed: float | None = None
        if ing is None:
            s1_t0 = time.perf_counter()
            self.on_progress("S1_ingest", 0, "解析輸入")
            # ★input_ref 原樣傳★ 它可能是路徑也可能是線上影片連結；
            #   包成 Path() 會把 `https://…` 變成一個不存在的相對路徑。
            ing = s1_ingest.run(
                spec.input_ref, workspace,
                report=lambda p, m: self.on_progress("S1_ingest", p, m),
                meta_title=spec.meta_title, meta_artist=spec.meta_artist,
                # 新的連結照這個畫質下載；做過的連結只有「這次明確選了」才換
                #   （given 為 None ＝ 整份 spec 都算給了，見 run() 的說明）
                download_quality=spec.download_quality,
                download_kind=spec.download_kind,
                requality=given is None or bool({"download_quality", "download_kind"} & given),
                cancel=self.cancel)        # 下載中按取消要馬上停（2026-10-22）
            s1_elapsed = time.perf_counter() - s1_t0
        work_dir = Path(ing["work_dir"])

        store = JobStore.load(work_dir) if resume else None
        if store is None:
            job_id = f"{datetime.now():%Y%m%d_%H%M%S}_{ing['song_id']}"
            store = JobStore.create(job_id, ing["song_id"], work_dir, spec)
        else:
            # ╔══════════════════════════════════════════════════════════════╗
            # ║ ★★ 既有的歌：只換這次明確給的欄位，其餘沿用 ★★（2026-09-25） ║
            # ║                                                              ║
            # ║ 症狀：在製作頁選一首做過的歌、再按一次「開始製作」，樣式設定 ║
            # ║ 頁調的字型／字級／顏色／描邊全部消失，S7 重跑成主題原樣 ——   ║
            # ║ 沒存成主題的話永遠回不來，而且畫面上沒有任何錯誤。           ║
            # ║                                                              ║
            # ║ ★合併只能放在這裡，不能放在 create_jobs★ 要沿用「哪一個工作區 ║
            # ║ 的設定」得等 S1 決定：線上連結要先用正規化網址查（或下載）、 ║
            # ║ 本機檔案要算 SHA256 與 song_id，兩者都可能開 `_2` 另起新的。 ║
            # ║ 入口在送出當下只知道「自己給了哪些欄位」，所以把那份清單     ║
            # ║ （`given`）一路帶到這裡，由找到工作區的這一刻來疊。          ║
            # ╚══════════════════════════════════════════════════════════════╝
            if given is not None:
                requested = spec
                spec = merge_spec(store.job.spec, requested, given)
                # ★沿用了什麼要講出來★ 摘要與進度區只看得到「重設了哪些階段」，
                #   看不到「哪些設定不是照這次的表單來的」—— 只列真的有差的欄位
                #   （沿用的值剛好等於這次組出來的，就沒什麼好說的）。
                kept = [f for f in JobSpec.model_fields
                        if getattr(spec, f) != getattr(requested, f)]
                if kept:
                    self.on_progress("", 0, "沿用這首歌原本的設定（這次沒有指定）："
                                            + ", ".join(kept))
                if spec.device != requested.device:
                    _require_gpu(spec)   # 沿用來的強制 GPU 也要驗，見 _require_gpu
            reset = store.apply_spec_change(spec)
            if reset:
                self.on_progress("", 0, f"參數變更，重設階段：{', '.join(reset)}")

        # ★工作區一建立就掛出來★ 見 __init__ 的說明。
        #   兩條路徑（新建與續跑）都要經過，所以放在 if/else 之後。
        self.store = store

        # ★S1 不走 begin()，current_stage 還停在上一次的階段，要自己指明★
        #   歸錯階段的後果是「重設 S7 卻把 S1 的警告清掉」。
        for w in ing["meta"].get("warnings", []):
            store.warn(w, stage="S1_ingest")

        if s1_elapsed is None:   # 沿用工作區：這次沒做事，保留上一次的耗時
            s1_elapsed = store.job.stages["S1_ingest"].elapsed_s or 0.0
        store.done("S1_ingest", s1_elapsed, artifacts=["source.wav", "meta.json"],
                   meta={"song_id": ing["song_id"], "has_video": ing["has_video"],
                         "reused_workspace": ing["reused_workspace"]})

        # ★重送時改了歌手／歌名 → 照 `/api/jobs/{id}/meta` 同一套規則重設★
        #   （2026-10-11）資訊卡與成品檔名在 S7／S8，依名字查來的封面在 S2。
        #   ★不重設 S5★ 與 /meta 端點一致：重查歌詞會連帶重跑 S6，把使用者在
        #   時間軸頁調好的時間整份洗掉，代價遠大於「歌詞查錯了自己換」。
        if ing.get("names_changed"):
            reset = store.reset_for_name_change(work_dir)     # 規則只在 jobstore 一份
            store.save()
            if reset:
                self.on_progress("", 0, f"歌手／歌名變更，重設階段：{', '.join(reset)}")

        if render_only:
            # ★S7 也會重跑，要講出來★ 只印 apply_spec_change() 那句的話，
            #   畫面上會出現一個沒人宣告過的 S7，看起來像流程亂跑。
            if reset := store.mark_render_only():
                self.on_progress("", 0, f"只重壓，重設階段：{', '.join(reset)}")

        models = config.resolve_models(
            spec.profile, spec.language,
            {"separator_model": spec.separator_model,
             "asr_model": spec.asr_model,
             "aligner_model": spec.aligner_model})

        ctx = {"ingest": ing, "work_dir": work_dir, "models": models, "spec": spec}

        while (stage := store.next_stage()) is not None:
            # ★每個階段開始前檢查★ 短階段靠這裡就能及時中止
            self._check_cancel()
            # 上次失敗留下的產物可能只寫了一半，續跑前務必清掉（§4.1 規則 2）
            removed = store.clean_failed_artifacts(stage)
            if removed:
                self.on_progress(stage, 0, f"清除上次失敗的產物：{len(removed)} 個")

            # ★輸入檔相依檢查★ 缺了就把產生它的階段一併重設
            # 典型情境：S9 刪掉 vocals.flac 後，事後換對齊器要重跑 S6
            if (missing := self._missing_inputs(stage, work_dir, spec)):
                for fname, producer in missing:
                    self.on_progress(stage, 0,
                                     f"缺少 {fname}，一併重跑 {producer}")
                    store.reset_from(producer, reason=f"{stage} 需要 {fname} 但檔案不存在")
                continue  # 重新從 next_stage() 取，會回到被重設的那一階段

            # ╔══════════════════════════════════════════════════════════════╗
            # ║ ★★ 🎹 打點對齊：S6 之前停下來等使用者打點 ★★（§6.4.18）     ║
            # ║                                                              ║
            # ║ 流程（使用者定案）：S1–S5 → 做預覽底片 → ⏸ 等待打點 →        ║
            # ║ 時間軸頁按「完成打點」→ S6 依打點對齊 → S7 → S8。            ║
            # ║ ★不先跑 S6★ 第一版「AI 先對齊、做到預覽才停」偏離了定案的    ║
            # ║   流程，使用者要多等一次 S6 才能開始打點（2026-10-02 回報）。║
            # ║ S6 的演算法不變：整首對齊＋依打點修正（基準上最準的做法）。  ║
            # ║ 這不是失敗也不是取消：S6 之後維持 pending，票正常結束。      ║
            # ╚══════════════════════════════════════════════════════════════╝
            if (stage == "S6_align" and spec.aligner_model == s6_align.TAP_ALIGNER
                    and not store.job.tap_done):
                t0 = time.perf_counter()
                try:
                    self._prepare_taps(ctx, store)
                except JobCancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 — 準備失敗要記錄在 S6 上，不能吞掉
                    store.fail(stage, f"準備打點失敗：{type(exc).__name__}: {exc}",
                               time.perf_counter() - t0)
                break

            t0 = time.perf_counter()
            store.begin(stage)
            try:
                result = self._dispatch(stage, ctx, store)
            except StageNotImplemented as exc:
                store.fail(stage, f"未實作：{exc}", time.perf_counter() - t0)
                break
            except Exception as exc:  # noqa: BLE001 — 任何階段失敗都要記錄後停下，不能吞掉
                store.fail(stage, f"{type(exc).__name__}: {exc}", time.perf_counter() - t0)
                break
            store.done(stage, time.perf_counter() - t0,
                       artifacts=result.get("artifacts", []),
                       meta=result.get("meta", {}))

        return store

    # ── 階段分派 ──────────────────────────────────────────────────────
    def _missing_inputs(self, stage: str, work_dir: Path,
                        spec: JobSpec) -> list[tuple[str, str]]:
        """回傳該階段缺少的輸入檔 [(檔名, 產生它的階段)]。

        `STAGE_REQUIRES` 是靜態表，但 S5 的相依取決於歌詞來源：
        **只有 `asr` 吃 `vocals.flac`**，`auto`／`manual` 兩條路不碰它。
        寫死在表裡的話，手動歌詞也會因為 S9 刪掉 vocals 而白白重跑 S3。
        """
        reqs = list(STAGE_REQUIRES.get(stage, []))
        if stage == "S5_lyrics" and spec.lyrics_source == "asr":
            reqs.append(("vocals.flac", "S3_separate"))
        return [(f, p) for f, p in reqs if not (work_dir / f).exists()]

    def _dispatch(self, stage: str, ctx: dict, store: JobStore) -> dict:
        return getattr(self, f"_{stage.lower()}")(ctx, store)

    def _visual_opts(self, spec: JobSpec) -> dict:
        """S8 合成背景用的參數：config 的 visual 區塊＋這首歌的「顯示專輯封面」。

        ★S8 與打點暫停時的預覽底片共用★ 兩處各自組的話，日後加欄位一定漏一邊。
        """
        return {**self.cfg.get("visual", {}), "show_cover": spec.show_cover,
                "bg_colors": spec.bg_colors}

    def _s2_visual(self, ctx: dict, store: JobStore) -> dict:
        spec: JobSpec = ctx["spec"]
        res = s2_visual.run(
            ctx["work_dir"], Path(ctx["ingest"]["source"]), ctx["ingest"]["meta"],
            self.cfg, has_video=ctx["ingest"]["has_video"],
            background=spec.background,
            report=lambda p, m: self.on_progress("S2_visual", p, m))
        if res["meta"].get("cover_source") == "default":
            # ★取自封面的背景在預設底圖上會失色，要講★（2026-10-03 使用者回報
            #   「背景沒有動態的感覺，都是靜態黑色」）預設底圖是平滑的深藍漸層，
            #   呼吸、推移這類縮放平移沒有紋理可以讓人看出在動。最常見的原因是
            #   歌手／歌名不對、MusicBrainz 查不到 —— 改對之後會重查封面。
            #   ★2026-10-04 起樣式有 13 款★ 只有背景取自封面的那幾款才會受影響
            #   （星空、霓虹本來就不用封面），所以依樣式的 cover_base 判斷。
            from app.core.bg_styles import is_style, style_of  # noqa: PLC0415
            cover_based = is_style(spec.background) and style_of(spec.background)["cover_base"]
            # 2026-10-04 起退到的是有光暈與光點紋理的內建預設背景（backgrounds.
            #   default_backdrop），呼吸、推移在上面看得出來；但它終究不是這首歌的封面
            store.warn("找不到專輯封面（內嵌與 MusicBrainz 都沒有），已改用內建預設背景"
                       + ("。這款背景原本取自封面 —— 若歌手／歌名不對，在製作頁改正後"
                          "重壓就會重查封面" if cover_based else ""))
        if res["meta"]["kind"] != "video_source" and spec.hardsub != "keep":
            # --hardsub 遮的是「原片燒死的字幕」，純音訊來源沒有原片可遮。
            # 不擋，但要講清楚，否則使用者會以為參數沒生效（§4.3.5 的警語）
            store.warn(f"--hardsub {spec.hardsub} 對純音訊來源沒有作用："
                       f"背景是我們自己合成的，不存在原片硬字幕")
        return res

    @staticmethod
    def _report_cpu_retry(res: dict, store: JobStore) -> None:
        """GPU 子行程 native crash 改用 CPU 重跑後，把**實際結果**告訴使用者。

        ╔══════════════════════════════════════════════════════════════╗
        ║ ★★ 舊版無條件說「已自動改用 CPU 完成」★★（2026-09-12 修正）  ║
        ║                                                              ║
        ║ 那句話原本只看 `retried_on_cpu`，不看重試成不成功 —— 於是 CPU ║
        ║ 重試也崩掉時，使用者拿到的是自相矛盾的回報：                  ║
        ║                                                              ║
        ║   ⚠ S6_align：…已自動改用 CPU 完成                           ║
        ║   ✗ S6_align：RuntimeError: GPU 子行程異常結束，退出碼 …      ║
        ║                                                              ║
        ║ 「說完成了、但整首失敗」會讓人往完全錯誤的方向查。            ║
        ║                                                              ║
        ║ ★而且 CPU 不是萬用退路★ 實測 ctc-forced-aligner 崩潰後改用    ║
        ║   CPU 重跑，**仍以同一個退出碼收場**。3221226356 是           ║
        ║   `0xC0000374`（STATUS_HEAP_CORRUPTION）—— 記憶體損毀，       ║
        ║   跟 CUDA 無關，換裝置救不了。退路只擋得住「純 CUDA 層」      ║
        ║   的崩潰（驅動狀態壞掉、kernel 出錯），這點必須講清楚，       ║
        ║   否則使用者會一直去更新顯示卡驅動。                          ║
        ║                                                              ║
        ║ ★三個 GPU 階段共用這一份★ 原本 S3／S5-C／S6 各抄了一份一模   ║
        ║   一樣的程式碼，改一處就會漏掉另外兩處。                      ║
        ╚══════════════════════════════════════════════════════════════╝
        """
        if not res.get("retried_on_cpu"):
            return
        stage, code = res["stage"], res.get("gpu_exit_code")
        # ★現場存在哪裡要講出來★（2026-10-11，gpu_worker.save_crash_report）
        #   回報問題時把這個資料夾附上，就有輸入檔與崩潰當下停在哪一行
        where = res.get("gpu_crash_dir")
        saved = f"崩潰現場已保存在 {where}。" if where else ""
        if res.get("ok"):
            store.warn(f"{stage}：GPU 子行程異常結束（退出碼 {code}），"
                       f"已自動改用 CPU 完成。耗時因此拉長；"
                       f"若反覆發生請更新顯示卡驅動程式。{saved}")
            return
        hint = ""
        if code == HEAP_CORRUPTION_EXIT:
            hint = ("　★這個退出碼是記憶體損毀（0xC0000374），不是顯示卡的問題★"
                    " —— CPU 路徑一樣會發生，換裝置救不了。"
                    "可改用其他對齊器／檔位，或換一首歌確認是不是這份音訊特有的問題。")
        store.warn(f"{stage}：GPU 子行程異常結束（退出碼 {code}），"
                   f"改用 CPU 重試後**仍然失敗**。{hint}{saved}")

    def _s3_separate(self, ctx: dict, store: JobStore) -> dict:
        spec: JobSpec = ctx["spec"]
        model = ctx["models"]["separator"]
        # 線上人聲分離不可用時退回的本機模型 ＝ 不含使用者覆寫的檔位預設
        # （見 s3_separate.resolve_separator）
        fallback = config.resolve_models(spec.profile, spec.language, {}).get("separator")
        res = run_stage_isolated(
            "S3_separate",
            {"input_wav": ctx["ingest"]["wav"], "out_dir": str(ctx["work_dir"]),
             "model": model, "fallback_model": fallback,
             "model_dir": str(config.path_of("models_dir") / "人聲分離")},
            timeout_s=self.cfg["hardware"]["subprocess_timeout_s"],
            device=spec.device,
            cancel=self.cancel,
            on_progress=lambda p, m: self.on_progress("S3_separate", p, m),
        )
        if res.get("cancelled"):
            raise JobCancelled("使用者已取消")
        # ★降級要講，而且要講實話★ 成功與失敗要說不同的話，
        #   且 CPU 不是萬用退路 —— 見 _report_cpu_retry() 的說明
        self._report_cpu_retry(res, store)
        if not res["ok"]:
            raise RuntimeError(res["error"])
        r = res["result"]
        # ★降級、上傳、長度不符都要進警告★ 與 S5 的 asr_downgraded／asr_uploaded
        #   同一套：事後想確認「這首的音訊有沒有送出去」時，job.json 就是答案
        for k in ("separator_downgraded", "separator_uploaded", "duration_mismatch"):
            if r.get(k):
                store.warn(r[k])
        return {
            "artifacts": ["vocals.flac", "instrumental.flac", "instrumental.s3.flac"],
            # ★記實際用的★ 降級之後 model 與使用者選的不同，兩個都留
            "meta": {"model": r.get("model", model), "requested_model": model,
                     "stem_count": r["stem_count"],
                     "merged_instrumental": r["merged_instrumental"],
                     "peak_allocated_mb": res["peak_allocated_mb"],
                     "peak_device_used_mb": res["peak_device_used_mb"],
                     "leaked_mb": res["leaked_mb"]},
        }

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 主唱／和聲再分離：S4（伴奏保留和聲）與 S6（用主唱對齊）共用 ★★   ║
    # ║   （§4.4.3，2026-10-10）                                              ║
    # ║                                                                      ║
    # ║ 不是獨立階段：哪一邊先需要就由那一邊觸發，結果快取在工作區           ║
    # ║ （backing_split.json 記人聲檔的身分＋模型），另一邊直接沿用。         ║
    # ║ ★拿不到就退回改版前的做法並講明，不擋製作★ 模型沒下載、分離失敗，    ║
    # ║   伴奏照樣是乾淨伴奏、對齊照樣用整條人聲 —— 只是這次沒有這個加分。   ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    def _ensure_backing(self, ctx: dict, store: JobStore, stage: str,
                        lo: float, hi: float, why: str) -> bool:
        """確保 vocals_lead.flac／vocals_backing.flac 可用。回傳能不能用。"""
        spec: JobSpec = ctx["spec"]
        wd: Path = ctx["work_dir"]
        if backing.ready(wd):
            return True
        model_dir = config.path_of("models_dir") / "人聲分離"
        if backing.model_missing(model_dir):
            store.warn(f"勾了「{why}」，但「主唱／和聲分離」模型還沒下載（約 900 MB）—— "
                       "到「設定」頁的模型區下載後再製作一次。這次先照原本的做法")
            return False
        if not (wd / "vocals.flac").exists():
            store.warn(f"勾了「{why}」，但人聲軌（vocals.flac）已經被清掉了 —— "
                       "要重跑人聲分離才拆得出和聲。這次先照原本的做法")
            return False
        try:
            res = run_stage_isolated(
                "S3_backing",
                {"work_dir": str(wd), "model_dir": str(model_dir)},
                timeout_s=self.cfg["hardware"]["subprocess_timeout_s"],
                device=spec.device, cancel=self.cancel,
                on_progress=lambda p, m: self.on_progress(stage, lo + (hi - lo) * p / 100, m),
            )
        except JobCancelled:
            raise
        if res.get("cancelled"):
            raise JobCancelled("使用者已取消")
        if not res["ok"]:
            store.warn(f"主唱／和聲分離失敗（{str(res.get('error'))[:160]}）—— "
                       f"「{why}」這次沒有生效，其餘照常")
            return False
        return True

    def _regen_pristine(self, ctx: dict, store: JobStore) -> Path | None:
        """舊工作區沒有 S3 的原始伴奏（instrumental.s3.flac）時重做一次人聲分離取得它。

        ★為什麼一定要原始伴奏★ instrumental.flac 在 S4 之後已經被調過音量，
          和聲是原曲音量 —— 兩者直接相加，和聲與伴奏的比例就錯了。
        ★不重設任何階段★ 分離模型是同一個、結果是確定的，只把原始伴奏撿回來；
          人聲軌與對齊結果一個位元都不動（重設 S3 會連帶重新對齊，蓋掉手動調的時間）。
        """
        wd: Path = ctx["work_dir"]
        spec: JobSpec = ctx["spec"]
        redo = wd / "_s3redo"
        wav = wd / "source.wav"
        try:
            redo.mkdir(exist_ok=True)
            if not wav.exists():
                src = Path(ctx["ingest"]["source"])
                s1_ingest.extract_audio(src, redo / "source.wav")
                wav = redo / "source.wav"
            model = ctx["models"]["separator"]
            fallback = config.resolve_models(spec.profile, spec.language, {}).get("separator")
            self.on_progress("S4_loudness", 2, "舊工作區沒有原始伴奏，重做一次人聲分離（只取伴奏）")
            res = run_stage_isolated(
                "S3_separate",
                {"input_wav": str(wav), "out_dir": str(redo), "model": model,
                 "fallback_model": fallback,
                 "model_dir": str(config.path_of("models_dir") / "人聲分離")},
                timeout_s=self.cfg["hardware"]["subprocess_timeout_s"],
                device=spec.device, cancel=self.cancel,
                on_progress=lambda p, m: self.on_progress("S4_loudness", 2 + p * 0.3, m))
            if res.get("cancelled"):
                raise JobCancelled("使用者已取消")
            if not res["ok"] or not (redo / "instrumental.flac").exists():
                store.warn(f"重做人聲分離失敗（{str(res.get('error'))[:160]}）—— 伴奏這次不含和聲")
                return None
            dst = wd / backing.PRISTINE
            (redo / "instrumental.flac").replace(dst)
            return dst
        finally:
            import shutil  # noqa: PLC0415
            shutil.rmtree(redo, ignore_errors=True)

    def _prepare_instrumental(self, ctx: dict, store: JobStore) -> bool:
        """S4 電平回貼之前：決定 instrumental.flac 要不要含和聲。回傳是否已混入和聲。

        有 S3 的原始伴奏（instrumental.s3.flac）時 ★一律從它重新開始★ ——
        S4 的結果只由「原始伴奏＋要不要和聲」決定，開關切幾次都一樣，
        不會把增益疊兩次，也不會留著上一次混進去的和聲。
        """
        spec: JobSpec = ctx["spec"]
        wd: Path = ctx["work_dir"]
        pristine = wd / backing.PRISTINE
        inst = wd / "instrumental.flac"
        if spec.keep_backing:
            if not self._ensure_backing(ctx, store, "S4_loudness", 2, 40, "伴奏保留和聲"):
                spec_keep = False
            else:
                if not pristine.exists():
                    pristine = self._regen_pristine(ctx, store) or pristine
                spec_keep = pristine.exists()
            if spec_keep:
                # ★模型沒認出主唱要警告★ 歌聲被分進和聲軌，保留和聲＝把那些歌詞留在伴奏裡。
                #   不擋（使用者明確要和聲），但要講、並給出兩個辦法
                miss = backing.lead_missing_ratio(wd)
                if miss is not None and miss > backing.LEAD_MISSING_MAX:
                    store.warn(f"主唱／和聲分離沒有認出這首的主唱：有在唱的時間裡 {miss:.0%} 的歌聲被分進和聲"
                               "（多人合唱、疊唱或特殊唱腔都可能）——「伴奏保留和聲」會把那些歌詞留在伴奏裡。"
                               "建議取消保留和聲，或到時間軸頁「🔇 和聲」把那些段落的和聲靜音")
                self.on_progress("S4_loudness", 42, "把和聲加回伴奏")
                backing.mix_backing(pristine, wd / backing.BACKING, inst,
                                    mutes=[(m.start_ms, m.end_ms) for m in spec.backing_mute])
                return True
        if pristine.exists():
            # 從原始伴奏重來（上一次可能混過和聲、或已經調過音量）
            import shutil  # noqa: PLC0415
            tmp = inst.with_name("instrumental.restore.tmp.flac")
            shutil.copy2(pristine, tmp)
            s4_loudness._replace_with_retry(tmp, inst)
        return False

    def _s4_loudness(self, ctx: dict, store: JobStore) -> dict:
        mixed = self._prepare_instrumental(ctx, store)
        ld = s4_loudness.run(
            ctx["work_dir"], max_gain_db=self.cfg["loudness"]["max_gain_db"],
            # ★S4 要掃四趟整首歌★ 不回報的話畫面上就是二十幾秒不動的 10%
            on_progress=lambda p, m: self.on_progress("S4_loudness", p, m),
            cancel=self.cancel)
        if ld["skipped"] and "已在目標" not in (ld["skip_reason"] or ""):
            store.warn(f"電平回貼被放棄：{ld['skip_reason']}")
        self.on_progress("S4_loudness", 100, "完成")
        return {"artifacts": ["loudness.json"],
                "meta": {"backing_mixed": mixed,
                         "target_gain_db": ld["target_gain_db"],
                         "residual_lu": ld.get("residual_lu"),
                         "linear": ld["linear"], "skipped": ld["skipped"]}}

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 這首歌實際生效的語言：S5 開頭定案，S6 照著用 ★★（2026-09-30）    ║
    # ║                                                                      ║
    # ║ 原本只有 AI 聽寫會做檔名關鍵字判定（`resolve_language`），而且結果    ║
    # ║ 只給語音辨識用；S6 拿的是 `spec.language` —— 使用者沒指定就是 auto。 ║
    # ║ 於是「台語老歌」資料夾裡的歌：辨識用台語模型（Breeze），逐字對齊卻  ║
    # ║ 按**國語發音**比對，台羅那條路整個沒走到（§6.4.5）。                ║
    # ║                                                                      ║
    # ║ 現在兩條歌詞路都在 S5 開頭定案一次，記進 S5 的 meta                  ║
    # ║ （`language_resolved`），S6 與之後的提示都讀這個值。                 ║
    # ║ ★記進 meta 而不是只放在 ctx★ 單獨重跑 S6（換對齊器、時間軸頁重對）  ║
    # ║   時 S5 不會再跑，ctx 裡沒有它 —— 只有 job.json 裡的 meta 還在。      ║
    # ║ ★不改 spec.language★ 使用者選的仍是「自動」；把判定結果寫回 spec    ║
    # ║   會讓下次重送時「沒動過的語言欄位」變成 nan，混淆兩者。             ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    def _resolve_language(self, ctx: dict, store: JobStore) -> str:
        """S5 開頭定案這首實際生效的語言（使用者指定 > 檔名關鍵字 > auto）。"""
        spec: JobSpec = ctx["spec"]
        language, note = s5_asr.resolve_language(
            spec.language, Path(ctx["ingest"]["meta"].get("source_file")
                                or ctx["ingest"]["source"]),
            self.cfg.get("lyrics", {}).get("taigi_keywords"))
        if note:
            # 判定之後會改變哪些事，依歌詞來源而不同 —— 講實際會發生的那幾件
            if language == "yue":
                # 粵語：辨識模型照檔位（Whisper／Qwen3 都認得粵語）；對齊會多試粵拼
                #   ★不說「改走粵拼」★ 實測 10 首只有 1 首選中粵拼（§6.4.22）
                what = ("語音辨識指定粵語、逐字對齊會多試一次粵拼"
                        if spec.lyrics_source == "asr"
                        else "逐字對齊會多試一次粵拼（取模型較有把握的）")
            else:
                what = ("語音辨識改用 Breeze-ASR-26、逐字對齊改走台羅"
                        if spec.lyrics_source == "asr"
                        else "逐字對齊改走台羅（不再按國語發音比對）")
            store.warn(f"{note}：{what}。判斷錯誤的話請到製作頁「語言」明確指定"
                       f"（CLI：--language）")
        return language

    def _effective_language(self, ctx: dict, store: JobStore) -> str:
        """這首歌實際生效的語言：使用者有指定就用它，否則用 S5 定案的那個。

        ★舊工作區的 S5 meta 沒有這個欄位★（2026-09-30 之前做的）—— 退回
          `spec.language`，也就是改版前的行為，不會壞。
        """
        spec: JobSpec = ctx["spec"]
        if spec.language != "auto":
            return spec.language
        meta = store.job.stages["S5_lyrics"].meta or {}
        return meta.get("language_resolved") or spec.language

    def _s5_lyrics(self, ctx: dict, store: JobStore) -> dict:
        spec: JobSpec = ctx["spec"]
        language = self._resolve_language(ctx, store)
        if spec.lyrics_source == "asr":
            return self._s5_asr(ctx, store, language)
        res = s5_lyrics.run(
            ctx["work_dir"], ctx["ingest"]["meta"], self.cfg,
            source=spec.lyrics_source, lyrics_file=spec.lyrics_file,
            lyrics_text=spec.lyrics_text,
            language=language,
            auto_singer=spec.auto_singer,
            report=lambda p, m: self.on_progress("S5_lyrics", p, m))
        if not res["has_line_anchors"]:
            # 沒有行級錨點時 S6 只能整首對齊，準確度明顯較差（§6.4）
            store.warn("找到的歌詞沒有每一句的時間，只能整首一起對齊，逐字時間會比較不準（有時間標記的歌詞檔會準一些）")
        self._warn_if_taigi(ctx, store, language)
        self._warn_repeat_markers(ctx, store)
        self._warn_singer_marks(store, res.get("singer_marks") or {})
        return {"artifacts": ["lyrics.json"], "meta": {**res, "language_resolved": language}}

    @staticmethod
    def _warn_singer_marks(store: JobStore, sm: dict) -> None:
        """歌詞裡有聲部標記、卻沒有（或沒辦法完整）自動標聲部時，講清楚原因（§6.4.14）。

        ★順利標好的不發警告★ 成品上的顏色就是確認；警告留給「要使用者動手」的情況。
        ★放在 S5★ 改「合唱歌曲自動標記聲部」會重設 S5 起的階段，這則會跟著被清掉。
        """
        from app.core.lyrics.singer_marks import label_text  # noqa: PLC0415

        if not sm.get("markers"):
            return
        labels = [label_text(k) for k in sm.get("labels") or []]
        shown = "、".join(f"「{x}」" for x in labels[:4])
        if sm.get("disabled"):
            store.warn(
                f"歌詞裡有聲部標記（{shown}），但「合唱歌曲自動標記聲部」沒有開：標記會"
                f"原樣出現在字幕上，也會被當成歌詞去對齊。到製作頁勾選後再製作一次"
                f"（人聲分離會沿用）；CLI 用 --auto-singer on")
            return
        if not sm.get("duet"):
            store.warn(
                f"歌詞裡只有一種聲部標記（{shown}），分不出其他句是誰唱的：標記已從字幕"
                f"移除，但沒有自動標聲部。需要的話到「字幕時間軸」頁手動標（可多選行一次標）")
            return
        if names := sm.get("names"):
            store.warn(
                f"歌詞用歌手名字（{'、'.join(names[:4])}）標示誰唱哪一句，系統分不出誰是"
                f"男聲、誰是女聲：名字已從字幕移除，這幾句的聲部請到「字幕時間軸」頁"
                f"手動標（可多選行一次標）。男／女／合的標記已自動標好")

    def _warn_repeat_markers(self, ctx: dict, store: JobStore) -> None:
        """歌詞裡有「×2」「（重複副歌）」這類標記時，提醒要展開成完整歌詞（2026-09-30）。

        ★只接在歌詞來源那一路★ AI 聽寫的輸出不會有這種標記。
        ★判準與製作頁共用 `repeat_markers()`★ 所有歌詞來源（貼上、同名歌詞檔、
          線上搜尋、CLI）都靠這一則；製作頁的即時提醒只看得到貼上框。
        ★放在 S5★ 改歌詞會重設 S5 起的階段，改好之後這則警告會跟著被清掉。
        """
        from app.core.lyrics.repeat_marks import repeat_markers  # noqa: PLC0415

        try:
            doc = LyricsDoc.model_validate_json(
                (ctx["work_dir"] / "lyrics.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return                      # 讀不到就不提醒 —— 這只是建議，不能讓 S5 失敗
        if marks := repeat_markers("\n".join(l.text for l in doc.lines)):
            store.warn(
                f"歌詞裡有重複標記（{'、'.join(f'「{m}」' for m in marks[:3])}）—— "
                f"對齊器只照文字對：標記本身會被當成歌詞、出現在字幕上，而省略掉的"
                f"那一段等於少寫，附近幾行常會錯好幾十秒。請把重複的段落照實際"
                f"演唱補完整、刪掉標記，再製作一次（人聲分離會沿用）")

    def _warn_if_taigi(self, ctx: dict, store: JobStore, language: str) -> None:
        """語言是「自動偵測」、歌詞卻看起來是台語時，講清楚要怎麼辦（2026-09-29）。

        ★自動偵測認不出台語★（§6.3.1）—— 使用者沒指定、檔名也沒有「台語」等
          關鍵字時，S6 就是用國語發音去對齊台語的歌聲。實測〈夢中的情話〉第一句被
          吸到前奏 0:11；改成台語後回到 0:33.74、低信心字少一半。
        ★放在 S5 而不是 S6★ 它講的是「歌詞的語言」，而改語言會重設 S5 起的
          階段（PARAM_AFFECTS_STAGE）—— 改好之後這則警告會跟著被清掉。
        ★所有歌詞來源都走這裡★ 製作頁的即時提醒只看得到貼上框；同名歌詞檔、
          線上搜尋、CLI 都靠這一則。判準與製作頁共用 `taigi_markers()`。
        """
        from app.core.lyrics.lang_guess import taigi_markers, yue_markers  # noqa: PLC0415

        # ★看實際生效的語言★ 檔名已經判定成台語的話，S6 本來就會走台羅，
        #   再叫使用者去改語言是錯的建議（2026-09-30）
        if language != "auto":
            return
        try:
            doc = LyricsDoc.model_validate_json(
                (ctx["work_dir"] / "lyrics.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return                      # 讀不到就不提醒 —— 這只是建議，不能讓 S5 失敗
        if marks := taigi_markers("\n".join(l.text for l in doc.lines)):
            store.warn(
                f"這份歌詞看起來是台語（出現「{'、'.join(marks[:6])}」等台語用字），"
                f"但語言是「自動偵測」—— 自動偵測認不出台語，逐字對齊會用國語發音"
                f"去比對，常見的症狀是第一句跑到前奏去、低信心字偏多。"
                f"建議到製作頁把語言改成「台語」再製作一次（人聲分離會沿用，只重跑"
                f"歌詞之後的步驟，約一兩分鐘）；CLI 用 --language nan")
        elif marks := yue_markers("\n".join(l.text for l in doc.lines)):
            # ★粵語同一套提醒★（2026-10-11）只有寫了口語字的歌抓得到（見 yue_markers）
            store.warn(
                f"這份歌詞看起來是粵語（出現「{'、'.join(marks[:6])}」等粵語用字），"
                f"但語言是「自動偵測」—— 逐字對齊會用國語發音去比對。建議到製作頁"
                f"把語言改成「粵語」再製作一次（人聲分離會沿用）；CLI 用 --language yue")

    def _s5_asr(self, ctx: dict, store: JobStore, language: str) -> dict:
        """`--lyrics-source asr`：走 GPU 子行程做語音辨識（§4.6 C）。

        `language` 是 `_resolve_language()` 定案的值（不能只信 spec.language，
        §6.3.1）。Whisper 偵測不到台語，只能靠使用者指定或檔名關鍵字；而檔名
        關鍵字判定出來的 nan 又會反過來改變該用哪個 ASR 模型，所以順序是
        「先定語系、再定模型」。
        """
        spec: JobSpec = ctx["spec"]
        asr_model = s5_asr.choose_asr(ctx["models"].get("asr", ""), language, self.cfg)

        res = run_stage_isolated(
            "S5_asr",
            {"work_dir": str(ctx["work_dir"]),
             "vocals": str(ctx["work_dir"] / "vocals.flac"),
             "asr": asr_model,
             "language": language,
             "opencc_mode": self.cfg.get("lyrics", {}).get("opencc_mode", "s2tw"),
             "min_gap_ms": self.cfg.get("countdown", {}).get("min_gap_ms", 5000),
             "meta": ctx["ingest"]["meta"]},
            timeout_s=self.cfg["hardware"]["subprocess_timeout_s"],
            device=spec.device,
            on_progress=lambda p, m: self.on_progress("S5_lyrics", p, m),
            cancel=self.cancel,
        )
        if res.get("cancelled"):
            raise JobCancelled("使用者已取消")
        # ★降級要講，而且要講實話★ 成功與失敗要說不同的話，
        #   且 CPU 不是萬用退路 —— 見 _report_cpu_retry() 的說明
        self._report_cpu_retry(res, store)
        if not res["ok"]:
            raise RuntimeError(res["error"])
        r = res["result"]
        if r.get("asr_downgraded"):
            store.warn(r["asr_downgraded"])
        if r.get("asr_uploaded"):
            store.warn(r["asr_uploaded"])
        if r.get("dropped_segments"):
            # ★丟掉的內容必須講★ 靜靜刪掉模型的輸出，出問題時無從追查。
            #   前奏／間奏／尾奏是 Whisper 幻覺的高發區（它會冒出「作词 ○○○」
            #   或 YouTube 字幕式的「请不吝点赞 订阅 转发」）。
            detail = "；".join(f"{d['start_ms'] / 1000:.0f}s「{d['text'][:18]}」（{d['reason']}）"
                               for d in (r.get("dropped") or [])[:3])
            store.warn(f"語音辨識丟棄了 {r['dropped_segments']} 段疑似幻覺的結果：{detail}")
        if not r["line_count"]:
            # 辨識不出任何一行 —— 多半是這首歌根本沒有人聲，或分離失敗
            raise RuntimeError(
                "語音辨識沒有產出任何歌詞行 —— 這首可能是純演奏曲，"
                "或人聲太弱以致辨識結果全被幻覺過濾器擋下。"
                "請改用「自備歌詞檔」，或確認這首歌真的有人聲。")
        if not r["has_line_anchors"]:
            store.warn("AI 聽寫沒有拿到每一句的時間，只能整首一起對齊，逐字時間會比較不準")
        self._warn_if_taigi(ctx, store, language)
        # ╔══════════════════════════════════════════════════════════════════╗
        # ║ ★★ S5-C 的顯存峰值也要記 ★★（2026-09-14）                        ║
        # ║                                                                  ║
        # ║ 三個 GPU 階段裡，S3 與 S6 都把 `peak_allocated_mb` 寫進 meta，   ║
        # ║ **只有這裡漏了**。後果不是少一個數字而已 —— 交接檔從 2026-09-12 ║
        # ║ 就記著「Breeze-ASR-26 的顯存尚未量到，下次跑台語歌時補」，而在   ║
        # ║ 那之後台語歌其實已經跑過兩首（阿嬤的話、馬到成功），兩份         ║
        # ║ `job.json` 的 S5 meta 裡都沒有顯存欄位。                         ║
        # ║                                                                  ║
        # ║ ★「還沒量到」與「量了但沒存」看起來一模一樣★ —— 差別在於前者    ║
        # ║ 再跑一次就有，後者再跑一百次也不會有。                           ║
        # ╚══════════════════════════════════════════════════════════════════╝
        return {"artifacts": ["lyrics.json"],
                "meta": {**r,
                         # ★S6 讀這個值★ 見 _effective_language
                         "language_resolved": language,
                         "peak_allocated_mb": res["peak_allocated_mb"],
                         "peak_device_used_mb": res["peak_device_used_mb"]}}

    def _prepare_taps(self, ctx: dict, store: JobStore) -> None:
        """🎹 打點對齊的暫停前準備（§6.4.18）。字幕時間軸頁打點要用的三樣東西：

        ① 歌詞切成逐字（還沒有時間）—— 打點面板一個字一個格子，逐字模式要按到字。
          ★與 S6 同一支 tokenize★ S6 之後按索引對回這些字（鎖定的字原封不動），
          切法不同就會整句錯位。★只補沒有字的行★ 已經有字（例如以前對齊過、
          或使用者改用打點重做）的保留原樣，畫面上照樣看得到舊的時間。
          ★排第一個★ 最便宜；預覽底片在不在，是 awaiting_tap() 判斷「準備做完了
          沒有」的依據，所以底片一定最後做。
        ② waveform.json —— 時間軸頁畫波形（S6 之後會重算一次，內容相同）
        ③ 預覽底片 —— 打點時看的畫面（854×480、不燒字幕；純音訊來源用 S2 的背景）
        """
        spec: JobSpec = ctx["spec"]
        work_dir: Path = ctx["work_dir"]
        self.on_progress("S6_align", 2, "準備打點：把歌詞切成逐字")
        lp = work_dir / "lyrics.json"
        doc = LyricsDoc.model_validate_json(lp.read_text(encoding="utf-8"))
        filled = 0
        for line in doc.lines:
            # ★整行都還沒有時間、也沒鎖定的，照目前的斷詞重切★（2026-10-02）以前做的
            #   準備用的是舊規則（U+2002 空白、U+2800 點字空白會變成一個「字」）；
            #   有任何一個字有時間或被鎖定，就是對齊或打點過的資料，一個字都不碰
            if any(w.end_ms > w.start_ms or w.locked for w in line.words):
                continue
            toks = s6_align.tokenize(line.text)
            if [w.text for w in line.words] != toks:
                line.words = [Word(text=t) for t in toks]
                filled += 1
        if filled:
            lp.write_text(doc.model_dump_json(indent=2), encoding="utf-8")

        self.on_progress("S6_align", 8, "準備打點：擷取人聲波形")
        extract_waveform(work_dir / "vocals.flac", work_dir / "waveform.json",
                         self.cfg.get("alignment", {}).get("waveform_points_per_second", 50))

        # ★底片已經有、而且比來源新就沿用★ 以前做過的歌改用打點重做時不必再等一次
        prev = work_dir / "preview.mp4"
        src = next((p for p in work_dir.glob("source.*") if p.suffix != ".wav"), None)
        if not (prev.exists() and src is not None
                and prev.stat().st_mtime >= src.stat().st_mtime):
            s8_render.render_preview_footage(
                work_dir, resolution=spec.resolution,
                visual_opts=self._visual_opts(spec), cancel=self.cancel,
                on_progress=lambda p: self.on_progress(
                    "S6_align", 15 + p * 0.8, "準備打點：產生預覽底片"))
        self.on_progress("S6_align", 100,
                         "⏸ 等待打點：請到「字幕時間軸」頁的 🎹 打點模式，打完按「✅ 完成打點」")

    def _s6_align(self, ctx: dict, store: JobStore) -> dict:
        spec: JobSpec = ctx["spec"]
        aligner = ctx["models"].get("aligner", "ctc_forced_aligner")
        # ★用 S5 定案的語言，不是 spec.language★（2026-09-30）檔名判定成台語的歌，
        #   這裡原本拿到的是 auto —— 台羅那條路整個沒走到，見 _effective_language
        language = self._effective_language(ctx, store)
        # ★用主唱對齊★（§4.4.3）拿得到主唱軌就用它；拿不到 _ensure_backing 會講明，
        #   這次照原本用整條人聲
        vocals = ctx["work_dir"] / "vocals.flac"
        on_lead = bool(spec.align_on_lead) and self._ensure_backing(
            ctx, store, "S6_align", 0, 10, "用主唱對齊")
        # ★主唱軌大段沒聲音就不用主唱對齊★（見 backing.LEAD_MISSING_MAX 的方框）模型沒認出
        #   主唱、把歌聲分進和聲軌，那些歌詞在主唱軌裡沒有聲音 —— 實測整首錯位。改回整條人聲並講明
        if on_lead:
            miss = backing.lead_missing_ratio(ctx["work_dir"])
            if miss is not None and miss > backing.LEAD_MISSING_MAX:
                on_lead = False
                store.warn(f"主唱／和聲分離沒有認出這首的主唱：有在唱的時間裡 {miss:.0%} 的歌聲被分進和聲"
                           "（多人合唱、疊唱或特殊唱腔都可能）—— 用主唱對齊會整首錯位，這次改用整條人聲對齊")
        if on_lead:
            vocals = ctx["work_dir"] / backing.LEAD
        res = run_stage_isolated(
            "S6_align",
            {"work_dir": str(ctx["work_dir"]),
             "vocals": str(vocals),
             "model_dir": str(config.path_of("models_dir")),
             "aligner": aligner,
             "language": language,
             "min_gap_ms": self.cfg.get("countdown", {}).get("min_gap_ms", 5000),
             "waveform_pps": self.cfg.get("alignment", {}).get(
                 "waveform_points_per_second", 50),
             "vad_method": self.cfg.get("alignment", {}).get("vad_method", "energy"),
             "vad_threshold": self.cfg.get("alignment", {}).get("vad_threshold", 0.06),
             "low_confidence_threshold": self.cfg.get("alignment", {}).get(
                 "low_confidence_threshold", 0.30)},
            timeout_s=self.cfg["hardware"]["subprocess_timeout_s"],
            device=spec.device,
            on_progress=lambda p, m: self.on_progress("S6_align", p, m),
            cancel=self.cancel,
        )
        if res.get("cancelled"):
            raise JobCancelled("使用者已取消")
        # ★降級要講，而且要講實話★ 成功與失敗要說不同的話，
        #   且 CPU 不是萬用退路 —— 見 _report_cpu_retry() 的說明
        self._report_cpu_retry(res, store)
        if not res["ok"]:
            raise RuntimeError(res["error"])
        r = res["result"]
        if r.get("aligner_downgraded"):
            # §6.4.1 的降級鏈：拿不到指定的對齊器就換一個能跑的，但必須講
            store.warn(r["aligner_downgraded"])
        if r.get("aligner_uploaded"):
            # §6.6 鐵則 5：人聲送到外部服務一定要留痕跡（與 S3／S5 同一套）
            store.warn(r["aligner_uploaded"])
        # ★行長度不合理★ 對齊把這幾行放到錯的音訊位置去了，
        #   字幕會在畫面上掛很久不走。程式不自作主張改資料（改了只是
        #   把錯誤藏起來），而是明白告訴使用者哪幾行要檢查。
        if r.get("over_long_lines"):
            rows = "、".join(f"第{o['index'] + 1}行「{o['text']}」"
                             f"{o['ms'] / 1000:.0f}秒" for o in r["over_long_lines"][:3])
            more = (f"，另有 {len(r['over_long_lines']) - 3} 行"
                    if len(r["over_long_lines"]) > 3 else "")
            store.warn(f"有 {len(r['over_long_lines'])} 行的時間長度異常（{rows}{more}），"
                       f"字幕會在畫面上停留過久，建議到字幕時間軸頁修正")
        # ★行序倒退要單獨講★（2026-09-14）這與「行太長」是兩種不同的錯法：
        #   前者是行被拉長，後者是行被放到**前面**去了。實測重複出現的歌詞
        #   （〈我問天〉的「我問天」）會被 CTC 對到前一次的位置。
        if r.get("out_of_order_lines"):
            rows = "、".join(
                f"第{o['index'] + 1}行「{o['text']}」早了 "
                f"{o['earlier_by_ms'] / 1000:.1f} 秒"
                for o in r["out_of_order_lines"][:3])
            more = (f"，另有 {len(r['out_of_order_lines']) - 3} 行"
                    if len(r["out_of_order_lines"]) > 3 else "")
            store.warn(
                f"有 {len(r['out_of_order_lines'])} 行被對到前面去了（{rows}{more}）——"
                f"重複出現的歌詞容易對錯位置，建議到字幕時間軸頁確認")
        # ★被硬塞進一小段音訊的行★（2026-09-18 使用者回報）
        #   這是三種行級錯法裡**最嚴重**的一種：它不只是那一行不準，而是
        #   「後面每一句都跟著往前挪一格」。使用者的原話是「人聲還沒唱就
        #   出現歌詞」「倒數結束後接的是第二句」—— 光看低信心度的統計數字
        #   完全猜不到會是這個症狀，所以要單獨講，而且要講**症狀**。
        # ★擠壓行全都是「多貼沒唱」的那幾行時，不發擠壓警告★（2026-10-21〈開始懂了〉）
        #   擠壓警告的結論是「後面每一句會跟著往前錯一格」，但多貼的情況後面其實都對 ——
        #   兩則警告講相反的話，使用者不知道該信哪個。下面的「沒唱」警告會講對的那一個。
        unsung_idx = {u["index"] for u in r.get("unsung_lines") or []}
        crammed_rest = [c for c in r.get("crammed_lines") or [] if c["index"] not in unsung_idx]
        if crammed_rest:
            c = crammed_rest[0]
            rows = "、".join(f"第{o['index'] + 1}行「{o['text']}」"
                             f"（{o['words']} 字擠在 {o['seconds']} 秒）"
                             for o in crammed_rest[:2])
            more = (f"，另有 {len(crammed_rest) - 2} 行"
                    if len(crammed_rest) > 2 else "")
            # 原因那一句看擠壓行是不是重複句（可能多寫了一段），見 crammed_cause()
            cause = crammed_cause(crammed_rest)
            store.warn(
                f"★有 {len(crammed_rest)} 行的字被擠在很短的時間裡★（{rows}{more}）"
                f"—— 全曲每秒約 {c['median_density']} 字，這幾行卻到 {c['density']} 字。"
                f"{cause}請到字幕時間軸頁從第"
                f"{crammed_rest[0]['index'] + 1}行開始核對")

        # ★被丟到離其他歌詞很遠的孤立行★（2026-09-18 使用者回報）
        #   〈可惜沒如果〉的第一句被對到 02:27，第二句在 03:41 —— 中間空了
        #   69 秒，其餘 46 行全對。★這種行的字密度是正常的★，所以上面那支
        #   crammed 偵測不到；使用者看到的是「第一句太早出現」。
        #   要講得出「它應該在哪」—— 只說「這行很可疑」等於把問題丟回去。
        if r.get("stranded_lines"):
            rows = "、".join(
                f"第{o['index'] + 1}行「{o['text']}」（現在在 {_mmss(o['start_ms'])}，"
                f"距離第{o['suggest_near_index'] + 1}行有 {o['gap_ms'] / 1000:.0f} 秒）"
                for o in r["stranded_lines"][:2])
            more = (f"，另有 {len(r['stranded_lines']) - 2} 行"
                    if len(r["stranded_lines"]) > 2 else "")
            first = r["stranded_lines"][0]
            # ★有「有人聲、還沒字幕」的位置就講那裡★（2026-10-21〈開始懂了〉）舊版一律講
            #   錨點那一行的時間（0:36＝第 2 行自己的開頭），照做還是錯；真正開唱是 0:29.5。
            #   時間軸頁那一行旁邊有「移到 …」按鈕（editor-lines.js），一按就搬過去。
            sug = first.get("suggest_start_ms")
            fix = (f"請到字幕時間軸頁按第{first['index'] + 1}行旁邊的「移到 {_mmss_t(sug)}」"
                   f"（{_mmss_t(sug)} 開始有人聲、還沒有字幕），或自己拖過去；"
                   if sug is not None else
                   f"請到字幕時間軸頁把第{first['index'] + 1}行拖到 "
                   f"{_mmss(first['suggest_near_ms'])} 附近；")
            store.warn(
                f"★有 {len(r['stranded_lines'])} 行被丟到離其他歌詞很遠的地方★"
                f"（{rows}{more}）—— 這一行的字距是正常的，只是**整行被放錯位置**，"
                f"多半是那個時間點有別的人聲（MV 開頭的試聽片段、長片的前段、MV 的對白、"
                f"人聲分離的殘留）被當成了這句。"
                f"{fix}**其餘各行不受影響，不必整首重對**")

        # ★歌詞多貼了、實際上沒唱的行★（2026-10-21〈開始懂了〉）一行攤進沒有人聲的間奏、
        #   旁邊幾行擠在一起。後面的句子是對的 —— 只要刪掉這幾行（時間軸頁那幾行旁邊有按鈕）。
        if r.get("unsung_lines"):
            u = r["unsung_lines"]
            rows = "、".join(f"第{o['index'] + 1}行「{o['text']}」" for o in u[:3])
            more = f"，另有 {len(u) - 3} 行" if len(u) > 3 else ""
            store.warn(
                f"★有 {len(u)} 行可能根本沒唱★（{rows}{more}，在 {_mmss_t(u[0]['start_ms'])} 附近）"
                f"—— 這幾行被擠在一起、或攤進沒有人聲的間奏，AI 也完全沒把握。"
                f"多半是**貼的歌詞多了這幾行**（例如第二段實際上沒有重唱主歌開頭那幾句）。"
                f"★後面的句子是對的★，到字幕時間軸頁聽一下，確定沒唱就按那幾行旁邊的"
                f"「這行沒唱？刪掉」；下次製作時也可以先把歌詞裡多的這幾行拿掉")

        # ★歌詞可能少寫了一段重複★（2026-09-30，§6.4.13）
        #   這是「錯幾十秒、卻沒有任何警告」的那一種 —— 實測八首故意少寫一段的歌，
        #   原本的四種偵測一次都沒響。★要講得出「少了哪一段」★ 把對得上的那幾句
        #   直接寫出來，使用者才知道要補什麼。
        if msg := missing_repeat_warning(r.get("missing_repeat")):
            store.warn(msg)

        if r["low_confidence_words"]:
            # ★講清楚那個分數是「誰對誰錯」★（2026-09-17 使用者問「53/228 是
            #   對的還是錯的？」）原本寫「53/228 個字的對齊信心度偏低」——
            #   分子分母看得出來，但看不出**哪一邊是壞的**，也看不出「信心度低」
            #   不等於「對錯了」。這是模型自評沒把握，多半是氣音、長音、疊字。
            msg = (f"全曲 {r['words']} 個字裡，有 {r['low_confidence_words']} 個"
                   f"**模型自己沒把握**（不代表一定對錯，常見於氣音、長音、疊字）"
                   f"—— 已在字幕時間軸頁標註，建議去聽一下那幾個字")
            # ★比例太高時要給得出「那我該怎麼辦」★（2026-09-18）
            #   〈夢中的情話〉是 43%（正常水準約 12%），而使用者從那句話
            #   完全看不出下一步該做什麼。列出兩個**這個專案真的會遇到**的
            #   原因：沒有行級時間戳、以及台語歌詞（uroman 把漢字按國語念，
            #   台語的音素根本對不上，見 ctc_aligner._ISO3）。
            ratio = r["low_confidence_words"] / max(r["words"], 1)
            if ratio >= LOW_CONF_HINT_RATIO:
                causes = []
                if not r.get("had_line_anchors"):
                    causes.append("**歌詞沒有每一句的時間**（純文字只能整首一起對齊）"
                                  "—— 換成有時間標記的歌詞檔（.lrc）會差很多")
                # ╔══════════════════════════════════════════════════════════╗
                # ║ ★★ 台語這條原本寫「目前無解」—— 那句話已經過期了 ★★      ║
                # ║                                                          ║
                # ║ 2026-09-27 的台羅改動（`app/core/tailo.py`，§6.4.5）就是  ║
                # ║ 它的解：漢字先轉臺灣閩南語羅馬字再送去對齊，而不是讓      ║
                # ║ uroman 按國語念。實測低信心字少三到六成。                ║
                # ║ ★留著那句「無解」會讓使用者放棄一條真的有效的路★         ║
                # ║                                                          ║
                # ║ ★而且現在判斷得出來，不必再用「如果」★ 語系就在 spec 裡， ║
                # ║   與 S6 內部 `_tailo_text()` 用的是同一個值 —— 講得準才   ║
                # ║   不會對國語歌誤導。                                     ║
                # ╚══════════════════════════════════════════════════════════╝
                from app.core import tailo  # noqa: PLC0415 — 只在要講話時才載入
                if language == "nan":
                    if tailo.available():
                        causes.append(
                            "**台語歌**：已把漢字轉成台羅再對齊（比按國語發音"
                            "準得多），但辭典對歌詞用字的覆蓋率約四分之三，"
                            "轉不出來的行會逐行退回國語拼音 —— 這些行就是"
                            "信心度偏低的主要來源")
                    else:
                        causes.append(
                            "**台語歌，而且 taibun 沒有安裝**：目前是讓對齊器"
                            "把漢字按**國語**發音轉成羅馬拼音，台語的音素對不上"
                            " —— 跑一次 `uv sync` 裝上 taibun 就會改用台羅，"
                            "實測低信心字少三到六成")
                elif language == "yue":
                    from app.core import jyutping  # noqa: PLC0415
                    if jyutping.available():
                        causes.append(
                            "**粵語歌**：已同時試粵拼與國語拼音、取模型較有把握的那個；"
                            "實測粵語歌按國語拼音反而常對得比較準（§6.4.22），所以低信心"
                            "多半要靠 .lrc 的行時間或到時間軸頁手動調")
                    else:
                        causes.append(
                            "**粵語歌，而且 ToJyutping 沒有安裝**：目前是按**國語**發音"
                            "對齊 —— 跑一次 `uv sync` 會多試粵拼（實測效果有限，§6.4.22）")
                elif language != "zh":
                    # 明確指定了別的語言（或 auto）時才提 —— 對國語歌講死了只會誤導
                    causes.append(
                        "**如果這是台語或粵語歌**：要在製作頁的語言選單指定（CLI "
                        "`--language nan`／`yue`）才會走台羅或粵拼；否則漢字會按國語發音"
                        "轉成羅馬拼音，音素對不上")
                msg += (f"\n比例偏高（超過 {LOW_CONF_HINT_RATIO:.0%}，一般約一成），"
                        "常見原因："
                        + "；".join(f"{'①②③'[i]}{c}" for i, c in enumerate(causes)))
            store.warn(msg)
        voice = self._voice_parts(ctx, store)
        return {
            "artifacts": ["lyrics.json", "waveform.json", "lyrics.s6.json"],
            "meta": {**{k: v for k, v in r.items() if k != "waveform"},
                     # 事後追查「這首是按什麼發音對齊的」—— 使用者選 auto 時
                     # 可能是 S5 依檔名判定的 nan
                     "language": language,
                     # 實際用哪條人聲對齊（勾了「用主唱對齊」但模型沒下載時是 False）
                     "align_on_lead": on_lead,
                     # 合唱歌依聲音判斷聲部的結果（§6.4.15；沒啟用時只記清掉幾行）
                     "voice_parts": voice,
                     "waveform_kb": r["waveform"]["size_kb"],
                     "peak_allocated_mb": res["peak_allocated_mb"],
                     "peak_device_used_mb": res["peak_device_used_mb"]},
        }

    def _voice_parts(self, ctx: dict, store: JobStore) -> dict:
        """合唱歌依聲音判斷聲部（§6.4.15 情況二）。S6 對齊完之後做。

        ★只在使用者勾了「這首是合唱歌」才跑★ 聲音判斷不出是不是合唱歌
          （獨唱歌也會被判出兩種聲音）—— 使用者定案只看手動指定。
        ★沒勾也要呼叫★ 上一次依聲音標的要清掉（使用者剛把它關掉時，PARAM_AFFECTS_STAGE
          讓 S6 重跑，就是為了走到這裡）。
        ★失敗不可以讓 S6 失敗★ 這只是上色，歌詞與時間都已經對好了。
        """
        from app.core.pipeline import voice_parts  # noqa: PLC0415

        spec: JobSpec = ctx["spec"]
        work_dir = ctx["work_dir"]
        enabled = bool(spec.auto_singer and spec.singer_from_audio)
        try:
            if not enabled:
                return voice_parts.apply(work_dir, enabled=False)
            if voice_parts.unlabeled_lines(work_dir) == 0:
                # 歌詞標記已經把每一行都標好了 —— 不必花 3.5 分鐘聽
                return {**voice_parts.apply(work_dir, enabled=False), "skipped": "all_labeled"}
            model_dir = config.path_of("models_dir") / "人聲分離"
            if not voice_parts.ready(work_dir):
                if missing := voice_parts.missing_models(model_dir):
                    store.warn(
                        "勾了「這首是合唱歌」，但依聲音判斷聲部要用的模型還沒下載"
                        f"（{len(missing)} 個，共約 1 GB）—— 到「設定」頁的模型區「聲部判斷」"
                        "下載後再製作一次（只會重跑對齊之後的步驟）。這次先不分色")
                    return {**voice_parts.apply(work_dir, enabled=False), "skipped": "no_model"}
                res = run_stage_isolated(
                    "S6_voice",
                    {"work_dir": str(work_dir), "vocals": str(work_dir / "vocals.flac"),
                     "model_dir": str(model_dir)},
                    timeout_s=self.cfg["hardware"]["subprocess_timeout_s"],
                    device=spec.device,
                    on_progress=lambda p, m: self.on_progress("S6_align", 90 + p / 10, m),
                    cancel=self.cancel,
                )
                if res.get("cancelled"):
                    raise JobCancelled("使用者已取消")
                if not res["ok"]:
                    raise RuntimeError(res["error"])
            stats = voice_parts.apply(work_dir, enabled=True)
        except JobCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 — 見 docstring：上色失敗不擋製作
            store.warn(f"依聲音判斷聲部失敗（{type(exc).__name__}: {str(exc)[:160]}）"
                       "—— 歌詞與時間不受影響，只是這次沒有分色")
            return {"error": f"{type(exc).__name__}: {exc}"[:300]}
        if msg := voice_parts_warning(stats):
            store.warn(msg)
        return stats

    def _s7_ass(self, ctx: dict, store: JobStore) -> dict:
        # 字型版本鎖定（§8.1）—— 只警告不擋，使用者有權換自己的字型
        for msg in fonts.verify(config.path_of("fonts_dir")):
            store.warn(msg)
        res = s7_ass.run(ctx["work_dir"], self.cfg, ctx["spec"],
                         report=lambda p, m: self.on_progress("S7_ass", p, m))
        # ★這首歌的字，選的字型裡有沒有★（2026-10-09）沒有的字 libass 會悄悄換別的
        #   字型畫（台語用字最常中）—— 要在出片前講，見 glyphcheck 的方框。只提醒不擋。
        try:
            from app.core import glyphcheck  # noqa: PLC0415
            from app.core.ass.themes import get_theme  # noqa: PLC0415
            spec: JobSpec = ctx["spec"]
            doc = LyricsDoc.model_validate_json(
                (Path(ctx["work_dir"]) / "lyrics.json").read_text(encoding="utf-8"))
            report = glyphcheck.song_report(doc, get_theme(spec.theme, spec.theme_overrides))
            for msg in glyphcheck.warning_text(report):
                store.warn(msg)
            res["missing_glyphs"] = report
        except Exception:  # noqa: BLE001 — 檢查失敗不能擋住字幕
            pass
        if res["infocard_events"] == 0 and ctx["spec"].infocard:
            store.warn("前奏太短，已自動關閉前奏資訊卡（§8.4 降級行為）")
        return {"artifacts": ["subtitle.ass"], "meta": res}

    def _s8_render(self, ctx: dict, store: JobStore) -> dict:
        spec: JobSpec = ctx["spec"]
        meta = ctx["ingest"]["meta"]
        # ★輸出檔名一定要過 strip_illegal★ 專案早就有這道防護，但原本只用在
        #   song_id，輸出檔名直接用原始中繼資料 —— 而 YouTube 標題常帶冒號
        #   （「周杰倫 Jay Chou (特別演出: 派偉俊)」），在 NTFS 上那是 ADS
        #   分隔符，成品會被寫進另一個檔案的資料流、在檔案總管完全看不見。
        #   詳見 s1_ingest.strip_illegal() 的說明。
        # ★檔名格式：歌手_歌名★（2026-10-08 使用者要求，例：藍又時_孤單心事、
        #   向蕙玲&沈建豪_東京戀情）由 config.yaml 的 output.filename_template 決定，
        #   見 s1_ingest.output_name()。
        name = s1_ingest.output_name(meta, self.cfg, profile=spec.profile)
        out_dir = Path(spec.output_dir)
        if not out_dir.is_absolute():
            out_dir = config.ROOT / out_dir

        # 防覆蓋策略（§4.9.4）：這支輸出檔是不是「這個 job 自己產的」？
        #
        # ★判準是所有權，不是「檔案存不存在」，也不是「輸入有沒有比較新」★
        #   （2026-09-04 兩次修正才找對方向）
        #
        #   一開始只看檔案在不在 —— 上游重算完，S8 抱著舊影片印綠色 ✓，
        #   交付過期成品且毫無提示。
        #   改成比對輸入檔 mtime 仍然不夠：這次是參數（--hardsub）和程式碼
        #   變了，輸入檔一個位元都沒動，照樣跳過。
        #
        #   這道保護真正要防的是「洗掉別首歌的成品」。job.output 已經指向
        #   這支檔案，就代表它是本 job 上一輪的產物，重壓不會失去任何東西 ——
        #   使用者重跑就是要新的結果。反之（job.output 未設或指向別處），
        #   這支檔案來歷不明，一律保護。
        #
        #   中斷續跑不需要這道判斷把關：S8 若上一輪已完成，狀態機在更外層
        #   就跳過了，根本不會走到這裡。
        target = out_dir / f"{name}.{spec.container}"
        if target.exists() and not spec.overwrite and store.job.output != str(target):
            # ★這裡一定要 warn★（2026-09-13）
            #   `store.skip()` 設的 SKIPPED 與 skip_reason，會被外層統一的
            #   `store.done()` 連同這裡回傳的 meta 一起覆寫掉 —— 狀態變回
            #   done、理由整句消失。結果使用者只看到摘要上的「✓ S8」和最後
            #   印出來的輸出路徑，而那個檔案的時間戳根本沒變，會理所當然地
            #   以為重壓成功了。實測踩到：`--render-only 七里香` 之後檔案
            #   還是前一天的，CLI 卻一路打勾。
            #   warn 會進 job.warnings，CLI 與 Web UI 都會把它顯示出來。
            # ★解法要講使用者眼前看得到的東西★ 這則訊息 CLI 與 Web UI 都會
            #   顯示，只講旗標的話，Web UI 使用者根本不知道要去哪裡按。
            msg = (f"輸出已存在、且不是這個工作區產出的，這次沒有重新壓制："
                   f"{target.name}　要覆蓋請勾選「覆蓋既有輸出」"
                   f"（CLI：--overwrite）")
            store.skip("S8_render", msg)
            store.warn(msg)
            store.job.output = str(target)
            return {"meta": {"skipped_existing": True, "skip_reason": msg}}

        self.on_progress("S8_render", 2, "封裝中")
        res = s8_render.run(
            ctx["work_dir"], out_dir, name,
            mode=spec.mode, container=spec.container, resolution=spec.resolution,
            subtitle=(ctx["work_dir"] / "subtitle.ass") if spec.mode == "full" else None,
            fonts_dir=config.path_of("fonts_dir"),
            hardsub=spec.hardsub,
            # ★每首的設定覆蓋全域預設★（2026-09-14）字幕位置因片而異：
            #   新式 MV 壓在最底部，老 KTV 帶高得多（實測〈我問天〉在
            #   畫面高度的 69.6%–90%）。spec 沒給就沿用 config 的值。
            # ★單首設定疊在 config 之上，None 代表「沒指定、沿用全域」★
            #   三個欄位同一套規則，所以用迴圈組出來 —— 各寫一行的話，
            #   日後加第四個一定會漏掉其中一處。
            # ★2026-09-19 真的加了第四個（hardsub_regions）★ 上面那句
            #   「日後加第四個一定會漏掉其中一處」的預言成立了 —— 因為寫成
            #   迴圈，這次只加一行、沒有任何地方要同步修改。
            #   矩形要轉成純 dict：s8_render 是 pipeline 層，不認識 pydantic
            #   模型（它也被 CLI 直接呼叫，那邊傳進來的本來就是 dict）。
            hardsub_opts={**self.cfg.get("render", {}),
                          **{k: v for k, v in (
                              ("hardsub_band_ratio", spec.hardsub_band_ratio),
                              ("hardsub_blur_sigma", spec.hardsub_blur_sigma),
                              ("hardsub_feather_ratio", spec.hardsub_feather_ratio),
                              ("hardsub_regions",
                               [r.model_dump() for r in spec.hardsub_regions]
                               if spec.hardsub_regions else None),
                          ) if v is not None}},
            visual_opts=self._visual_opts(spec),
            # 壓制後順便產出預覽底片（同一個 ffmpeg 指令的第二個輸出，
            # 來源只解碼一次）。模式一不產 —— 沒有字幕要疊，且會拖慢極速檔。
            preview_path=((ctx["work_dir"] / "preview.mp4")
                          if spec.mode == "full" and self.cfg.get(
                              "preview", {}).get("auto_generate", True) else None),
            # ★附加輸出（lrc／ass／mp3）★ 這個參數原本沒傳下去，
            #   使用者在 UI 勾了核取方塊卻什麼都沒產出（2026-09-06 回報）。
            extras=spec.extras,
            # 成品兩條音軌誰在前（2026-09-24）。只影響 -map 順序與 default 旗標
            track_order=spec.track_order,
            # NVENC 速度／畫質（2026-10-11 移進 config.yaml，使用者定案預設 p4）
            nvenc_preset=self.cfg.get("render", {}).get("nvenc_preset", "p4"),
            nvenc_cq=self.cfg.get("render", {}).get("nvenc_cq", 21),
            cancel=self.cancel,
            # ★做到「可以預覽」就停★（2026-09-19）只產預覽底片，不壓成品。
            #   第一次製作完成的當下使用者還沒開始調字幕，那一次壓制幾乎
            #   一定會被下一次「套用並重壓」取代 —— 實測長片省 67.6 秒。
            #   模式一沒有優化空間，s8_render 會自己降級；純音訊來源（2026-10-05 起）
            #   只產背景底片，與樣式設定頁點背景卡片時做的是同一支。
            preview_only=spec.stop_at_preview,
            # 壓制佔掉 S8 幾乎全部的時間，直接把它的 0–100 當成本階段進度
            on_progress=lambda p: self.on_progress("S8_render", p, "壓制中"),
        )
        # ★沒有成品時不可以覆寫 output★ 停在預覽的那次回傳 None，
        #   直接寫進去會把上一次真的壓出來的成品路徑抹掉。
        if res.get("output"):
            self._retire_renamed_output(store, Path(res["output"]))
            store.job.output = res["output"]
        if res.get("preview_only"):
            self.on_progress("S8_render", 100,
                             f"預覽底片完成 {res['size_mb']} MB（尚未產生成品）")
            return {"meta": {"preview": res["preview"], "preview_only": True,
                             "preview_hardsub": res.get("preview_hardsub"),
                             # 純音訊：底片裡是哪一組背景（樣式設定頁據此決定要不要換）
                             "preview_background": res.get("preview_background"),
                             "notes": res["notes"]}}
        self.on_progress("S8_render", 100, f"完成 {res['size_mb']} MB")
        return {"meta": {"output": res["output"], "size_mb": res["size_mb"],
                         "video_copied": res["video_copied"],
                         "audio_only_source": res["audio_only_source"],
                         "preview": res["preview"],
                         # 預覽底片裡烘了什麼模糊 —— 樣式設定頁據此決定要不要即時近似
                         "preview_hardsub": res.get("preview_hardsub"),
                         "preview_background": res.get("preview_background"),
                         "notes": res["notes"]}}

    def _retire_renamed_output(self, store: JobStore, new: Path) -> None:
        """這首歌上一次的成品換了檔名時，把舊檔（連同副輸出）送進資源回收桶。

        ╔══════════════════════════════════════════════════════════════════╗
        ║ ★★ 為什麼要處理 ★★（2026-10-08 成品檔名改成「歌手_歌名」）        ║
        ║                                                                  ║
        ║ 重壓一首舊歌，新成品叫「藍又時_孤單心事.mkv」，舊的「孤單心事 -   ║
        ║ 藍又時.mkv」卻原封不動留在輸出資料夾 —— 同一首歌兩支成品，而且    ║
        ║ job.output 改指新檔之後，製作頁的「刪除成品」再也找不到舊的那支。 ║
        ║ 歌手歌名在進度區改過之後重壓，也是同一回事。                     ║
        ║                                                                  ║
        ║ 檔名沒變時，重壓本來就是覆蓋自己的上一支成品；換了檔名的處理要    ║
        ║ 與它等價 —— 只是改走資源回收桶，救得回來。                       ║
        ╚══════════════════════════════════════════════════════════════════╝
        ★只處理「同一個資料夾」★ 換了輸出資料夾的，舊成品是使用者放在別處的，
          維持改版前的行為不動。
        ★job.output 才算數★ 那是這個工作區自己產出的檔案；資料夾裡其他同名
          的東西一概不碰。
        """
        prev = store.job.output
        if not prev:
            return
        old = Path(prev)
        try:
            if old.resolve() == new.resolve() or old.parent.resolve() != new.parent.resolve():
                return
        except OSError:
            return
        if not old.exists():
            return
        # ★只換了容器（同名 .mp4 ↔ .mkv）不算改名★ 兩種格式各留一支是改版前就有的
        #   行為，使用者可能是刻意兩種都要
        if old.stem == new.stem:
            return
        from app.core import trash  # noqa: PLC0415
        # 與 main._outputs_of 同一組副輸出（伴奏 MP3 叫「<名稱>（伴奏）.mp3」）
        targets = [old, old.with_suffix(".lrc"), old.with_suffix(".ass"),
                   old.with_name(f"{old.stem}（伴奏）.mp3")]
        moved, kept = [], []
        for t in targets:
            if not t.exists():
                continue
            try:
                trash.delete(t)
                moved.append(t.name)
            except trash.TrashError:
                kept.append(t.name)
        if moved:
            self.on_progress("S8_render", 100,
                             f"成品改名為「{new.name}」，舊檔已移到資源回收桶：{'、'.join(moved)}")
        if kept:
            store.warn(f"成品已改名為「{new.name}」，但舊檔名的檔案正被別的程式開著、"
                       f"沒能移走，仍留在輸出資料夾：{'、'.join(kept)}", stage="S8_render")

    def _s9_cleanup(self, ctx: dict, store: JobStore) -> dict:
        # ★停在預覽時絕對不能清理★ S9 會刪掉 preview.mp4（它的前提是
        #   「成品都壓好了，中間檔可以丟」）—— 而這個模式下成品還沒產生，
        #   底片正是接下來要拿來調字幕的東西，刪了就要再等一次 28 秒。
        if ctx["spec"].stop_at_preview:
            msg = "停在預覽模式，暫不清理（產生成品後才會清）"
            store.skip("S9_cleanup", msg)
            return {"meta": {"skipped": True, "reason": msg}}
        r = self.cfg["retention"]
        res = s9_cleanup.run(ctx["work_dir"], keep_vocals=r["keep_vocals"],
                             keep_source=r["keep_source"], keep_preview=r["keep_preview"],
                             # 線上來源才有下載暫存要清（見 s9_cleanup._purge_staging）
                             source_url=ctx["spec"].input_ref)
        self.on_progress("S9_cleanup", 100,
                         f"釋出 {res['freed_mb']} MB，保留 {res['retained_mb']} MB")
        return {"meta": res}
