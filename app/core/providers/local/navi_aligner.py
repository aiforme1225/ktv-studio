# -*- coding: utf-8 -*-
"""navi0105/LyricAlignment 逐字對齊（可選，★只支援國語★，規格書 §6.4.11）。

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼值得試：它是唯一「為歌唱訓練、而且見過伴奏」的國語對齊器 ★★        ║
║                                                                              ║
║ Wang, Leong, Lin, Su, Jang (ASRU 2023)，台大。Whisper medium 的編碼器接一層   ║
║ 雙向 GRU，把每個音框分到約 400 個**不帶聲調的拼音**類別，再用 Viterbi 解出   ║
║ 每個字的起訖。訓練資料是 Opencpop（國語歌唱），**另外混入伴奏**             ║
║ （SNR 0／−5／−10 dB）—— 我們送的是人聲分離後的音軌，本來就帶著伴奏殘留。     ║
║ 論文在 MIR-1k（分離後的人聲）上逐字 MAE 71ms。                               ║
║                                                                              ║
║ ★國語以外一律不用★ 它的輸出類別是國語拼音，台語歌會被當成國語念 ——         ║
║   正是台羅（§6.4.5）花了一輪才修掉的那個錯。`s6_align.resolve_aligner()`     ║
║   看到台語就降級回 ctc（台羅），不會讓它跑。                                ║
║                                                                              ║
║ **`ctc_forced_aligner` 完全不受影響** —— 預設、三個檔位、降級目標都還是它。  ║
╚══════════════════════════════════════════════════════════════════════════════╝

★權重與原始碼都不在 repo 裡★ 用 `scripts/fetch_navi_aligner.py` 下載到
  `AI模型/歌詞對齊/navi0105/`（不入庫）。原始碼的 GitHub repo **沒有附授權檔**，
  所以本專案不抄它的程式碼，而是執行時從那裡 import 它的模型類別與 Viterbi 核心。

★跑在主環境、不另開 venv★ 它只需要 openai-whisper 與 pypinyin，
  與本專案的 torch 2.6／transformers 5.x 都不衝突（與 Qwen 對齊器不同）。
  S6 本來就在獨立子行程裡跑（gpu_worker），顯存一樣會在結束時全部還回去。

★不做任何權重轉換★ 用它自己的 `AlignModel` 類別、`load_state_dict(strict)`：
  名稱或形狀有一個對不上就當場報錯，不會安靜地產生垃圾結果。
"""
from __future__ import annotations

import json
import sys
import unicodedata
from pathlib import Path
from typing import Any, Callable

from app.core.models import LyricsDoc
from app.core.pipeline.s6_align import tokenize

SUBDIR = ("歌詞對齊", "navi0105")
SAMPLE_RATE = 16000
HOP_MS = 20                 # Whisper 編碼器輸出 50 fps（mel 10ms × 下採樣 2）
# 每個字至少佔幾格（見 viterbi_min_dur）。★5 格＝100ms，國語基準 10 首實測★（規格書 §6.4.12）：
#   起點平均誤差 1 格 55ms → 3 格 52 → 5 格 48 → 6 格 47；短於 60ms 的字 78 → 0（3 格起）。
#   ★不取更大★ 7 格時第 24 首整首錯位（平均誤差 696ms）—— 格數接近真實演唱的最短長度
#   就會在某些歌引發連鎖錯位。人工標注 18,702 字裡短於 100ms 的只有 0.1%、最短 1% 是 142ms，
#   5 格離那條線有餘裕
MIN_TOKEN_FRAMES = 5
# 第一趟被壓到剛好 MIN_TOKEN_FRAMES 的字，第二趟至少給幾格（見 _decode）。
# ★10 格＝200ms，國語基準 10 首實測★（規格書 §6.4.12）：起點平均誤差 46ms → 42、
#   錯超過 200ms 的字 1.9% → 1.4%（與 ctc 持平）、結束時間誤差 67 → 62ms，
#   ★十首沒有一首變差★。8 格有兩首各差 1–2ms；12、15 格與 10 格幾乎相同（41ms）
#   —— 已經到頂，取最保守的那個。
SQUEEZED_MIN_FRAMES = 10
# Whisper medium 的結構尺寸（openai-whisper 的 ModelDimensions）。
# ★寫死而不叫 whisper.load_model("medium")★ 那會先從 OpenAI 的 CDN 下載 1.4 GB
#   的原版權重，下一行又被 best_model.pt 整份蓋掉 —— 白抓。尺寸寫錯的話
#   strict 載入會當場報形狀不符，不會默默跑錯。
WHISPER_MEDIUM = dict(n_mels=80, n_audio_ctx=1500, n_audio_state=1024,
                      n_audio_head=16, n_audio_layer=24, n_vocab=51865,
                      n_text_ctx=448, n_text_state=1024, n_text_head=16,
                      n_text_layer=24)
# 逐行對齊時，窗口幀數至少要是字數的幾倍才送進 Viterbi。
# ★比 ctc 的 1.5×(2N+1) 寬鬆★ 這個 Viterbi 允許相鄰不同的字之間不插空白，
#   最少只要 N 幀就有解；但剛好 N 幀代表每個字 20ms，那已經是「對不出來」了。
MIN_FRAMES_PER_CHAR = 2


def navi_dir(models_dir: Path | None = None) -> Path:
    if models_dir is None:
        from app.core import config  # noqa: PLC0415
        models_dir = config.path_of("models_dir")
    return Path(models_dir).joinpath(*SUBDIR)


def unavailable_reason(models_dir: Path | None = None) -> str | None:
    """能不能用；不能用就回一句**講得出下一步**的原因（給降級訊息用）。"""
    d = navi_dir(models_dir)
    if not (d / "alignment" / "best_model.pt").exists() \
            or not (d / "src" / "module" / "align_model.py").exists():
        return ("權重或原始碼還沒下載（約 3 GB），請執行 "
                "`uv run python scripts/fetch_navi_aligner.py`")
    try:
        import pypinyin  # noqa: F401, PLC0415
        import whisper  # noqa: F401, PLC0415
    except ImportError as exc:
        return f"缺少套件 {exc.name}，請執行 `uv sync`"
    return None


def _is_cjk(tok: str) -> bool:
    return len(tok) == 1 and unicodedata.name(tok, "").startswith("CJK")


# ── 容許的混淆音（2026-10-02）──────────────────────────────────────────────
# 聲母：平翹舌；韻母：前後鼻音。★只收這兩組★ 國語基準 10 首實測（最少 5 格之上）：
#   不容許 48ms → 平翹舌 47 → 平翹舌＋前後鼻音 46（≤50ms 74.2% → 74.9%，沒有任何一首
#   變差超過 1ms）；再加 n/l、f/h、an/ang 反而沒有更好（46ms、74.5%）。
_INITIALS = ("zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l", "g", "k", "h",
             "j", "q", "x", "r", "z", "c", "s", "y", "w")
_MERGE_INITIAL = {"zh": "z", "ch": "c", "sh": "s"}
_MERGE_FINAL = {"eng": "en", "ing": "in"}


def confusable_key(py: str) -> str:
    """拼音 → 混淆等價類的代表（cao 與 chao 同一類、chen 與 cheng 同一類）。"""
    ini = next((i for i in _INITIALS if py.startswith(i)), "")
    fin = py[len(ini):]
    return _MERGE_INITIAL.get(ini, ini) + _MERGE_FINAL.get(fin, fin)


def blend_confusable(lp, labels: list[int], table: dict[str, int]):
    """把歌詞用到的每個拼音類別，換成「它與所有混淆音的機率加總」（回傳新矩陣）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼要容許混淆 ★★（2026-10-02〈蒲公英的約定〉實測）             ║
    ║                                                                      ║
    ║ navi0105 是逐格判斷「這是哪個拼音音節」。周杰倫唱「操」（cao），模型   ║
    ║ 在那段時間聽到的是 chao／qiao —— cao 的機率幾乎是 0，解碼器只好把它   ║
    ║ 壓到最短。台灣國語的平翹舌、前後鼻音本來就常不分，歌唱更是如此。     ║
    ║ ctc（MMS）逐字母比對，c-a-o 與 c-h-a-o 大部分相同，所以不會整個崩掉。 ║
    ║                                                                      ║
    ║ ★只改歌詞用到的那幾欄★ 其他類別不動；用 logaddexp 加總機率（不是取   ║
    ║   最大），兩個混淆音都有一點證據時能互相補。                         ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    import numpy as np  # noqa: PLC0415

    groups: dict[str, list[int]] = {}
    id2py: dict[int, str] = {}
    for py, i in table.items():
        if isinstance(i, int) and 0 < i <= lp.shape[1]:
            groups.setdefault(confusable_key(py), []).append(i)
            id2py[i] = py
    out = lp.copy()
    for lab in set(labels):
        py = id2py.get(lab)
        if py is None or py == "bad":
            continue
        cols = [i - 1 for i in groups.get(confusable_key(py), [lab])]
        if len(cols) > 1:
            out[:, lab - 1] = np.logaddexp.reduce(lp[:, cols], axis=1)
    return out


def _labels(toks: list[str], table: dict[str, int]) -> tuple[list[int], int]:
    """一行的 token → 拼音類別編號。回傳 (編號們, 查不到的個數)。

    ★拼音一律走 `mandarin_g2p.syllables()`★ 整行一起查（多音字）、先轉簡體
      （pypinyin 的詞組辭典以簡體為主），見那支的檔頭。

    ★非漢字（英文單字、數字）給 'bad' 類別★ 訓練時非漢字的 token 就是這一類。
    """
    from app.core.providers.local.mandarin_g2p import syllables  # noqa: PLC0415

    bad = table["bad"]
    han = [t for t in toks if _is_cjk(t)]
    it = iter(syllables("".join(han)))
    out, unknown = [], 0
    for t in toks:
        if _is_cjk(t):
            cls = table.get(next(it))
            if cls is None:
                unknown += 1
                cls = bad
            out.append(cls)
        else:
            out.append(bad)
    return out, unknown


def _import(d: Path, rel: str, name: str):
    """依檔案路徑載入它原始碼裡的一支模組。

    ★不把 src/ 加進 sys.path★ 它的套件叫 `module`、`utils` —— 太通用了，
      別的相依只要也有一個頂層 `utils`，誰先載入誰就贏，錯的那一邊會拿到
      不相干的函式、而且不一定當場報錯。改用獨一無二的模組名稱逐檔載入。
    """
    import importlib.util  # noqa: PLC0415

    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, d / "src" / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load(d: Path, device: str):
    """載入模型。★用它自己的 AlignModel 類別★（見檔頭「不做任何權重轉換」）"""
    import torch  # noqa: PLC0415
    from whisper.model import ModelDimensions, Whisper  # noqa: PLC0415

    AlignModel = _import(d, "module/align_model.py", "_navi_align_model").AlignModel

    args = json.loads((d / "alignment" / "args.json").read_text(encoding="utf-8"))
    margs = json.loads((d / "alignment" / "model_args.json").read_text(encoding="utf-8"))
    if args.get("whisper_model") != "medium":
        raise RuntimeError(f"預期 Whisper medium，權重卻是 {args.get('whisper_model')}")

    whisper_model = Whisper(ModelDimensions(**WHISPER_MEDIUM))
    model = AlignModel(whisper_model=whisper_model,
                       embed_dim=margs["embed_dim"], hidden_dim=margs["hidden_dim"],
                       output_dim=margs["output_dim"],
                       bidirectional=margs.get("bidirectional", True),
                       device=device)
    # ★weights_only=True★ .pt 是 pickle，第三方檔案不可以讓它執行任意程式碼
    sd = torch.load(d / "alignment" / "best_model.pt", map_location="cpu",
                    weights_only=True)
    model.load_state_dict(sd)                       # strict：名稱形狀全對才過
    del sd
    # ★丟掉解碼器★ 對齊只用編碼器（frame_manual_forward → embed_audio），
    #   解碼器是訓練時的轉寫任務用的。省下約 1.8 GB 顯存。
    model.whisper_model.decoder = torch.nn.Identity()
    model.to(device).eval()
    return model


def _posteriors(model, audio) -> tuple[Any, Any]:
    """整首一次前向 → (每幀每類的對數機率 [T,K]、每幀的靜音對數機率 [T])。

    ★與它的 `perform_viterbi_ctc` 前半段完全相同★：去掉第 0 類（CTC 空白）與
      最後一維（靜音的 sigmoid），類別機率再乘上「有聲」的機率。
    ★超過 30 秒由它自己切窗★ `frame_manual_forward` 每 30 秒編碼一次再接起來。
    """
    import torch  # noqa: PLC0415
    import torch.nn.functional as F  # noqa: PLC0415

    with torch.no_grad():
        logits, _ = model.frame_manual_forward([audio])
    logits = logits.float().cpu()[0]                # [T, C]
    lp = F.log_softmax(logits[:, 1:-1], dim=-1)
    sil = torch.sigmoid(logits[:, -1])
    lp = torch.clip(lp + torch.log(1.0 - sil).unsqueeze(-1), min=-1000)
    lsil = torch.clip(torch.log(sil), min=-1000)
    return lp.numpy().astype("float64"), lsil.numpy().astype("float64")


def _viterbi(lp, lsil, labels: list[int], core) -> list[tuple[int, int, float]] | None:
    """在 lp[T,K] 上解出每個字的 (起幀, 訖幀含, 平均對數機率)。

    ★動態規劃核心直接用它的 `run_viterbi_core`★（numba 編譯的那支），
      外圍改寫只為了兩件事：
        ① 它用巢狀 list comprehension 建 T×(2N+1) 的矩陣 —— 5 分鐘、572 字的歌
           就是 1,700 萬個 Python float，12 分鐘的長片會吃掉好幾 GB。改 np.full。
        ② 它逐字用 `list.index()` 找首尾幀，是 O(T×N)。改成單趟掃過。
      轉移規則、初值、終點的取法都照抄，所以結果相同。
    """
    import numpy as np  # noqa: PLC0415

    T, n = lp.shape[0], len(labels)
    if n == 0 or T < n:
        return None
    lab = np.asarray(labels, dtype=np.int64)
    S = 2 * n + 1
    dp = np.full((T, S), -10000000.0, dtype=np.float64)
    bt = np.zeros((T, S), dtype=np.int64)
    dp[0, 0] = lsil[0]
    dp[0, 1] = lp[0, lab[0] - 1]
    dp, bt = core(dp, bt, lp, lsil.reshape(-1, 1), lab)

    k = S - 1 if dp[-1, S - 1] > dp[-1, S - 2] else S - 2
    if dp[-1, k] <= -9000000.0:      # 終點不可達 —— 幀數塞不下這些字
        return None
    path = np.empty(T, dtype=np.int64)
    path[-1] = k
    for t in range(T - 1, 0, -1):
        k = bt[t, k]
        path[t - 1] = k

    first = np.full(n, -1, dtype=np.int64)
    last = np.full(n, -1, dtype=np.int64)
    for t in range(T):
        s = path[t]
        if s % 2:
            i = s // 2
            if first[i] < 0:
                first[i] = t
            last[i] = t
    if (first < 0).any():
        return None
    return [(int(first[i]), int(last[i]),
             float(lp[first[i]:last[i] + 1, lab[i] - 1].mean())) for i in range(n)]


def viterbi_min_dur(lp, lsil, labels: list[int], m) -> list[tuple[int, int, float]] | None:
    """同 `_viterbi`，但★每個字至少佔 m 格★（2026-10-01〈蒲公英的約定〉實測）。

    m 可以是整數（每個字一樣），或與 labels 等長的序列（每個字各自的下限，
    `_decode` 的第二趟用）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼要有最短長度 ★★                                              ║
    ║                                                                      ║
    ║ CTC 的轉移允許一個字只佔 1 格（20ms）。模型對某個字沒把握時，最省的   ║
    ║ 路徑就是給它 1 格、把時間全讓給下一個字 —— 實測〈蒲公英的約定〉8 個字 ║
    ║ 被壓成 20–40ms（「午睡操場」的操 20ms、場 1320ms），時間軸上看不到、 ║
    ║ 掃字一閃而過。ctc（MMS）對同一首歌一個都沒有。                       ║
    ║                                                                      ║
    ║ ★在解碼時限制，不是事後硬分★ 每個字展開成 m 個串接的狀態（只能往前  ║
    ║   走、最後一個可以停留），邊界仍由聲音決定 —— 事後把短字撐開，只是猜  ║
    ║   該從鄰字借多少。                                                   ║
    ╚══════════════════════════════════════════════════════════════════════╝

    狀態排列：空白 b0、字 0 的 m 格、空白 b1、字 1 的 m 格、…、空白 bn。
    轉移規則照它的 `run_viterbi_core`：空白可停留或往下一個字；字的最後一格
    可停留、可進空白，也可以直接跳下一個字（★前後兩字相同時不行★，要經過空白）。
    塞不下（幀數 < 各字下限的總和）回 None，呼叫端退回原本的解法。
    """
    import numpy as np  # noqa: PLC0415

    T, n = lp.shape[0], len(labels)
    if n == 0:
        return None
    ms = np.full(n, m, dtype=np.int64) if np.isscalar(m) else np.asarray(m, dtype=np.int64)
    if len(ms) != n or (ms < 1).any() or T < int(ms.sum()):
        return None
    lab = np.asarray(labels, dtype=np.int64)
    blk = np.zeros(n + 1, dtype=np.int64)                 # 空白狀態的位置
    blk[1:] = np.cumsum(ms + 1)
    S = int(blk[-1]) + 1
    first = blk[:-1] + 1                                   # 每個字的第一格
    last = blk[:-1] + ms                                   # 每個字的最後一格
    tok_idx = np.concatenate([np.arange(a, b + 1) for a, b in zip(first, last)])
    owner = np.full(S, -1, dtype=np.int64)                 # 狀態 → 第幾個字（空白是 -1）
    owner[tok_idx] = np.repeat(np.arange(n), ms)
    pred = np.full((S, 3), -1, dtype=np.int64)            # 每個狀態最多 3 個來源
    pred[blk, 0] = blk                                     # 空白停留
    pred[blk[1:], 1] = last                                # 字的最後一格 → 下一個空白
    pred[first, 0] = blk[:-1]                              # 前一個空白 → 字的第一格
    same = np.zeros(n, dtype=bool)
    same[1:] = lab[1:] == lab[:-1]
    skip = np.where(~same[1:])[0] + 1                      # 可以不經空白直接跳過來的字
    pred[first[skip], 1] = last[skip - 1]
    inner = tok_idx[owner[tok_idx - 1] == owner[tok_idx]]  # 不是第一格的字內狀態
    pred[inner, 0] = inner - 1                             # 字內往前一格
    pred[last, 2] = last                                   # 最後一格可以停留
    tok_lab = (lab - 1)[owner[tok_idx]]

    NEG = -1e18
    valid = pred >= 0
    safe = np.where(valid, pred, 0)
    dp = np.full(S, NEG)
    dp[blk[0]] = lsil[0]
    dp[first[0]] = lp[0, lab[0] - 1]
    bt = np.zeros((T, S), dtype=np.int8)
    em = np.empty(S)
    for t in range(1, T):
        cand = np.where(valid, dp[safe], NEG)
        arg = cand.argmax(axis=1)
        best = cand[np.arange(S), arg]
        em[blk] = lsil[t]
        em[tok_idx] = lp[t, tok_lab]
        dp = best + em
        bt[t] = arg
    ends = [last[-1], blk[-1]]
    k = int(ends[int(np.argmax(dp[ends]))])
    if dp[k] <= NEG / 2:
        return None
    path = np.empty(T, dtype=np.int64)
    path[-1] = k
    for t in range(T - 1, 0, -1):
        k = int(pred[k, bt[t, k]])
        path[t - 1] = k
    w = owner[path]
    out = []
    for i in range(n):
        f = np.flatnonzero(w == i)
        if len(f) == 0:
            return None
        out.append((int(f[0]), int(f[-1]), float(lp[f[0]:f[-1] + 1, lab[i] - 1].mean())))
    return out


def _decode(lp, lsil, labels: list[int], core) -> list[tuple[int, int, float]] | None:
    """先用「每字至少 MIN_TOKEN_FRAMES 格」解；塞不下（行太擠）才退回原本的解法。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 第二趟：被壓到最短的字再給一次機會 ★★（2026-10-02）              ║
    ║                                                                      ║
    ║ 第一趟之後還是剛好 MIN_TOKEN_FRAMES 格的字，代表模型★根本沒聽出它★ ║
    ║ ——〈蒲公英的約定〉的「好」被聽成 gao、「投」被聽成 de／jiu，正確的   ║
    ║ 拼音機率幾乎是 0，解碼器能給多短就給多短。這時它的長度不是聲音決定的，║
    ║ 只是下限本身；與其停在 100ms，不如給一個像樣的音節長度。             ║
    ║                                                                      ║
    ║ ★只有這些字放寬下限★ 其他字維持 MIN_TOKEN_FRAMES，邊界照樣由聲音決定 ║
    ║   —— 實測多出來的時間來自「搶走它時間的那個鄰字」，正是該還的。     ║
    ║ ★第二趟塞不下就用第一趟的結果★ 不會比改版前差。                    ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    if MIN_TOKEN_FRAMES > 1:
        spans = viterbi_min_dur(lp, lsil, labels, MIN_TOKEN_FRAMES)
        if spans is not None:
            squeezed = [i for i, (a, b, _) in enumerate(spans) if b - a + 1 <= MIN_TOKEN_FRAMES]
            if squeezed and SQUEEZED_MIN_FRAMES > MIN_TOKEN_FRAMES:
                ms = [MIN_TOKEN_FRAMES] * len(labels)
                for i in squeezed:
                    ms[i] = SQUEEZED_MIN_FRAMES
                again = viterbi_min_dur(lp, lsil, labels, ms)
                if again is not None:
                    return again
            return spans
    return _viterbi(lp, lsil, labels, core)


def _results(spans, offset_frames: int) -> list[dict[str, Any]]:
    """換成 ctc_aligner._fill_words 吃的格式（秒；score 為平均對數機率）。"""
    return [{"start": (offset_frames + a) * HOP_MS / 1000,
             "end": (offset_frames + b + 1) * HOP_MS / 1000,
             "score": sc} for a, b, sc in spans]


def align_document(doc: LyricsDoc, vocals: Path, model_dir: Path, language: str,
                   has_anchors: bool,
                   report: Callable[[float, str], None],
                   *, anchor_lag: int = 0) -> dict[str, Any]:
    """簽章與 `ctc_aligner.align_document` 完全相同（`s6_align._align` 依此分派）。

    ★有行錨點就逐行對、沒有就整首對★ 與 ctc 同一套分法；逐行時的窗口
      直接用 `ctc_aligner.line_window_ms()`，不另寫一份（見那支的說明）。
    ★模型只前向一次★ 整首的每幀機率先算好，逐行時只切出窗口那一段做
      Viterbi —— 貴的是 Whisper 編碼器，Viterbi 很便宜。
    """
    import gc  # noqa: PLC0415

    import torch  # noqa: PLC0415

    from app.core.audio import load_audio_16k_mono  # noqa: PLC0415
    from app.core.providers.local.ctc_aligner import (  # noqa: PLC0415
        _even_words, _fill_words, line_window_ms)

    d = navi_dir(model_dir)
    reason = unavailable_reason(model_dir)
    if reason:
        raise RuntimeError(f"navi0105 對齊器無法使用：{reason}")
    run_viterbi_core = _import(d, "utils/alignment.py", "_navi_alignment").run_viterbi_core

    device = "cuda" if torch.cuda.is_available() else "cpu"
    report(42, f"載入 navi0105 對齊模型（{device}）")
    import time  # noqa: PLC0415
    t0 = time.time()
    model = _load(d, device)
    table = json.loads((d / "src" / "bert_base_chinese_pronunce_table.json")
                       .read_text(encoding="utf-8"))[2]
    load_s = time.time() - t0

    audio = load_audio_16k_mono(vocals).squeeze().numpy().astype("float32")
    report(50, "navi0105：計算每幀的拼音機率")
    t1 = time.time()
    if device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    lp, lsil = _posteriors(model, audio)
    peak = int(torch.cuda.max_memory_allocated() / 1048576) if device == "cuda" else 0
    del model
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()

    stats: dict[str, Any] = {
        "mode": "line_anchored" if has_anchors else "whole_file",
        "aligned_lines": 0, "failed_lines": 0, "device": device,
        "anchor_lag_ms": anchor_lag, "unknown_pinyin": 0,
        "load_s": round(load_s, 1), "peak_allocated_mb": peak,
    }
    total_frames = lp.shape[0]

    # ★容許平翹舌、前後鼻音的混淆★（見 blend_confusable）。整首的機率矩陣只換一次
    all_labels: list[int] = []
    for line in doc.lines:
        all_labels.extend(_labels(tokenize(line.text), table)[0])
    lp = blend_confusable(lp, all_labels, table)

    if has_anchors:
        timed = [l for l in doc.lines if l.has_timing]
        for n, line in enumerate(timed):
            if n % 5 == 0:
                report(55 + 30 * n / max(len(timed), 1), f"對齊第 {n + 1}/{len(timed)} 行")
            toks = tokenize(line.text)
            labels, unk = _labels(toks, table)
            stats["unknown_pinyin"] += unk
            lo_ms, hi_ms = line_window_ms(timed, n, anchor_lag)
            f0 = max(int(lo_ms // HOP_MS), 0)
            f1 = min(int(hi_ms // HOP_MS), total_frames)
            spans = None
            if labels and f1 - f0 >= MIN_FRAMES_PER_CHAR * len(labels):
                spans = _decode(lp[f0:f1], lsil[f0:f1], labels, run_viterbi_core)
            if spans is None:
                line.words = _even_words(line)
                stats["failed_lines"] += 1
                continue
            _fill_words(line, _results(spans, f0), offset_ms=0)
            stats["aligned_lines"] += 1
    else:
        report(55, "navi0105：整首對齊（無行級錨點）")
        per_line = [tokenize(l.text) for l in doc.lines]
        labels: list[int] = []
        for toks in per_line:
            lab, unk = _labels(toks, table)
            labels.extend(lab)
            stats["unknown_pinyin"] += unk
        spans = _decode(lp, lsil, labels, run_viterbi_core) if labels else None
        if spans is None:
            raise RuntimeError("navi0105 整首對齊無解（音訊太短、塞不下這麼多字）")
        res = _results(spans, 0)
        cursor = 0
        for line, toks in zip(doc.lines, per_line):
            chunk = res[cursor:cursor + len(toks)]
            cursor += len(toks)
            _fill_words(line, chunk, offset_ms=0)
            if chunk:
                line.start_ms = line.words[0].start_ms
                line.end_ms = line.words[-1].end_ms
                stats["aligned_lines"] += 1
            else:
                stats["failed_lines"] += 1
    stats["align_s"] = round(time.time() - t1, 1)
    return stats
