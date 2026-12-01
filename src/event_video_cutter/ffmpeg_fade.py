"""Build and run ffmpeg commands that add fade-in/out to a finished segment."""
import subprocess

from event_video_cutter import procutil


def video_fade_filter(duration_seconds: float, fade_seconds: float) -> str:
    """Return the ffmpeg -vf string for symmetric fade-in/out."""
    out_start = duration_seconds - fade_seconds
    return f"fade=t=in:st=0:d={fade_seconds},fade=t=out:st={out_start}:d={fade_seconds}"


def audio_fade_filter(duration_seconds: float, fade_seconds: float) -> str:
    """Return the ffmpeg -af string for symmetric afade-in/out."""
    out_start = duration_seconds - fade_seconds
    return f"afade=t=in:st=0:d={fade_seconds},afade=t=out:st={out_start}:d={fade_seconds}"


def quality_flags(video_codec: str) -> list[str]:
    """Encoder quality flags: constant-quality for NVENC, CRF for libx264."""
    return ["-cq", "19"] if "nvenc" in video_codec else ["-crf", "18"]


def build_fade_command(
    ffmpeg: str,
    src: str,
    dst: str,
    duration_seconds: float,
    fade_seconds: float,
    video_codec: str = "libx264",
) -> list[str]:
    """Return an ffmpeg argv that adds symmetric video+audio fades.

    Defaults to libx264 for portability. NVENC (h264_nvenc) is faster but reports
    "No capable devices found" in non-interactive session contexts; callers running
    in an interactive desktop session may pass video_codec="h264_nvenc".
    """
    vf = video_fade_filter(duration_seconds, fade_seconds)
    af = audio_fade_filter(duration_seconds, fade_seconds)
    quality = quality_flags(video_codec)
    return [
        ffmpeg,
        "-y",
        "-i",
        src,
        "-vf",
        vf,
        "-af",
        af,
        "-c:v",
        video_codec,
        *quality,
        "-c:a",
        "aac",
        "-b:a",
        "256k",
        dst,
    ]


def run_fade(
    ffmpeg: str,
    src: str,
    dst: str,
    duration_seconds: float,
    fade_seconds: float,
) -> None:
    """Execute the fade command, raising CalledProcessError on failure (no silent swallow)."""
    cmd = build_fade_command(ffmpeg, src, dst, duration_seconds, fade_seconds)
    procutil.run(cmd, check=True)


def build_audio_fade_command(
    ffmpeg: str,
    src: str,
    dst: str,
    duration_seconds: float,
    fade_seconds: float,
) -> list[str]:
    """Audio-only fade: copy the (already preset-encoded) video through untouched
    with -c:v copy and apply only a symmetric audio fade. Used when Resolve has
    already rendered the video to its render preset, which must not be re-encoded.
    """
    af = audio_fade_filter(duration_seconds, fade_seconds)
    return [
        ffmpeg, "-y", "-i", src,
        "-c:v", "copy",
        "-af", af,
        "-c:a", "aac", "-b:a", "256k",
        dst,
    ]


def run_audio_fade(
    ffmpeg: str,
    src: str,
    dst: str,
    duration_seconds: float,
    fade_seconds: float,
) -> None:
    """Execute the audio-only fade command, raising CalledProcessError on failure."""
    cmd = build_audio_fade_command(ffmpeg, src, dst, duration_seconds, fade_seconds)
    subprocess.run(cmd, check=True)


def probe_duration(ffprobe: str, path: str) -> float:
    """Return media duration in seconds using ffprobe."""
    result = procutil.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(result.stdout.strip())
