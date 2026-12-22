# 第三方元件與授權

本專案的**程式碼**採用 [MIT 授權](LICENSE)。程式在執行時會下載下面這些元件，**它們各自保有自己的授權**，
不因為本專案是 MIT 就變成 MIT。這些元件都**沒有放在本專案的 GitHub 裡**，是使用者在自己電腦上下載的
（唯一的例外是 `wheels/` 裡的 ctc-forced-aligner，見「Python 套件」）。

> 本文件依各元件公開的授權條款整理（2026-10-19 逐項查過上游原文），**不構成法律意見**。
> 要把做出來的影片用在商業用途，請先自行確認或諮詢專業人士。

## ⚠️ 先看這裡：會用到「非商業」授權的地方

| 什麼時候會用到 | 元件 | 授權 |
|---|---|---|
| **逐字對齊（極速、平衡、旗艦三個檔位都用；「🎹 打點對齊」也是以它為基礎）** | MMS-300m forced aligner（HuggingFace `MahmoudAshraf/mms-300m-1130-forced-aligner`） | **CC BY-NC 4.0（非商業）** |
| **極速檔位的人聲分離（HTDemucs）** | `diffq` 套件（由 audio-separator 引入；平衡、旗艦檔位不會載入） | **CC BY-NC 4.0（程式本身限非商業）** |
| **勾「這首是合唱歌」時的聲部判斷** | Chorus Male/Female BS-RoFormer（HuggingFace `Sucial/Chorus_Male_Female_BS_Roformer`） | **CC BY-NC-SA 4.0（非商業、相同方式分享）** |

- ✅ 個人在家唱歌、做給自己或朋友看：沒問題
- ⚠️ 做出來的影片拿去**營利**（例如 YouTube 開營利、商業場所播放、收費服務）：可能超出上面這些元件的授權範圍。
  逐字對齊在三個檔位都會用到，目前沒有能完全避開它的本機做法
- 影片裡的**歌曲、歌詞、專輯封面的著作權屬於原權利人**，與本工具的授權無關（見 README「授權與使用範圍」）

## AI 模型（設定頁「AI 模型」或第一次製作時下載）

| 用途 | 模型 | 來源 | 授權 |
|---|---|---|---|
| 逐字對齊（**所有檔位**） | MMS-300m forced aligner | HuggingFace `MahmoudAshraf/mms-300m-1130-forced-aligner` | **CC BY-NC 4.0（非商業）**；程式 [ctc-forced-aligner](https://github.com/MahmoudAshraf97/ctc-forced-aligner) 為 BSD-2-Clause |
| 逐字對齊（選配，只限國語） | navi0105 歌聲對齊權重 | [Zenodo 10373790](https://zenodo.org/records/10373790) | CC BY 4.0（使用須標示出處） |
| 人聲分離（極速） | HTDemucs v4 | Meta [demucs](https://github.com/facebookresearch/demucs) | MIT（但執行時會載入 `diffq`，見上表） |
| 人聲分離（平衡，預設） | Mel-Band RoFormer Vocals（作者 Kimberley Jensen） | HuggingFace `KimberleyJSN/melbandroformer` | MIT |
| 人聲分離（旗艦） | BS-RoFormer `ep_317_sdr_12.9755`（作者 viperx） | UVR 社群，經 [audio-separator](https://github.com/nomadkaraoke/python-audio-separator) 下載（來源 `TRvlvr/model_repo`） | **未明示授權**（下載來源沒有授權檔），商用前請自行確認 |
| 聲部判斷（選配） | Chorus Male/Female BS-RoFormer（作者 Sucial） | HuggingFace `Sucial/Chorus_Male_Female_BS_Roformer` | **CC BY-NC-SA 4.0（非商業）** |
| 聲部判斷（選配） | BS-RoFormer Male/Female（作者 aufr33） | UVR 社群，經 audio-separator 下載 | **未明示授權**，商用前請自行確認 |
| 主唱／和聲分離（選配） | Mel-Band RoFormer Karaoke（作者 Gabox） | UVR 社群，經 audio-separator 下載 | **未明示授權**，商用前請自行確認 |
| 聲紋比對（聲部判斷用） | WavLM base plus sv | HuggingFace `microsoft/wavlm-base-plus-sv` | **CC BY-SA 3.0**（Microsoft [UniSpeech](https://github.com/microsoft/UniSpeech) 的官方授權） |
| AI 聽寫 | Whisper large-v3-turbo | HuggingFace `openai/whisper-large-v3-turbo` | MIT |
| AI 聽寫（台語） | Breeze-ASR-26 | HuggingFace `MediaTek-Research/Breeze-ASR-26` | Apache 2.0 |
| AI 聽寫（旗艦） | Qwen3-ASR-1.7B、FireRedASR-AED-L | HuggingFace | Apache 2.0 |
| 人聲區間偵測 | Silero VAD | pip 套件 `silero-vad` 內附 | MIT |

人聲分離的程式 [audio-separator](https://github.com/nomadkaraoke/python-audio-separator) 為 MIT；UVR 社群的權重多半沒有附正式授權，
慣例是使用時標示作者（上表已列出）。

## Python 套件（`uv` 依 `pyproject.toml` 安裝，共約 110 個）

絕大多數是 MIT、BSD、Apache 2.0、ISC 這類寬鬆授權。需要特別說明的：

| 套件 | 授權 | 說明 |
|---|---|---|
| `diffq`（`diffq-fixed`） | **CC BY-NC 4.0** | 見最上面的表：只有極速檔位會載入 |
| `ctc-forced-aligner` | BSD-2-Clause | ★放在本專案的 `wheels/`★：由[官方原始碼](https://github.com/MahmoudAshraf97/ctc-forced-aligner)（commit `11855d1d`）未經修改直接編譯，讓使用者不必安裝 Git 與 C++ 編譯器；授權全文見 [wheels/LICENSE-ctc-forced-aligner.txt](wheels/LICENSE-ctc-forced-aligner.txt)（套件內的中繼資料寫 CC-BY-NC，以上游的 LICENSE 與 README 為準）|
| `mutagen` | GPL-2.0 以上 | 讀歌曲檔案的標籤（歌名、歌手） |
| `Unidecode` | GPL-2.0 以上 | 由 ctc-forced-aligner 引入，對齊時轉寫文字 |
| `soxr` | LGPL-2.1 以上 | 由 librosa 引入，音訊重新取樣 |

本專案只在**使用者自己的電腦上**安裝並呼叫這些套件，除了上面的 `ctc-forced-aligner`（BSD-2，允許散布），沒有把它們和本專案的程式打包在一起發布，所以本專案的程式碼可以維持 MIT。
**如果有人把本專案連同這些套件一起打包散布**（例如做成安裝檔），就必須遵守 GPL／LGPL 對散布的要求。

## 執行環境與工具

| 元件 | 用途 | 授權 | 怎麼取得 |
|---|---|---|---|
| [uv](https://github.com/astral-sh/uv) | 準備 Python 環境 | MIT／Apache 2.0 | ktv-studio.bat 第一次執行時詢問後安裝 |
| [PyTorch](https://pytorch.org/) | AI 運算 | BSD-3-Clause | uv 依 `pyproject.toml` 安裝（依顯示卡選 CUDA 版或 CPU 版） |
| [ffmpeg](https://ffmpeg.org/)（[Gyan](https://www.gyan.dev/ffmpeg/builds/) 的 Windows 版） | 影片處理、燒字幕 | **GPL v3**（Gyan 的版本含 GPL 元件） | 設定頁「環境檢查」：winget 安裝，或直接下載到 `tools/bin/` |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | 下載線上影片 | Unlicense | 設定頁「環境檢查」（選配） |
| [JASSUB](https://github.com/ThaUnknown/jassub)（含 libass） | 網頁上的字幕預覽 | MIT（libass 為 ISC） | 第一次啟動時自動下載到 `web/vendor/` |

本工具只是**呼叫** ffmpeg、yt-dlp 這些獨立程式，沒有把它們編進本專案的程式碼，也沒有在本專案裡散布它們。

## 字型（設定頁「環境檢查」下載）

15 款全部是 **SIL Open Font License 1.1**（逐款查過上游原文），允許嵌入與再散布。字型不放在本專案裡，是使用者從各字型的官方來源下載。
逐款的名稱、來源與原作者見 [字型/授權說明.md](字型/授權說明.md)。

## 背景照片（「世界風景照」與「台灣風景照」，選配）

全部來自 [Wikimedia Commons](https://commons.wikimedia.org/)，**只收 CC0 或公有領域**的照片（401 張；2026-10-19 重新向 Commons 確認過授權，
也沒有標示肖像權等使用限制），不需要標示作者。照片不放在本專案裡，是使用者從 Commons 下載。
每一張的來源頁、作者、授權記在 [背景/風景清單.yaml](背景/風景清單.yaml)。

本專案內附的 `主題/預設底圖.jpg` 是本專案自己產生的深藍漸層圖，沒有第三方內容。

## 歌詞與封面

| 來源 | 說明 |
|---|---|
| [LRCLIB](https://lrclib.net/) | 開放的歌詞 API，預設使用 |
| QQ 音樂、魔鏡歌詞網 | **預設關閉**。不是公開的歌詞服務，使用條款通常不允許程式自動抓取；使用者在設定頁自己打開才會使用，責任自負 |
| [MusicBrainz](https://musicbrainz.org/)／[Cover Art Archive](https://coverartarchive.org/) | 純音樂檔沒有內嵌封面時，用來找專輯封面 |

歌詞與專輯封面的著作權屬於原權利人。

## 參考過的開源專案

下列專案啟發了部分功能的做法（本專案是依其想法自行實作，並用自己的資料重新量測調整，沒有複製其程式碼）：

- [karaoke-gen](https://github.com/nomadkaraoke/karaoke-gen)（MIT）：主唱／和聲再分離、對齊時間的可疑訊號、量測人工修改的方法
- karaoke-video-maker（MIT）：倒數燈對準拍點、壓製前的字形檢查
- karaoke-jp：對齊時在最後一個字後面補 `<star>` 的做法

## 開發用的工具（不在本專案裡）

作者開發時使用的前端設計技能 [impeccable](https://github.com/pbakaus/impeccable)（Apache 2.0）**沒有放在本專案裡**；
需要的開發者請自行從官方安裝。
