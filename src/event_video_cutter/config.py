"""Environment configuration for Resolve scripting and ffmpeg."""
import os
from pathlib import Path

# DaVinci Resolve scripting API locations on Windows (fixed install paths).
RESOLVE_SCRIPT_API = Path(
    os.environ.get(
        "RESOLVE_SCRIPT_API",
        r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting",
    )
)
RESOLVE_SCRIPT_LIB = Path(
    os.environ.get(
        "RESOLVE_SCRIPT_LIB",
        r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll",
    )
)
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")

# Proxy transcode video codec. libx264 (CPU) is the portable default; set
# PROXY_VIDEO_CODEC=h264_nvenc on a machine with an NVIDIA GPU for a large
# speedup (the proxy is only for browser annotation, so quality is non-critical).
PROXY_VIDEO_CODEC = os.environ.get("PROXY_VIDEO_CODEC", "libx264")

# Parallel chunked proxy transcode. >1 splits a long source into keyframe-aligned
# chunks encoded concurrently (falls back to single-pass on any problem). Default
# 1 (off) for portability; start_console.ps1 raises it on this multi-core box.
PROXY_PARALLEL_WORKERS = int(os.environ.get("PROXY_PARALLEL_WORKERS", "1"))
# Only chunk sources at least this long (seconds); short clips don't benefit.
PROXY_CHUNK_MIN_SECONDS = float(os.environ.get("PROXY_CHUNK_MIN_SECONDS", "600"))

# Cloudflare R2 (S3-compatible) credentials and annotation service URL.
# All read from the environment; never hard-code secrets.
R2_ACCOUNT_ID = os.environ.get("R2_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "")
R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "")
R2_BUCKET = os.environ.get("R2_BUCKET", "event-video-cutter-proxy")
CLOUD_BASE_URL = os.environ.get("CLOUD_BASE_URL", "")

# Where finished segment renders are written. Defaults to an "output" folder
# next to wherever the console is launched.
OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "output")

# Minimum free space (GB) required on the output drive before a batch render.
MIN_FREE_GB = float(os.environ.get("MIN_FREE_GB", "10"))

# DaVinci Resolve Deliver render preset applied to every batch-output segment.
# Loaded by name via Project.LoadRenderPreset; must already exist in the operator's
# Resolve. Empty means "use the project's current Deliver settings".
RENDER_PRESET = os.environ.get("RENDER_PRESET", "")


def inject_resolve_modules_path() -> None:
    """Prepend the Resolve Modules folder to sys.path so DaVinciResolveScript imports."""
    import sys

    modules = str(RESOLVE_SCRIPT_API / "Modules")
    if modules not in sys.path:
        sys.path.insert(0, modules)
    os.environ.setdefault("RESOLVE_SCRIPT_API", str(RESOLVE_SCRIPT_API))
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", str(RESOLVE_SCRIPT_LIB))
