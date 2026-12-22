# -*- coding: utf-8 -*-
"""合唱歌依聲音判斷聲部（男聲／女聲／合唱）—— 「情況二」（規格書 §6.4.15）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼這樣做 ★★（2026-10-01 評估後使用者定案；同日〈小酒窩〉實測後改版）  ║
║                                                                              ║
║ 歌詞沒有「男：」「(女)」標記的合唱歌，只能聽聲音判斷誰唱哪一句。手上有三種   ║
║ 訊號，各有盲點：                                                             ║
║                                                                              ║
║   · 男女聲分離模型（把人聲再拆成男聲軌／女聲軌，比兩軌的能量）              ║
║       兩人同時唱的「合」抓得很準，但**判斷性別受歌手音色影響**，而且         ║
║       兩個模型各自在不同的歌手身上失效：Sucial（A）把林憶蓮低沉的段落分到    ║
║       男聲軌；aufr33（B）把周杰倫、林俊傑整個分到女聲軌                       ║
║   · 聲紋（WavLM）：分得出「哪幾句是同一個人」，不受上面那種偏移影響；但      ║
║       兩人同時唱時判不出「合」                                               ║
║   · 音高：同一首歌裡男女常常重疊，不可靠（評估過，不採用）                  ║
║                                                                              ║
║ ★第一版是「兩個分離模型一致才標」★ 〈小酒窩〉實測：B 把林俊傑整個判成女聲， ║
║   兩者幾乎都不一致 → 29 行只標 13 行、男聲 0 行、還標錯 2 行。               ║
║                                                                              ║
║ ★現行：用聲紋挑「這首歌哪個分離模型可信」★                                   ║
║   1. 聲紋把各行分成兩群（兩位歌手；合唱的行會落在其中一群）                  ║
║   2. 哪個模型的數值跟這兩群最一致（組間變異佔比 η² 較高），就用哪個模型      ║
║      —— 失效的模型會把兩位歌手的行混在一起，η² 很低（〈小酒窩〉B 0.12）      ║
║   3. 用那個模型的「男減女 dB」判斷：> +8 男、< −8 女、其間合                 ║
║   7 首評估：舊做法 157／221（71%，留空算錯）→ 現行 194／221（88%）；         ║
║   使用者親手標的〈小酒窩〉11 → 25／29、〈知否知否〉44／44（規格書 §6.4.15）。║
║                                                                              ║
║ ★試過、拿掉了：聲紋否決★（模型判成獨唱、聲紋卻像另一位歌手 → 以聲紋為準）   ║
║   〈小酒窩〉多對 1 行，〈選擇〉卻多錯 2 行 —— 只看前 5 首時以為有效。          ║
║                                                                              ║
║ ★「是不是合唱歌」不靠聲音判斷★ 三種訊號都會把獨唱歌判出兩種聲音（林俊傑    ║
║   的歌被判 34% 女聲）。所以只在使用者勾了「這首是合唱歌」時才跑。            ║
╚══════════════════════════════════════════════════════════════════════════════╝

流程：
  1. GPU 子行程（`run()`，註冊在 gpu_worker 的 "S6_voice"）：
     a. 兩個模型各把 vocals.flac 拆成男／女兩軌 → 每 10ms 一格能量 →
        `voice_parts.npz`。★不留分離出來的音檔★（四軌約 200 MB），只留能量曲線。
        ★有快取就不重跑★（一首約 3.5 分鐘）
     b. 每一行的聲紋 → `voice_lines.npz`（約 10 秒；行的時間變了才重算）
  2. 父行程（`apply()`）：讀 lyrics.json，對**還沒有聲部的行**逐行判斷，寫回。
     ★歌詞標記優先★ 情況一已經標好的行不動；使用者在時間軸頁標過的也不動。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable
from app.core.fsutil import atomic_write_text

# 兩個男女聲分離模型。檔名就是 audio-separator 的模型代號
MODELS: tuple[str, ...] = (
    "model_chorus_bs_roformer_ep_267_sdr_24.1275.ckpt",   # A：BS-RoFormer Chorus Male-Female（Sucial）
    "bs_roformer_male_female_by_aufr33_sdr_7.2889.ckpt",  # B：BS-RoFormer Male-Female（aufr33）
)
CACHE_NAME = "voice_parts.npz"
FPS = 100                 # 能量曲線一秒幾格（10ms 一格，比最短的字還細）

# 聲紋模型（HuggingFace，第一次用會自動下載，約 380 MB）
EMB_REPO = "microsoft/wavlm-base-plus-sv"
EMB_CACHE = "voice_lines.npz"
EMB_MAX_MS = 10000        # 一行最多取 10 秒（再長也不會更準，只是更慢）
EMB_MIN_MS = 500          # 太短的行前後補到這麼長（WavLM 吃太短的片段會不穩）

# ── 判斷門檻（dB，男聲軌減女聲軌）──────────────────────────────────────────
# 一行取各字的中位數：> HI → 男、< LO → 女、介於兩者之間 → 合（兩個人同時唱）。
# ★±8 dB 是量出來的★ 7 首評估在 ±8～±10 之間準確率相同，取 8（規格書 §6.4.15）。
LO_DB = -8.0
HI_DB = 8.0
MIN_LINES = 6             # 行數太少分不了群 —— 退回「兩個模型一致才標」


def _sig(vocals: Path) -> list[int]:
    """人聲檔的身分：大小＋修改時間。人聲檔重新分離過，快取就要作廢。"""
    st = vocals.stat()
    return [int(st.st_size), int(st.st_mtime)]


def cache_valid(work_dir: Path) -> bool:
    """`voice_parts.npz` 是不是這一份人聲檔、這兩個模型算出來的。"""
    import numpy as np  # noqa: PLC0415

    p, v = work_dir / CACHE_NAME, work_dir / "vocals.flac"
    if not p.exists():
        return False
    try:
        z = np.load(p, allow_pickle=False)
        models = [str(m) for m in z["models"]]
        if models != list(MODELS):
            return False
        # 人聲檔已被 S9 清掉時無從比對 —— 沿用快取（那時也沒有東西可以重算）
        return not v.exists() or z["sig"].tolist() == _sig(v)
    except Exception:  # noqa: BLE001 — 讀壞了就當沒有
        return False


def line_spans(doc) -> list[list[int]]:
    """要算聲紋的每一行：[行號, 起 ms, 訖 ms]（只算有字的行）。"""
    out = []
    for i, l in enumerate(doc.lines):
        if l.words:
            out.append([i, int(l.words[0].start_ms), int(l.words[-1].end_ms)])
    return out


def _doc(work_dir: Path):
    from app.core.models import LyricsDoc  # noqa: PLC0415

    return LyricsDoc.model_validate_json((Path(work_dir) / "lyrics.json").read_text(encoding="utf-8"))


def emb_valid(work_dir: Path) -> bool:
    """`voice_lines.npz` 是不是照**目前**每一行的時間算的（時軸改過就要重算）。"""
    import numpy as np  # noqa: PLC0415

    p = Path(work_dir) / EMB_CACHE
    if not p.exists():
        return False
    try:
        z = np.load(p, allow_pickle=False)
        return (str(z["repo"]) == EMB_REPO
                and z["spans"].tolist() == line_spans(_doc(work_dir)))
    except Exception:  # noqa: BLE001
        return False


def ready(work_dir: Path) -> bool:
    """兩份快取都對得上 —— 不必跑 GPU。"""
    return cache_valid(Path(work_dir)) and emb_valid(Path(work_dir))


def missing_models(model_dir: Path) -> list[str]:
    return [m for m in MODELS if not (Path(model_dir) / m).exists()]


def _envelope(path: Path, fps: int = FPS):
    """音檔 → 每格的平均功率（單聲道），float32。"""
    import numpy as np  # noqa: PLC0415
    import soundfile as sf  # noqa: PLC0415

    x, sr = sf.read(str(path), always_2d=True, dtype="float32")
    x = x.mean(axis=1)
    hop = max(1, int(round(sr / fps)))
    n = len(x) // hop
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    return (x[:n * hop].reshape(n, hop) ** 2).mean(axis=1).astype(np.float32)


def _which(name: str) -> str | None:
    """audio-separator 的輸出檔名 → "male"／"female"。

    ★先判斷 female★ "male" 是 "female" 的子字串；而且 aufr33 那個模型的檔名
      本身就含 "_female"（male_female_by_aufr33），只能認括號裡的 stem 名稱。
    """
    n = name.lower()
    if "(female)" in n:
        return "female"
    if "(male)" in n:
        return "male"
    return None


def _separate(work_dir: Path, vocals: Path, model_dir: Path, report) -> list[float]:
    """兩個模型各拆一次男女聲，存能量曲線 `voice_parts.npz`。回傳各自的秒數。"""
    import shutil  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    from app.core.ort_quiet import separator_class  # noqa: PLC0415 — 會拉進 torch

    Separator = separator_class()  # noqa: N806 — 沒有 N 卡時不印一整排 CUDA 載入失敗

    # ★暫存目錄名稱要短★ 實測路徑超過 Windows 的 260 字元上限時，audio-separator
    #   寫檔會失敗，而且錯誤訊息看起來像「找不到檔案」（2026-10-01 評估時踩到）
    tmp = work_dir / "_voice"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    arrays: dict[str, Any] = {}
    timing: list[float] = []
    try:
        for k, model in enumerate(MODELS):
            report(5 + k * 40, f"男女聲分離 {k + 1}/{len(MODELS)}（約 1–2 分鐘）")
            t0 = time.perf_counter()
            sep = Separator(output_dir=str(tmp), model_file_dir=str(model_dir),
                            output_format="WAV", log_level=40)
            sep.load_model(model_filename=model)
            outs = [tmp / Path(p).name for p in sep.separate(str(vocals))]
            got = {_which(p.name): p for p in outs}
            if "male" not in got or "female" not in got:
                raise RuntimeError(f"模型 {model} 沒有輸出男／女兩軌：{[p.name for p in outs]}")
            arrays[f"m{k}"] = _envelope(got["male"])
            arrays[f"f{k}"] = _envelope(got["female"])
            for p in outs:
                p.unlink(missing_ok=True)
            del sep
            timing.append(round(time.perf_counter() - t0, 1))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    tmp_out = work_dir / (CACHE_NAME + ".tmp.npz")
    np.savez(tmp_out, models=np.array(MODELS), sig=np.array(_sig(vocals)), fps=FPS, **arrays)
    tmp_out.replace(work_dir / CACHE_NAME)
    return timing


def _embed(work_dir: Path, vocals: Path, report) -> None:
    """每一行一個聲紋向量（已正規化），存 `voice_lines.npz`。"""
    import numpy as np  # noqa: PLC0415
    import torch  # noqa: PLC0415
    from transformers import AutoFeatureExtractor, WavLMForXVector  # noqa: PLC0415

    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415
    from app.core.model_lock import revision_kwargs_for_repo  # noqa: PLC0415

    report(85, "比對每一句的聲紋")
    spans = line_spans(_doc(work_dir))
    rev = revision_kwargs_for_repo(EMB_REPO)      # 鎖定版本（§6.1.2）
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    fe = AutoFeatureExtractor.from_pretrained(EMB_REPO, **rev)
    model = WavLMForXVector.from_pretrained(EMB_REPO, **rev).to(dev).eval()
    wav = load_audio_16k_mono(vocals).squeeze().numpy()
    embs = []
    for _i, s, e in spans:
        e = min(e, s + EMB_MAX_MS)
        if e - s < EMB_MIN_MS:
            pad = (EMB_MIN_MS - (e - s)) // 2
            s, e = max(0, s - pad), e + pad
        seg = wav[int(s * 16):int(e * 16)]
        with torch.no_grad():
            v = model(**fe(seg, sampling_rate=16000, return_tensors="pt").to(dev)).embeddings[0]
        v = v.float().cpu().numpy()
        embs.append(v / (np.linalg.norm(v) + 1e-9))
    p = work_dir / EMB_CACHE
    tmp = work_dir / (EMB_CACHE + ".tmp.npz")
    np.savez(tmp, repo=np.array(EMB_REPO), spans=np.array(spans, dtype=np.int64).reshape(-1, 3),
             emb=np.array(embs, dtype=np.float32).reshape(len(embs), -1))
    tmp.replace(p)


def run(payload: dict[str, Any], report: Callable[[float, str], None]) -> dict[str, Any]:
    """GPU 子行程：缺哪份快取就補哪份。payload：work_dir、vocals、model_dir"""
    work_dir, vocals = Path(payload["work_dir"]), Path(payload["vocals"])
    timing: list[float] = []
    cached = True
    if not cache_valid(work_dir):
        timing = _separate(work_dir, vocals, Path(payload["model_dir"]), report)
        cached = False
    if not emb_valid(work_dir):
        _embed(work_dir, vocals, report)
    report(100, "完成")
    return {"cached": cached, "elapsed_s": timing}


# ── 判斷（父行程，純 numpy／sklearn）──────────────────────────────────────
def word_db(m, f, fps: int, start_ms: int, end_ms: int) -> float:
    """一個字的「男聲軌減女聲軌」dB。"""
    import numpy as np  # noqa: PLC0415

    i = int(start_ms * fps / 1000)
    j = max(int(end_ms * fps / 1000), i + 1)
    pm = float(np.sum(m[i:j])) + 1e-12
    pf = float(np.sum(f[i:j])) + 1e-12
    return float(10 * np.log10(pm / pf))


def classify(db: float, lo: float = LO_DB, hi: float = HI_DB) -> str:
    return "M" if db > hi else "F" if db < lo else "MF"


def line_db(line, env: dict[str, Any], k: int) -> float | None:
    """一行在模型 k 下的「各字 dB 的中位數」。"""
    import numpy as np  # noqa: PLC0415

    words = [w for w in line.words if w.end_ms >= w.start_ms]
    if not words:
        return None
    fps = int(env["fps"])
    return float(np.median([word_db(env[f"m{k}"], env[f"f{k}"], fps, w.start_ms, w.end_ms)
                            for w in words]))


def line_vote(line, env: dict[str, Any]) -> str | None:
    """退路：每個模型各自分類，全部一致才算數（行數太少分不了群時用）。"""
    votes = set()
    for k in range(len(MODELS)):
        d = line_db(line, env, k)
        if d is None:
            return None
        votes.add(classify(d))
    return votes.pop() if len(votes) == 1 else None


def eta2(d, lab) -> float:
    """d 在分群 lab 下的組間變異佔比（0–1）。越高＝這個模型的數值跟聲紋分群越一致。"""
    import numpy as np  # noqa: PLC0415

    d, lab = np.asarray(d, dtype=float), np.asarray(lab)
    tot = float(((d - d.mean()) ** 2).sum()) + 1e-9
    between = sum(float((lab == c).sum()) * (float(d[lab == c].mean()) - float(d.mean())) ** 2
                  for c in set(lab.tolist()))
    return between / tot


def decide(dbs, emb) -> tuple[list[str], dict[str, Any]]:
    """每一行的聲部。dbs：(行數, 模型數) 的男減女 dB；emb：(行數, 維度) 的聲紋。

    ★純函式★ 測試直接餵合成資料。回傳 (每行的聲部, 判斷依據的統計)。
    """
    import numpy as np  # noqa: PLC0415
    from sklearn.cluster import KMeans  # noqa: PLC0415

    dbs, emb = np.asarray(dbs, dtype=float), np.asarray(emb, dtype=float)
    lab = KMeans(2, n_init=20, random_state=0).fit(emb).labels_
    if len(set(lab.tolist())) < 2:
        lab = np.zeros(len(emb), dtype=int)
    etas = [round(eta2(dbs[:, k], lab), 3) for k in range(dbs.shape[1])]
    k = int(np.argmax(etas))
    out = [classify(float(x)) for x in dbs[:, k]]
    return out, {"basis": "AB"[k] if k < 2 else str(k), "eta": etas}


def is_unlabeled(line) -> bool:
    """這一行還沒有任何聲部（歌詞標記沒標到、使用者也沒標過）。"""
    return (not line.singer and not line.singer_parts
            and not any(w.singer for w in line.words))


def clear_auto(doc) -> int:
    """把上一次依聲音標的聲部清掉（使用者關掉這個功能、或要重新判斷時）。"""
    n = 0
    for line in doc.lines:
        if line.singer_by_audio:
            line.singer = None
            line.singer_by_audio = False
            for w in line.words:
                w.singer = None
            n += 1
    return n


def _set(line, sid: str) -> None:
    line.singer = sid
    line.singer_by_audio = True
    # ★行級與字級一起設★ 時間軸頁的約定（見 singer_marks.fill_word_singers）
    for w in line.words:
        w.singer = sid


def label(doc, env: dict[str, Any], lines_emb: dict[str, Any] | None = None) -> dict[str, Any]:
    """對還沒有聲部的行逐行判斷（就地修改 doc）。回傳統計。

    ★分群與挑模型用**全部**有字的行★（含歌詞標記已經標好的）—— 資料越多分得越準；
      但只改還沒有聲部的行。
    """
    from collections import Counter  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415

    from app.core.models import DEFAULT_SINGERS  # noqa: PLC0415

    counts: Counter[str] = Counter()
    undecided = kept = 0
    timed = [l for l in doc.lines if l.words]
    info: dict[str, Any] = {}
    preds: dict[int, str | None] = {}
    spans = line_spans(doc)
    if (lines_emb is not None and len(timed) >= MIN_LINES
            and np.asarray(lines_emb["spans"]).tolist() == spans):
        dbs = [[line_db(l, env, k) for k in range(len(MODELS))] for l in timed]
        p, info = decide(dbs, lines_emb["emb"])
        preds = {id(l): s for l, s in zip(timed, p)}
    else:
        info = {"basis": "agree"}              # 退路：兩個模型一致才標
        preds = {id(l): line_vote(l, env) for l in timed}
    for line in timed:
        if not is_unlabeled(line):
            kept += 1
            continue
        sid = preds.get(id(line))
        if sid is None:
            undecided += 1
            continue
        _set(line, sid)
        counts[sid] += 1
    if counts and not doc.singers:
        doc.singers = list(DEFAULT_SINGERS)
    return {"labeled": dict(counts), "undecided": undecided, "kept": kept, **info}


def load_env(work_dir: Path) -> dict[str, Any]:
    import numpy as np  # noqa: PLC0415

    z = np.load(Path(work_dir) / CACHE_NAME, allow_pickle=False)
    return {k: z[k] for k in z.files}


def load_lines(work_dir: Path) -> dict[str, Any] | None:
    import numpy as np  # noqa: PLC0415

    p = Path(work_dir) / EMB_CACHE
    if not p.exists():
        return None
    z = np.load(p, allow_pickle=False)
    return {k: z[k] for k in z.files}


def apply(work_dir: Path, enabled: bool) -> dict[str, Any]:
    """父行程：清掉上次依聲音標的，啟用時再對沒有聲部的行重新判斷，寫回 lyrics.json。"""
    work_dir = Path(work_dir)
    path = work_dir / "lyrics.json"
    doc = _doc(work_dir)
    cleared = clear_auto(doc)
    stats: dict[str, Any] = {"cleared": cleared}
    if enabled:
        stats.update(label(doc, load_env(work_dir), load_lines(work_dir)))
    if cleared or (enabled and stats.get("labeled")):
        atomic_write_text(path, doc.model_dump_json(indent=2))   # 換名撞上佔用會重試（fsutil）
    return stats


def unlabeled_lines(work_dir: Path) -> int:
    """還沒有聲部的行數（★依聲音標過的也算沒有★ 它們每次都重新判斷）。"""
    doc = _doc(work_dir)
    return sum(1 for l in doc.lines if l.words and (l.singer_by_audio or is_unlabeled(l)))
