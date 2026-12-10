# Keeps every Stemroom file on one drive, in one folder, with nothing on C:.
# Dot-source it in a PowerShell window before installing anything for Stemroom:
#     . D:\snubbyoke\stemroom\scripts\windows\env.ps1
# start.ps1 does this itself. The base folder is the one that holds this repository (whatever the
# repository folder is called):
#
#   D:\snubbyoke\
#     stemroom\ this repository (and stemroom\.venv, the Python environment)
#     data\     songs, stems, music videos, library, models   (STEMROOM_DATA)
#     tools\    portable uv.exe, deno.exe, ffmpeg.exe, ffprobe.exe; PortableGit in tools\git
#     python\   the Python that uv installs
#     cache\    download and compile caches (uv, pip, deno, yt-dlp, Hugging Face, MIOpen, numba)
#     tmp\      temporary files
#
# Only the AMD graphics driver, Windows itself and anything installed with a normal installer
# (Claude Code, for example) stay on C:.

$App = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path   # this repository
$Base = Split-Path $App -Parent
$Cache = Join-Path $Base 'cache'
foreach ($d in 'data', 'tools', 'python', 'cache', 'tmp') {
    New-Item -ItemType Directory -Force -Path (Join-Path $Base $d) | Out-Null
}

$env:STEMROOM_DATA = Join-Path $Base 'data'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Base 'python'
# Download caches: keep ones already set (e.g. a shared D:\cache), otherwise use cache\.
if (-not $env:UV_CACHE_DIR) { $env:UV_CACHE_DIR = Join-Path $Cache 'uv' }
if (-not $env:PIP_CACHE_DIR) { $env:PIP_CACHE_DIR = Join-Path $Cache 'pip' }
if (-not $env:HF_HOME) { $env:HF_HOME = Join-Path $Cache 'huggingface' }
$env:DENO_DIR = Join-Path $Cache 'deno'
$env:XDG_CACHE_HOME = $Cache                       # yt-dlp
$env:MIOPEN_USER_DB_PATH = Join-Path $Cache 'miopen'
$env:MIOPEN_CUSTOM_CACHE_DIR = Join-Path $Cache 'miopen'
$env:NUMBA_CACHE_DIR = Join-Path $Cache 'numba'    # librosa
$env:TEMP = Join-Path $Base 'tmp'
$env:TMP = $env:TEMP

# RX 9070 cards: avoid GPU resets in hipBLASLt (see CLAUDE.pc.md).
$env:TORCH_BLAS_PREFER_HIPBLASLT = '0'
$env:PYTHONUTF8 = '1'

$tools = Join-Path $Base 'tools'
$env:PATH = "$tools;$(Join-Path $tools 'git\cmd');$env:PATH"

Write-Host "Stemroom folder: $Base"
