# KTV-Studio | KTV Video Maker

[繁體中文](README.md) | **English**

A karaoke (KTV) video maker that runs **offline on your own PC**. It turns a music file, a video file or an online video link into a karaoke video with **two switchable audio tracks (backing track / original)** and **word-by-word colour-changing lyrics**.

It is not an online service and needs no account. Apart from looking up lyrics and downloading the AI models the first time, everything runs offline.

> **The Web UI is available in English.** Use the language menu at the top right of any page (繁體中文 / English). The choice is remembered by your browser.

---

## Status

| Mode | Status |
|---|---|
| ⚡ **Mode 1**: Fast dual-track (no subtitles burned in) | ✅ **Available** |
| 🎤 **Mode 2**: Full karaoke with word-by-word lyrics | ✅ **Available** |
| 🖥️ **Web UI** | ✅ **Available** (five pages: Make / Style / Lyric timeline / Batch queue / Settings) |
| 🔗 **Online video links** | ✅ **Available** (install `yt-dlp` with one click in Settings) |

Mode 1 passed a listening test: switching between the two tracks gives **no audible volume jump**.
Mode 2 works with video sources and with **audio-only sources** (a background is built from the album cover automatically).

### Measured times (5 min 03 s song / RTX 3050 8 GB)

| Case | Total time |
|---|---|
| Mode 1 (Fast level) | about 56 s |
| Mode 1 (Balanced level, default) | about 82 s |
| **Mode 2 (Balanced level)** | **about 127 s** |
| Mode 2 (Flagship level) | about 9 min ← 88% of it in S3 |

**S3 vocal separation: three performance levels**

| Level | Model | SDR | Time | Peak VRAM |
|---|---|---|---|---|
| Fast | HTDemucs v4 | 9.0 | 32.5 s | 0.80 GB |
| Balanced (default) | Mel-Band RoFormer | 12.6 | 58.8 s | 3.68 GB |
| Flagship | BS-RoFormer | 12.98 | **473 s** | 3.05 GB |

> ⚠️ **Flagship does not "use more graphics memory" — it spends 8× the time for 3% more SDR.** It actually uses less memory than Balanced.
> It suits a single song you care about and are willing to wait for, **not batches**.

**Without an NVIDIA graphics card (everything on the CPU, Balanced level)**

| Computer | Case | Total time |
|---|---|---|
| Laptop, Core Ultra 5 125H / 16 GB RAM | Mode 1, one pop song | about 12–18 min |
| Same | **Mode 2, one pop song** | **about 19 min** ← 70% of it is vocal separation |

> Roughly 9× the time with a graphics card; the Fast level is about 3× (some vocals remain in the backing track).
> 16 GB of RAM is enough, but close other large programs while it works.

Re-render after fine-tuning (`--render-only`): **0.7 s**. Re-render after changing only the background: **28 s**.

---

## Installation

Requires **Windows 10 / 11**. An NVIDIA graphics card is optional — it works without one, but the AI steps are much slower.

1. **Download**: get the latest `Source code (zip)` from [Releases](https://github.com/aiforme1225/ktv-studio/releases)
   (or press the green **Code → Download ZIP** on the project page), about 2 MB
2. **Unzip** it to a folder you can find again, e.g. `D:\KTV`
   - Avoid folders synced by OneDrive / Google Drive (the workspace gets large and syncing is slow)
3. **Double-click `ktv-studio.bat`** in that folder
   - If Windows shows "Windows protected your PC", choose **More info → Run anyway** (Windows asks this for any downloaded file)
   - The first time, it asks whether to install [uv](https://docs.astral.sh/uv/) (the official tool that prepares Python;
     it goes into your user folder and needs no administrator rights). Press Y
   - It then prepares Python 3.12 and all packages: **about 5.5 GB with an NVIDIA card, about 2 GB without**
     (detected automatically — without a card it skips the GPU build of PyTorch). This takes a while
   - When ready, the web page opens automatically (http://127.0.0.1:8756)
4. In the web page, go to **Settings → Environment check** and press **"Install all"**: the ticked items are downloaded or installed one by one, with progress shown

| Item | Required? | Size | Notes |
|---|---|---|---|
| ffmpeg (video processing) | **Required** | about 90 MB | Installed with winget if available (pressing the button = accepting the winget and ffmpeg licence terms); otherwise downloaded into the project's `tools` folder |
| Visual C++ runtime | **Required** | about 25 MB | Free Microsoft component; most computers already have it |
| Subtitle preview component | **Required** | about 8 MB | Usually already downloaded on first launch |
| Subtitle fonts | Recommended | about 210 MB | Works without them, just fewer font choices |
| AI models (vocal separation, word alignment) | Recommended | about 2.1 GB | If not downloaded now, they download on the first job |
| yt-dlp (online video download) | Optional | about 18 MB | Only needed for YouTube and other links |
| AI transcription model | Optional | about 1.6 GB | Only needed when no lyrics are found and you use AI transcription |
| World scenery + Taiwan scenery photos | Optional | about 1.1 GB | Slideshow backgrounds for audio-only songs |

From then on, just double-click `ktv-studio.bat` each time; closing that black window stops the program.

> Command-line users: `uv run python scripts/setup_env.py` (the same checks and installs; `--check` only checks, `--yes` answers yes to everything).
> Developers can also `git clone https://github.com/aiforme1225/ktv-studio.git`; the remaining steps are the same.

### Updating

Settings → **Version & updates** → **🔄 Check for new version**. If there is a new version, its changes are listed; press "Update to latest".
After updating, close the server window and double-click `ktv-studio.bat` again — new packages are prepared then.

- If you unzipped a ZIP: the latest GitHub Release is downloaded over the program files. **Your workspace, videos, models, fonts, custom themes and settings are not touched**
- If you used git clone: same as `git pull --ff-only`; if you changed program files yourself, it won't update and tells you why
- It won't update while a song is being made

---

## Using the Web UI

Double-click **`ktv-studio.bat`** — it restores the environment, downloads the front-end files on first run,
starts the server and opens your browser (http://127.0.0.1:8756).

The Make page can do everything the CLI can: choose files (or a whole folder), mode and performance level, lyrics source,
subtitle style, karaoke effects and output settings, with a live preview and the nine-step progress on the right.

> **Choosing files browses folders on the server; nothing is uploaded.** The server is your own computer —
> browsers don't give web pages absolute paths for security reasons, and uploading a multi-GB folder just so the
> back end can read files that are already next to it makes no sense. The server only listens on `127.0.0.1`, not your local network.

---

## Using the command line

```bash
# One song
uv run python -m app.cli --input "D:/Songs/some song.mp4" --mode fast

# A whole folder as a batch (subfolders are scanned too)
uv run python -m app.cli --input "D:/MV folder" --mode fast

# Batch + your own lyrics: put each lyrics file next to its media file with the same name
#   D:/Playlist/some song.mp4  +  D:/Playlist/some song.lrc
#   D:/Playlist/another.mp3    +  D:/Playlist/another.txt
uv run python -m app.cli --input "D:/Playlist" --mode full --lyrics-source manual

# Full karaoke with word-by-word lyrics (Mode 2)
uv run python -m app.cli --input "D:/Songs/some song.mp3" --mode full

# No lyrics found online: let AI transcribe the separated vocals
uv run python -m app.cli --input "..." --mode full --lyrics-source asr

# Use your own lyrics file
uv run python -m app.cli --input "..." --mode full   --lyrics-source manual --lyrics-file "lyrics/some song.txt"

# Online video links (YouTube, Bilibili… anything yt-dlp supports)
uv run python -m app.cli --input "https://www.youtube.com/watch?v=XXXX" --mode full

# Force CPU (no graphics memory used; about 9× slower at the Balanced level — see "Without an NVIDIA graphics card" above)
uv run python -m app.cli --input "..." --device cpu

# Taiwanese songs ★must be set manually, or put the file in a folder whose name contains 台語★
uv run python -m app.cli --input "..." --language nan

# Background for audio-only sources: gentle motion / still / your own image or video
uv run python -m app.cli --input "..." --background motion
uv run python -m app.cli --input "..." --background "D:/Backgrounds/night.jpg"

# The original video already has lyrics burned in: cover them so they don't clash with the karaoke text
uv run python -m app.cli --input "..." --mode full --hardsub band

# Re-render only, skipping all AI steps
uv run python -m app.cli --render-only "Artist_Title" --container mp4
```

All options: `uv run python -m app.cli --help` (the help text is in Chinese).

---

## Playing the result

**The result is a dual-track MKV. Use a player that can switch audio tracks to hear the backing track.**

| Player | Switching tracks |
|---|---|
| ✅ PotPlayer | Press `L`, or right-click → Audio → Select audio track |
| ✅ VLC | Menu → Audio → Audio Track |
| ✅ mpv / MPC-HC | Press `#` |
| ❌ Windows "Movies & TV" | Not supported |
| ⚠️ Phone players, TV boxes | Usually play only the first track (backing) |

Track 1 is the backing track (plays by default); Track 2 is the original audio (**a bit-exact copy, fully lossless**).

---

## Matching lyrics in a batch

Give each **lyrics file the same name as its media file, in the same folder**, then add the whole folder:

```
D:/Playlist/
├─ some song.mp4
├─ some song.lrc      ← used for some song.mp4
├─ another.mp3
└─ another.txt        ← used for another.mp3
```

| Extension | Timestamps? | Alignment quality |
|---|---|---|
| **`.lrc`** | ✅ per line | **Best** — the model only has to find a few words in a 3–6 s window |
| `.srt` | ✅ per line | Same as above |
| `.txt` | ❌ | Worse — it has to find hundreds of words across the whole song, and one mistake throws off the rest |

If several extensions exist for the same name, the order above wins. Names like `some song.mp4.lrc` also work.

**A song with no lyrics fails on its own without stopping the batch**; the error is logged to `logs/failures.jsonl`.
To have it handled automatically, use `--lyrics-source auto` (search online) or `asr` (AI transcription).

> ⚠️ **Don't use `--lyrics-file` in a batch** — every song would get the same lyrics.
> The tool blocks this, because the mistake raises no error: it just produces a normal-looking video
> with completely wrong words.

---

## Things that affect the result

**Taiwanese must be set manually with `--language nan`**
Whisper has no Taiwanese language tag, so `auto` always detects Mandarin and never picks the Taiwanese model. File or folder names containing 台語／臺語／閩南／Taigi are detected automatically, but don't rely on it.

**If it was interrupted, just run it again**
Resuming is the default and continues from the right step. **Don't delete the workspace to start over** — that redoes minutes of vocal separation for nothing. Add `--no-resume` only if you really want to redo the whole song.

**Use `--render-only` to change only the format or subtitle style**
It skips every AI step and finishes in 0.7 s.

**Existing outputs are skipped by default**
This lets an interrupted batch resume safely. Add `--overwrite` to replace them.

**One failed song doesn't stop the batch**
The failure is written to `job.json` with the reason, and the rest carry on.

---

## Where files go

The folder names are in Chinese:

```
AI模型/          AI model weights (not in git, 15–40 GB)
專案工作區/       Workspace: intermediate files for each song (not in git)
  <Artist_Title>/
    job.json           nine-step state machine
    instrumental.flac  ★the key to re-rendering without redoing AI; don't delete it★
    vocals.flac        deleted automatically after rendering
輸出/            Final videos (not in git)
config.yaml      Settings; machine-specific overrides go in config.local.yaml
```

A finished song keeps about **46 MB** (84 MB with `keep_source: true`).

---

## Licence and permitted use

- The code is under the **[MIT licence](LICENSE)**. Models, packages, fonts, photos, ffmpeg and other parts downloaded at run time have their own licences,
  listed in **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**
- ⚠️ **The following three are "non-commercial" licences.** Personal use is fine; if you want to make money from the videos (YouTube monetisation, playing them in a business, etc.), check first:
  - **Word alignment model (MMS-300m)**: CC BY-NC 4.0, **used at all three performance levels** (tap alignment builds on it too)
  - **Vocal separation at the Fast level** loads the `diffq` package: CC BY-NC 4.0
  - **Duet part-detection model** (only when "This is a duet" is ticked): CC BY-NC-SA 4.0
- Several UVR community weights, such as the Flagship vocal separation model, **state no licence**; check before commercial use
- This tool is only for making karaoke videos from **music you legally own**, **not for infringing distribution**.
  The videos contain the song and lyrics, and audio-only songs may automatically get the **album cover**; their copyright belongs to the rights holders
- When **downloading online videos** (YouTube etc.), follow that site's terms of use and copyright law
- `字型/` (fonts) only contains fonts whose licences, such as SIL OFL, clearly allow redistribution. Fonts you add yourself are your own responsibility
- Online lyrics sources: **LRCLIB** is an open lyrics API and is used by default. **QQ Music and Mojim are off by default** —
  their terms usually don't allow automated scraping; you can turn them on yourself under Settings → Making preferences, at your own risk
- The software is provided "as is", without warranty of any kind (see LICENSE); nothing here is legal advice

---

## Support the project

**Every feature is free. Sponsoring is just a kind gesture and doesn't affect any feature.** If this tool helped you make a karaoke video you love, feel free to buy me a coffee:

- 🌏 International: [Ko-fi](https://ko-fi.com/aiforme1225)
- 🇹🇼 Taiwan: [Portaly](https://portaly.cc/aiforme1225/support)

---

## Documentation

The full guide is inside the app: click **Help** at the top right of any page (18 chapters, Chinese and English).
