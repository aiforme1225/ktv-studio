"""`job.json` 的持久化與階段狀態機（規格書 §4.1）。

★本模組會被父行程 import，不得引入 torch★

為什麼不能「只看輸出檔存不存在」就決定要不要重跑：
若上次死在「S3 分離完成、S6 對齊失敗」，只看成品檔不存在就整首重跑，
會白白重跑好幾分鐘的人聲分離。這是本專案最容易被忽略、卻最浪費時間的坑。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from app.core.models import (
    FAST_MODE_SKIPPED,
    PARAM_AFFECTS_STAGE,
    STAGE_ORDER,
    Job,
    JobSpec,
    JobWarning,
    StageState,
    StageStatus,
    downstream_of,
    now_iso,
)

# job.json 取代撞上別人正在讀時重試幾次、每次等多久（見 JobStore.save）
SAVE_REPLACE_TRIES = 20
SAVE_REPLACE_WAIT_S = 0.1

# 🎹 打點對齊在製作頁「歌詞對齊」選單上的代號（與 s6_align.TAP_ALIGNER 相同；
#   這裡不 import s6_align —— jobstore 是最底層的模組，不該反過來依賴管線）
TAP_ALIGNER = "tap"


def awaiting_tap(job: Job) -> bool:
    """這首是不是「停在 S6 之前，等使用者打點」（§6.4.18）。

    ★判準只寫在這裡一份★ 製作頁、批次佇列、時間軸頁、CLI、各端點都問它 ——
      各自湊條件的話，遲早有一處湊錯（同 `_job_row` 的 stop_at_preview）。

    條件：選了打點對齊、還沒按「完成打點」、S5 做完、S6 還沒做，
    而且★暫停前的準備做完了★（波形與預覽底片都在）—— 準備到一半被取消的，
    不算等待打點，要續跑把準備做完。
    """
    if job.spec.aligner_model != TAP_ALIGNER or job.tap_done:
        return False
    st = job.stages
    if "S5_lyrics" not in st or "S6_align" not in st:
        return False
    if st["S5_lyrics"].status not in (StageStatus.DONE, StageStatus.SKIPPED):
        return False
    if st["S6_align"].status != StageStatus.PENDING:
        return False
    wd = Path(job.work_dir)
    return (wd / "waveform.json").exists() and (wd / "preview.mp4").exists()


# 改樣式、歌詞或背景只會把這幾個標回 pending（不必重跑 AI）。★S2 也算★ 純音訊的歌換背景
#   會重設 S2（畫面層）—— 少了它，換過背景的歌會被當成「做到一半」（2026-10-12 實測抓到）
RESTYLE_STAGES: frozenset[str] = frozenset({"S2_visual", "S7_ass", "S8_render", "S9_cleanup"})

# phase 的值（顯示文字在前端 common.js 的 PHASES，一份）
PHASES = ("failed", "awaiting_tap", "preview", "stale", "done", "partial", "new")


def phase_of(job: Job) -> str:
    """這首歌「現在在哪一步」—— 批次佇列、製作頁工作區清單、完成通知共用（2026-10-12）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 判準只寫在這裡一份 ★★                                            ║
    ║                                                                      ║
    ║ 改版前前端各自用「完成幾個階段」湊狀態，結果兩種情況都講錯：          ║
    ║   · 剛停在預覽的歌每個階段都跑完了 → 被叫成「完成」，其實還沒有成品  ║
    ║   · 停在預覽後改過樣式（S7 之後標回 pending）→ 叫「未完成 67%」，    ║
    ║     還給一顆「續跑」—— 按了只會再做一次預覽，看起來像卡住或壞掉     ║
    ╚══════════════════════════════════════════════════════════════════════╝

      failed        有階段失敗
      awaiting_tap  停在 S6 之前等打點（判準見 awaiting_tap）
      preview       預覽好了、還沒有成品 —— 等使用者確認後按「產生成品」
                    （之後改過樣式或歌詞、S7 之後待重跑，也還是這一步）
      stale         有成品，但之後改過樣式或歌詞，成品要重壓才會是新的
      done          成品完成
      partial       做到一半（中斷、取消）
      new           一個階段都還沒做
    """
    st = job.stages
    if any(s.status == StageStatus.FAILED for s in st.values()):
        return "failed"
    if awaiting_tap(job):
        return "awaiting_tap"
    undone = {n for n, s in st.items() if s.status not in (StageStatus.DONE, StageStatus.SKIPPED)}
    started = any(s.status in (StageStatus.DONE, StageStatus.SKIPPED) for s in st.values())
    has_preview = (Path(job.work_dir) / "preview.mp4").exists()
    if not undone:
        # 每個階段都跑完卻沒有成品 ＝ 停在預覽（模式一一律直接出成品，不會走到這裡）
        return "done" if job.output or not has_preview else "preview"
    if started and undone <= RESTYLE_STAGES:
        if job.output:
            return "stale"
        if has_preview:
            return "preview"
    return "partial" if started else "new"


class JobStore:
    """一首歌一份 `job.json`。所有狀態轉移都經過這裡，不散落在 pipeline 各處。"""

    def __init__(self, job: Job):
        self.job = job
        # ★本次執行真正跑過的階段★（2026-09-14）只存在記憶體裡，不寫進
        #   job.json —— 它描述的是「這一次跑了什麼」，不是工作的持久狀態。
        #   摘要要靠它才分得出「這次算的」與「沿用上次結果」，見 summary()。
        self._ran_now: set[str] = set()

    # ── 建立與載入 ────────────────────────────────────────────────────
    @classmethod
    def create(cls, job_id: str, song_id: str, work_dir: Path, spec: JobSpec) -> JobStore:
        stages = {
            name: StageState(
                status=StageStatus.SKIPPED if (spec.mode == "fast" and name in FAST_MODE_SKIPPED)
                else StageStatus.PENDING
            )
            for name in STAGE_ORDER
        }
        job = Job(job_id=job_id, song_id=song_id, work_dir=str(work_dir),
                  spec=spec, stages=stages)
        store = cls(job)
        store.save()
        return store

    @classmethod
    def load(cls, work_dir: Path) -> JobStore | None:
        p = Path(work_dir) / "job.json"
        if not p.exists():
            return None
        try:
            return cls(Job.model_validate_json(p.read_text(encoding="utf-8")))
        except Exception:
            return None  # 壞掉的狀態檔當成不存在，由呼叫端重建

    @classmethod
    def list_all(cls, workspace_root: Path) -> list[JobStore]:
        """掃描工作區根目錄，載入所有 `job.json`。新到舊排序。

        佇列頁與 `GET /api/jobs` 需要「所有歌」的清單，而 `load()` 只認得
        單一工作區。壞掉或不完整的工作區直接略過 —— 一首讀不出來不該讓
        整個清單掛掉。
        """
        root = Path(workspace_root)
        if not root.exists():
            return []
        stores = [s for d in root.iterdir() if d.is_dir()
                  if (s := cls.load(d)) is not None]
        stores.sort(key=lambda s: s.job.updated_at or "", reverse=True)
        return stores

    @classmethod
    def unreadable_dirs(cls, workspace_root: Path) -> list[str]:
        """`list_all()` 略過了哪幾個資料夾。

        ★略過是對的，靜靜略過不是★（2026-09-26 使用者回報）
        `list_all()` 讓一首讀不出來的歌不要弄掛整個清單 —— 那個決定沒問題。
        問題是**沒有人告訴使用者**：資料夾還在、還佔著硬碟，但它從 UI 上
        整個消失了，只能自己去檔案總管翻。多半是 S1 跑到一半中斷、或是
        `job.json` 壞掉。

        依專案一貫的判準（可見的問題比隱形的損失好），把名字撈出來讓前端
        提一行。★不含 `_下載暫存`★ 那是管線自己的暫存區，不是工作區。
        """
        from app.core.pipeline.download import STAGING_DIRNAME  # noqa: PLC0415
        root = Path(workspace_root)
        if not root.exists():
            return []
        return sorted(d.name for d in root.iterdir()
                      if d.is_dir() and d.name != STAGING_DIRNAME
                      and cls.load(d) is None)

    def save(self) -> None:
        self.job.updated_at = now_iso()
        p = self.job.path()
        p.parent.mkdir(parents=True, exist_ok=True)
        # 先寫暫存再原子性取代 —— 中途斷電不會留下半截 JSON
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(self.job.model_dump_json(indent=2), encoding="utf-8")
        # ╔══════════════════════════════════════════════════════════════════╗
        # ║ ★★ 取代撞上別人正在讀，要等一下再試 ★★（2026-10-02 實測抓到）     ║
        # ║                                                                  ║
        # ║ Windows 不允許取代「正被開著」的檔案 —— 有人在讀 job.json 的那一  ║
        # ║ 瞬間 replace 就拋 PermissionError，整首歌直接失敗（實測：S7 跑完  ║
        # ║ 存檔時撞上輪詢狀態的讀取）。讀 job.json 的人很多：另一個開著的伺服  ║
        # ║ 器列工作清單、批次佇列頁每幾秒重整、防毒軟體掃描。讀取都很短，     ║
        # ║ 等一下就放開 —— 重試約 2 秒，真的一直換不上才報錯。                ║
        # ╚══════════════════════════════════════════════════════════════════╝
        for attempt in range(SAVE_REPLACE_TRIES):
            try:
                tmp.replace(p)
                return
            except PermissionError:
                if attempt == SAVE_REPLACE_TRIES - 1:
                    raise
                time.sleep(SAVE_REPLACE_WAIT_S)

    # ── 狀態轉移 ──────────────────────────────────────────────────────
    def begin(self, stage: str) -> None:
        st = self.job.stages[stage]
        self._ran_now.add(stage)        # 這個階段本次有真的執行
        st.status = StageStatus.RUNNING
        st.started_at = now_iso()
        st.error = None
        self.job.current_stage = stage
        self.save()

    def done(self, stage: str, elapsed_s: float, *,
             artifacts: list[str] | None = None, meta: dict[str, Any] | None = None) -> None:
        st = self.job.stages[stage]
        # ★這裡也要記★ S1 不走 begin()（它在 store 建立之前就跑完了，
        #   見 runner 裡「S1 不走 begin()」那段），只靠 begin() 收集的話
        #   S1 會永遠被標成「沿用」—— 即使它這次真的重新下載了一支影片。
        #   沿用的階段根本不會走到 done()，所以在這裡補記不會誤標。
        self._ran_now.add(stage)
        st.status = StageStatus.DONE
        st.finished_at = now_iso()
        st.elapsed_s = round(elapsed_s, 1)
        st.artifacts = artifacts or []
        st.meta = meta or {}
        st.error = None
        self.save()

    def fail(self, stage: str, error: str, elapsed_s: float | None = None) -> None:
        st = self.job.stages[stage]
        st.status = StageStatus.FAILED
        st.finished_at = now_iso()
        st.error = error
        st.retry_count += 1
        if elapsed_s is not None:
            st.elapsed_s = round(elapsed_s, 1)
        self.save()

    def skip(self, stage: str, reason: str = "") -> None:
        st = self.job.stages[stage]
        st.status = StageStatus.SKIPPED
        st.finished_at = now_iso()
        if reason:
            st.meta["skip_reason"] = reason
        self.save()

    def warn(self, message: str, stage: str | None = None) -> None:
        """記一則整首層級的警告。

        `stage` 省略時歸給目前執行中的階段（`begin()` 設的 `current_stage`）。
        S1 不走 `begin()`，呼叫端要自己指明。歸屬決定了這則警告會在**哪個
        階段被重設時**跟著清掉 —— 見 `_reset()` 的說明。
        """
        owner = stage or self.job.current_stage or ""
        if not any(w.message == message for w in self.job.warnings):
            self.job.warnings.append(JobWarning(stage=owner, message=message))
            self.save()

    # ── 續跑邏輯（§4.1）────────────────────────────────────────────────
    def next_stage(self) -> str | None:
        """從 stages 中找出第一個非 done／非 skipped 的階段。全部完成回 None。"""
        for name in STAGE_ORDER:
            if self.job.stages[name].status not in (StageStatus.DONE, StageStatus.SKIPPED):
                return name
        return None

    def clean_failed_artifacts(self, stage: str) -> list[str]:
        """★failed 階段的產物視為不可信，重跑前先刪除★（§4.1 續跑規則第 2 條）。

        中途失敗留下的檔案可能只寫了一半 —— 若不刪，續跑時的
        「檔案已存在就跳過」邏輯會直接採用損毀的產物。
        """
        st = self.job.stages[stage]
        removed: list[str] = []
        if st.status != StageStatus.FAILED:
            return removed
        base = Path(self.job.work_dir)
        for name in st.artifacts:
            p = base / name if not Path(name).is_absolute() else Path(name)
            if p.exists():
                p.unlink(missing_ok=True)
                removed.append(str(p))
        st.artifacts = []
        self.save()
        return removed

    def reset_from(self, stage: str, reason: str = "") -> list[str]:
        """把指定階段、以及所有消費它產物的階段重設為 pending。

        ★重設範圍依 `STAGE_CONSUMERS` 的傳遞閉包，不是「排在它後面的全部」★
          （2026-09-04 修正，見 models.py 該表的說明）
          管線是 DAG 不是直線：S5 歌詞不吃 S3 的分離結果、S3–S7 不吃 S2 的
          背景圖。照 STAGE_ORDER 一路清到底，換一張背景桌布就要重跑 57 秒的
          人聲分離。

        模式一被跳過的階段維持 skipped，不會被叫醒。
        """
        return self._reset(set(downstream_of(stage)), reason)

    def reset_for_name_change(self, work_dir: Path, *, cover_too: bool = True) -> list[str]:
        """歌手／歌名改了之後要重跑哪些階段（★唯一的一份規則★，2026-10-22 /simplify）。

        原本「/api/jobs/{id}/meta」與「重送時改了名字（runner）」各寫一份，連重設原因都已經不一樣。
          · 資訊卡（S7）與成品檔名（S8）吃這兩個欄位 → 從 S7 重設
          · ★封面也是拿歌手／歌名去查的★（2026-10-03〈林俊傑_愛笑的眼睛_320k.mp3〉被解析成歌名＝320k）
            —— 只在封面是「查來的」或「預設底圖」時才從 S2 重設；內嵌封面、自訂背景、有影像的來源
            都跟名字無關，重跑只是白做（s2_visual.cover_follows_names）
          · ★不重設 S5★ 重查歌詞會連帶重跑 S6，把使用者在時間軸頁調好的時間整份洗掉
        cover_too=False：名字其實沒變（/meta 只是確認），封面不必重查。不存檔，呼叫端自己 save()。
        """
        from app.core.pipeline.s2_visual import cover_follows_names  # noqa: PLC0415  （避免循環匯入）

        reset = self.reset_from("S7_ass", reason="歌手／歌名變更")
        if cover_too and cover_follows_names(work_dir):
            reset = list(dict.fromkeys(
                self.reset_from("S2_visual", reason="歌手／歌名變更（封面依名字查）") + reset))
        return reset

    def _reset(self, stages: set[str], reason: str = "") -> list[str]:
        """把指定的一組階段重設為 pending。依 STAGE_ORDER 順序處理。

        接受「一組」而不是「一個起點」，是因為同時變更多個參數時，受影響的
        階段可能分散在好幾條相依鏈上（例如同時改 `--background` 與 `--theme`，
        S2 與 S7 兩條鏈都要重設，而它們之間沒有相依關係）。
        """
        reset: list[str] = []
        # ★警告跟著重設一起清掉，但★只清★被重設的那幾個階段的★
        # 會清：否則同一階段的新舊警告並存，畫面上同時出現「40/315 信心度
        #       偏低」與「212/315 信心度偏低」，使用者無從判斷哪則是現況。
        # 只清這幾個：舊版寫 `warnings = []` 全清，結果改字幕顏色（只重設
        #       S7–S9）會把 S6 的對齊品質警告一起清掉 —— 而 S6 是 done、
        #       不會重跑，那則警告永遠回不來。實測七里香的「106/408 個字
        #       信心度偏低」就是這樣消失的（2026-09-13 修正）。
        # 來源不明的（stage=""，舊 job.json 載入的）一律保留，寧可多留也
        #       不要無聲刪掉使用者還沒看過的訊息。
        self.job.warnings = [w for w in self.job.warnings
                             if w.stage not in stages]
        # ★歌詞重新取得，打點就要重打★（§6.4.18）S5 重跑會改寫 lyrics.json，
        #   舊的打點跟著消失；不清的話管線會以為「已經打完點」而直接對齊
        if "S5_lyrics" in stages and self.job.tap_done:
            self.job.tap_done = False
        for name in STAGE_ORDER:
            if name not in stages:
                continue
            st = self.job.stages[name]
            if self.job.spec.mode == "fast" and name in FAST_MODE_SKIPPED:
                continue
            if st.status != StageStatus.PENDING:
                st.status = StageStatus.PENDING
                st.error = None
                st.finished_at = None
                st.elapsed_s = None
                if reason:
                    st.meta["reset_reason"] = reason
                reset.append(name)
        if reset:
            self.save()
        return reset

    def apply_spec_change(self, new_spec: JobSpec) -> list[str]:
        """比對新舊參數，把受影響的階段與其後全部重設為 pending。

        ★這是「續跑」與「改參數重做」的分界★（§4.1 續跑規則第 3 條）
        沒有這一步，使用者換了人聲分離模型卻沿用舊的 instrumental.flac，
        成品與參數不符而且完全看不出來。

        ★`new_spec` 必須是完整的一份★ 這裡是**整份取代**：沒填的欄位就是
        JobSpec 的預設值，會把工作區原本的設定蓋掉（樣式覆寫、貼上的歌詞…）。
        入口只給了部分欄位時（製作頁、CLI 一般重跑），先用
        `models.merge_spec()` 疊到 `self.job.spec` 上再傳進來 —— runner 會依
        `given` 自動做（見 Pipeline.run 的說明與 §4.1 續跑規則第 5 條）。
        """
        old = self.job.spec
        if old == new_spec:
            return []

        # ★取所有變更參數的閉包「聯集」，不是「最早那個階段再往後清」★
        #   （2026-09-04 修正）
        #   改成依相依閉包重設之後，「取最早階段」就不夠了：同時改
        #   `--background`（S2）與 `--theme`（S7）時，最早是 S2，但 S2 的閉包
        #   是 {S2, S8, S9}，**S7 會被整個漏掉** —— 成品會沿用舊主題的字幕。
        #   S2 與 S7 分屬兩條互不相依的鏈，只能各自展開後取聯集。
        affected: set[str] = set()
        changed: list[str] = []
        for field, stage in PARAM_AFFECTS_STAGE.items():
            if getattr(old, field) != getattr(new_spec, field):
                changed.append(field)
                # 一個參數可以影響好幾條互不相依的鏈（download_kind 同時要 S2 與 S7）
                for st in (stage if isinstance(stage, tuple) else (stage,)):
                    affected |= set(downstream_of(st))

        # mode 改變等於換一整條流程。S5/S6/S7 的 skipped↔pending 在這裡直接
        # 設定，其餘受影響的階段照樣走閉包（S1 的產物與 mode 無關，不必重跑）。
        if old.mode != new_spec.mode:
            changed.append("mode")
            for name in FAST_MODE_SKIPPED:
                self.job.stages[name].status = (
                    StageStatus.SKIPPED if new_spec.mode == "fast" else StageStatus.PENDING)
            affected |= set(downstream_of("S2_visual"))

        self.job.spec = new_spec
        reset: list[str] = []
        if affected:
            reset = self._reset(affected, reason=f"參數變更：{', '.join(changed)}")
        self.save()
        return reset

    def mark_render_only(self) -> list[str]:
        """`--render-only`：重新產生 ASS 並重壓，其餘保持 done（§4.1 規則第 4 條）。

        回傳被重設的階段清單，**讓呼叫端有東西可以回報**（2026-09-14）——
        原本回傳 None，於是畫面上只看得到 `apply_spec_change()` 那句
        「參數變更，重設階段：S8_render, S9_cleanup」，S7 明明也重跑了卻
        沒人提，看起來像是憑空多跑一個階段。

        這是「免重跑 AI 的二次微調重壓」的實作核心。

        ★連 S7 一起重設，不是只有 S8/S9★（2026-09-08）
          原本只強制 S8/S9 回 pending，S7 若已是 done 就不會重新產生
          `subtitle.ass`。樣式設定／字幕時間軸頁改完 `lyrics.json` 或樣式後按重壓，
          拿到的會是舊字幕——S7 是純函數、幾乎零成本，沒有理由把它當成
          「昂貴到要省」的階段。改用既有的 `downstream_of()`／`_reset()`，
          兩者都自帶 fast-mode 的 `FAST_MODE_SKIPPED` 保護。
        """
        stages = set(downstream_of("S7_ass"))  # {S7_ass, S8_render, S9_cleanup}
        # 之前失敗的非 S7/S8/S9 階段仍然要跑，否則後面階段沒有輸入
        stages |= {n for n, st in self.job.stages.items() if st.status == StageStatus.FAILED}
        return self._reset(stages, reason="重新壓制")

    # ── 呈現 ──────────────────────────────────────────────────────────
    @property
    def carried_over(self) -> list[str]:
        """本次沒有執行、直接沿用上次結果的已完成階段。"""
        return [n for n in STAGE_ORDER
                if self.job.stages[n].status == StageStatus.DONE
                and n not in self._ran_now]

    def summary(self) -> str:
        """一行階段摘要。

        ╔══════════════════════════════════════════════════════════════════╗
        ║ ★★ 「這次算的」與「沿用的」必須分得出來 ★★（2026-09-14）         ║
        ║                                                                  ║
        ║ 原本沿用的階段也印成 `✓ S3(70s)`，跟真的跑了 70 秒一模一樣 ——   ║
        ║ 那個秒數是**上次**留在 job.json 裡的。實測時就是被這行騙過：     ║
        ║ 明明沿用了卻以為 GPU 又白跑一輪，往錯的方向追了好一陣子。        ║
        ║                                                                  ║
        ║ 沿用改標 `↺`。這也順便讓「續跑有沒有生效」變成一眼可驗證的事。   ║
        ╚══════════════════════════════════════════════════════════════════╝
        """
        icons = {StageStatus.DONE: "✓", StageStatus.SKIPPED: "–",
                 StageStatus.FAILED: "✗", StageStatus.RUNNING: "▶",
                 StageStatus.PENDING: "·"}
        carried = set(self.carried_over)
        parts = []
        for name in STAGE_ORDER:
            st = self.job.stages[name]
            t = f"{st.elapsed_s:.0f}s" if st.elapsed_s else ""
            icon = "↺" if name in carried else icons[st.status]
            parts.append(f"{icon} {name.split('_')[0]}{f'({t})' if t else ''}")
        return "  ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return json.loads(self.job.model_dump_json())
