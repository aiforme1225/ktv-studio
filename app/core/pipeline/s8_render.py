"""S8｜壓制與封裝（規格書 §4.9）。

不使用 GPU 推論（NVENC 是獨立的編碼引擎，不吃 CUDA context），
在父行程直接執行即可。

雙音軌配置（§4.9.2）：
  純伴奏      已電平回貼的 instrumental.flac
  原始音軌    來源音訊 **位元完全複製**（MKV），不做任何處理

  兩條軌的先後由 `track_order` 決定（2026-09-24 起可選）：
    instrumental_first（內建）  Track 0 純伴奏／Track 1 原始音軌
    original_first              Track 0 原始音軌／Track 1 純伴奏
  ★排在第一條的那條一律設為預設播放（default）★
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from app.core import ffmpeg

from app.core.pipeline import s2_visual

RESOLUTIONS = {"720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440),
               "4k": (3840, 2160)}

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 成品解析度「跟原片一樣」（resolution="source"，2026-10-08）★★          ║
# ║                                                                          ║
# ║ 使用者要求：下載選 2K／4K，成品就要是 2K／4K。原本成品解析度另外由       ║
# ║ 「解析度」決定（內建 1080p），下載 4K 也會被縮成 1080p。                 ║
# ║                                                                          ║
# ║ 「跟原片一樣」＝裝得下原片、不必縮小的最小 16:9 畫面（見 target_size）：  ║
# ║   3840×2160 → 3840×2160　2560×1440 → 2560×1440　1920×800 → 1920×1080    ║
# ║ ★完整 KTV 至少 1080p★ 歌詞是燒進畫面的，老 KTV 帶（640×480）照原尺寸壓  ║
# ║   字會糊掉 —— 改版前一律 1080p，這裡維持不變。極速模式沒有字，照原尺寸。 ║
# ║ ★純音訊來源沒有原片★ 一律 1080p（與改版前相同）。                       ║
# ║ ★上限 2160p（4K）★ 8K 影片很少見（使用者定案不特別處理），縮成 4K。    ║
# ╚══════════════════════════════════════════════════════════════════════════╝
SOURCE_RES = "source"
FULL_MODE_MIN_HEIGHT = 1080
MAX_HEIGHT = 2160

# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 編碼器：1080p 以下 H.264、以上 HEVC（2026-10-08）★★                    ║
# ║                                                                          ║
# ║ 使用者要求 2K／4K 成品也要能在電視上播。H.264 雖然最通用，但 4K 60fps    ║
# ║ 需要 level 5.2，不少電視的 H.264 解碼器只到 5.1（4K 30fps）；而 HEVC 是   ║
# ║ 4K 電視的標準格式，2014 年以後的 4K 電視都支援。                         ║
# ║ 實測（4K 60fps VP9 片段 20 秒）：燒字幕壓 HEVC 20.7 秒、壓 H.264 19.7 秒，║
# ║   速度差不多；改版前縮成 1080p 是 8.2 秒 —— 4K 成品約與片長一樣久。      ║
# ╚══════════════════════════════════════════════════════════════════════════╝
HEVC_ABOVE_HEIGHT = 1080
# 電視、手機普遍播得了、可以直接搬進成品（極速模式不重壓）的編碼。
#   ★VP9／AV1 不在裡面★ YouTube 1080p 以上只有這兩種，電腦播得了、
#   電視／手機／車機常常不行（2026-09-14 實測過 AV1 的模式一成品）。
TV_SAFE_CODECS = frozenset({"h264", "hevc"})


def _even(v: float) -> int:
    """編碼器要求寬高是偶數。"""
    return max(2, int(round(v / 2)) * 2)


def target_size(resolution: str, vinfo: dict[str, Any] | None,
                mode: str = "full") -> tuple[int, int]:
    """成品的寬高。固定解析度直接查表；`source` 依原片算（見上面的方框）。"""
    if resolution != SOURCE_RES:
        return RESOLUTIONS[resolution]
    if vinfo is None:                       # 純音訊來源：沒有原片可跟
        return RESOLUTIONS["1080p"]
    w, h = int(vinfo.get("width") or 0), int(vinfo.get("height") or 0)
    if w <= 0 or h <= 0:
        return RESOLUTIONS["1080p"]
    # 裝得下原片、不必縮小的最小 16:9：寬的片看寬、高的片看高
    th = max(h, w * 9 / 16)
    if mode == "full":
        th = max(th, FULL_MODE_MIN_HEIGHT)
    th = min(th, MAX_HEIGHT)
    th = _even(th)
    return _even(th * 16 / 9), th


def preview_canvas_size(tw: int, th: int) -> tuple[int, int]:
    """預覽底片（854×480）合成時用的畫布：成品超過 1080p 就用 1080p（比例相同）。"""
    return (tw, th) if th <= 1080 else RESOLUTIONS["1080p"]


NVENC_PRESETS = ("p1", "p2", "p3", "p4", "p5", "p6", "p7")


def nvenc_quality_args(preset: Any, cq: Any) -> list[str]:
    """成品的 NVENC 速度／畫質參數（config.yaml 的 render.nvenc_preset／nvenc_cq）。

    ★原本寫死 `-preset p5 -cq 21`★（Phase 1 起）。2026-10-11 實測後移進設定檔，
    並經使用者定案改用 p4（24／30fps 編碼快 24–29%，VMAF 只少 0.2）。
    ★設定檔打錯不可以讓整首壓不出來★ —— 不認得的值退回內建值，與其給 ffmpeg 一個它看不懂的參數、在 S8 才失敗，不如照常壓好。
    """
    p = str(preset).lower() if preset is not None else "p4"
    try:
        q = int(cq)
    except (TypeError, ValueError):
        q = 21
    return ["-preset", p if p in NVENC_PRESETS else "p4",
            "-cq", str(q if 0 <= q <= 51 else 21)]


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 沒有可用的 NVENC 時改用 CPU 編碼（2026-12-21）★★                       ║
# ║                                                                          ║
# ║ 原本一律用 NVENC：沒有 NVIDIA 顯示卡的電腦會在跑完所有 AI 階段之後，     ║
# ║ 到最後一步才失敗（規格書 §9.1 寫了要退 libx264，但一直沒有實作）。       ║
# ║                                                                          ║
# ║ ★判準是「真的編幾格看看」，不是「有沒有 N 卡」★ 有 N 卡也可能不能用：   ║
# ║   驅動太舊（ffmpeg 要求的 NVENC API 版本較新）、老卡沒有 HEVC 編碼。     ║
# ║                                                                          ║
# ║ 參數實測（scripts/measure_s8_encode.py --cpu，i5-12400，三支片）：        ║
# ║   veryfast／crf 19 → VMAF 94.2–96.5，檔案不比 NVENC 大多少，速度是       ║
# ║   NVENC 的 0.84–0.94 倍；medium 畫質只多 0.7–1.5，1080p 要多花五到七成。 ║
# ║ ★超過 1080p 也用 H.264★ libx265 要做到相近的畫質，實測要 1.5–2.3 倍時間  ║
# ║   （1440p 是 1.5 倍）；沒有顯示卡的電腦本來就慢。代價是 4K 60fps 在部分  ║
# ║   電視播不了（見 HEVC_ABOVE_HEIGHT），會寫進 notes 告訴使用者。          ║
# ╚══════════════════════════════════════════════════════════════════════════╝
CPU_ENCODER = "libx264"
CPU_QUALITY_ARGS = ("-preset", "veryfast", "-crf", "19")
_NVENC_PROBE_TIMEOUT_S = 20
# ★只記「可以用」★ 失敗可能是暫時的（同時編碼的數量滿了），記住的話要重開程式才會恢復；
#   而試一次不到一秒，每次壓制重試的代價可以忽略。
_nvenc_ok: set[str] = set()


def nvenc_works(codec: str) -> bool:
    """實際編幾格，確認這個 NVENC 編碼器在這台電腦上能用（見上面的方框）。"""
    if codec in _nvenc_ok:
        return True
    try:
        ok = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=640x360:r=25",
             "-frames:v", "5", "-c:v", codec, "-pix_fmt", "yuv420p", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, capture_output=True,
            timeout=_NVENC_PROBE_TIMEOUT_S).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
    if ok:
        _nvenc_ok.add(codec)
    return ok


def video_encoder(th: int, encoder: str = "auto") -> str:
    """依輸出高度挑編碼器；NVENC 不能用就退回 CPU（見上面兩個方框）。呼叫端指定了就照用。"""
    if encoder not in ("auto", ""):
        return encoder
    codec = "hevc_nvenc" if th > HEVC_ABOVE_HEIGHT else "h264_nvenc"
    return codec if nvenc_works(codec) else CPU_ENCODER


def quality_args(vcodec: str, nvenc_preset: Any, nvenc_cq: Any) -> list[str]:
    """這個編碼器的速度／畫質參數。★兩種編碼器的參數不通用★ libx264 收到 `-preset p4` 會直接報錯。"""
    if vcodec.endswith("_nvenc"):
        return nvenc_quality_args(nvenc_preset, nvenc_cq)
    return list(CPU_QUALITY_ARGS)

# ── 兩條音軌的先後順序（§4.9.2）──────────────────────────────────────────
# ffmpeg 的輸出串流順序＝`-map` 出現的順序，所以「換順序」就是換 -map 的
# 先後；編碼參數、標題、default 旗標再依輸出位置（a:0／a:1）逐條補上。
#   inst  純伴奏    來自輸入 1（instrumental.flac）
#   orig  原始音軌  來自輸入 0（來源檔）
TRACK_ORDERS: dict[str, tuple[str, str]] = {
    "instrumental_first": ("inst", "orig"),
    "original_first": ("orig", "inst"),
}
TRACK_INPUT = {"inst": "1:a:0", "orig": "0:a:0"}
TRACK_TITLE = {"inst": "純伴奏", "orig": "原始音軌"}

# ── 預覽底片（§4.3.4）────────────────────────────────────────────────────
# 供 Web UI 的 <video> 播放，JASSUB 在其上疊字幕。
#
# ★三個關鍵規格，每個都有理由，不可自行更動★
#   854x480  夠看清版面與字幕相對位置，檔案小、seek 快
#   不含音訊  ← 這是「雙音軌即時切換不中斷畫面」的前提（§7.2）：音訊由
#             獨立的 <audio> 元素提供，切軌時只換 <audio> 的 src，
#             <video> 完全不動，所以畫面不會黑一下也不用 seek 回去
#   -g 30    縮短關鍵幀間隔，時間軸拖曳 seek 才跟得上
#
# ★用 libx264 而非 NVENC★ 預覽是附帶產物，不該去搶 NVENC ——
#   那顆編碼器可能正被其他 job 的主輸出使用。
PREVIEW_SIZE = (854, 480)
PREVIEW_CRF = 30
PREVIEW_PRESET = "veryfast"
PREVIEW_GOP = 30

# 換上新預覽時，舊檔若正被瀏覽器讀著（Windows 不讓取代開著的檔），重試多久
PREVIEW_SWAP_TRIES = 20
PREVIEW_SWAP_WAIT_S = 0.5


def preview_staging(preview_path: Path) -> Path:
    """預覽底片的暫存寫入位置：`preview.next.mp4`（副檔名留著，ffmpeg 靠它挑容器）。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 不可以直接覆寫 preview.mp4 ★★（2026-09-30 使用者回報「在時間軸  ║
    ║    頁邊播邊按產生成品，完成時預覽畫面當掉，要重新整理」）           ║
    ║                                                                      ║
    ║ 時間軸頁在壓制期間照樣可以播預覽 —— 而那支預覽正是這裡要重寫的檔。  ║
    ║ ffmpeg `-y` 一開檔就把它截成 0，最後 `+faststart` 還要整檔重排；     ║
    ║ 瀏覽器還在對同一個檔發 Range 請求，讀到的是半截或錯位的位元組。     ║
    ║ 改成寫到旁邊的暫存檔，壓完才用 `os.replace` 一次換上。              ║
    ║ ★與 S4 的 instrumental.flac 同一個教訓★（見製作頁 index.js 那段）   ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    return preview_path.with_name(preview_path.stem + ".next" + preview_path.suffix)


def swap_in_preview(staged: Path, preview_path: Path) -> bool:
    """把壓好的暫存預覽換上。回傳是否真的換上了。

    ★Windows 不讓取代「正被開著」的檔★ 瀏覽器正在讀舊預覽時 `os.replace`
      會拋 PermissionError。讀取是一段一段的請求，通常一兩秒內就放開，
      所以重試一陣子；還是換不上就留著舊的、刪掉暫存檔 —— **成品不受影響**，
      只是預覽還是上一版（呼叫端會據實寫進 notes）。
    """
    import os  # noqa: PLC0415
    import time  # noqa: PLC0415

    for _ in range(PREVIEW_SWAP_TRIES):
        try:
            os.replace(staged, preview_path)
            return True
        except PermissionError:
            time.sleep(PREVIEW_SWAP_WAIT_S)
    staged.unlink(missing_ok=True)
    return False


def escape_filter_path(path: Path) -> str:
    r"""把路徑轉成能安全放進 ffmpeg filtergraph 的字串。

    ★Windows 的磁碟機冒號會被當成 filter 選項分隔符★
      `ass=D:/x/sub.ass` 會被 ffmpeg 解析成「選項 ass=D」＋「選項 /x/sub.ass」，
      後者被套到下一個位置參數（`original_size`）上，報出完全看不懂的
      `Unable to parse option value "/x/sub.ass" as image size`。

    ★必須「單引號 ＋ 跳脫冒號」兩者並用，缺一不可★（2026-09-04 實測）

        ✗ D:/path/sub.ass       原樣
        ✗ D\:/path/sub.ass      只跳脫冒號
        ✗ 'D:/path/sub.ass'     只加單引號
        ✓ 'D\:/path/sub.ass'    兩者並用

      單引號讓 filtergraph 層把整段視為一個 token，跳脫則讓 filter
      選項解析器不把冒號當分隔符 —— 兩層解析各需要一個，所以缺一不可。
    """
    s = path.as_posix().replace("\\", "/")
    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ 路徑裡有單引號就無解，只能繞開 ★★（2026-09-07 實測）           ║
    # ║                                                                  ║
    # ║ ffmpeg 的 `ass` 濾鏡**沒有任何寫法**能讓檔名帶著單引號通過。      ║
    # ║ 實測六種跳脫組合，ffmpeg 收到的檔名一律是把撇號吃掉的結果：       ║
    # ║                                                                  ║
    # ║   原始         …/Can't_Fly/sub.ass                                ║
    # ║   '…\'…'        …/Cant_Fly/sub.ass   ← 撇號消失            ║
    # ║   '…'\''…'      …/Cant_Fly/sub.ass   ← shell 慣用法也不行     ║
    # ║   無引號       …/Cant_Fly/sub.ass                                ║
    # ║   '…\\'…'       …/Can\t_Fly/sub.ass  ← 變成反斜線          ║
    # ║                                                                  ║
    # ║ 所以這個函式只負責「冒號」那一關；單引號由 `safe_filter_path()`   ║
    # ║ 在上游改用暫存副本繞過。歌名帶撇號（Superman Can't Fly）並不罕見。║
    # ╚══════════════════════════════════════════════════════════════════╝
    s = s.replace(":", r"\:")
    return f"'{s}'"
@contextlib.contextmanager
def safe_filter_path(path: Path):
    """產生一條「filtergraph 一定吃得下」的路徑。必要時複製到暫存檔。

    ★單引號是 ffmpeg 濾鏡檔名的死穴★（見 `escape_filter_path` 的實測）
      沒有任何跳脫寫法救得了，唯一的辦法是不要讓它出現在路徑裡。
      歌名帶撇號並不罕見（Superman Can't Fly、Don't Stop Me Now…），
      而 `song_id` 直接用歌名當資料夾名，所以整條路徑都會帶著它。

    只有在路徑真的含單引號時才複製 —— 一般情況零成本，原樣讓過。
    複製出來的暫存檔在離開 with 區塊時刪除。
    """
    if "'" not in str(path):
        yield path
        return

    import shutil  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    tmp_dir = Path(tempfile.mkdtemp(prefix="ktv_fg_"))
    try:
        if path.is_dir():
            dst = tmp_dir / "d"
            shutil.copytree(path, dst)
        else:
            dst = tmp_dir / f"sub{path.suffix}"
            shutil.copy2(path, dst)
        yield dst
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


BLUR_SIGMA_1080P = 28.0          # §4.3.1 基準值，隨解析度等比縮放
HARDSUB_BLUR_SIGMA_1080P = 24.0  # 遮蓋原片硬字幕用，同樣隨解析度等比縮放
HARDSUB_BAND_RATIO = 0.30        # band 模式模糊畫面底部的比例
HARDSUB_FEATHER_RATIO = 0.40     # 模糊帶上緣的羽化高度（佔帶高的比例）
AR_TOLERANCE = 0.01              # 寬高比誤差在此範圍內視為 16:9

# ── 自訂模糊區域（region 模式，§4.3.5）────────────────────────────────────
# ★矩形座標一律以 1920×1080 為基準★ 與 hardsub_blur_sigma、字幕的 cdX／icX
#   同一套慣例：像素量的視覺效果會隨解析度改變，所以存的是基準值，套用時才
#   依實際輸出等比縮放 —— 使用者換 720p／4K 輸出時不必重設每一個框。
REGION_BASE_W, REGION_BASE_H = 1920, 1080
# 距畫面邊緣幾像素以內算「貼邊」。使用者在預覽上拖框很難拖到剛好 0，
# 差個一兩像素就多羽化一整邊，反而看起來像沒對齊。
EDGE_SNAP_PX = 4
HARDSUB_MAX_REGIONS = 8          # 單首上限；每個框多一組 crop/blur/overlay


def probe_video(path: Path) -> dict[str, Any] | None:
    """取得第一條**真正的**視訊串流。純音訊檔回 None。

    ★內嵌封面也是 video 串流，必須排除★（與 s1_ingest.has_video_stream 同一個坑）
      帶專輯封面的 mp3 在 ffprobe 眼中有一條 `mjpeg 600x600 (attached pic)`。
      取 `v:0` 就會拿到它，然後整條算出 600x600 的畫布濾鏡、把封面當視訊軌，
      成品只有一幀。判準是 disposition 的 attached_pic：真影片 0、封面 1。
    """
    from app.core.ffmpeg import first_video_stream  # noqa: PLC0415

    return first_video_stream(path, "index,codec_name,width,height,r_frame_rate", check=True)


def probe_duration_s(path: Path) -> float:
    """容器時長（秒）。取不到回 0。（查詢本身在 ffmpeg.format_duration_s，全專案一份）"""
    from app.core.ffmpeg import format_duration_s  # noqa: PLC0415

    return format_duration_s(path) or 0.0


# ── MP4 的 AAC 碼率（§4.9.2）─────────────────────────────────────────────
# 伴奏（無損的 instrumental.flac 轉過來）一律用上限 320k —— MP4 容器下的實務上限。
# 原始音軌取 min(320k, 來源碼率)，下限 96k。★碼率不該超過來源★ —— 有損轉有損
# 不會變好，只會把檔案灌大。量不到來源時才退回上限 320k（寧可大，不可糊）。
MP4_AAC_MAX_KBPS = 320
MP4_ORIG_MIN_KBPS = 96


def probe_audio_bitrate(path: Path) -> dict[str, Any]:
    """來源第一條音軌（`0:a:0`，與 S8 對映的是同一條）的平均碼率。

    回傳 {"bps": int | None, "how": "stream" | "packets" | "", "codec": str}

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ MKV／WebM 沒有「單軌碼率」這個欄位 ★★（2026-09-25 實測）          ║
    ║                                                                      ║
    ║ 原本只讀 ffprobe 的 `stream=bit_rate`，拿不到就一律 320k。實測這個   ║
    ║ 欄位在 MKV、WebM、MKA、Ogg Opus、FLAC **全部是 N/A** —— 而 yt-dlp   ║
    ║ 合併線上影片產出的正是 .mkv／.webm，於是**最常見的來源每一首都退回   ║
    ║ 320k**。〈知否知否〉的原始音軌是 Opus 實測平均 103.4k，MP4 成品卻   ║
    ║ 轉成 320k，灌大三倍、音質一分不會多。                                ║
    ╚══════════════════════════════════════════════════════════════════════╝

    取得順序：
      ① `stream`   容器自己標的碼率。MP4／M4A 由 mov 解多工器依實際樣本大小
                   算出、MP3 取自 Xing 標頭、WAV 是 PCM 定值 —— 實測都與逐封包
                   量測相符（MP4 128151 vs 128083）。有就直接用，不必讀整個檔。
      ② `packets`  逐封包加總大小 ÷ 這條音軌的時間跨度。任何 ffprobe 讀得了的
                   容器都適用，而且量的是**實際資料**，不會過期。
                   代價是讀過整個檔：實測 61 MB、4 分 36 秒的 MKV 只要 0.12 秒，
                   而且接下來的壓制本來就要把整個檔讀一遍（還順便暖了快取）。
      兩者都取不到 → bps 為 None，由呼叫端退回上限。

    ★不採用 mkvmerge 的 `BPS`／`BPS-eng` 統計標籤★
      看起來是免費的捷徑，但**ffmpeg 重新編碼時會把它原封不動抄過去**：
      實測 FLAC 轉 AAC 128k 之後，成品的 `BPS` 仍寫著 900000（過期 7 倍），
      只有 DURATION 被 ffmpeg 更新 —— ffprobe 的輸出裡沒有任何辦法分辨
      新舊。何況 ffmpeg 合併的檔案（yt-dlp 的產物）根本不寫這個標籤。
      封包量測一樣便宜又不會錯，沒有理由去賭一個可能過期的數字。
    """
    head = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name,bit_rate", "-of", "json", path.as_posix()],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout
    try:
        streams = json.loads(head or "{}").get("streams") or []
    except json.JSONDecodeError:
        streams = []
    if not streams:
        return {"bps": None, "how": "", "codec": ""}
    codec = str(streams[0].get("codec_name") or "")

    # ① 容器標的值。★"0" 也要當成沒有★ isdigit() 會放行它，而 0 夾到下限
    #   就是 96k —— 讀不到碼率反而把音質砍到最低，方向完全錯了。
    declared = str(streams[0].get("bit_rate") or "")
    if declared.isdigit() and int(declared) > 0:
        return {"bps": int(declared), "how": "stream", "codec": codec}

    # ② 逐封包量測
    bps = _measure_packets_bps(path)
    if bps is not None:
        return {"bps": bps, "how": "packets", "codec": codec}
    return {"bps": None, "how": "", "codec": codec}


def _measure_packets_bps(path: Path) -> int | None:
    """第一條音軌所有封包的大小總和 ÷ 時間跨度（bps）。量不出來回 None。

    ★時間跨度要算到最後一個封包「結束」，不是它開始★
      只取「最後 pts − 最初 pts」會少掉最後一個封包本身的長度。每個封包
      以 pts＋duration 算出結束時間；duration 讀不到（實測 MKA 的最後一個
      封包就是 N/A）時，用平均封包間隔補。
    ★用 min／max 不用頭尾★ Opus 的 pre-skip、AAC 的 priming 會讓開頭的
      pts 是負的，封包也不保證嚴格依序。
    """
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "packet=pts_time,duration_time,size",
         # ★帶欄位名稱輸出（compact 預設 nk=0）★ 不依賴 ffprobe 內部的欄位順序
         "-of", "compact=p=0", path.as_posix()],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout

    total = 0
    spans: list[tuple[float, float | None]] = []      # (pts, duration or None)
    for line in out.splitlines():
        kv = dict(f.split("=", 1) for f in line.split("|") if "=" in f)
        size = kv.get("size", "")
        if size.isdigit():
            total += int(size)
        try:
            pts = float(kv.get("pts_time", ""))
        except ValueError:
            continue                                    # 沒有 pts 的封包只算大小
        try:
            dur: float | None = float(kv.get("duration_time", ""))
        except ValueError:
            dur = None
        spans.append((pts, dur))
    if total <= 0:
        return None

    if len(spans) >= 2:
        starts = [p for p, _ in spans]
        step = (max(starts) - min(starts)) / (len(spans) - 1)    # 平均封包間隔
        end = max(p + (d if d is not None and d > 0 else step) for p, d in spans)
        span = end - min(starts)
    else:
        # 封包沒有 pts（罕見的裸串流）→ 退回容器時長
        span = probe_duration_s(path)
    if span <= 0:
        return None
    return int(total * 8 / span)


def mp4_original_audio(info: dict[str, Any]) -> tuple[int, str]:
    """依 `probe_audio_bitrate()` 的結果決定 MP4 原始音軌的 AAC 碼率（kbps），
    並產生一句說明寫進 notes。

    ★說明要講實話★ 原本不論碼率從哪來，notes 一律寫「（不超過來源碼率）」
      —— 連讀不到來源、直接退回 320k 的時候也這樣寫，而那正是這個缺陷的
      樣子。現在分四種情況各自講清楚：數字從哪來、有沒有被上下限夾過。
    """
    bps, how = info.get("bps"), info.get("how", "")
    codec = info.get("codec") or "音訊"
    if not bps or bps <= 0:
        return MP4_AAC_MAX_KBPS, (
            f"⚠ MP4 原始音軌 AAC {MP4_AAC_MAX_KBPS}k —— 讀不到來源碼率，"
            f"退回上限（檔案可能比需要的大）")
    # ★無條件捨去★ 規則是「不可超過來源」，129.9k 取 129k 而不是 130k
    kbps = min(MP4_AAC_MAX_KBPS, max(bps // 1000, MP4_ORIG_MIN_KBPS))
    src = f"來源 {codec} {bps / 1000:.1f}k"
    if how == "packets":
        src += "，容器沒標碼率、由封包大小實測"
    if bps // 1000 > MP4_AAC_MAX_KBPS:
        why = f"高於上限，取 {MP4_AAC_MAX_KBPS}k"
    elif bps // 1000 < MP4_ORIG_MIN_KBPS:
        why = f"低於下限，取 {MP4_ORIG_MIN_KBPS}k"
    else:
        why = "不超過來源碼率"
    return kbps, f"MP4 原始音軌 AAC {kbps}k（{src}；{why}）"


def has_subtitle(path: Path) -> bool:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "s",
         "-show_entries", "stream=index", "-of", "csv=p=0", path.as_posix()],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.strip()
    return bool(out)


def build_canvas_filter(w: int, h: int, tw: int, th: int,
                        src: str = "[0:v]") -> str | None:
    """16:9 畫布規格（§4.3.1）。已經是目標規格時回 None，代表不需要濾鏡。

    非 16:9 來源：原始畫面 100% 完整保留（不裁切、不變形），
    空白處以同一畫面的高斯模糊放大版填滿。

    `src` 是輸入標籤。預設 `[0:v]`（來源視訊），自訂背景影片走 `[2:v]`。
    ★只能傳「輸入串流」標籤，不能傳中間標籤★ 這段 filtergraph 把 src
    用了兩次，ffmpeg 只會替輸入串流自動插 split；中間標籤用兩次會直接
    報 "Filter has an unconnected output"。
    """
    if (w, h) == (tw, th) and abs(w / h - tw / th) < AR_TOLERANCE:
        return None  # 完全相符 → 不需要任何處理

    # sigma 必須隨解析度等比縮放（§4.3.1）—— 它的單位是像素，
    # 同一個值在 4K 上的視覺模糊程度只有 1080p 的一半。
    sigma = BLUR_SIGMA_1080P * (th / 1080)
    return (
        f"{src}scale={tw}:{th}:force_original_aspect_ratio=increase,"
        f"crop={tw}:{th},gblur=sigma={sigma:.1f},"
        f"eq=brightness=-0.12:saturation=0.7[bg];"
        f"{src}scale={tw}:{th}:force_original_aspect_ratio=decrease[fg];"
        # setsar=1：16:9 畫布依定義就是方形像素。來源若帶著非 1:1 的 SAR
        # （變形寬螢幕的 DVD rip 等），不歸零會讓成品在播放器裡被拉伸。
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[vout]"
    )


def even_px(v: float) -> int:
    """取偶數像素。

    ★yuv420p 的色度平面是 2×2 取樣★ crop 與 overlay 落在奇數座標時色度
    對不齊，實測會在區塊邊緣拉出一條偏色的細邊。寬高與位置一律取偶數。
    """
    return int(round(v / 2)) * 2


def scale_region(region: dict[str, Any], tw: int, th: int
                 ) -> tuple[int, int, int, int] | None:
    """1920×1080 基準的矩形 → 實際輸出解析度的 (x, y, w, h)。

    超出畫面的部分直接夾掉（使用者在預覽上拖框很容易拖出邊界）；
    夾完寬或高不到 2px 的框視為無效，回 None 讓呼叫端略過。
    """
    sx, sy = tw / REGION_BASE_W, th / REGION_BASE_H
    x0 = even_px(max(0.0, float(region.get("x", 0)) * sx))
    y0 = even_px(max(0.0, float(region.get("y", 0)) * sy))
    x1 = even_px(min(float(tw), (float(region.get("x", 0)) + float(region.get("w", 0))) * sx))
    y1 = even_px(min(float(th), (float(region.get("y", 0)) + float(region.get("h", 0))) * sy))
    w, h = x1 - x0, y1 - y0
    if w < 2 or h < 2:
        return None
    return x0, y0, w, h


def feather_edges(x: int, y: int, w: int, h: int, tw: int, th: int) -> tuple[str, ...]:
    """這個矩形要羽化哪幾邊 —— ★只羽化「不貼畫面邊緣」的邊★

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼是這條規則 ★★（2026-09-19）                                  ║
    ║                                                                      ║
    ║ 羽化的用途只有一個：不要在畫面**中間**留下一條硬邊。硬邊落在畫面     ║
    ║ 邊緣時根本看不見（那裡本來就是畫面的盡頭），羽化它只會白白糊掉一條   ║
    ║ 本來清楚的邊。                                                       ║
    ║                                                                      ║
    ║ 這條規則讓 band 成為 region 的特例：底部帶貼著左、右、下三邊，       ║
    ║ 依規則只羽化上緣 —— 與 2026-09-04 以來的行為**完全相同**，不必為     ║
    ║ 每種擺法各寫一套。左側直帶貼左、上、下，就只羽化右緣；浮在畫面中間   ║
    ║ 的框則四邊都羽化。                                                   ║
    ╚══════════════════════════════════════════════════════════════════════╝
    """
    edges: list[str] = []
    if y > EDGE_SNAP_PX:
        edges.append("top")
    if (th - (y + h)) > EDGE_SNAP_PX:
        edges.append("bottom")
    if x > EDGE_SNAP_PX:
        edges.append("left")
    if (tw - (x + w)) > EDGE_SNAP_PX:
        edges.append("right")
    return tuple(edges)


def mask_expr(w: int, h: int, feather_ratio: float, edges: Sequence[str]) -> str:
    """遮罩的 geq 亮度運算式：不透明處 255，要羽化的邊由 0 線性漸增。

    ★四邊取 min 而不是相乘★ 相乘會讓兩邊交會的角落衰減兩次、糊出一個
    明顯的圓角；取 min 則讓每一邊各自維持線性漸層，角落是乾淨的直角。

    羽化寬度分開算：上下緣用框高、左右緣用框寬。長條形的框若共用同一個
    值，短邊那側會被整條吃掉（左側直帶的寬只有 300px，用 1080 的 40%
    去羽化等於整塊全糊）。
    """
    fv = max(int(h * feather_ratio), 1)   # 上下緣：以框高為準
    fh = max(int(w * feather_ratio), 1)   # 左右緣：以框寬為準
    terms: list[str] = []
    if "top" in edges:
        terms.append(f"min(1,Y/{fv})")
    if "bottom" in edges:
        terms.append(f"min(1,(H-1-Y)/{fv})")
    if "left" in edges:
        terms.append(f"min(1,X/{fh})")
    if "right" in edges:
        terms.append(f"min(1,(W-1-X)/{fh})")
    if not terms:
        return "255"                       # 四邊都貼邊（＝整格），不需要漸層
    expr = terms[0]
    for t in terms[1:]:                    # geq 的 min 只吃兩個參數，往內嵌
        expr = f"min({expr},{t})"
    return f"255*{expr}"


def make_region_mask(path: Path, w: int, h: int,
                     feather_ratio: float = HARDSUB_FEATHER_RATIO,
                     edges: Sequence[str] = ("top",)) -> Path:
    """產生模糊區域用的漸層遮罩（每個框各一張，只做一次）。

    ★不可改成在 filtergraph 裡用 geq 逐幀產生★
      geq 是逐像素解譯運算式，實測單張 1920x360 就要 90 毫秒 ——
      一首 5 分鐘的歌有 7500 幀，等於多花十分鐘算一張每幀都一模一樣的圖。
      先算好存成 PNG，之後每幀只做便宜的 alphamerge。

    ★★ 遮罩「不可以」用任何形式的無限循環 ★★（實測踩了兩次）
      濾鏡圖裡只要有一條永不 EOF 的分支，ffmpeg 就不會結束 ——
      實測影片資料早就寫完（檔案已達最終大小），行程仍繼續掛著 20 分鐘
      以上。`-loop 1`（輸入層）與 `loop=loop=-1`（濾鏡層）都會這樣，
      換一層一樣掛。

      正解是**完全不循環**：輸入只給一張圖，靠 `alphamerge` 的 framesync
      預設行為 `repeatlast=1` —— 次要輸入結束後自動沿用最後一幀。
      單張圖的輸入會自然 EOF，濾鏡圖沒有無限分支，就能正常收尾。
    """
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi",
         "-i", f"color=black:s={w}x{h}",
         "-vf", f"geq=lum='{mask_expr(w, h, feather_ratio, edges)}'"
                f":cb=128:cr=128,format=gray",
         "-frames:v", "1", "-y", path.as_posix()],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return path


def make_feather_mask(path: Path, width: int, band_h: int,
                      feather_ratio: float = HARDSUB_FEATHER_RATIO) -> Path:
    """底部模糊帶的遮罩（只羽化上緣）—— make_region_mask 的薄封裝。

    保留這個名字是因為它就是 band 模式的語意（「底部帶的羽化遮罩」），
    而且 §4.3.5 與規格書都以這個名字描述。實作只有一份，見上面那支。
    """
    return make_region_mask(path, width, band_h, feather_ratio, edges=("top",))


def resolve_regions(mode: str, tw: int, th: int,
                    band_ratio: float = HARDSUB_BAND_RATIO,
                    regions: Sequence[dict[str, Any]] | None = None
                    ) -> list[tuple[int, int, int, int]]:
    """把 band／region 兩種模式收斂成同一份「要模糊的矩形清單」。

    ★band 是 region 的特例，不是另一條路★ 底部帶就是「貼著左右下三邊的
    矩形」，走同一組遮罩與濾鏡程式碼。這樣 band 的行為由 region 的測試
    一併保障，日後改羽化或改遮罩也不會只改到其中一邊（本專案已經因為
    「同一個值散在多處」踩過五次）。
    """
    if mode == "band":
        band_h, band_y = band_geometry(th, band_ratio)
        return [(0, band_y, tw, band_h)]
    if mode != "region":
        return []
    out: list[tuple[int, int, int, int]] = []
    for r in list(regions or [])[:HARDSUB_MAX_REGIONS]:
        rect = scale_region(r, tw, th)
        if rect is not None:
            out.append(rect)
    return out


def region_windows(mode: str, tw: int, th: int,
                   regions: Sequence[dict[str, Any]] | None = None
                   ) -> list[tuple[float | None, float | None]]:
    """每個要模糊的矩形「什麼時候生效」，順序與 resolve_regions 一一對應。

    ★必須套用與 resolve_regions 完全相同的篩選★（上限、無效的框略過），
    否則時段會對到別的框上 —— 這正是兩份清單各自篩選時最容易犯的錯。
    band 只有一個框、一律整首；None ＝ 從頭／到尾。
    """
    if mode != "region":
        return [(None, None)] * len(resolve_regions(mode, tw, th, HARDSUB_BAND_RATIO, regions))
    out: list[tuple[float | None, float | None]] = []
    for r in list(regions or [])[:HARDSUB_MAX_REGIONS]:
        if scale_region(r, tw, th) is not None:
            s, e = r.get("start"), r.get("end")
            out.append((None if s is None else float(s), None if e is None else float(e)))
    return out


def enable_expr(start: float | None, end: float | None) -> str:
    """ffmpeg 時間軸運算式（overlay 的 enable 選項）。整首回空字串。"""
    if start is None and end is None:
        return ""
    if start is not None and end is not None:
        expr = f"between(t,{start:.3f},{end:.3f})"
    elif start is not None:
        expr = f"gte(t,{start:.3f})"
    else:
        expr = f"lte(t,{end:.3f})"
    # ★運算式裡的逗號要跳脫★ 濾鏡圖用逗號分隔濾鏡，不包起來會被切成好幾段
    return f":enable='{expr}'"


def build_hardsub_filter(mode: str, tw: int, th: int,
                         src: str = "[vout]", dst: str = "[vhs]",
                         mask_base: int = 2,
                         sigma_1080p: float = HARDSUB_BLUR_SIGMA_1080P,
                         band_ratio: float = HARDSUB_BAND_RATIO,
                         regions: Sequence[dict[str, Any]] | None = None
                         ) -> str | None:
    """遮蓋原片燒死的字幕。keep 回 None，代表不需要濾鏡。

    ╔══════════════════════════════════════════════════════════════════════╗
    ║ ★★ 為什麼需要這個選項 ★★（2026-09-04）                                ║
    ║                                                                      ║
    ║ 很多 MV 把歌詞燒死在畫面上。這種來源做成 KTV 會同時出現兩層字：       ║
    ║ 原片那層永遠不變色，我們這層正常掃字 —— 觀眾盯著不變色的那層，       ║
    ║ 會以為卡拉OK 壞了。實測就是這樣被誤判成掃字沒跟上。                   ║
    ║                                                                      ║
    ║ 注意這跟 §4.3.2 的 `--background` 是兩件事：background 決定「純音訊  ║
    ║ 來源要顯示什麼畫面」，這裡處理的是「有畫面的來源，它自己帶的字」。   ║
    ╚══════════════════════════════════════════════════════════════════════╝

    band    只模糊底部字幕帶 —— 硬字幕多半在這裡，主體畫面（人、場景）
            維持清晰，是畫面保留與遮蓋效果之間最好的折衷。
            ★上緣必須羽化★ 直接硬切會在畫面中央拉出一條水平接縫，
            看起來像壞掉而不是設計。遮罩由 make_feather_mask 事先產生。
    region  模糊指定的矩形（可多個）。★底部帶遮不到的片就靠這個★
            實測〈可惜沒如果〉官方 MV 把歌詞**直排在畫面左側**，
            底部橫帶怎麼調都碰不到它；而整格模糊又會把有劇情的畫面
            全糊掉。羽化哪幾邊由 feather_edges 自動決定。
    full    整格模糊，等同傳統 KTV 背景。原片再怎麼放字都蓋得掉。

    我們自己的字幕在這道濾鏡「之後」才燒上去，所以不會被一起模糊掉。

    ★遮罩輸入的索引由 mask_base 起算，一個框一張★ 呼叫端要保證
    `-i` 的順序與這裡算出來的矩形順序一致（見 run 的組裝）。
    """
    if mode == "keep":
        return None
    sigma = sigma_1080p * (th / 1080)
    if mode == "full":
        return f"{src}gblur=sigma={sigma:.1f},eq=brightness=-0.10:saturation=0.75{dst}"

    rects = resolve_regions(mode, tw, th, band_ratio, regions)
    windows = region_windows(mode, tw, th, regions)
    if not rects:
        # region 模式但一個有效的框都沒有 —— 等同 keep。
        # ★不可以退回整格模糊★ 那是「什麼都沒設定」變成「整個畫面被糊掉」，
        #   使用者完全沒有要求過的破壞性結果。
        return None

    parts: list[str] = []
    cur = src
    for i, (x, y, w, h) in enumerate(rects):
        out = dst if i == len(rects) - 1 else f"[hs_o{i}]"
        parts.append(
            f"{cur}split[hs_a{i}][hs_b{i}];"
            f"[hs_b{i}]crop={w}:{h}:{x}:{y},gblur=sigma={sigma:.1f}[hs_blur{i}];"
            f"[{mask_base + i}:v]format=gray[hs_mask{i}];"
            f"[hs_blur{i}][hs_mask{i}]alphamerge[hs_rgn{i}];"
            # ★只在指定時段疊上★（2026-10-09）其他時間 overlay 直接放行原畫面
            f"[hs_a{i}][hs_rgn{i}]overlay={x}:{y}{enable_expr(*windows[i])}{out}"
        )
        # 下一個框疊在「已經處理過前一個框」的畫面上，框重疊時才不會
        # 互相蓋掉對方的結果。
        cur = out
    return ";".join(parts)


def band_geometry(th: int, band_ratio: float = HARDSUB_BAND_RATIO) -> tuple[int, int]:
    """模糊帶的高度與起點。高度取偶數，避免 yuv420p 的色度平面對不齊。"""
    band_h = int(round(th * band_ratio / 2)) * 2
    return band_h, th - band_h


def run(
    work_dir: Path,
    output_dir: Path,
    output_name: str,
    *,
    mode: str = "fast",
    container: str = "mkv",
    resolution: str = "1080p",
    subtitle: Path | None = None,
    fonts_dir: Path | None = None,
    hardsub: str = "keep",
    hardsub_opts: dict[str, Any] | None = None,
    visual_opts: dict[str, Any] | None = None,
    preview_path: Path | None = None,
    allow_video_copy: bool = True,
    encoder: str = "auto",
    nvenc_preset: str = "p4",
    nvenc_cq: int = 21,
    preview_only: bool = False,
    extras: list[str] | None = None,
    track_order: str = "instrumental_first",
    cancel: Any | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """封裝雙音軌成品。

    `track_order` 見 `TRACK_ORDERS`。不認得的值直接報錯 —— 靜靜退回內建順序
    的話，使用者會拿到一支「順序跟設定相反」的成品卻沒有任何提示。
    """
    if track_order not in TRACK_ORDERS:
        raise ValueError(f"不認得的音軌順序：{track_order!r}（可用：{', '.join(TRACK_ORDERS)}）")
    work_dir, output_dir = Path(work_dir), Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    source = next((p for p in work_dir.glob("source.*") if p.suffix != ".wav"), None)
    if source is None:
        raise FileNotFoundError(f"找不到來源檔：{work_dir}/source.*")
    inst = work_dir / "instrumental.flac"
    if not inst.exists():
        raise FileNotFoundError(f"找不到伴奏檔：{inst}（S3/S4 是否已完成？）")

    vinfo = probe_video(source)
    audio_only = vinfo is None
    tw, th = target_size(resolution, vinfo, mode)
    out_path = output_dir / f"{output_name}.{container}"

    # ╔══════════════════════════════════════════════════════════════════════╗
    # ║ ★★ 只產預覽底片（`stop_at_preview`，2026-09-19）★★                    ║
    # ║                                                                      ║
    # ║ 燒字幕是逐幀重新編碼，實測 12 分 04 秒的片要 96 秒 —— 而第一次製作   ║
    # ║ 完成的當下使用者根本還沒開始調字幕，那一次壓制幾乎一定會被下一次     ║
    # ║ 「套用並重壓」取代。這條路只產 854×480 的預覽底片（實測 28.6 秒）。  ║
    # ║                                                                      ║
    # ║ ★兩種情況沒有優化空間，直接降級成完整壓制★                          ║
    # ║   · 模式一：不燒字幕，S8 只是封裝（實測 0.7 秒）                     ║
    # ║   · 沒有要產預覽底片：那停在預覽就等於什麼都沒做                     ║
    # ║                                                                      ║
    # ║ ★純音訊來源原本也在這張表上，2026-10-05 拿掉★ 當時的理由是「畫面是   ║
    # ║   自己合成的靜態圖，本來就不貴」—— 10-04 改成 13 款動態背景之後就不   ║
    # ║   成立了：實測 4 分 15 秒的歌完整壓制 78.8 秒，只產背景底片 6–25 秒。 ║
    # ║   使用者選了「先做到可預覽」，mp3 卻直接出了成品（使用者回報）。     ║
    # ╚══════════════════════════════════════════════════════════════════════╝
    if preview_only and (mode != "full" or preview_path is None):
        preview_only = False
    if preview_only and audio_only:
        # 純音訊的預覽底片就是「只有背景」—— 與樣式設定頁點卡片時做的是同一支
        return _render_audio_preview_only(work_dir, source, preview_path, visual_opts,
                                          cancel=cancel, on_progress=on_progress)

    # ★暫存副本要活到 ffmpeg 跑完★ 見 safe_filter_path —— 路徑含單引號時
    #   會複製一份到暫存目錄，這個 stack 負責在壓制結束後清掉。
    stack = contextlib.ExitStack()
    cmd: list[str] = ["ffmpeg", "-hide_banner", "-y", "-i", source.as_posix(), "-i", inst.as_posix()]
    notes: list[str] = []
    burn_subtitle = mode == "full" and subtitle is not None
    ho = hardsub_opts or {}

    # ── 視訊 ──────────────────────────────────────────────────────────
    visual: dict[str, Any] | None = None
    canvas: str | None = None
    bplan: Any | None = None          # 內建背景樣式的合成計畫（backgrounds.Plan）
    # 只有「模式二且真的要燒字幕」時才分岔預覽底片 —— 模式一沒有字幕要疊，
    # 而它的定位是「⚡ 極速」，多一次 480p 編碼會拖累它的頭號指標。
    preview_label: str | None = None

    if audio_only:
        # 純音訊來源：畫面由 S2 決定的背景合成（§4.3.2）
        visual = s2_visual.load(work_dir)
        if visual is None or visual.get("kind") == "video_source":
            raise FileNotFoundError(
                f"純音訊來源需要 S2 產出的 visual.json，但 {work_dir} 裡沒有"
                f"（或內容標記為有影像來源）。請先讓 S2_visual 跑完。")
        vopts = s2_visual.opts_of(visual_opts)
        fps = visual.get("fps") or vopts["fps"]

        dur_s = (visual.get("duration_ms") or 0) / 1000 or probe_duration_s(source)
        if dur_s <= 0:
            raise ValueError(f"取不到來源時長，無法決定背景長度：{source}")
        # ★背景輸入必須在「輸入層」就有明確的結束點★
        #   -loop 1 與 -stream_loop -1 本身都是無限來源。濾鏡圖裡只要有
        #   一條永不 EOF 的分支，ffmpeg 就不會收尾（§4.3.5 坑二，實測掛過
        #   20 分鐘）。在 -i 之前加 -t 是把它切成有限串流，濾鏡圖裡不再有
        #   無限分支 —— 實測 30 秒片段 3 秒正常結束，不需要也不該用 -shortest
        #   （-shortest 會被較短的那條音軌截斷）。
        #   多給 0.2 秒是避免最後幾毫秒沒畫面；容器時長仍以音軌為準。
        vdur = dur_s + 0.2

        if visual["kind"] == "custom_video":
            bg = Path(visual["background_file"])
            bginfo = probe_video(bg)
            if bginfo is None:
                raise ValueError(
                    f"「背景」選的自訂影片沒有視訊軌：{bg}（CLI：--background）")
            cmd += ["-stream_loop", "-1", "-t", f"{vdur:.3f}", "-i", bg.as_posix()]
            canvas = build_canvas_filter(int(bginfo["width"]), int(bginfo["height"]),
                                         tw, th, src="[2:v]")
            notes.append(f"自訂背景影片「{bg.name}」，短於歌曲長度時自動循環")
        elif visual["kind"] == "cover":
            # ★內建背景樣式一律交給 backgrounds.plan()★（2026-10-04 起 13 款，
            #   見 app/core/bg_styles.py）—— S8 不認識任何一款的細節，只負責把
            #   它回傳的輸入接在指令後面、濾鏡圖接進下面的 filters。
            bplan = _background_plan(visual, work_dir, tw, th, fps, vdur,
                                     base_index=cmd.count("-i"), source=source, vopts=vopts)
            cmd += bplan.inputs
            notes.append(f"純音訊來源，背景由封面合成"
                         f"（來源：{visual.get('cover_source', '?')}）")
            notes += bplan.notes
        else:
            # 自訂背景圖（canvas 風格：原圖完整保留，空白處用模糊放大版填滿，
            # 見 s2_visual.build_background_still 的說明）
            image = Path(visual["background_file"])
            if not image.is_absolute():
                image = work_dir / image
            still = s2_visual.build_background_still(
                image, work_dir, tw, th, vopts, style=visual.get("style", "canvas"))
            cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{vdur:.3f}",
                    "-i", still.as_posix()]
            notes.append(f"純音訊來源，自訂背景圖「{image.name}」")
    else:
        w, h = int(vinfo["width"]), int(vinfo["height"])
        canvas = build_canvas_filter(w, h, tw, th)

    if preview_only:
        # 走獨立的短路徑，不要把 if 散進下面那整段（音訊、字幕軌、extras、
        # 視訊直通…）—— 那段本來就複雜，多一種模式穿插其中只會更難讀。
        stack.close()
        # ★底片只有 854×480，畫布不必照成品的 4K 算★ 只看比例，1080p 就夠
        ptw, pth = preview_canvas_size(tw, th)
        # 原片本來就是 16:9（4K MV）時不需要畫布，底片直接縮小 —— 交給
        #   build_canvas_filter 的話它只認「尺寸完全相同」，會白跑一次 gblur
        pcanvas = (canvas if (ptw, pth) == (tw, th)
                   else None if abs(w / h - ptw / pth) < AR_TOLERANCE
                   else build_canvas_filter(w, h, ptw, pth))
        return _render_preview_only(source, preview_path, ptw, pth, pcanvas,
                                    cancel=cancel, on_progress=on_progress)

    # ★模式一且畫面完全不需要處理時，直接 copy★
    #   §4.9.1 的編碼器優先序讀起來像無論如何都要重編，但那對
    #   「⚡ 極速雙音軌」的定位是矛盾的：畫面一個像素都沒動，
    #   重編只會損失畫質又多花 20 倍時間。
    # band／region 每個要模糊的矩形各需要一張羽化遮罩，接在既有輸入後面
    #
    # ★純音訊來源一律當成 keep★ --hardsub 遮的是「原片燒死的字幕」，
    #   背景是我們自己合成的，沒有原片可遮。更實際的理由是索引 2 已經
    #   被背景輸入佔走了，再塞遮罩會讓兩者互相錯位。
    effective_hardsub = "keep" if audio_only else hardsub
    band_ratio = ho.get("hardsub_band_ratio", HARDSUB_BAND_RATIO)
    feather_ratio = ho.get("hardsub_feather_ratio", HARDSUB_FEATHER_RATIO)
    hs_regions = ho.get("hardsub_regions") or []
    # ★遮罩的起始索引用「目前有幾個 -i」算，不要寫死 2★ 純音訊來源會多一個
    #   背景輸入，寫死的話兩者互相錯位（而且錯得很安靜：ffmpeg 只會抱怨
    #   標籤找不到，或更糟 —— 拿背景圖當遮罩，畫面整塊透明）。
    rects = resolve_regions(effective_hardsub, tw, th, band_ratio, hs_regions)
    hardsub_filter = build_hardsub_filter(
        effective_hardsub, tw, th, mask_base=cmd.count("-i"),
        sigma_1080p=ho.get("hardsub_blur_sigma", HARDSUB_BLUR_SIGMA_1080P),
        band_ratio=band_ratio, regions=hs_regions)
    if hardsub_filter and rects:          # full 模式沒有矩形，不需要遮罩
        for i, (rx, ry, rw, rh) in enumerate(rects):
            mask_path = make_region_mask(
                work_dir / f"hardsub_mask{i}.png", rw, rh, feather_ratio,
                feather_edges(rx, ry, rw, rh, tw, th))
            # ★不加 -loop 1★ 見 make_region_mask 的說明：無限輸入會讓 ffmpeg 掛住不結束
            cmd += ["-i", mask_path.as_posix()]
    # ★來源編碼電視播不了就不直通★（2026-10-08 使用者要求極速模式的 2K／4K 成品
    #   也要能在電視上播）YouTube 1080p 以上只有 VP9／AV1，原封不動搬進成品的話
    #   電腦播得了、電視常常不行 —— 改成照原尺寸重壓（見 video_encoder 的方框）。
    src_codec = str((vinfo or {}).get("codec_name") or "")
    tv_unsafe = not audio_only and src_codec not in TV_SAFE_CODECS
    video_copy = (allow_video_copy and not audio_only and canvas is None
                  and not burn_subtitle and hardsub_filter is None and not tv_unsafe)
    if video_copy:
        cmd += ["-map", "0:v:0", "-c:v", "copy"]
        notes.append(f"視訊直通（來源 {src_codec} {w}x{h} 已符合輸出 {tw}x{th}，"
                     f"未重新編碼，零畫質損失）")
    else:
        filters: list[str] = []
        if canvas:
            filters.append(canvas)
            if audio_only:
                notes.append(f"自訂背景非 {tw}x{th}，套用 16:9 高斯模糊填滿")
            else:
                notes.append(f"來源 {w}x{h} 非 {tw}x{th}，套用 16:9 高斯模糊填滿")
        elif audio_only:
            # 內建背景樣式：濾鏡圖由 backgrounds.plan() 組好（產出 [vout]）；
            # 自訂背景圖已經是目標解析度的靜態圖，直接通過
            filters.append(bplan.graph if bplan is not None else "[2:v]null[vout]")
        else:
            filters.append("[0:v]null[vout]")
        label = "[vout]"

        # ★順序不可調換★ 遮蓋原片硬字幕必須在燒錄我們的字幕「之前」，
        #   否則自家字幕會被一起糊掉。
        if hardsub_filter:
            filters.append(hardsub_filter)
            label = "[vhs]"
            if hardsub == "full":
                notes.append("整格模糊以遮蓋原片硬字幕")
            elif hardsub == "region":
                # 把實際落地的矩形寫進 notes —— 使用者填的是 1920×1080 基準值，
                # 這裡列的是換算後真正模糊的位置，對不上時一眼就看得出來。
                shape = "／".join(f"{rw}×{rh}@{rx},{ry}" for rx, ry, rw, rh in rects)
                notes.append(f"模糊 {len(rects)} 個指定區域以遮蓋原片硬字幕（{shape}）")
            else:
                notes.append(f"模糊畫面底部 {band_ratio:.0%} 以遮蓋原片硬字幕")

        if burn_subtitle:
            # ★預覽底片必須從「燒字幕之前」的畫面分岔出去★（§4.3.4、§7.2）
            #   JASSUB 會在前端自己疊同一份 .ass —— 底片若already 燒了字，
            #   預覽就會出現兩層字。分岔點必須在 ass 濾鏡之前、但在畫布與
            #   原片硬字幕遮蓋之後，這樣預覽看到的版面才與成品一致。
            #
            #   放在同一個 ffmpeg 指令裡當第二個輸出，來源只解碼一次；
            #   另開一支指令會把整個畫面管線（含 gblur）重跑一遍。
            if preview_path is not None:
                pw, ph = PREVIEW_SIZE
                filters.append(f"{label}split=2[vmain][vprev]")
                filters.append(f"[vprev]scale={pw}:{ph}[vpreview]")
                label = "[vmain]"
                preview_label = "[vpreview]"
            # ★路徑必須跳脫★ 否則 D: 的冒號會被當成選項分隔符
            # ★路徑帶單引號時要先換成暫存副本★ 見 safe_filter_path。
            #   出了這個 with 區塊暫存檔就會被刪，所以 ffmpeg 必須在區塊內跑完
            #   —— 這也是整段壓制被包進 `_render_stack` 的原因。
            sub_path = stack.enter_context(safe_filter_path(subtitle))
            fdir = stack.enter_context(safe_filter_path(fonts_dir)) if fonts_dir else None
            fd = f":fontsdir={escape_filter_path(fdir)}" if fdir else ""
            filters.append(f"{label}ass={escape_filter_path(sub_path)}{fd}[vsub]")
            label = "[vsub]"
        vcodec = video_encoder(th, encoder)
        cmd += ["-filter_complex", ";".join(filters), "-map", label,
                "-c:v", vcodec, *quality_args(vcodec, nvenc_preset, nvenc_cq), "-pix_fmt", "yuv420p",
                "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
        # ★MP4 裡的 HEVC 要標成 hvc1★ ffmpeg 預設寫 hev1，Apple 裝置（iPhone、
        #   Apple TV、QuickTime）認不得、只有聲音沒畫面。MKV 不受影響。
        if vcodec.startswith("hevc") and container == "mp4":
            cmd += ["-tag:v", "hvc1"]
        if (mode == "fast" and tv_unsafe and canvas is None
                and hardsub_filter is None):
            notes.append(f"來源是 {src_codec.upper()}（電視、手機常常播不了），"
                         f"照原尺寸 {tw}x{th} 重新編碼成 {vcodec}")
        else:
            notes.append(f"視訊重新編碼（{vcodec}，{tw}x{th}）")
        if vcodec == CPU_ENCODER and encoder in ("auto", ""):
            notes.append("這台電腦沒有可用的 NVIDIA 影片編碼器，改用 CPU 編碼（比較慢）")
            if th > HEVC_ABOVE_HEIGHT:
                notes.append("成品超過 1080p 又是 H.264，部分電視可能播不了；"
                             "要在電視上播，解析度請改選 1080p")

    # ── 音訊：兩條軌，先後依 track_order（第一條＝預設播放）────────────
    order = TRACK_ORDERS[track_order]
    if container == "mkv":
        # MKV：原始音軌 -c:a copy 位元完全複製，母帶級無損直通
        codec = {"inst": ["flac"], "orig": ["copy"]}
        notes.append("原始音軌 bitstream copy（母帶級無損直通）")
    else:
        # MP4 無法直通任意編碼，且★碼率不該超過來源★ ——
        # 128k 轉 320k 不會變好，只是把檔案灌大兩倍半（有損轉有損只會更差）。
        # ★來源碼率不能只讀 stream=bit_rate★ MKV／WebM 沒有這個欄位，原本
        #   yt-dlp 抓來的每一首都因此退回 320k（2026-09-25），見 probe_audio_bitrate。
        # ★只在輸出 MP4 時才量★ MKV 是 -c:a copy，碼率與來源天生相同，不必讀檔。
        kbps, note = mp4_original_audio(probe_audio_bitrate(source))
        # ★碼率旗標要跟著輸出位置走★ `-b:a:N` 的 N 是「第幾條輸出音軌」，
        #   不是「伴奏／原始」—— 換了順序還寫死 a:0＝320k，320k 就會套到
        #   原始音軌上（正好是上面說的「灌大卻不會變好」）。
        codec = {"inst": ["aac", f"{MP4_AAC_MAX_KBPS}k"], "orig": ["aac", f"{kbps}k"]}
        notes.append(note)

    for i, kind in enumerate(order):
        cmd += ["-map", TRACK_INPUT[kind], f"-c:a:{i}", codec[kind][0]]
        if len(codec[kind]) > 1:
            cmd += [f"-b:a:{i}", codec[kind][1]]
    if container != "mkv":
        cmd += ["-movflags", "+faststart"]
    if track_order != "instrumental_first":
        notes.append(f"音軌順序：第一條＝{TRACK_TITLE[order[0]]}、第二條＝{TRACK_TITLE[order[1]]}")

    for i, kind in enumerate(order):
        # ★第一條一律 default、其餘明確清成 0★ 只給第一條 default 而不管
        #   第二條的話，ffmpeg 可能沿用來源軌的旗標 —— 兩條都是 default 時
        #   各家播放器挑的軌不一樣，等於把選擇權丟回播放器。
        cmd += [f"-metadata:s:a:{i}", f"title={TRACK_TITLE[kind]}",
                f"-disposition:a:{i}", "default" if i == 0 else "0"]
    # ★視訊軌的 default 要明講★（2026-09-14）只要對任何一條軌用過
    #   `-disposition`，沒被指名的軌就會被清掉旗標。實測模式二
    #   （重新編碼）的成品視訊軌 default=0，而模式一（copy）是 1，
    #   兩種模式行為不一致。明確指定就不必去猜 ffmpeg 的預設。
    cmd += ["-disposition:v:0", "default"]

    if container != "mkv":
        # ╔══════════════════════════════════════════════════════════════╗
        # ║ ★★ MP4 不吃 stream title ★★（2026-09-14 實測三種寫法）       ║
        # ║                                                              ║
        # ║ 同樣一組 `-metadata:s:a:N title=…`，MKV 存得好好的，MP4 卻   ║
        # ║ 一個字都不留 —— 成品只剩 `language=und`／`eng`，使用者在     ║
        # ║ 播放器裡切軌時**根本認不出哪條是伴奏**。                     ║
        # ║                                                              ║
        # ║ 實測：只給 title ✗／title ＋ `-movflags use_metadata_tags`   ║
        # ║ ✗／**handler_name ✓**。MP4 的軌道名稱存在 hdlr box，要寫     ║
        # ║ 的是 handler_name 而不是 title。                             ║
        # ║                                                              ║
        # ║ title 那組照樣留著 —— 對 MP4 無害，換成別的容器時仍有效。   ║
        # ╚══════════════════════════════════════════════════════════════╝
        for i, kind in enumerate(order):
            cmd += [f"-metadata:s:a:{i}", f"handler_name={TRACK_TITLE[kind]}"]

    # ── 字幕軌（§4.9.2 模式一）─────────────────────────────────────────
    src_has_sub = has_subtitle(source)
    if mode == "fast" and src_has_sub:
        if container == "mkv":
            cmd += ["-map", "0:s?", "-c:s", "copy"]
            notes.append("保留原片內嵌字幕軌")
        else:
            notes.append("⚠ 原片字幕軌因 MP4 容器限制未保留，建議改用 MKV")

    cmd.append(out_path.as_posix())

    # ── 第二個輸出：預覽底片 ─────────────────────────────────────────
    # ffmpeg 支援一次多個輸出，每個輸出的選項寫在它自己的檔名之前。
    staged = None
    if preview_label:
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        # ★先寫暫存檔、壓完才換上★ 時間軸頁此刻可能正在播舊的預覽，見 preview_staging
        staged = preview_staging(preview_path)
        cmd += ["-map", preview_label,
                "-c:v", "libx264", "-crf", str(PREVIEW_CRF),
                "-preset", PREVIEW_PRESET, "-g", str(PREVIEW_GOP),
                "-pix_fmt", "yuv420p",
                "-an",                      # ★不含音訊軌★ 見 PREVIEW_SIZE 的說明
                "-movflags", "+faststart",  # 支援 HTTP Range 漸進播放
                staged.as_posix()]
        notes.append(f"另產預覽底片 {PREVIEW_SIZE[0]}x{PREVIEW_SIZE[1]}（無音訊，供 Web UI 預覽）")

    try:
        # ★壓制是 S8 裡唯一花時間的事★ 實測 38–63 秒，沒有進度的話
        #   畫面上就是一個不動的 10%（2026-09-15 使用者回報）。
        rc, err = _run_ffmpeg(cmd, cancel,
                              total_s=probe_duration_s(source),
                              report=on_progress,
                             cleanup=[out_path, staged])
        if rc != 0:
            staged and staged.unlink(missing_ok=True)
            raise RuntimeError(f"封裝失敗：\n{' '.join(cmd)}\n\n{err[-1500:]}")
    finally:
        stack.close()
    preview_swapped = staged is not None and swap_in_preview(staged, preview_path)
    if staged is not None and not preview_swapped:
        notes.append("⚠ 舊的預覽底片正被播放器讀取，這次沒換上新版"
                     "（成品不受影響；預覽畫面維持上一版）")
    # ╔══════════════════════════════════════════════════════════════════╗
    # ║ ★★ 記下「預覽底片裡烘了什麼模糊」★★（2026-10-04 使用者回報）    ║
    # ║                                                                  ║
    # ║ 樣式設定頁原本只在「停在預覽」時才用 CSS 即時近似模糊 —— 理由是  ║
    # ║ 壓過成品的底片已經烘進模糊了。但那是**上一次壓制時**的設定：先壓 ║
    # ║ 了成品、之後才去調模糊的歌，右邊的預覽一點模糊都沒有，看起來像   ║
    # ║ 設定沒作用。記下來之後，頁面比對「目前的設定」跟「底片裡的」，    ║
    # ║ 不一樣就照目前的設定即時近似。                                    ║
    # ╚══════════════════════════════════════════════════════════════════╝
    preview_hardsub = ({"mode": effective_hardsub, "band": band_ratio, "feather": feather_ratio,
                        "sigma": ho.get("hardsub_blur_sigma", HARDSUB_BLUR_SIGMA_1080P),
                        "regions": hs_regions} if preview_swapped else None)

    # ★純音訊來源也記下「預覽底片裡是哪一組背景」★（2026-10-05）理由與上面的模糊
    #   同一條：樣式設定頁拿它比對面板目前的選擇，一樣就播底片、不一樣才換背景預覽。
    preview_background = None
    if audio_only and preview_swapped and visual is not None:
        vo = visual_opts or {}
        preview_background = background_record(
            visual.get("background") if visual.get("kind") == "cover"
            else str(visual.get("background_file") or ""),
            vo.get("show_cover", True), vo.get("bg_colors"))

    extra_files = _write_extras(work_dir, output_dir, output_name, extras or [],
                                mode=mode, notes=notes)

    return {
        "output": str(out_path),
        "size_mb": round(out_path.stat().st_size / 1024**2, 1),
        "video_copied": video_copy,
        "audio_only_source": audio_only,
        "preview": str(preview_path) if preview_label else None,
        "preview_hardsub": preview_hardsub,
        "preview_background": preview_background,
        "container": container,
        "extras": extra_files,
        "notes": notes,
        "cmd": " ".join(cmd),
    }


def _background_plan(visual: dict[str, Any], work_dir: Path, tw: int, th: int, fps: int,
                     vdur: float, *, base_index: int, source: Path,
                     vopts: dict[str, Any]) -> Any:
    """內建背景樣式的合成計畫（run() 與 render_preview_footage() 共用）。

    `visual["background"]` 是樣式 id；不認得的值（例如之後被移除的樣式）退回
    「呼吸（輕）」—— 與改版前 motion 的畫法相同，不會因為一個舊值整首壓不出來。
    「顯示專輯封面」由 runner 透過 visual_opts 的 show_cover 傳進來（沒傳＝顯示）。
    """
    from app.core import backgrounds  # noqa: PLC0415 — 只有純音訊來源才需要 PIL
    from app.core.bg_styles import colors_rgb, is_style  # noqa: PLC0415

    style = visual.get("background")
    if not is_style(style):
        style = "motion"
    image = Path(visual["background_file"])
    if not image.is_absolute():
        image = work_dir / image
    return backgrounds.plan(
        style, work_dir=work_dir, image=image,
        cover_real=visual.get("cover_source") != "default",
        show_cover=bool(vopts.get("show_cover", True)),
        tw=tw, th=th, fps=int(fps), vdur=vdur, base_index=base_index,
        source=source, opts=vopts,
        # 背景配色（2026-10-04）：None ＝ 自動；runner 透過 visual_opts 的 bg_colors 傳進來
        colors=colors_rgb(vopts.get("bg_colors")))


def render_preview_footage(work_dir: Path, *, resolution: str = "1080p",
                           visual_opts: dict[str, Any] | None = None,
                           cancel: Any | None = None,
                           on_progress: Callable[[float], None] | None = None,
                           ) -> dict[str, Any]:
    """只產 `preview.mp4`，不碰成品、不需要字幕（🎹 打點對齊的暫停點用，§6.4.18）。

    ★為什麼不直接呼叫 run(preview_only=True)★ run() 要伴奏檔與完整的壓制參數，
      而打點暫停時根本還沒有字幕（2026-10-05 前它對純音訊來源還會「降級成完整
      壓制」，現在已改成只產背景底片，見 _render_audio_preview_only）。
      這裡兩種來源都只產底片：
      · 有影像的來源：與「停在預覽」同一條短路徑（`_render_preview_only`）
      · 純音訊來源：S2 合成的背景（靜態圖或自訂背景影片），不做 zoompan 的
        緩慢推移 —— 底片只是打點時看的畫面，成品照舊由 S8 正式合成
    """
    work_dir = Path(work_dir)
    source = next((p for p in work_dir.glob("source.*") if p.suffix != ".wav"), None)
    if source is None:
        raise FileNotFoundError(f"找不到來源檔：{work_dir}/source.*")
    preview_path = work_dir / "preview.mp4"
    vinfo = probe_video(source)
    # 底片只有 854×480 —— 畫布照成品算再縮小是白做（「跟原片一樣」的 4K 尤其明顯）
    tw, th = preview_canvas_size(*target_size(resolution, vinfo, "full"))
    if vinfo is not None:
        vw, vh = int(vinfo["width"]), int(vinfo["height"])
        # 16:9 的原片（不論多大）直接縮小，不必合成模糊畫布（見 run() 的同一段）
        canvas = None if abs(vw / vh - tw / th) < AR_TOLERANCE \
            else build_canvas_filter(vw, vh, tw, th)
        return _render_preview_only(source, preview_path, tw, th, canvas,
                                    cancel=cancel, on_progress=on_progress)

    visual = s2_visual.load(work_dir)
    if visual is None or visual.get("kind") == "video_source":
        raise FileNotFoundError(
            f"純音訊來源需要 S2 產出的 visual.json，但 {work_dir} 裡沒有。請先讓 S2_visual 跑完。")
    vopts = s2_visual.opts_of(visual_opts)
    fps = visual.get("fps") or vopts["fps"]
    dur_s = (visual.get("duration_ms") or 0) / 1000 or probe_duration_s(source)
    vdur = f"{dur_s + 0.2:.3f}"      # 與 run() 同理：輸入層就要有明確的結束點
    if visual["kind"] == "custom_video":
        bg = Path(visual["background_file"])
        binfo = probe_video(bg)
        if binfo is None:
            raise ValueError(f"「背景」選的自訂影片沒有視訊軌：{bg}")
        inputs = ["-stream_loop", "-1", "-t", vdur, "-i", bg.as_posix()]
        canvas = build_canvas_filter(int(binfo["width"]), int(binfo["height"]), tw, th)
    else:
        if visual["kind"] == "cover":
            # 內建背景樣式：用它的「代表畫面」（靜態），動態效果只出現在成品裡
            still = _background_plan(visual, work_dir, tw, th, fps, float(vdur),
                                     base_index=2, source=source, vopts=vopts).still
        else:
            image = Path(visual["background_file"])
            if not image.is_absolute():
                image = work_dir / image
            still = s2_visual.build_background_still(
                image, work_dir, tw, th, vopts, style=visual.get("style", "canvas"))
        inputs = ["-loop", "1", "-framerate", str(fps), "-t", vdur, "-i", still.as_posix()]
        canvas = None                # 靜態圖已經是 tw×th 的成品畫布
    return _render_preview_only(source, preview_path, tw, th, canvas,
                                cancel=cancel, on_progress=on_progress, inputs=inputs)


# ── 背景預覽底片（純音訊來源，2026-10-05）─────────────────────────────────
# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 純音訊來源的預覽底片＝「只有背景」的 854×480 影片 ★★                  ║
# ║                                                                          ║
# ║ 使用者兩個需求（2026-10-05）：                                           ║
# ║  ① mp3 也要「先做到可預覽」—— 原本純音訊一律降級成完整壓制（78.8 秒），  ║
# ║     理由是「畫面是自己合成的靜態圖，本來就不貴」。10-04 改成 13 款動態    ║
# ║     背景之後這個前提就不成立了。                                          ║
# ║  ② 樣式設定頁點別的背景卡片，右邊預覽馬上換，不必重壓。                  ║
# ║                                                                          ║
# ║ 兩件事是同一個東西：純音訊來源的預覽底片本來就只有背景（字幕由 JASSUB    ║
# ║ 在前端疊），所以「某一款背景的預覽底片」可以事先、單獨做出來。          ║
# ║                                                                          ║
# ║ ★直接在 854×480 合成，不是 1080p 合成再縮小★ 實測同一首 4 分 15 秒：     ║
# ║   1080p 合成再縮小  51.2 秒（散景光點）                                  ║
# ║   直接 854×480      6–25 秒（靜態 6.0／散景 13.7／頻譜 25.3）             ║
# ║ 合成參數（模糊、封面卡、陰影、圓角、頻譜柱）全部依畫面高度等比例換算    ║
# ║ （_scaled、th/1080），所以兩者看起來一樣 —— test_bg_live_preview.py      ║
# ║ 會抽格比對。                                                              ║
# ║                                                                          ║
# ║ ★快取在工作區的「背景預覽/」★ 鍵含樣式、封面開關、配色、封面檔、長度，    ║
# ║ 點回看過的款式直接拿現成的；S8 停在預覽時也直接沿用（同一份畫面不做兩次）。║
# ║ 產成品後 S9 會整個清掉（隨時能重做）。                                    ║
# ╚══════════════════════════════════════════════════════════════════════════╝
BG_FOOTAGE_DIR = "背景預覽"
# 畫法改了就加一 —— 舊的快取鍵對不上，自然會重做
BG_FOOTAGE_VERSION = 1

# ★新的請求取消同一首歌還在做的舊請求★ 使用者在卡片間快速點來點去時，
#   每一張都做到完是白燒 CPU（頻譜一張 25 秒）。只有「最後點的那張」重要。
_FOOTAGE_GUARD = threading.Lock()
_FOOTAGE_ACTIVE: dict[str, tuple[str, Any]] = {}     # 工作區 → (快取鍵, 取消旗標)


class _AnyCancel:
    """兩個取消旗標任一個舉起就算取消（ffmpeg.run 只認 `.is_set()`）。"""

    def __init__(self, *flags: Any) -> None:
        self.flags = [f for f in flags if f is not None]

    def is_set(self) -> bool:
        return any(f.is_set() for f in self.flags)


def background_record(style: str, show_cover: bool, colors: list[str] | None) -> dict[str, Any]:
    """預覽底片裡是哪一組背景。★樣式設定頁拿它比對面板目前的選擇★
    一樣就直接播 preview.mp4，不一樣才換成那一組的背景預覽底片。"""
    return {"background": style, "show_cover": bool(show_cover),
            "bg_colors": [c.lower() for c in colors] if colors else None}


def _footage_inputs(work_dir: Path, visual_opts: dict[str, Any] | None,
                    show_cover: bool, colors: list[str] | None,
                    ) -> tuple[dict[str, Any], dict[str, Any], Path, Path, bool]:
    """背景預覽要用的素材：(visual, vopts, 來源, 封面圖, 是不是真的封面)。

    ★從自訂背景切回內建樣式時，visual.json 還是自訂的那份★（S2 要等重壓才重跑）
      這時用工作區裡留著的 cover.jpg；沒有就先用內建預設背景（cover_real=False），
      真正的封面會在「套用並重壓」時由 S2 去找。
    """
    visual = s2_visual.load(work_dir)
    if visual is None or visual.get("kind") == "video_source":
        raise FileNotFoundError("只有純音訊來源才有背景可以預覽（有畫面的來源一律用原片）")
    source = next((p for p in work_dir.glob("source.*") if p.suffix != ".wav"), None)
    if source is None:
        raise FileNotFoundError(f"找不到來源檔：{work_dir}/source.*")
    vopts = s2_visual.opts_of({**(visual_opts or {}), "show_cover": show_cover,
                               "bg_colors": colors})
    if visual.get("kind") == "cover":
        image = Path(visual["background_file"])
        if not image.is_absolute():
            image = work_dir / image
        cover_real = visual.get("cover_source") != "default"
    else:
        image = work_dir / "cover.jpg"
        cover_real = image.exists()
        if not cover_real:
            from app.core import backgrounds  # noqa: PLC0415
            image = backgrounds.default_backdrop(None)
    return visual, vopts, source, image, cover_real


def _footage_key(style: str, show_cover: bool, colors: list[str] | None,
                 image: Path, cover_real: bool, dur_s: float, fps: int,
                 extra: Any = None) -> str:
    """快取鍵：凡是會改變畫面的都要在裡面（封面換了檔 → 大小／時間不同 → 重做）。
    `extra`：短片用（「這是短片」與它從第幾秒的音樂畫起），整首底片不帶。"""
    from app.core import backgrounds, scenery  # noqa: PLC0415
    st = image.stat() if image.exists() else None
    base = (BG_FOOTAGE_VERSION, style, bool(show_cover),
            [c.lower() for c in colors] if colors else None,
            cover_real, (st.st_size, st.st_mtime_ns) if st else None,
            round(dur_s, 2), int(fps))
    # 這一款的畫法改過版（backgrounds.STYLE_REV）才多帶一項 —— 沒改過的款式鍵不變、
    #   已經做好的底片照常沿用（2026-10-12 背景推移、星空閃爍改用次像素平移）
    if style in backgrounds.STYLE_REV:
        base += (("rev", backgrounds.STYLE_REV[style]),)
    # 風景輪播：照片還沒下載時做的是替代背景，下載後要重做（scenery.photo_count）
    if (n := scenery.photo_count(style)) is not None:
        base += (("photos", n),)
    # ★不帶 extra 時鍵要與加這個參數之前一模一樣★ 已經做好的整首底片才不會全部作廢
    return backgrounds._key(base if extra is None else base + (extra,))  # noqa: SLF001


def _footage_plan(style: str, tmp: Path, image: Path, cover_real: bool, show_cover: bool,
                  fps: int, vdur: float, source: Path, vopts: dict[str, Any],
                  colors: list[str] | None, loop_dir: Path | None = None) -> Any:
    """在 854×480 直接合成的背景計畫。中間檔寫進 `tmp`（每個請求一個，用完就刪）——
    ★不寫進工作區★ 兩個請求並行時，`backdrop_tint_854x480.png` 這種同名中間檔會互相蓋掉
    （與 2026-10-04 縮圖破圖同一種競態）。"""
    from app.core import backgrounds  # noqa: PLC0415
    from app.core.bg_styles import colors_rgb  # noqa: PLC0415
    pw, ph = PREVIEW_SIZE
    return backgrounds.plan(style, work_dir=tmp, image=image, cover_real=cover_real,
                            show_cover=show_cover, tw=pw, th=ph, fps=int(fps), vdur=vdur,
                            base_index=0, source=source, opts=vopts,
                            colors=colors_rgb(colors), loop_dir=loop_dir)


def background_footage(work_dir: Path, *, style: str, show_cover: bool,
                       colors: list[str] | None, visual_opts: dict[str, Any] | None = None,
                       supersede: bool = False, cancel: Any | None = None,
                       on_progress: Callable[[float], None] | None = None,
                       ) -> dict[str, Any]:
    """某一款背景的預覽底片（854×480、全長、無字幕、無音訊）。有快取。

    `supersede`  樣式設定頁用：同一首歌還有別款在做，就把它取消（只有最後點的那張重要）。
                 S8 不用 —— 管線自己的那一次不該被頁面上的點擊打斷。
    回傳 {path, cached, elapsed_s, record}；被後來的請求取消時拋 models.JobCancelled。
    """
    import shutil  # noqa: PLC0415
    import time  # noqa: PLC0415

    from app.core import backgrounds  # noqa: PLC0415
    from app.core.bg_styles import is_style  # noqa: PLC0415

    if not is_style(style):
        raise ValueError(f"不是內建的背景樣式：{style!r}")
    work_dir = Path(work_dir)
    visual, vopts, source, image, cover_real = _footage_inputs(work_dir, visual_opts,
                                                               show_cover, colors)
    fps = int(visual.get("fps") or vopts["fps"])
    dur_s = (visual.get("duration_ms") or 0) / 1000 or probe_duration_s(source)
    key = _footage_key(style, show_cover, colors, image, cover_real, dur_s, fps)
    out = work_dir / BG_FOOTAGE_DIR / f"{style}_{key}.mp4"
    record = background_record(style, show_cover, colors)
    cached = out.exists() and out.stat().st_size > 0

    mine = threading.Event()
    wd_key = str(work_dir.resolve())
    if supersede:
        with _FOOTAGE_GUARD:
            prev = _FOOTAGE_ACTIVE.get(wd_key)
            # ★點到現成的那款也要取消★ 使用者已經離開那張卡了，它做完也沒人看
            if prev is not None and prev[0] != key:
                prev[1].set()
                _FOOTAGE_ACTIVE.pop(wd_key, None)
            if not cached:
                _FOOTAGE_ACTIVE[wd_key] = (key, mine)
    if cached:
        return {"path": out, "cached": True, "elapsed_s": 0.0, "record": record}
    stop = _AnyCancel(mine, cancel)
    t0 = time.time()

    def make(dst: Path) -> None:
        tmp = out.parent / f"_tmp_{key}_{threading.get_ident()}"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            pl = _footage_plan(style, tmp, image, cover_real, show_cover, fps,
                               dur_s + 0.2, source, vopts, colors, loop_dir=work_dir)
            cmd = ["ffmpeg", "-hide_banner", "-y", *pl.inputs,
                   "-filter_complex", pl.graph, "-map", "[vout]",
                   # ★以音軌長度為準★ 背景輸入在輸入層就有 -t（見 run() 的說明），
                   #   這裡再夾一次，底片長度才會與 S8 那支一致
                   "-t", f"{dur_s:.3f}",
                   "-c:v", "libx264", "-crf", str(PREVIEW_CRF),
                   "-preset", PREVIEW_PRESET, "-g", str(PREVIEW_GOP),
                   "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart",
                   dst.as_posix()]
            # ★頁面觸發的才降優先權★ 讓同時在做的 10 秒短片先拿到 CPU；
            #   S8 自己呼叫（supersede=False）照常
            rc, err = _run_ffmpeg(cmd, stop, total_s=dur_s, report=on_progress,
                                  cleanup=[dst], low_priority=supersede)
            if rc != 0:
                raise RuntimeError(f"背景預覽底片產生失敗（{style}）：\n{err[-1500:]}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    try:
        backgrounds._make_once(out, make)  # noqa: SLF001 — 同一張只做一次、寫完才改名
    finally:
        if supersede:
            with _FOOTAGE_GUARD:
                if _FOOTAGE_ACTIVE.get(wd_key, (None, None))[1] is mine:
                    del _FOOTAGE_ACTIVE[wd_key]
    return {"path": out, "cached": False, "elapsed_s": round(time.time() - t0, 1),
            "record": record}


def background_still(work_dir: Path, *, style: str, show_cover: bool,
                     colors: list[str] | None,
                     visual_opts: dict[str, Any] | None = None) -> Path:
    """某一款背景的代表畫面（854×480 靜態圖，零點幾秒）。

    ★點卡片的當下先給這個★ 動態底片要 6–25 秒，這段時間右邊預覽若毫無變化，
      使用者會以為沒點到。先換成這張、動態做好再換上去。
    """
    import shutil  # noqa: PLC0415

    from app.core import backgrounds  # noqa: PLC0415
    from app.core.bg_styles import is_style  # noqa: PLC0415

    if not is_style(style):
        raise ValueError(f"不是內建的背景樣式：{style!r}")
    work_dir = Path(work_dir)
    visual, vopts, source, image, cover_real = _footage_inputs(work_dir, visual_opts,
                                                               show_cover, colors)
    fps = int(visual.get("fps") or vopts["fps"])
    key = _footage_key(style, show_cover, colors, image, cover_real, 0.0, fps)
    out = work_dir / BG_FOOTAGE_DIR / f"{style}_{key}.png"

    def make(dst: Path) -> None:
        tmp = out.parent / f"_tmp_still_{key}_{threading.get_ident()}"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            pl = _footage_plan(style, tmp, image, cover_real, show_cover, fps, 1.0,
                               source, vopts, colors, loop_dir=work_dir)
            shutil.copyfile(pl.still, dst)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    return backgrounds._make_once(out, make)  # noqa: SLF001


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 先讓畫面動起來：10 秒循環短片 ★★（2026-10-05 使用者回報「載入有點久」）║
# ║                                                                          ║
# ║ 整首的背景底片要 6–25 秒（4 分 15 秒的歌）。實測時間幾乎都花在「合成」， ║
# ║ 不在編碼：改用顯示卡編碼只快 10–30%，降到 15fps 頂多快一倍又會讓預覽比   ║
# ║ 成品卡頓。而 10 秒短片只要 0.5–1.3 秒 —— 所以分兩段：前端先循環播這支，  ║
# ║ 整首做好再無縫換上（它跟音樂、字幕的時間才對得上）。                     ║
# ║                                                                          ║
# ║ ★音樂頻譜要畫「目前播放位置」那一段★ 其他款式的動態跟音樂無關，從頭畫  ║
# ║ 就好；頻譜的柱子是音樂畫出來的，從頭畫的話使用者在副歌看到的是前奏的柱子。║
# ║ 起點取到 5 秒一格，拖一下進度條不必每次都重做。                          ║
# ╚══════════════════════════════════════════════════════════════════════════╝
BG_CLIP_SECONDS = 10


def background_clip(work_dir: Path, *, style: str, show_cover: bool,
                    colors: list[str] | None, at_s: float = 0.0,
                    visual_opts: dict[str, Any] | None = None) -> Path:
    """某一款背景的 10 秒短片（854×480、無音訊）。整首底片做好之前，前端循環播它。"""
    import shutil  # noqa: PLC0415

    from app.core import backgrounds  # noqa: PLC0415
    from app.core.bg_styles import is_style  # noqa: PLC0415

    if not is_style(style):
        raise ValueError(f"不是內建的背景樣式：{style!r}")
    work_dir = Path(work_dir)
    visual, vopts, source, image, cover_real = _footage_inputs(work_dir, visual_opts,
                                                               show_cover, colors)
    fps = int(visual.get("fps") or vopts["fps"])
    dur_s = (visual.get("duration_ms") or 0) / 1000 or probe_duration_s(source)
    start = 0
    if style == "spectrum":
        start = int(max(0.0, min(float(at_s), dur_s - BG_CLIP_SECONDS)) // 5 * 5)
    key = _footage_key(style, show_cover, colors, image, cover_real, dur_s, fps,
                       extra=("clip", BG_CLIP_SECONDS, start))
    out = work_dir / BG_FOOTAGE_DIR / f"{style}_{key}.mp4"

    def make(dst: Path) -> None:
        tmp = out.parent / f"_tmp_clip_{key}_{threading.get_ident()}"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            src = source
            if start:
                # 頻譜：先切出那一段音樂（只有零點幾秒），合成時就從它的第 0 秒畫起
                src = tmp / "excerpt.wav"
                rc, err = _run_ffmpeg(["ffmpeg", "-hide_banner", "-y", "-ss", str(start),
                                       "-t", f"{BG_CLIP_SECONDS + 0.5:.1f}",
                                       "-i", source.as_posix(), "-vn", src.as_posix()], None)
                if rc != 0:
                    raise RuntimeError(f"切不出那一段音樂：\n{err[-800:]}")
            pl = _footage_plan(style, tmp, image, cover_real, show_cover, fps,
                               BG_CLIP_SECONDS + 0.2, src, vopts, colors, loop_dir=work_dir)
            cmd = ["ffmpeg", "-hide_banner", "-y", *pl.inputs,
                   "-filter_complex", pl.graph, "-map", "[vout]",
                   "-t", str(BG_CLIP_SECONDS),
                   "-c:v", "libx264", "-crf", str(PREVIEW_CRF),
                   "-preset", PREVIEW_PRESET, "-g", str(PREVIEW_GOP),
                   "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart",
                   dst.as_posix()]
            rc, err = _run_ffmpeg(cmd, None, cleanup=[dst])
            if rc != 0:
                raise RuntimeError(f"背景短片產生失敗（{style}）：\n{err[-1500:]}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    return backgrounds._make_once(out, make)  # noqa: SLF001


def _render_audio_preview_only(work_dir: Path, source: Path, preview_path: Path,
                               visual_opts: dict[str, Any] | None, *,
                               cancel: Any | None = None,
                               on_progress: Callable[[float], None] | None = None,
                               ) -> dict[str, Any]:
    """純音訊來源「先做到可預覽」：只產背景預覽底片，換上成 preview.mp4。

    內建樣式直接拿 `background_footage()`（樣式設定頁看過這款就是現成的）；
    自訂圖片／影片走打點用的那條（`render_preview_footage`，也只產底片）。
    """
    import shutil  # noqa: PLC0415

    from app.core.bg_styles import is_style  # noqa: PLC0415

    visual = s2_visual.load(work_dir) or {}
    vo = visual_opts or {}
    show_cover = bool(vo.get("show_cover", True))
    colors = vo.get("bg_colors")
    style = visual.get("background")
    if visual.get("kind") == "cover" and is_style(style):
        res = background_footage(work_dir, style=style, show_cover=show_cover, colors=colors,
                                 visual_opts=visual_opts, cancel=cancel,
                                 on_progress=on_progress)
        staged = preview_staging(preview_path)
        shutil.copyfile(res["path"], staged)        # ★複製不是搬★ 快取要留著給樣式設定頁
        swapped = swap_in_preview(staged, preview_path)
        if not preview_path.exists():
            raise RuntimeError("預覽底片壓好了，但換不上 preview.mp4（檔案被其他程式鎖住）")
        record = res["record"]
        notes = [("沿用樣式設定頁做好的背景預覽" if res["cached"]
                  else f"背景預覽底片 {res['elapsed_s']} 秒")]
    else:
        out = render_preview_footage(work_dir, visual_opts=visual_opts, cancel=cancel,
                                     on_progress=on_progress)
        swapped = out.get("preview_hardsub") is not None
        record = {"background": visual.get("background_file") or style,
                  "show_cover": show_cover, "bg_colors": colors}
        notes = []
    pw, ph = PREVIEW_SIZE
    return {
        "output": None,
        "size_mb": round(preview_path.stat().st_size / 1024**2, 1),
        "video_copied": False,
        "audio_only_source": True,
        "preview": str(preview_path),
        "preview_only": True,
        "preview_hardsub": {"mode": "keep"} if swapped else None,
        # 預覽底片裡是哪一組背景 —— 沒換上就不知道底片裡是什麼
        "preview_background": record if swapped else None,
        "container": None,
        "extras": [],
        "notes": [f"只產預覽底片 {pw}x{ph}（純音訊來源：背景照常會動，字幕由預覽疊上）——"
                  f"調完字幕樣式與時間軸後再按「產生成品」"] + notes
                 + ([] if swapped else ["⚠ 舊的預覽底片正被播放器讀取，這次沒換上新版"
                                        "（預覽畫面維持上一版）"]),
        "cmd": "",
    }


def _render_preview_only(source: Path, preview_path: Path, tw: int, th: int,
                         canvas: str | None, *, cancel: Any | None = None,
                         on_progress: Callable[[float], None] | None = None,
                         inputs: list[str] | None = None,
                         ) -> dict[str, Any]:
    """只產預覽底片（`stop_at_preview`）。實測 12 分 04 秒的片 28.6 秒。

    與完整壓制的差別，以及為什麼：

    ★不燒字幕★ 預覽底片本來就是「燒字幕之前」的畫面 —— JASSUB 會在前端自己
      疊同一份 ASS。這一點與既有行為相同。

    ★不套原片字幕的模糊★ 這是刻意的取捨（2026-09-19 使用者決定）。實測
      `gblur` 佔掉 26.3 秒（含模糊 54.9s vs 不含 28.6s），而它在預覽裡的價值
      本來就有限 —— 舊版預覽底片雖然烘進了模糊，那是**上一次壓制時**的狀態，
      調了模糊參數也不會更新（「調了看不到差別」正是使用者反覆回報的問題）。
      改成前端用 CSS 在框的位置即時近似，反而看得到當下的設定。
      ★面板必須講明那是近似★ 否則就變成另一種「面板顯示 A、成品是 B」。

    ★不做音訊★ 預覽的音訊由獨立的 <audio> 元素提供（雙音軌即時切換的前提，
      見 PREVIEW_SIZE 的說明），底片本來就不含音軌。
    """
    pw, ph = PREVIEW_SIZE
    filters = [canvas] if canvas else ["[0:v]null[vout]"]
    filters.append(f"[vout]scale={pw}:{ph}[vpreview]")
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    # ★同樣先寫暫存檔★ 時間軸頁的「套用並重壓」（停在預覽）走的就是這條，
    #   而使用者按下去時很可能正在播舊的預覽 —— 見 preview_staging
    staged = preview_staging(preview_path)
    # `inputs`：畫面不是來源本身時（純音訊來源的合成背景）由呼叫端給，[0:v] 就是它
    cmd = [
        "ffmpeg", "-hide_banner", "-y", *(inputs or ["-i", source.as_posix()]),
        "-filter_complex", ";".join(filters), "-map", "[vpreview]",
        "-c:v", "libx264", "-crf", str(PREVIEW_CRF),
        "-preset", PREVIEW_PRESET, "-g", str(PREVIEW_GOP),
        "-pix_fmt", "yuv420p",
        "-an",                      # ★不含音訊軌★
        "-movflags", "+faststart",  # 支援 HTTP Range 漸進播放
        staged.as_posix(),
    ]
    rc, err = _run_ffmpeg(cmd, cancel, total_s=probe_duration_s(source),
                          report=on_progress, cleanup=[staged])
    if rc != 0:
        staged.unlink(missing_ok=True)
        raise RuntimeError(f"預覽底片產生失敗：\n{' '.join(cmd)}\n\n{err[-1500:]}")
    swapped = swap_in_preview(staged, preview_path)
    if not preview_path.exists():
        # 換不上、而且根本沒有舊的可用 —— 這條路產出的就只有預覽，不能假裝成功
        raise RuntimeError("預覽底片壓好了，但換不上 preview.mp4（檔案被其他程式鎖住）")
    return {
        # ★沒有成品★ 呼叫端要據此判斷「這首還沒出片」，不可以當成 output
        "output": None,
        "size_mb": round(preview_path.stat().st_size / 1024**2, 1),
        "video_copied": False,
        "audio_only_source": False,
        "preview": str(preview_path),
        "preview_only": True,
        # 這條路的底片一律不套模糊（見上面的說明）；沒換上就不知道底片裡是什麼
        "preview_hardsub": {"mode": "keep"} if swapped else None,
        "container": None,
        "extras": [],
        "notes": [f"只產預覽底片 {pw}x{ph}（未燒字幕、未套原片字幕模糊、無音訊）——"
                  f"調完字幕樣式與時間軸後再按「產生成品」"]
                 + ([] if swapped else ["⚠ 舊的預覽底片正被播放器讀取，這次沒換上新版"
                                        "（預覽畫面維持上一版）"]),
        "cmd": " ".join(cmd),
    }


# ── 可中斷的 ffmpeg 執行 ─────────────────────────────────────────────────
def _run_ffmpeg(cmd: list[str], cancel: Any | None,
                *, cleanup: list[Path | None] | None = None,
                total_s: float = 0.0,
                report: Callable[[float], None] | None = None,
                low_priority: bool = False) -> tuple[int, str]:
    """跑 ffmpeg，過程中可被取消、可回報進度。回傳 (returncode, stderr)。

    ★實作已搬到 `app.core.ffmpeg`★（2026-09-15）原本這裡自己有一份 Popen
      輪詢迴圈，而 S4 那邊是阻塞的 `subprocess.run` —— 於是 S4 既不能取消
      也沒有進度。共用之後兩邊行為一致，理由（為什麼不能用 subprocess.run、
      為什麼 stderr 要寫暫存檔）也集中寫在那個模組裡。
    """
    return ffmpeg.run(cmd, total_s=total_s, report=report,
                      cancel=cancel, cleanup=cleanup, low_priority=low_priority)


# ── 附加輸出（§3.1 `--extras`）────────────────────────────────────────────
def _write_extras(work_dir: Path, output_dir: Path, output_name: str,
                  extras: list[str], *, mode: str,
                  notes: list[str]) -> list[str]:
    """依 `--extras` 產出 lrc／ass／mp3，回傳實際產生的檔案路徑。

    ★這一段原本整個不存在★（2026-09-06 使用者回報）
      `--extras` 從 CLI 一路傳到 `JobSpec`，UI 也有兩個核取方塊，但
      **S8 從來沒有消費它** —— 使用者勾了「附加 LRC／ASS 字幕檔」，
      輸出資料夾裡卻只有影片，而且沒有任何錯誤或提示。
      「收了參數卻靜默不做事」是最難察覺的一種缺陷。

    附加檔與成品同名、只有副檔名不同，放在同一個輸出資料夾。
    """
    made: list[str] = []
    if not extras:
        return made

    want = {e.strip().lower() for e in extras if e.strip()}
    subtitle_src = work_dir / "subtitle.ass"
    lyrics_json = work_dir / "lyrics.json"

    # ── .ass：直接複製 S7 的產物 ──────────────────────────────────
    if "ass" in want:
        if mode != "full":
            notes.append("⚠ 極速模式沒有字幕，未產出 .ass")
        elif not subtitle_src.exists():
            notes.append(f"⚠ 找不到 {subtitle_src.name}，未產出 .ass")
        else:
            dst = output_dir / f"{output_name}.ass"
            dst.write_text(subtitle_src.read_text(encoding="utf-8"), encoding="utf-8")
            made.append(str(dst))

    # ── .lrc：由 lyrics.json 轉出 ─────────────────────────────────
    if "lrc" in want:
        if mode != "full":
            notes.append("⚠ 極速模式沒有歌詞，未產出 .lrc")
        elif not lyrics_json.exists():
            notes.append(f"⚠ 找不到 {lyrics_json.name}，未產出 .lrc")
        else:
            from app.core.lyrics.base import to_lrc  # noqa: PLC0415
            from app.core.models import LyricsDoc  # noqa: PLC0415

            doc = LyricsDoc.model_validate_json(lyrics_json.read_text(encoding="utf-8"))
            dst = output_dir / f"{output_name}.lrc"
            dst.write_text(to_lrc(doc), encoding="utf-8")
            made.append(str(dst))

    # ── .mp3：伴奏轉檔 ────────────────────────────────────────────
    if "mp3" in want:
        inst_src = work_dir / "instrumental.flac"
        if not inst_src.exists():
            notes.append(f"⚠ 找不到 {inst_src.name}，未產出伴奏 MP3")
        else:
            dst = output_dir / f"{output_name}（伴奏）.mp3"
            r = subprocess.run(
                ["ffmpeg", "-hide_banner", "-v", "error", "-y",
                 "-i", inst_src.as_posix(),
                 # 320k CBR —— 伴奏是要拿去唱的，不吝惜這點空間
                 "-c:a", "libmp3lame", "-b:a", "320k",
                 dst.as_posix()],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                notes.append(f"⚠ 伴奏 MP3 轉檔失敗：{r.stderr[-200:]}")
            else:
                made.append(str(dst))

    if made:
        notes.append("附加輸出：" + "、".join(Path(m).name for m in made))
    return made
