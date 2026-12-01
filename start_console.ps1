# event_video_cutter operator console launcher.
# Sets the non-secret config, loads R2 credentials from r2_secret.local.ps1
# (which you create yourself from the .example and which is gitignored),
# then starts the console at http://127.0.0.1:<CONSOLE_PORT>.
# Usage: right-click -> "Run with PowerShell", or run  .\start_console.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Console port. 8088 avoids the port ranges Windows can reserve for Hyper-V, WSL
# or Docker (a bind there fails with WinError 10013).
$env:CONSOLE_PORT = "8088"

# Cloud annotation service (Worker URL): used for publish + pulling annotations.
$env:CLOUD_BASE_URL = "https://event-video-cutter-annotate.<your-subdomain>.workers.dev"
$env:R2_ACCOUNT_ID  = "<your-cloudflare-account-id>"
$env:R2_BUCKET      = "event-video-cutter-proxy"

# Name of a saved DaVinci Resolve render preset applied to every segment.
# Leave empty to use the Resolve project's current Deliver settings.
$env:RENDER_PRESET = ""

# Where batch-rendered segments are written.
$env:OUTPUT_DIR = Join-Path $PSScriptRoot "output"

# Proxy transcode encoder. Use h264_nvenc on an NVIDIA GPU (libx264 on a 3-hour
# 4K source takes about 2 hours; NVENC is several times faster).
# The proxy is only an annotation preview, so encoder quality is non-critical.
$env:PROXY_VIDEO_CODEC = "h264_nvenc"

# Parallel chunked proxy encoding (workers > 1) stalls on 4:2:2 10-bit HEVC
# sources, so single-pass is the default. See README, Limitations.
$env:PROXY_PARALLEL_WORKERS = "1"

# R2 access key + secret live in a separate, gitignored file you create.
$secretFile = Join-Path $PSScriptRoot "r2_secret.local.ps1"
if (Test-Path $secretFile) {
    . $secretFile
    Write-Host "Loaded R2 credentials from r2_secret.local.ps1" -ForegroundColor DarkGray
} else {
    Write-Warning "r2_secret.local.ps1 not found - proxy upload will fail until you create it (copy r2_secret.local.ps1.example)."
}

# Console login session secret (gitignored). Required: without it the console
# fails closed (refuses all requests). Set CONSOLE_ALLOW_OPEN=1 to run open in dev.
$loginSecret = Join-Path $PSScriptRoot "console_secret.local.ps1"
if (Test-Path $loginSecret) {
    . $loginSecret
    Write-Host "Loaded console session secret from console_secret.local.ps1" -ForegroundColor DarkGray
} elseif ($env:CONSOLE_ALLOW_OPEN -eq "1") {
    Write-Warning "console_secret.local.ps1 not found and CONSOLE_ALLOW_OPEN=1 - starting WITHOUT login (dev only)."
} else {
    throw "console_secret.local.ps1 not found - refusing to start unprotected. Create it (see README, Console login), or set CONSOLE_ALLOW_OPEN=1 for local dev."
}

Write-Host "Starting event_video_cutter console -> open http://127.0.0.1:$($env:CONSOLE_PORT)  (Ctrl+C to stop)" -ForegroundColor Green
py src\event_video_cutter\run_console.py
