"""主唱／和聲再分離（2026-10-10，規格書 §4.4.3；參考 karaoke-gen 的兩段式分離）。

S3 把原曲分成「人聲」與「伴奏」；這裡再把**人聲**拆成「主唱」與「和聲」，
產出兩個檔：

  vocals_lead.flac     只有主唱 —— 對齊（S6）用它比較不會被前奏、副歌的和聲騙
  vocals_backing.flac  只有和聲 —— 「伴奏保留和聲」時把它加回伴奏（S4）

╔══════════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼要拆 ★★                                                            ║
║                                                                              ║
║ ① 台灣的 KTV 伴奏**通常留著和聲**，而 S3 的伴奏把所有人聲都拿掉了。          ║
║ ② 本專案至少六處把問題記在「前奏和聲被當成人聲」上：〈夢中的情話〉第一句被  ║
║    塞進前奏的和聲裡、擠壓行、少寫偵測、靜音救援……人聲軌裡有和聲，對齊與     ║
║    人聲偵測就會把和聲當成在唱歌詞。                                           ║
║                                                                              ║
║ 和聲判斷用的是 karaoke 專用模型（把「主唱」與「其他」分開，其他＝和聲），     ║
║ 餵的是 S3 的人聲軌而不是原曲 —— 人聲軌裡只剩人聲，拆出來的和聲最乾淨，而且   ║
║ 與 S3 的伴奏相加時不會重複算到樂器（karaoke-gen 也是這樣做）。               ║
╚══════════════════════════════════════════════════════════════════════════════╝

兩層：
  1. GPU 子行程（`run()`，註冊在 gpu_worker 的 "S3_backing"）：分離＋寫檔
  2. 父行程：`ready()` 判斷快取能不能用、`mix_backing()` 把和聲加回伴奏

★快取看人聲檔的身分（大小＋修改時間）與模型★ 人聲重新分離過（換分離模型），
  主唱／和聲就要重算；只有這兩件事會讓結果不同。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

# karaoke 專用模型。★選 Gabox 這個是看 audio-separator 內附的評分★
#   （models-scores.json：主唱 SDR 8.69、伴奏 16.37，是 karaoke 類裡兩項都最高的；
#   aufr33 那個 8.45／14.65）。只用一個 —— karaoke-gen 的三模型平均只多約 0.4 dB，
#   卻要三倍時間。
MODEL = "mel_band_roformer_karaoke_gabox.ckpt"

# S3 的原始伴奏（還沒做電平回貼）。S4 會就地調整 instrumental.flac 的音量，
#   和聲又是原曲音量 —— 要相加就得從還沒調過的那份開始，S3 因此另存一份。
PRISTINE = "instrumental.s3.flac"
# ★推論只做 OVERLAP 次重疊★ 這個模型的設定檔寫 num_overlap: 8（每段算 8 次再平均），
#   實測 4 分 50 秒的人聲要 358 秒 —— 主要的人聲分離同樣架構、設定 1 次，只要 1 分鐘。
#   改成 2 次的速度與差異見規格書 §4.4.3 的實測。
OVERLAP = 2
LEAD = "vocals_lead.flac"
BACKING = "vocals_backing.flac"
SIDECAR = "backing_split.json"

# audio-separator 的輸出檔名會帶分軌標籤，例如 `x_(Vocals)_model.flac`。
# karaoke 模型的「主唱」叫 vocals；另一軌各模型叫法不同（instrumental／karaoke／
# other／no vocals／backing）—— 一律當和聲。
_LEAD_TAGS = ("vocals", "vocal", "lead vocals", "lead")
_BACKING_TAGS = ("instrumental", "karaoke", "other", "no vocals", "no_vocals",
                 "backing", "backing vocals")


def _sig(vocals: Path) -> list[int]:
    """人聲檔的身分：大小＋修改時間（與 voice_parts 同一套）。"""
    st = vocals.stat()
    return [int(st.st_size), int(st.st_mtime)]


def ready(work_dir: Path, model: str = MODEL) -> bool:
    """主唱／和聲兩個檔在、而且是這一份人聲檔、這個模型拆出來的。"""
    work_dir = Path(work_dir)
    lead, back, side = work_dir / LEAD, work_dir / BACKING, work_dir / SIDECAR
    if not (lead.exists() and back.exists() and side.exists()):
        return False
    try:
        info = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if info.get("model") != model:
        return False
    v = work_dir / "vocals.flac"
    # 人聲檔已被 S9 清掉時無從比對 —— 沿用（那時也沒有東西可以重算）
    return not v.exists() or info.get("sig") == _sig(v)


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 對唱／合唱歌：karaoke 模型會把另一位歌手當成「和聲」★★（2026-10-10 實測）║
# ║                                                                          ║
# ║ MIR-MLPop 台語第 29 首〈翹腳髯嘴鬚〉是三人對唱：模型挑一位當主唱，另外兩   ║
# ║ 位整段分進和聲軌（30 秒處人聲 −27 dB、主唱軌 −96 dB）。後果有兩個：         ║
# ║   · 用主唱對齊 → 那些歌詞在主唱軌裡沒有聲音，整首錯位（起點誤差 327ms →    ║
# ║     6.2 秒，九成的字錯超過 200ms）                                        ║
# ║   · 伴奏保留和聲 → 另一位歌手的歌詞被留在伴奏裡                           ║
# ║ 判斷：有在唱的時間裡（人聲在最大聲 30 dB 以內），主唱軌比人聲小 15 dB 以上  ║
# ║ 的比例。★不只對唱★ 輪流唱的對唱歌（〈東京戀情〉〈小酒窩〉）只有 0–2%，    ║
# ║ 反而獨唱的〈夜曲〉（周杰倫，疊唱多）61%、〈陪我看日出〉100% —— 抓的是      ║
# ║ 「模型沒認出主唱」。正常歌最高 21%，失敗的 49–100%，門檻取 30%（§4.4.3）。 ║
# ╚══════════════════════════════════════════════════════════════════════════╝
LEAD_MISSING_MAX = 0.30
_FRAME_S = 0.5


def lead_missing_ratio(work_dir: Path) -> float | None:
    """有在唱的時間裡，主唱軌「幾乎沒聲音」的比例（0–1）。算不出來回 None。

    結果記進 backing_split.json，第二次直接讀（舊的 sidecar 沒有就現算一次）。
    """
    work_dir = Path(work_dir)
    side = work_dir / SIDECAR
    try:
        info = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        info = None
    if info and isinstance(info.get("lead_missing"), (int, float)):
        return float(info["lead_missing"])
    try:
        import numpy as np  # noqa: PLC0415
        import soundfile as sf  # noqa: PLC0415

        def env(p: Path):
            y, sr = sf.read(p)
            y = y.mean(1) if y.ndim > 1 else y
            k = int(sr * _FRAME_S)
            m = len(y) // k
            return 20 * np.log10(np.sqrt((y[:m * k].reshape(m, k) ** 2).mean(1)) + 1e-9)

        v, l = env(work_dir / "vocals.flac"), env(work_dir / LEAD)
        n = min(len(v), len(l))
        v, l = v[:n], l[:n]
        act = v > v.max() - 30
        if not act.any():
            return None
        ratio = float((((v - l) > 15) & act).sum() / act.sum())
    except Exception:  # noqa: BLE001 — 算不出來就不判斷，不擋製作
        return None
    if info is not None:
        info["lead_missing"] = round(ratio, 4)
        try:
            side.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return ratio


def model_missing(model_dir: Path, model: str = MODEL) -> bool:
    """模型檔還沒下載。★不在這裡自動下載★ 由設定頁下載（與聲部判斷同一套），
    製作中途才默默抓 800 MB 會讓使用者以為卡住。"""
    return not (Path(model_dir) / model).exists()


def _tag(name: str) -> str | None:
    """從輸出檔名的 `_(標籤)_` 判斷是主唱還是和聲。取**最後一組**括號 ——
    輸入檔名本身若帶括號（`vocals.flac` 不會，但保險起見），不能被它誤導。"""
    low = name.lower()
    i = low.rfind("_(")
    j = low.find(")", i + 2) if i >= 0 else -1
    if i < 0 or j < 0:
        return None
    t = low[i + 2:j].strip()
    if t in _LEAD_TAGS:
        return "lead"
    if t in _BACKING_TAGS:
        return "backing"
    return None


def run(payload: dict[str, Any], report: Callable[[float, str], None]) -> dict[str, Any]:
    """GPU 子行程：把人聲拆成主唱與和聲。payload：work_dir、model_dir、model（可省）"""
    from app.core.ort_quiet import separator_class  # noqa: PLC0415 — 會拉進 torch

    Separator = separator_class()  # noqa: N806 — 沒有 N 卡時不印一整排 CUDA 載入失敗

    work_dir = Path(payload["work_dir"])
    model = payload.get("model") or MODEL
    vocals = work_dir / "vocals.flac"
    if not vocals.exists():
        raise FileNotFoundError("找不到人聲檔 vocals.flac（人聲分離是否已完成？）")

    # ★暫存目錄名稱要短★ 路徑超過 260 字元時 audio-separator 寫檔失敗，錯誤訊息
    #   卻像「找不到檔案」（voice_parts 2026-10-01 踩過）
    tmp = work_dir / "_bv"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    t0 = time.perf_counter()
    try:
        report(5, "載入主唱／和聲分離模型")
        sep = Separator(output_dir=str(tmp), model_file_dir=str(payload["model_dir"]),
                        output_format="FLAC", log_level=40,
                        mdxc_params={"segment_size": 256, "override_model_segment_size": False,
                                     "batch_size": None, "pitch_shift": 0,
                                     "overlap": payload.get("overlap") or OVERLAP})
        sep.load_model(model_filename=model)
        report(15, "拆開主唱與和聲（約 1 分鐘）")
        outs = [tmp / Path(p).name for p in sep.separate(str(vocals))]
        got: dict[str, Path] = {}
        for p in outs:
            k = _tag(p.name)
            if k and k not in got:
                got[k] = p
        if set(got) != {"lead", "backing"}:
            raise RuntimeError(f"模型 {model} 的輸出認不出主唱／和聲：{[p.name for p in outs]}")
        report(90, "整理輸出")
        # ★先全部搬好再寫 sidecar★ sidecar 是「這兩個檔可信」的證明，
        #   中途失敗留下一個舊 sidecar 配新檔（或反過來）都會被 ready() 誤判
        (work_dir / SIDECAR).unlink(missing_ok=True)
        shutil.move(str(got["lead"]), work_dir / LEAD)
        shutil.move(str(got["backing"]), work_dir / BACKING)
        elapsed = round(time.perf_counter() - t0, 1)
        (work_dir / SIDECAR).write_text(json.dumps(
            {"model": model, "sig": _sig(vocals), "elapsed_s": elapsed},
            ensure_ascii=False), encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report(100, "完成")
    return {"model": model, "elapsed_s": elapsed}


RAMP_S = 0.03   # 靜音區段前後的淡入淡出（秒）：硬切會「啪」一聲


def mute_expr(mutes: list[tuple[int, int]]) -> str | None:
    """和聲靜音時段 → ffmpeg volume 的音量算式（每段前後 30ms 淡入淡出）。沒有就 None。

    每一段是「外面 1、裡面 0、邊緣線性」的函數，多段相乘 —— 重疊的兩段相乘
    仍然是 0，不必先合併。
    """
    parts = []
    for s_ms, e_ms in sorted(mutes):
        a, b, f = s_ms / 1000, e_ms / 1000, RAMP_S
        parts.append(f"if(lt(t,{a - f:.3f}),1,if(lt(t,{a:.3f}),({a:.3f}-t)/{f},"
                     f"if(lt(t,{b:.3f}),0,if(lt(t,{b + f:.3f}),(t-{b:.3f})/{f},1))))")
    return "*".join(parts) if parts else None


def mix_backing(instrumental: Path, backing: Path, out: Path,
                gain_db: float = 0.0, mutes: list[tuple[int, int]] | None = None) -> None:
    """伴奏＋和聲 → out（還沒做電平回貼，S4 接著做）。

    ★normalize=0 不可省★ 與 S3 合併 Demucs 分軌同一個理由：分離結果是原曲的
      加性分解，直接相加才是正確的重建；amix 預設會除以輸入數，整軌變小聲。
    ★gain_db★ 和聲要乘上與伴奏相同的增益才對得上比例 —— 呼叫端傳入伴奏
      目前相對於分離原始輸出的增益（全新的分離輸出就是 0）。
    ★24-bit★ 相加會產生非整數值，與 S4 同樣存 s32。
    ★先寫暫存檔再換名★ 混到一半失敗不能留下半截的伴奏。
    """
    tmp = out.with_name(out.stem + ".mix.tmp.flac")
    vol = f"volume={gain_db:.3f}dB," if abs(gain_db) > 1e-6 else ""
    # ★靜音段：先把音訊切成 64 個取樣一格再套算式★ volume 的 eval=frame 是
    #   「每一格算一次」，預設一格 1024 個取樣（約 23ms），30ms 的淡入淡出只會有
    #   一兩階，聽得到喀一聲；64 個取樣約 1.5ms，淡出就是平滑的
    expr = mute_expr(mutes or [])
    mute = (f"asetnsamples=n=64:p=0,volume='{expr}':eval=frame," if expr else "")
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(instrumental), "-i", str(backing),
         "-filter_complex",
         f"[1:a]{mute}{vol}aresample=async=0[b];"
         f"[0:a][b]amix=inputs=2:normalize=0:duration=first[a]",
         "-map", "[a]", "-sample_fmt", "s32", "-c:a", "flac", str(tmp)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"把和聲加回伴奏失敗：{(r.stderr or '').strip()[-300:]}")
    tmp.replace(out)
