@echo off
REM ============================================================
REM  KTV video maker - launcher
REM
REM  *** THIS FILE MUST STAY PURE ASCII ***
REM  cmd.exe parses .bat files using the system ANSI codepage
REM  (cp950 on Traditional Chinese Windows), NOT UTF-8. Any
REM  non-ASCII byte here gets mis-decoded and can swallow the
REM  line structure itself - `set`, `REM` and `echo` then fail
REM  with "is not recognized as an internal or external command".
REM  `chcp 65001` does NOT fix that: it changes console OUTPUT,
REM  not how cmd reads this file.
REM
REM  So: this file only starts Python. All Chinese messages and
REM  all real logic live in app/web/launch.py, where the encoding
REM  is set explicitly.
REM ============================================================

chcp 65001 >nul
cd /d "%~dp0"

REM Must be set BEFORE any Python process starts; setting it after
REM `import torch` has no effect. See spec 9.1.3.
set PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

REM Bind to loopback only - no auth, and /api/browse lists the
REM local filesystem. Do not expose this to the LAN.
set KTV_HOST=127.0.0.1
if not defined KTV_PORT set KTV_PORT=8756

REM ---- uv: needed before anything else (it builds the Python 3.12
REM environment + packages from pyproject.toml on `uv run`).
REM Everything else (fonts, ffmpeg, yt-dlp, scenery photos) is installed
REM from the web UI: Settings page -> "environment check" card.
where uv >nul 2>nul
if not errorlevel 1 goto have_uv
REM installed earlier but not on this window's PATH yet
if exist "%USERPROFILE%\.local\bin\uv.exe" (
    set "PATH=%USERPROFILE%\.local\bin;%PATH%"
    goto have_uv
)
REM ask first (the Chinese prompt lives in the UTF-8 BOM .ps1, not here)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install_uv.ps1"
if errorlevel 1 goto uv_missing
set "PATH=%USERPROFILE%\.local\bin;%PATH%"

:have_uv
REM ---- PyTorch build: CUDA (~2.5 GB) only when an NVIDIA driver is present,
REM otherwise the CPU build (~200 MB). pyproject.toml has two conflicting
REM dependency groups: "cuda" (default) and "cpu". nvidia-smi ships with the
REM NVIDIA driver, so its presence is the test. Override: set KTV_TORCH=cpu|cuda
set "KTV_UV_GROUPS="
if /i "%KTV_TORCH%"=="cuda" goto groups_done
if /i "%KTV_TORCH%"=="cpu" goto use_cpu
where nvidia-smi >nul 2>nul
if not errorlevel 1 goto groups_done
:use_cpu
set "KTV_UV_GROUPS=--no-default-groups --group cpu"
set "KTV_TORCH=cpu"
:groups_done

echo Preparing the Python environment. The first run downloads the packages
echo (about 2 GB, or 5.5 GB with an NVIDIA graphics card). Please wait...
echo.

REM `uv run` restores the environment automatically before running.
uv run %KTV_UV_GROUPS% python -m app.web.launch %*

if errorlevel 1 (
    echo.
    echo [X] Startup failed. See the messages above.
    echo.
    pause
)
exit /b

:uv_missing
echo.
echo [X] uv is required. Install it from https://docs.astral.sh/uv/ and run this again.
echo.
pause
exit /b 1
