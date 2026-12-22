"""工作：建立／列出／刪除工作區、票、佇列控制、歌手歌名、重壓、續跑、日誌、下載暫存（規格書 §7.2、§7.4）。

2026-10-11 自 app/web/main.py 原樣搬出（3700 行的單檔拆成五個 router），
函式本體一字未改。對 `app.web.main` 的屬性賦值會同步到這裡（見 main.py 的
_MainModule），所以既有測試的 monkeypatch 照樣攔得到。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from app.core import config, prefs, quality, trash
from app.core.jobstore import JobStore, awaiting_tap, phase_of
from app.core.lyrics.manual import SIDECAR_EXT, find_sidecar
from app.core.models import JobSpec, StageStatus
from app.core.pipeline.download import is_url
from app.core.pipeline.s1_ingest import collect_inputs
from app.web.worker import require_found, store_of, worker, workspace_of
from app.core.fsutil import atomic_write_text

router = APIRouter()


# ── 工作 ──────────────────────────────────────────────────────────────────
def _is_meta_confirm_warning(message: str) -> bool:
    """判斷交給 s1_ingest —— 那一類警告有兩則不同的訊息，見那邊的說明。"""
    from app.core.pipeline.s1_ingest import is_meta_confirm_warning  # noqa: PLC0415

    return is_meta_confirm_warning(message)


def _job_row(s: JobStore) -> dict[str, Any]:
    j = s.job
    meta_path = Path(j.work_dir) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    vis_path = Path(j.work_dir) / "visual.json"
    try:
        vis_kind = json.loads(vis_path.read_text(encoding="utf-8")).get("kind") if vis_path.exists() else None
    except (OSError, ValueError):
        vis_kind = None
    done = sum(1 for st in j.stages.values() if st.status in ("done", "skipped"))
    return {
        "song_id": j.song_id,
        "title": meta.get("title") or j.song_id,
        "artist": meta.get("artist", ""),
        "duration_ms": meta.get("duration_ms", 0),
        "mode": j.spec.mode,
        "profile": j.spec.profile,
        "current_stage": j.current_stage,
        "progress": round(done / len(j.stages) * 100),
        "output": j.output,
        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★ 已確認過的歌手／歌名，那則警告就不該再顯示 ★★（2026-09-15）║
        # ║                                                              ║
        # ║ 光靠 `/api/jobs/{id}/meta` 當場清掉是不夠的：使用者常常在     ║
        # ║ **製作中**就按確認，而那時 worker 手上還握著另一份 JobStore   ║
        # ║ （`store_of()` 每次都是重新 `JobStore.load()`，兩邊不共用）。 ║
        # ║ worker 下一次 `save()` 就把清掉的警告原封不動寫回來 ——        ║
        # ║ 使用者看到的是「我明明按了確認，訊息還在」（實際回報）。      ║
        # ║                                                              ║
        # ║ ★依 meta.json 的當下狀態過濾，結果才穩定★ 確認過就是 high，   ║
        # ║   那則警告的前提已經不成立，不管 job.json 裡還留著什麼。      ║
        # ╚══════════════════════════════════════════════════════════════╝
        "warnings": [
            w.message for w in j.warnings
            if not (meta.get("meta_confidence") == "high"
                    and _is_meta_confirm_warning(w.message))
        ],
        "stages": {n: {"status": st.status, "elapsed_s": st.elapsed_s, "error": st.error}
                   for n, st in j.stages.items()},
        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★「沒有成品」不等於「還沒做完」★★（2026-09-25 使用者回報）  ║
        # ║                                                              ║
        # ║ 停在預覽的歌 `output` 永遠是 None，而前端原本正是拿它判斷     ║
        # ║ 「做完了沒有」—— 於是做完一首歌之後，通往「樣式設定」與       ║
        # ║ 「字幕時間軸」的按鈕整組消失，偏偏那正是這個模式要人去做的事。║
        # ║                                                              ║
        # ║ ★給結構化欄位，不要讓前端自己推導★ 由「output 是空的、但     ║
        # ║   preview 在」去反推停在預覽是能推出來，但那種耦合在流程改動  ║
        # ║   時會靜靜失效（歌手／歌名那則警告已經教過一次）。            ║
        # ╚══════════════════════════════════════════════════════════════╝
        "stop_at_preview": bool(j.spec.stop_at_preview),
        # ★等待打點★（2026-10-02，§6.4.18）製作頁選了「🎹 打點對齊」的歌，S5 之後
        #   做好預覽底片就停在 S6 之前，等使用者去字幕時間軸頁打點、按「完成打點」。
        #   ★給結構化欄位★ 理由同上一欄：佇列頁、製作頁、時間軸頁都靠它顯示
        #   「⏸ 等待打點」與「去打點」，判準只在 jobstore.awaiting_tap() 一份。
        "awaiting_tap": awaiting_tap(j),
        # ★這首「現在在哪一步」★（2026-10-12）佇列頁的狀態、製作頁工作區清單的標籤、
        #   完成通知都讀它，判準只在 jobstore.phase_of() 一份 —— 原本前端各自用完成幾個
        #   階段去湊，停在預覽的歌被叫成「完成」或「未完成 67%」
        "phase": phase_of(j),
        "has_preview": (Path(j.work_dir) / "preview.mp4").exists(),
        # ★模式一不產預覽底片★（runner 的 preview_path：沒有字幕要疊，
        #   且會拖慢極速檔）。但雙音軌的兩個檔案都在，前端可以只放聲音、
        #   畫面留黑 —— 所以要讓它知道音訊還在不在。進階清理會把這兩支
        #   一起刪掉，那時連聲音也放不了，按鈕就該停用而不是按了沒反應。
        "has_instrumental": (Path(j.work_dir) / "instrumental.flac").exists(),
        "has_source_audio": any(p.suffix != ".wav"
                                for p in Path(j.work_dir).glob("source.*")),
        "has_lyrics": (Path(j.work_dir) / "lyrics.json").exists(),
        # ★純音訊還是影片★（2026-10-12）製作頁帶入這首的設定時，用它決定「背景」與
        #   「原片字幕」哪一塊用得到（S2 的 visual.json：video_source ＝ 有畫面）。
        #   S2 還沒跑完不知道 → None，兩塊都照常顯示
        "audio_only": None if vis_kind is None else vis_kind != "video_source",
        # ★用結構化欄位判斷「要不要請使用者確認歌手／歌名」★
        #   不要讓前端去比對警告字串 —— 那種耦合在訊息改寫時會靜靜失效
        #   （改文案時就踩過一次）。
        # ★線上影片的標題推測一樣不可靠★（2026-09-07 使用者回報）
        #   原本只認 meta_source == "filename"，但 yt-dlp 來源的值是
        #   「yt-dlp:Youtube」之類 —— 明明也標了 low confidence、警告也叫
        #   使用者確認，修正列卻不會出現。判準改成「只要信心度低就給改」。
        "needs_meta_confirm": meta.get("meta_confidence") == "low",
        # ★清單要看得出哪一筆正在跑★（2026-09-10 使用者回報）
        #   否則使用者會遇到「這一筆刪不掉、說它製作中，可是畫面上沒有任何
        #   東西在跑」—— 而正在跑的資訊只存在 worker 裡，清單完全沒提。
        "running": worker.current_song_id() == j.song_id,
        "updated_at": j.updated_at,
        # ★還有幾處待確認★（2026-10-11，批次佇列的「品質」欄）判準與字幕時間軸頁的
        #   問題跳轉相同，從目前的 lyrics.json 現算（修過、鎖定過的就不算）。
        #   沒對齊過（模式一、還沒跑到 S6）是 None，畫面顯示「—」。
        "quality": (quality.for_workspace(Path(j.work_dir), j.stages["S6_align"].meta,
                                          j.stages["S6_align"].finished_at)
                    if j.stages["S6_align"].status == "done" else None),
    }


# ★同步函式（def）★（2026-10-22 /simplify）裡面沒有 await，卻要讀遍每一首的 job.json／meta.json——寫成 async def 會卡住
#   整個事件迴圈，製作中的 WebSocket 進度推送跟著停。def 由 FastAPI 丟到執行緒池（同 /api/system/checks）
@router.get("/api/jobs")
def list_jobs() -> dict[str, Any]:
    """佇列（尚未落地成工作區的票）＋ 既有工作區。"""
    root = config.path_of("workspace_dir")
    return {
        "queue": worker.snapshot(),
        "jobs": [_job_row(s) for s in JobStore.list_all(root)],
        # 讀不到的資料夾不再靜靜消失 —— 前端會提一行，見 unreadable_dirs()
        "unreadable": JobStore.unreadable_dirs(root),
    }


@router.get("/api/jobs/{song_id}")
async def get_job(song_id: str) -> dict[str, Any]:
    s = require_found(store_of(song_id), song_id)
    d = s.to_dict()
    # ── 「重做這首」要知道來源還在不在（2026-09-26 使用者回報）──────
    #   製作頁點了工作區清單裡的一首歌之後，提示列原本只會說「要重做這首，
    #   再選一次它的檔案或連結」—— 但使用者剛剛才指著那首歌說「就是它」，
    #   而來源就記在 spec.input_ref 裡。讓前端直接給一顆按鈕。
    #   ★可用性要後端判斷★ 前端碰不到檔案系統；不先講的話，使用者會按下
    #   去、排進佇列、跑到 S1 才被告知檔案不見了。
    ref = s.job.spec.input_ref or ""
    is_url = ref.startswith(("http://", "https://"))
    d["source_ref"] = ref
    d["source_kind"] = "url" if is_url else "file"
    # 線上連結一律算可用（重抓就好）；本機檔案要真的還在
    d["source_ok"] = bool(ref) and (is_url or Path(ref).exists())
    # ★純音訊來源才有背景樣式可選★（2026-10-04）樣式設定頁的「背景」區塊靠它決定
    #   要不要顯示 —— 有畫面的來源一律用原片，選了也不會生效。S1 還沒跑完（不知道）
    #   時給 None，前端照樣顯示（寧可多給一個用不到的區塊，不要藏住能用的）。
    has_video = (s.job.stages["S1_ingest"].meta or {}).get("has_video")
    d["audio_only"] = None if has_video is None else not has_video
    return d


@router.post("/api/probe-meta")
async def probe_meta(payload: dict[str, Any]) -> dict[str, Any]:
    """送出製作之前先推測歌手／歌名，讓使用者當場確認（§4.2 第 4 層提前）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼要在製作「之前」問 ★★（2026-09-15 使用者回報）              ║
    ║                                                                      ║
    ║ 歌手／歌名不只影響 S7 的資訊卡與 S8 的輸出檔名 —— **S5 拿它去查歌詞**。║
    ║ 猜錯名字就查不到歌詞，整首歌跑完才發現，改完還得重壓一次 S7–S9。     ║
    ║ 使用者的原話是「整體流程不太順暢」。                                 ║
    ║                                                                      ║
    ║ ★順序必須與 `s1_ingest.run()` 的四層一致★ 否則會問一些本來不用問的： ║
    ║   第 0 層 既有工作區的 meta.json（做過的歌，早就定案了）             ║
    ║   第 1 層 檔案內嵌標籤                                               ║
    ║   第 2 層 yt-dlp 的 info.json（有 track 欄位才算高信心）             ║
    ║   第 3 層 檔名解析                                                   ║
    ║ 這裡只回報「猜出什麼、有多確定」，真正的決定權在使用者手上。         ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    # ★用 collect_inputs 展開★ 資料夾要攤成檔案、網址要正規化 —— 這樣回傳的
    #   `ref` 才與 `/api/jobs` 實際建立工作時用的字串**完全一致**，前端拿它
    #   當 key 送回確認結果才對得上。各展開一次必然漂移。
    refs = [str(x) for x in (payload.get("inputs") or [])]
    files, skipped = collect_inputs(refs)
    workspace = config.path_of("workspace_dir")
    # ★整段丟到執行緒★（2026-09-25）讀標籤要跑 ffprobe、線上連結要跑 yt-dlp
    #   （最久 25 秒）、做過的本機檔案還要算 SHA256 —— 放在事件迴圈上跑，
    #   這段期間 WebSocket 的製作進度一則都推不出去，畫面看起來像當掉。
    items = await asyncio.to_thread(
        lambda: [_probe_one(ref, workspace) for ref in files])
    return {"items": items, "skipped": skipped}


def _probe_one(ref: str, workspace: Path) -> dict[str, Any]:
    """推測一個輸入的歌手／歌名，並判斷它**做過沒有**。見 probe_meta 的四層。"""
    from app.core.pipeline.download import is_url, probe_online_meta  # noqa: PLC0415
    from app.core.pipeline.s1_ingest import (  # noqa: PLC0415
        existing_workspace_for, parse_filename, read_embedded_tags)

    row: dict[str, Any] = {"ref": ref, "title": "", "artist": "",
                           "confidence": "low", "source": "unknown", "existing": None}
    # ── 第 0 層：做過的歌（2026-09-25 起本機檔案也認）───────────────────────
    #   ★判定與 S1 同一條規則★（s1_ingest.source_matches）—— 這裡說「做過」，
    #   送出後 S1 就一定落在同一個工作區，製作頁據此把表單換成它原本的設定。
    #   歌手歌名也拿工作區裡的：那是確認過（可能還手動改正過）的版本，
    #   再從檔名猜一次只會把改正過的名字猜回去。
    found = existing_workspace_for(ref, workspace)
    if found is not None:
        d, meta = found
        row.update(title=str(meta.get("title") or ""),
                   artist=str(meta.get("artist") or ""),
                   confidence=str(meta.get("meta_confidence") or "low"),
                   source="既有工作區",
                   existing=_existing_summary(d, meta))
        # 做過的連結：工作區那份實際是幾 p（製作頁標在清單上，換畫質前先看得到）
        if meta.get("video_height"):
            row["video_height"] = int(meta["video_height"])
        return row

    if is_url(ref):
        if (probed := probe_online_meta(ref)) is not None:
            m = probed["meta"]
            # 這支影片有哪些解析度（高到低）—— 製作頁標「最高 1080p」，
            #   使用者選 4K 之前就知道這支根本沒有 4K
            row["heights"] = probed.get("heights") or []
            row.update(title=str(m.get("title") or ""),
                       artist=str(m.get("artist") or ""),
                       # 與 S1 同一個判準：有 track 欄位才算平台給的結構化資訊
                       confidence="high" if probed["info"].get("track") else "low",
                       source="線上平台")
    else:
        p = Path(ref)
        tags = read_embedded_tags(p) if p.exists() else {}
        if tags.get("title"):
            row.update(title=str(tags.get("title") or ""),
                       artist=str(tags.get("artist") or ""),
                       confidence="high", source="檔案標籤")
        else:
            artist, title, conf = parse_filename(p.stem)
            row.update(title=title, artist=artist,
                       confidence=conf, source="檔名")
    return row


def _existing_summary(work_dir: Path, meta: dict[str, Any]) -> dict[str, Any]:
    """做過的歌給製作頁的摘要：是哪一首、上次用什麼設定做的。

    `spec` 是 job.json 的完整設定（製作頁只取自己有的欄位來填表單）。
    job.json 讀不到（只跑完 S1 就中斷之類）時給 None —— 知道「做過」但沒有
    設定可帶，前端就維持原本的表單。
    """
    store = JobStore.load(work_dir)
    return {
        "song_id": work_dir.name,
        "title": str(meta.get("title") or work_dir.name),
        "artist": str(meta.get("artist") or ""),
        "spec": store.job.spec.model_dump(mode="json") if store else None,
    }


def _accepts_none(annotation: Any) -> bool:
    """這個型別收不收 None（`str | None`、`Optional[str]` 收；`str` 不收）。"""
    import typing  # noqa: PLC0415

    return annotation is type(None) or type(None) in typing.get_args(annotation)


@router.post("/api/jobs")
async def create_jobs(payload: dict[str, Any]) -> dict[str, Any]:
    """建立工作。`inputs` 為檔案或資料夾路徑陣列，其餘欄位對應 `JobSpec`。

    ★展開與配對規則必須與 CLI 完全一致★ 兩個入口對同一批檔案的行為
    不同的話，使用者會以為是工具壞了。所以資料夾展開共用
    `s1_ingest.collect_inputs()`，歌詞配對共用 `manual.find_sidecar()`。

    ★送了什麼才換什麼★（2026-09-25）已經有工作區的歌，沒送來的欄位沿用
    它原本的設定 —— 呼叫端（製作頁）**不可以**替自己沒有的欄位補送預設值，
    那等於要求把它改回預設。見下面 `given_common` 的方框。
    """
    inputs = payload.get("inputs") or []
    if not inputs:
        raise HTTPException(400, "inputs 不可為空")

    files, skipped = collect_inputs([str(i) for i in inputs])
    if not files:
        raise HTTPException(400, "沒有可處理的檔案。" + ("；".join(skipped) if skipped else ""))

    # ★meta_overrides 不可以進 base★ base 是**所有** input 共用的欄位，
    #   而歌手／歌名是每一首各自的 —— 混進去會讓整批都套上同一個歌名。
    overrides = payload.get("meta_overrides") or {}
    # 製作頁附上的「使用者在這一頁動過哪些欄位」（見下面 given_common 的第二個方框）
    touched = payload.get("touched")
    base = {k: v for k, v in payload.items()
            if k not in ("inputs", "meta_overrides", "touched")}
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 先記下「這一次明確給了哪些欄位」★★（2026-09-25）                 ║
    # ║                                                                      ║
    # ║ 選一首做過的歌再按一次「開始製作」，原本會用這裡組出來的 spec 整份   ║
    # ║ 取代工作區的設定 —— 製作頁沒有的欄位（樣式設定頁調的 theme_overrides、║
    # ║ 淡入淡出、字縫、模糊框、貼上的歌詞、停在預覽…）全被打回預設值。      ║
    # ║                                                                      ║
    # ║ 這裡**還不知道**會落在哪個工作區（要等 S1：線上連結查 source_key／   ║
    # ║ 下載、本機檔案算 SHA256），所以只記下欄位清單跟著票走，由 runner 在  ║
    # ║ 找到既有工作區之後用 `models.merge_spec()` 疊上去。                  ║
    # ║                                                                      ║
    # ║ ★一定要在下面補偏好預設值之前記★ `stop_at_preview`／`track_order`   ║
    # ║   沒送時會從 使用者偏好.yaml 補進來 —— 那是**建立新工作時**的預設，  ║
    # ║   不是使用者這一次的選擇。算進去的話，一首已經產生過成品的歌重送一次 ║
    # ║   就又被改回「停在預覽」（單首的偏好預設是 True）。                  ║
    # ║ ★只收 JobSpec 真的有的欄位★ 未知的鍵 pydantic 本來就會忽略，這裡    ║
    # ║   也不能讓它混進清單（merge_spec 會對未知欄位報錯）。                ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    given_common = {k for k in base if k in JobSpec.model_fields}
    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 製作頁：只算使用者「動過」的欄位 ★★（2026-09-25）                 ║
    # ║                                                                      ║
    # ║ 上面那條規則把「送了的欄位」都當成「給了」。可是製作頁**每次都送**   ║
    # ║ 它看得到的每一個欄位（模式、檔位、主題…），其中大多只是頁面預設值、 ║
    # ║ 使用者根本沒碰 —— 一次送好幾首、裡面有做過的歌時，它們各自的主題與 ║
    # ║ 檔位就會全被換成畫面上那一組（表單只有一份，裝不下每首各自的設定）。║
    # ║                                                                      ║
    # ║ 所以製作頁另外附上 `touched`：只有使用者在這一頁**親手改過**的欄位才 ║
    # ║ 算給了；沒碰過的，做過的歌沿用自己原本的值。新的歌不受影響 —— 它沒有 ║
    # ║ 原本的值可沿用，照樣用整份表單建立。單首做過的歌則是表單先換成它原  ║
    # ║ 本的設定（前端），兩條規則得到的結果相同。                           ║
    # ║                                                                      ║
    # ║ 沒附 `touched` 的呼叫端（舊版前端、其他工具）維持上面「送了就算」。   ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    if isinstance(touched, list):
        given_common &= {str(t) for t in touched}
    # ★null ＝「明確選了不指定」★ 例如把輸出資料夾清空、模型改回「跟隨檔位」。
    #   欄位本身不收 None 的（output_dir）就交給 JobSpec 用它的預設值 —— 但它
    #   仍算「這次給了」（given_common 已經先記下），做過的歌才會真的換回預設。
    for k in [k for k, v in base.items() if v is None and k in JobSpec.model_fields]:
        if not _accepts_none(JobSpec.model_fields[k].annotation):
            base.pop(k)
    explicit_lyrics = base.pop("lyrics_file", None)

    # ★製作流程的偏好由設定頁決定，但呼叫端指定時以呼叫端為準★（2026-09-19）
    #   「做到可預覽就停」是使用者的偏好（app.core.prefs），建立工作時帶進
    #   每一首自己的 spec —— 之後那首歌要不要出片就是它自己的事，改設定頁
    #   不會回頭影響已經建好的工作。
    # ★單首與批次分開設定★ 兩種情境要的東西相反：單首做完本來就要進去調，
    #   批次則是丟十首進去、不會一首一首調（見 prefs 的方框）。
    # ★用 files 而不是 inputs 判斷★ 一個資料夾也是一個 input，但 collect_inputs
    #   會把它展開成很多首 —— 用 inputs 的長度會把整個資料夾當成「單首」。
    if "stop_at_preview" not in base:
        p = prefs.load()
        base["stop_at_preview"] = p["batch_stop_at_preview"] if len(files) > 1 \
            else p["single_stop_at_preview"]
    # 音軌順序同一套規則（2026-09-24）：製作頁一定會送，這裡是給其他呼叫端的
    #   退路 —— 沒送就用這台電腦記住的那個，而不是 JobSpec 的內建值。
    if "track_order" not in base:
        base["track_order"] = prefs.load()["track_order"]
    # 下載畫質同一套規則（2026-10-08）：沒送就用設定頁的「預設下載畫質」
    if "download_quality" not in base:
        base["download_quality"] = prefs.load()["download_quality"]

    # ★貼上的歌詞優先於同名歌詞檔★（§4.6 B）
    #   這裡**只讀不取出** —— `lyrics_text` 要原樣留在 base 裡傳進 JobSpec。
    #   漏看這個欄位會讓「直接貼上歌詞」整條路失效：使用者明明貼了歌詞，
    #   卻被下面的同名檔守衛擋掉並回報「找不到同名的 .lrc／.srt／.txt」，
    #   而 UI 上就寫著「貼了內容就以貼上的為準」—— 行為與說明相反。
    pasted = (base.get("lyrics_text") or "").strip()
    is_manual = base.get("lyrics_source") == "manual"

    # 批次 ＋ 單一份歌詞 = 每首都套用同一份，且不會報錯（見 cli.resolve_lyrics_file）。
    # 貼上的歌詞與指定單一檔案是同一個問題的兩種形態，兩者都要擋。
    if len(files) > 1 and is_manual and (explicit_lyrics or pasted):
        raise HTTPException(400,
            ("批次不可使用「直接貼上歌詞」" if pasted else "批次不可指定單一歌詞檔")
            + " —— 那會讓每一首都套用同一份歌詞。"
            "請把歌詞檔與媒體檔同名放在一起，系統會自動配對")

    tickets: list[dict[str, Any]] = []
    problems: list[str] = list(skipped)
    for f in files:
        lyrics = explicit_lyrics
        # ★批次每首各自的歌詞★（2026-10-17 使用者要求）製作頁已選清單裡每一首可以貼自己的歌詞，
        #   跟歌手／歌名一樣放在 meta_overrides[路徑] —— 線上連結配不到同名歌詞檔，這是批次唯一的路。
        #   上面那道「批次不可共用同一份」的擋照舊：這裡每一首各是各的。
        own_lyrics = str((overrides.get(f) or {}).get("lyrics_text") or "").strip() or None
        # 貼了歌詞就不必找同名檔 —— 它才是這一首要用的歌詞
        if is_manual and not lyrics and not pasted and not own_lyrics:
            # ★線上連結沒有「同名歌詞檔」可配★ 檔案還沒下載下來，
            #   而且它落在暫存目錄裡，旁邊本來就不會有使用者的歌詞檔。
            if is_url(f):
                problems.append(
                    f"{f[:60]}…（線上連結無法配對同名歌詞檔，請改用"
                    f"「直接貼上歌詞」、「自動線上搜尋」或「AI 聽寫」）")
                continue
            side = find_sidecar(Path(f))
            if side is None:
                problems.append(
                    f"{Path(f).name}（找不到同名的 {'／'.join(SIDECAR_EXT)} 歌詞檔，"
                    f"也沒有貼上歌詞）")
                continue
            lyrics = str(side)
        try:
            # 使用者在送出之前確認過的歌手／歌名（§4.2 第 4 層提前）。
            # 空字串當成「沒給」—— 歌名空白時讓 S1 照常去推測，比寫入空值好。
            ov = overrides.get(f) or {}
            meta_title = str(ov.get("title") or "").strip() or None
            meta_artist = str(ov.get("artist") or "").strip() or None
            spec = JobSpec(input_ref=f, lyrics_file=lyrics,
                           meta_title=meta_title, meta_artist=meta_artist,
                           **({**base, "lyrics_text": own_lyrics} if own_lyrics else base))
        except Exception as exc:  # noqa: BLE001 — 參數錯要講得清楚，不是 500
            raise HTTPException(400, f"參數不正確：{exc}") from exc
        # 這一首的「明確給了」＝共用的那組，再加上**這一首自己決定的**：
        #   · 同名歌詞檔是這裡配對出來的 —— 跟直接指定歌詞檔一樣算數。
        #     ★漏了它，既有工作區裡上一次貼的歌詞會被沿用，而 S5 的規則是
        #     「貼上的文字優先」，剛配到的歌詞檔就完全不會被讀★（見 merge_spec ②）
        #   · 歌手／歌名是每一首各自確認的；沒填（None）就沿用這首原本的。
        given = set(given_common)
        if lyrics:
            given.add("lyrics_file")
        # 這一首自己貼的歌詞：兩欄一組都算「這次給了」（見 merge_spec ②）——
        #   不然做過的歌會沿用上次的歌詞檔，S5 讀到的不是剛貼的這份
        if own_lyrics:
            given.update(("lyrics_text", "lyrics_file"))
        if meta_title is not None:
            given.add("meta_title")
        if meta_artist is not None:
            given.add("meta_artist")
        tickets.append(worker.submit(spec, given=given).to_dict())

    if not tickets:
        raise HTTPException(400, "沒有一首能建立：" + "；".join(problems))
    return {"tickets": tickets, "skipped": problems}


@router.post("/api/tickets/{ticket_id}/cancel")
async def cancel_ticket(ticket_id: str) -> dict[str, Any]:
    """取消一筆製作中或排隊中的工作（§7.4）。

    ★取消是使用者的權利，不是例外處理★ 一首歌要跑 2–9 分鐘，選錯檔案或
      設定的時候只能眼睜睜看它跑完，是很糟的體驗。工作區會保持原樣，
      修正設定後照樣可以續跑，已完成的階段不會白費。
    """
    ok, msg = worker.cancel(ticket_id)
    if not ok:
        raise HTTPException(409, msg)
    return {"ok": True, "message": msg}


@router.delete("/api/tickets/{ticket_id}")
async def remove_ticket(ticket_id: str) -> dict[str, Any]:
    """把一張已結束的票移出佇列清單。★只動清單，不刪任何檔案★"""
    ok, msg = worker.remove_ticket(ticket_id)
    if not ok:
        raise HTTPException(409, msg)
    return {"ok": True, "message": msg}


# ── 佇列控制（§7.4 批次控制）──────────────────────────────────────────────
@router.get("/api/queue")
async def queue_state() -> dict[str, Any]:
    """佇列狀態列 ＋ 工作清單的初次載入資料（§7.4）。

    ★WebSocket 已經會推同一份 snapshot，為什麼還要這支★
      WS 要等連線建立才收得到第一則，中間那段空窗期畫面會是空的；
      而且「重新整理後正在跑的工作不可以消失」這條（見 index.js 的 snapshot
      分支）本來就吃過虧。有一支 HTTP 端點，首次繪製就不必等 WS。
    """
    cfg = config.load()
    batch = cfg.get("batch", {}) or {}
    return {
        **worker.snapshot(),
        # 排程策略顯示（§7.4.1）——Phase 1–4 固定序列，設定檔沒寫就是預設值
        "policy": {
            "max_concurrent": batch.get("max_concurrent", 1),
            "overlap_cpu_stages": bool(batch.get("overlap_cpu_stages", False)),
        },
    }


@router.post("/api/queue/pause")
async def queue_pause() -> dict[str, Any]:
    worker.pause()
    return {"ok": True, "paused": True}


@router.post("/api/queue/resume")
async def queue_resume() -> dict[str, Any]:
    worker.resume()
    return {"ok": True, "paused": False}


@router.post("/api/queue/clear-finished")
async def queue_clear_finished() -> dict[str, Any]:
    """把已結束的票從佇列清單移除。★只清清單，不刪任何檔案★"""
    return {"ok": True, "removed": worker.clear_finished()}


@router.post("/api/queue/restore")
async def queue_restore() -> dict[str, Any]:
    """把伺服器重開前沒做完的歌重新排隊（2026-10-11，見 worker._persist）。"""
    ids = worker.restore()
    return {"ok": True, "tickets": ids, "count": len(ids)}


@router.delete("/api/queue/restore")
async def queue_discard_restore() -> dict[str, Any]:
    """不要接著做。★只丟清單，工作區不動★ 之後仍可在工作清單按續跑。"""
    return {"ok": True, "discarded": worker.discard_restorable()}


@router.post("/api/queue/retry-failed")
async def queue_retry_failed() -> dict[str, Any]:
    ids = worker.retry_failed()
    return {"ok": True, "tickets": ids, "count": len(ids)}


@router.post("/api/jobs/{song_id}/meta")
async def update_meta(song_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """修正歌手／歌名（§4.2 中繼資料的第 4 層：使用者確認）。

    ★S1 從檔名推測時無法分辨欄位順序★ `A_B` 究竟是「歌手_歌名」還是
      「歌名_歌手」，字面上沒有任何線索 —— `林俊傑_江南` 與 `江南_林俊傑`
      在程式眼中一模一樣。S1 會依常見慣例猜「歌手在前」並標記低信心度，
      **這個端點就是讓使用者確認或改正的地方**。

      在此之前那則警告寫著「請於 Web UI 確認」，但 Web UI 根本沒有可以
      確認的地方 —— 訊息指向一個不存在的功能（2026-09-06 使用者回報）。

    ★只改 meta.json，不動 song_id★ song_id 決定工作區目錄名，改它等於
      搬家，而且既有的 job.json／輸出檔都指著舊路徑。標題與歌手只影響
      資訊卡與輸出檔名，重跑 S7／S8 就會套用。
    """
    wd = require_found(workspace_of(song_id), song_id)
    meta_path = wd / "meta.json"
    if not meta_path.exists():
        raise HTTPException(404, "這個工作區沒有 meta.json")

    title = str(payload.get("title", "")).strip()
    artist = str(payload.get("artist", "")).strip()
    if not title:
        raise HTTPException(400, "歌名不可為空")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    names_changed = (title, artist) != (str(meta.get("title") or ""),
                                        str(meta.get("artist") or ""))
    meta["title"], meta["artist"] = title, artist
    meta["meta_source"] = "user_confirmed"
    meta["meta_confidence"] = "high"
    meta["needs_manual_meta"] = False
    # 確認過就把那則「請確認歌手／歌名」的警告收掉，不然它會一直掛在畫面上。
    # ★判斷交給 s1_ingest★ 那一類警告有兩則不同的訊息（線上來源與本機檔案），
    #   在這裡自己比對字串只會漏掉一種 —— 見那邊的說明。
    from app.core.pipeline.s1_ingest import is_meta_confirm_warning  # noqa: PLC0415

    meta["warnings"] = [w for w in meta.get("warnings", [])
                        if not is_meta_confirm_warning(w)]
    atomic_write_text(meta_path, json.dumps(meta, ensure_ascii=False, indent=2))   # 換名撞上佔用會重試（fsutil）

    # 資訊卡（S7）與輸出檔名（S8）吃這兩個欄位，要重跑才會生效
    reset: list[str] = []
    store = store_of(song_id)
    if store is not None:
        store.job.warnings = [w for w in store.job.warnings
                              if not is_meta_confirm_warning(w.message)]
        # 重設哪些階段（S7 起；封面依名字查的話連 S2）—— 規則與重送時同一份，見 JobStore.reset_for_name_change
        reset = store.reset_for_name_change(wd, cover_too=names_changed)
        store.save()
    return {"ok": True, "title": title, "artist": artist, "reset_stages": reset}


@router.post("/api/jobs/{song_id}/render")
async def render_only(song_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """只重壓（S8），跳過所有 AI 階段（§7.5）。

    `{"final": true}` ＝「產生成品」：把這首的 `stop_at_preview` 關掉再壓。
    ★沒帶 final 時沿用這首歌目前的設定★ 停在預覽的歌按「重新產生預覽」
    就只會再產一次底片（28 秒），不會偷偷壓出一個使用者沒要求的成品。
    """
    s = require_found(store_of(song_id), song_id)
    # ★等待打點的歌還沒有字幕可壓★（§6.4.18）S6 還沒跑 —— 送出去也只會在 S6 前
    #   再停一次，使用者按了「產生成品」卻什麼都沒出來
    if awaiting_tap(s.job):
        raise HTTPException(409, "這首還在等打點：請先到字幕時間軸頁打點、按「✅ 完成打點」，"
                                 "對齊完才有字幕可以壓")
    spec = s.job.spec
    if (payload or {}).get("final") and spec.stop_at_preview:
        # 走 apply_spec_change 這條既有的路 —— 它會依 PARAM_AFFECTS_STAGE
        # 把 S8 與下游重設為待跑，不必在這裡自己動階段狀態。
        spec = JobSpec.model_validate({**spec.model_dump(), "stop_at_preview": False})
        s.apply_spec_change(spec)
    # ★把工作區一起傳下去★ 否則 Pipeline 會重跑 S1 去辨識這是哪一首，
    #   而線上來源的 S1 開頭就是 download() —— 暫存被清掉時會整支重抓
    #   （使用者回報「按重壓卻在解析 YouTube 連結」）。詳見 runner.py。
    t = worker.submit(spec, render_only=True, work_dir=s.job.work_dir)
    return {"ticket": t.to_dict()}


# ── 使用者偏好（設定頁，§7.5）────────────────────────────────────────────
@router.get("/api/prefs")
async def get_prefs() -> dict[str, Any]:
    """讀這台電腦的偏好。檔案不存在時回內建預設（＝改動前的行為）。"""
    return prefs.load()


@router.post("/api/prefs")
async def set_prefs(payload: dict[str, Any]) -> dict[str, Any]:
    """存偏好。只收白名單內、型別正確的欄位，回傳存檔後的完整偏好。

    ★不影響已經建好的工作★ 偏好是「建立新工作時的預設」，每首歌建立時
    就把它抄進自己的 spec —— 否則改一次設定會讓佇列裡所有歌的行為跟著變。
    """
    return prefs.save(payload or {})


@router.post("/api/jobs/{song_id}/resume")
async def resume_job(song_id: str) -> dict[str, Any]:
    """從斷點續跑（§7.4 每列操作的 ▶）。

    ★就是拿原本的 spec 再排一次隊★ 不需要新的「續跑」機制 ——
      Pipeline 本來就會跳過 job.json 裡已經 done 的階段，這正是斷點續跑。
      跟「重新壓制」的差別只在 render_only：那個會強制重跑 S7 之後，
      這個則是「還沒做完的才做」。
    """
    s = require_found(store_of(song_id), song_id)
    if worker.current_song_id() == song_id:
        raise HTTPException(409, "這首歌正在製作中")
    # ★work_dir 一定要傳★ 理由同上面的重壓端點：不傳的話 Pipeline 會重跑
    #   S1，而線上來源的 S1 開頭就是 download() —— 續跑一首 YouTube 的歌
    #   會整支重抓，暫存被清掉時尤其明顯，網路不通還會直接失敗。
    t = worker.submit(s.job.spec, work_dir=s.job.work_dir)
    return {"ticket": t.to_dict()}


@router.get("/api/jobs/{song_id}/logs")
async def job_logs(song_id: str, tail: int = 50) -> dict[str, Any]:
    """失敗詳情用的資料（§7.4「失敗詳情」）。

    ★這個專案沒有逐首的 log 檔★ 階段層級的錯誤存在 job.json 的
      `stages[].error`，整首層級的問題存在 `warnings`；CLI 另外會把失敗
      追加到 `logs/failures.jsonl`。三者湊起來才是完整的追查線索，
      所以這裡一次回傳，不要讓前端跑三個地方拼。
    """
    s = require_found(store_of(song_id), song_id)
    j = s.job

    # CLI 的失敗紀錄：只挑跟這首有關的（來源路徑含 song_id 或工作區路徑）
    hits: list[dict[str, Any]] = []
    log_file = config.path_of("logs_dir") / "failures.jsonl"
    if log_file.exists():
        for raw in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if song_id in str(row.get("source", "")) or song_id in str(row.get("error", "")):
                hits.append(row)

    # ── 總耗時（2026-10-11 使用者要求：「我才知道這首歌花了多久完成」）──
    # ★各階段處理時間的加總，不是「第一個階段開始到最後一個結束」★ 一首歌常分好幾次
    #   做完（停在預覽等你調、打點、隔天重壓），頭尾相減會把等你的時間也算進去
    #   （實測〈雲開雨也過〉S2 到 S6 頭尾 17 分鐘，實際處理 93 秒）。
    #   重做過的階段只算最近那一次 —— 那是現在這支成品實際花的時間。
    total_s = round(sum(st.elapsed_s or 0 for st in j.stages.values()), 1)
    unfinished = [n for n, st in j.stages.items()
                  if st.status not in (StageStatus.DONE, StageStatus.SKIPPED)]
    s9 = j.stages.get("S9_cleanup")
    return {
        "song_id": song_id,
        "error": next((st.error for st in j.stages.values() if st.error), None),
        "stages": [{"name": n, "status": st.status, "elapsed_s": st.elapsed_s,
                    "error": st.error} for n, st in j.stages.items()],
        "total_s": total_s,
        "unfinished": unfinished,
        "finished_at": s9.finished_at if s9 and not unfinished else None,
        "warnings": [w.message for w in j.warnings],
        "failures": hits[-tail:],
        "work_dir": j.work_dir,
        "output": j.output,
    }


def _output_roots(job: Any) -> list[Path]:
    """這支 job 的成品**允許**落在哪些根目錄底下。

    ★輸出資料夾是每首歌各自指定的，不是只有 config 那一個★（2026-09-17）
      使用者在輸出設定把資料夾改成 `D:/Downloads/555`，成品確實壓在
      那裡、job.json 的 `output` 也指著它，但這裡原本只認 `config` 的
      `輸出/` —— 驗證一律不過，於是「🎬 開啟成品資料夾」回「這首還沒有
      成品檔」（檔案明明就在），刪除預覽也說沒有成品、勾了也刪不到。
      ★通則：拿「允許的根目錄」做驗證時，要把使用者真的能改的那些入口
      全部列進去，少一個就是功能在某些設定下整個失效★

    ★但不能退成「job.json 寫什麼就開什麼／刪什麼」★ 那等於讓一份被改過的
      job.json 叫本機開啟或刪除任意路徑。折衷是只認兩個根 —— 預設輸出區、
      以及這支 job 當初自己指定的輸出資料夾 —— 成品仍必須落在其中之一底下。
    """
    spec = getattr(job, "spec", None) if job else None
    roots: list[Path] = []
    for raw in (config.path_of("output_dir"), getattr(spec, "output_dir", None)):
        if not raw:
            continue
        p = Path(raw)
        if not p.is_absolute():
            p = config.ROOT / p        # 與 runner._s8_render 同一套相對路徑解讀
        try:
            rp = p.resolve()
        except OSError:                # 磁碟沒掛載、網路磁碟斷線
            continue
        if rp not in roots:
            roots.append(rp)
    return roots


def _outputs_of(job: Any) -> list[Path]:
    """這支 job 在磁碟上的成品檔：成品本身，加上 S8 的副輸出。

    ★刪除、開啟資料夾、磁碟統計三處都走這一支★ 「哪些檔案算這首的成品」
      只能有一個答案 —— 各寫一份的下場，前一輪（工作區清單 `slice(0,12)`
      對上全選的 `jobsCache`）已經看過了。
    """
    out = getattr(job, "output", None) if job else None
    if not out:
        return []
    try:
        op = Path(out).resolve()
    except OSError:                      # 磁碟沒掛載、網路磁碟斷線
        return []
    if not any(r in op.parents for r in _output_roots(job)):
        return []                        # 不在允許的根底下：當作沒有

    # ★伴奏 MP3 不是「同名不同副檔名」★ 它叫 `<名稱>（伴奏）.mp3`
    #   （見 s8_render._write_extras），用 with_suffix(".mp3") 永遠抓不到 ——
    #   刪除會把它漏在輸出資料夾裡，使用者以為清乾淨了。
    sidecars = [op.with_suffix(e) for e in (".lrc", ".ass")]
    sidecars.append(op.with_name(f"{op.stem}（伴奏）.mp3"))
    found: list[Path] = []
    for cand in [op, *sidecars]:
        if cand.exists() and cand.is_file() and cand not in found:
            found.append(cand)
    return found


def _delete_targets(song_id: str) -> tuple[Path, list[Path], list[Path]]:
    """算出這個工作要刪哪些檔案。回傳 (工作區, 工作區內的檔案, 成品檔)。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 刪除只准動兩個地方，而且都要驗證在允許的根目錄底下 ★★              ║
    ║                                                                      ║
    ║   ① `專案工作區/<song_id>/`  —— 整個目錄                             ║
    ║   ② `job.output` 指到的那支成品，以及同名的 .lrc／.ass／.mp3 副輸出   ║
    ║                                                                      ║
    ║ `song_id` 來自網址，**一定要當成不可信的輸入**。用 `resolve()` 之後   ║
    ║ 比對它是不是真的落在工作區根目錄底下，否則 `../../` 這種路徑就能      ║
    ║ 讓刪除跑到專案外面去。同理，`job.output` 是 job.json 裡的字串，       ║
    ║ 也要驗證它落在**允許的輸出根目錄之一**底下才准刪（見                  ║
    ║ `_output_roots()` —— 預設輸出區，或這支 job 自己指定的輸出資料夾）。  ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    # ★直接用 `workspace_of()`★ 它是「在既有工作區清單裡比對名稱」，
    #   `../` 之類的內容從根本上就指不到外面去 —— 不要另寫一套拼路徑。
    wd = workspace_of(song_id)
    if wd is None or not wd.is_dir():
        raise HTTPException(404, f"找不到工作：{song_id}")
    wd = wd.resolve()

    inner = sorted((f for f in wd.rglob("*") if f.is_file()),
                   key=lambda f: f.stat().st_size, reverse=True)

    store = JobStore.load(wd)
    outputs = _outputs_of(store.job if store else None)
    return wd, inner, outputs


def _brief(files: list[Path]) -> list[dict[str, Any]]:
    return [{"name": f.name, "bytes": f.stat().st_size} for f in files]


@router.get("/api/jobs/{song_id}/delete-preview")
async def delete_preview(song_id: str) -> dict[str, Any]:
    """先告訴使用者「按下去會刪掉什麼」，再讓他決定（§7.4）。

    ★刪除不可逆，所以不能只跳一句「確定嗎」★ 工作區裡有花了幾分鐘 GPU
      算出來的 `instrumental.flac`，成品更是完全不可重生 —— 使用者必須
      看得到清單與大小才有辦法判斷。
    """
    wd, inner, outputs = _delete_targets(song_id)
    running = worker.current_song_id() == song_id
    return {
        "song_id": song_id,
        "work_dir": str(wd),
        "running": running,
        "workspace": {"files": _brief(inner[:100]), "count": len(inner),
                      "bytes": sum(f.stat().st_size for f in inner)},
        "outputs": {"files": _brief(outputs), "count": len(outputs),
                    "bytes": sum(f.stat().st_size for f in outputs)},
    }


def _trash_workspace(song_id: str, include_output: bool) -> dict[str, Any]:
    """刪除一首的工作區（＋可選的成品），單首與批次刪除共用。

    ★先刪工作區、再刪成品★（2026-10-03）工作區送不進回收桶（檔案被佔用）
      時 `trash.delete()` 會拋 `TrashError` 而且一個檔案都沒動 —— 這時成品
      也不可以先被刪掉，否則使用者看到「刪除失敗」，成品卻已經不見了。
    成品送不進去（多半是播放器正開著它）不算整首失敗：工作區已經刪了，
    只把「哪支成品沒刪」放進 `warning` 講給使用者聽。
    """
    wd, inner, outputs = _delete_targets(song_id)
    freed = sum(f.stat().st_size for f in inner)

    # ★使用者按的刪除一律走資源回收桶★（2026-09-16）工作區裡的
    #   instrumental.flac 是幾十秒 GPU 算出來的，成品更是完全不可重生 ——
    #   誤刪要救得回來。判準與例外見 `app/core/trash.py`。
    outcomes: list[trash.Outcome] = [trash.delete(wd)]   # 失敗就拋，什麼都沒刪
    removed_outputs: list[str] = []
    kept_outputs: list[str] = [] if include_output else [f.name for f in outputs]
    warning = ""
    if include_output:
        for f in outputs:
            size = f.stat().st_size
            try:
                outcomes.append(trash.delete(f))
            except trash.TrashError as exc:
                kept_outputs.append(f.name)
                warning = f"工作區已刪除，但成品沒有刪：{exc}"
                continue
            freed += size
            removed_outputs.append(f.name)
    return {"song_id": song_id, "files": len(inner) + len(removed_outputs),
            "removed_outputs": removed_outputs, "kept_outputs": kept_outputs,
            "freed": freed, "outcomes": outcomes, "warning": warning}


# ★兩支刪除端點都是同步的 def（FastAPI 會丟進執行緒池跑）★（2026-10-03）
#   送進回收桶失敗時 trash.delete() 會 sleep 重試，等預覽的串流放開檔案 ——
#   而那個串流就跑在事件迴圈上。寫成 async def 等於一邊等它放手、一邊卡住它。
@router.delete("/api/jobs/{song_id}")
def delete_job(song_id: str, include_output: bool = False) -> dict[str, Any]:
    """刪除工作區；`include_output=true` 才會一併刪掉成品。

    ★預設不刪成品★ 兩者的風險完全不同：工作區的階段檔重跑得回來（代價是
      幾分鐘的 GPU），成品被刪就真的沒了。所以要分開，而且成品那項預設關閉。
    """
    if worker.current_song_id() == song_id:
        raise HTTPException(409, "這首歌正在製作中，請先取消再刪除")
    try:
        r = _trash_workspace(song_id, include_output)
    except trash.TrashError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "song_id": song_id,
            "removed_files": r["files"],
            "removed_outputs": r["removed_outputs"],
            "kept_outputs": r["kept_outputs"],
            "freed_mb": round(r["freed"] / 1024 / 1024, 1),
            "warning": r["warning"],
            # ★實際走了哪一條路要如實回報★ 使用者是衝著「誤刪可以救」
            #   按下去的，回收桶用不了時必須讓他知道。
            "trash_note": trash.describe(r["outcomes"])}


@router.post("/api/jobs/batch-delete-preview")
async def batch_delete_preview(payload: dict[str, Any]) -> dict[str, Any]:
    """一次算好多首的刪除影響。

    ★批次比單筆更需要「先看清楚」★ 一次刪十首，錯了就是十首。
      所以逐首列出，並把「正在製作中」的挑出來單獨講 —— 那幾首會被跳過，
      使用者要知道最後實際刪了哪些。
    """
    ids = [str(x) for x in (payload.get("song_ids") or [])]
    if not ids:
        raise HTTPException(400, "song_ids 不可為空")

    running = worker.current_song_id()
    items: list[dict[str, Any]] = []
    blocked: list[str] = []
    missing: list[str] = []
    for sid in ids:
        if sid == running:
            blocked.append(sid)
            continue
        try:
            wd, inner, outputs = _delete_targets(sid)
        except HTTPException:
            missing.append(sid)
            continue
        store = JobStore.load(wd)
        job = store.job if store else None
        items.append({
            "song_id": sid,
            "title": f"{getattr(job, 'artist', '') or ''} {getattr(job, 'title', '') or sid}".strip(),
            "workspace_bytes": sum(f.stat().st_size for f in inner),
            "workspace_count": len(inner),
            "output_names": [f.name for f in outputs],
            "output_bytes": sum(f.stat().st_size for f in outputs),
        })
    return {
        "items": items,
        "blocked": blocked,          # 正在製作中，會被跳過
        "missing": missing,          # 已經不存在（例如剛被別處刪掉）
        "workspace_bytes": sum(i["workspace_bytes"] for i in items),
        "output_bytes": sum(i["output_bytes"] for i in items),
        "output_count": sum(len(i["output_names"]) for i in items),
    }


@router.post("/api/jobs/batch-delete")
def batch_delete(payload: dict[str, Any]) -> dict[str, Any]:
    """批次刪除。`include_output` 才會一併刪掉成品。

    ★單首失敗不中斷整批★ 逐首回報結果 —— 十首裡有一首刪不掉（檔案被
      佔用之類），不該讓另外九首也留著，但使用者必須知道是哪一首沒刪成。
    """
    ids = [str(x) for x in (payload.get("song_ids") or [])]
    if not ids:
        raise HTTPException(400, "song_ids 不可為空")
    include_output = bool(payload.get("include_output"))

    running = worker.current_song_id()
    results: list[dict[str, Any]] = []
    outcomes: list[trash.Outcome] = []      # 每一項實際走了回收桶還是永久刪
    freed = 0
    files = 0
    for sid in ids:
        if sid == running:
            results.append({"song_id": sid, "ok": False, "error": "製作中，已跳過"})
            continue
        try:
            r = _trash_workspace(sid, include_output)
            freed += r["freed"]
            files += r["files"]
            outcomes += r["outcomes"]
            results.append({"song_id": sid, "ok": True, "files": r["files"],
                            "warning": r["warning"]})
        except trash.TrashError as exc:
            # 訊息本身就是給使用者看的（哪個檔案被佔用、要關掉什麼），不加型別名
            results.append({"song_id": sid, "ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 — 見上面的說明
            results.append({"song_id": sid, "ok": False,
                            "error": f"{type(exc).__name__}: {exc}"})
    ok = sum(1 for r in results if r["ok"])
    return {"ok": ok, "failed": len(results) - ok, "results": results,
            "removed_files": files, "freed_mb": round(freed / 1024 / 1024, 1),
            # 與單首刪除同樣要如實回報實際走了哪一條路
            "trash_note": trash.describe(outcomes)}


@router.get("/api/staging")
async def list_staging() -> dict[str, Any]:
    """列出下載暫存區。

    ★這是「保險」不是主要機制★ S9 成功時本來就會清掉自己那份與孤兒
      （見 `s9_cleanup._purge_staging`）。這顆按鈕是給「下載了但沒做完」
      或「舊版留下來」的殘骸用的 —— 使用者不該為了收硬碟去翻檔案總管。
    """
    from app.core.pipeline.download import scan_staging  # noqa: PLC0415

    rows = scan_staging(config.path_of("workspace_dir"), _busy_staging_keys())
    dup = [r for r in rows if r["empty"] or r["已在工作區"]]
    orphan = [r for r in rows if r["orphan"]]
    needed = [r for r in rows if r["needed"]]
    size = lambda rs: sum(r["bytes"] for r in rs)  # noqa: E731
    return {"rows": rows,
            "count": len(rows),
            "bytes": size(rows),
            # 重複（工作區已有一份）或空的 —— 直接刪，一定沒有損失
            "dup_count": len(dup), "dup_bytes": size(dup),
            # 沒有任何工作區在用（2026-10-13）—— 送資源回收桶，之後要用會重新下載
            "orphan_count": len(orphan), "orphan_bytes": size(orphan),
            # 真的還有人要用：工作區的來源只剩這份、或排隊中／製作中的工作要用 —— 不清
            "needed_count": len(needed), "needed_bytes": size(needed),
            # 按「清理下載暫存」會處理的：前兩類
            "safe_count": len(dup) + len(orphan), "safe_bytes": size(dup) + size(orphan)}


def _busy_staging_keys() -> set[str]:
    """排隊中／製作中的工作要用的暫存目錄（它們的 S1 可能正要讀，或正在下載）。"""
    from app.core.pipeline.download import is_url, source_key  # noqa: PLC0415

    keys: set[str] = set()
    for t in worker.tickets():
        ref = t.get("input_ref") or ""
        if t.get("status") in ("queued", "running") and ref and is_url(ref):
            try:
                keys.add(source_key(ref))
            except Exception:  # noqa: BLE001 — 認不出網址就當它不佔用任何暫存
                pass
    return keys


@router.delete("/api/staging")
def clear_staging() -> dict[str, Any]:
    """清理下載暫存（2026-10-13 改）。

      · 重複（工作區已有一份）與空目錄 → 直接刪（不可能有損失）
      · 沒有任何工作區在用 → ★送資源回收桶★（與刪除工作區同一條路，後悔還救得回來；
        之後要用會重新下載）
      · 還有人要用的（工作區的來源只剩這份、排隊中／製作中的工作）→ 不動

    ★同步函式★ 送回收桶失敗時會等一下再試（trash.delete），不可以卡住事件迴圈。
    """
    from app.core import trash  # noqa: PLC0415
    from app.core.pipeline.download import purge_staging, scan_staging, staging_root  # noqa: PLC0415

    root = config.path_of("workspace_dir")
    rows = scan_staging(root, _busy_staging_keys())
    dup_keys = [r["key"] for r in rows if r["empty"] or r["已在工作區"]]
    r = purge_staging(root, keys=dup_keys) if dup_keys else {"removed": [], "freed_bytes": 0}
    trashed, permanent, failed, orphan_bytes = 0, 0, [], 0
    for row in (x for x in rows if x["orphan"]):
        try:
            how = trash.delete(staging_root(root) / row["key"])
        except trash.TrashError as exc:
            failed.append(f"{row['title'] or row['key']}：{exc}")
            continue
        orphan_bytes += row["bytes"]
        trashed += how == "trash"
        permanent += how == "permanent"
    return {"ok": True, "removed": len(r["removed"]),
            "freed_mb": round(r["freed_bytes"] / 1024 / 1024, 1),
            "trashed": trashed, "permanent": permanent,
            "orphan_mb": round(orphan_bytes / 1024 / 1024, 1),
            "failed": failed,
            "kept": sum(1 for x in rows if x["needed"])}
