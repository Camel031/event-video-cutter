"""Build and run ffmpeg commands that produce a burn-in-timecode proxy."""
import logging
import subprocess
from typing import Callable, Optional

logger = logging.getLogger("event_video_cutter.proxy")


def build_proxy_command(
    ffmpeg: str,
    src: str,
    dst: str,
    height: int = 720,
    font_path: str = "C:/Windows/Fonts/consola.ttf",
    video_codec: str = "libx264",
    start_number: int = 0,
    seek: Optional[float] = None,
    frames: Optional[int] = None,
    with_audio: bool = True,
) -> list[str]:
    """Build ffmpeg argv for a height-p proxy with a burned-in frame counter.

    Keeps source fps so the burned-in frame number equals the source frame index,
    letting an annotator map a paused frame straight back to a cut point. Defaults
    to libx264 for portability; pass video_codec="h264_nvenc" in a desktop session.

    start_number offsets the burned-in counter so a chunk that starts at source
    frame S shows S (since -ss lands on a keyframe and %{n} restarts at 0). seek
    (-ss before -i) and frames (-frames:v) bound a chunk for parallel encoding.
    with_audio=False (video-only) is used for parallel chunks, whose audio is
    supplied as one continuous stream by the finalize/mux step instead, so there
    is no per-chunk audio truncation to drift across the concat seam.
    """
    # drawtext needs the Windows drive colon escaped.
    font = font_path.replace(":", "\\:")
    draw = (
        f"drawtext=fontfile='{font}':text='%{{n}}':start_number={start_number}:"
        f"x=20:y=20:fontsize=48:fontcolor=yellow:box=1:boxcolor=black@0.6"
    )
    vf = f"scale=-2:{height},{draw}"
    quality = ["-cq", "23"] if "nvenc" in video_codec else ["-crf", "23"]
    seek_args = ["-ss", str(seek)] if seek is not None else []
    frame_args = ["-frames:v", str(frames)] if frames is not None else []
    audio_args = ["-c:a", "aac", "-b:a", "192k"] if with_audio else ["-an"]
    return [
        ffmpeg,
        "-y",
        *seek_args,
        "-i",
        src,
        "-vf",
        vf,
        "-c:v",
        video_codec,
        *quality,
        # Source footage is 10-bit 4:2:2; browsers only decode 8-bit 4:2:0
        # H.264, so down-convert the proxy to yuv420p for playback.
        "-pix_fmt",
        "yuv420p",
        *audio_args,
        *frame_args,
        # Move the moov atom to the front so the browser annotation tool can
        # stream the proxy over HTTP Range without stalling at readyState 0.
        "-movflags",
        "+faststart",
        dst,
    ]


def probe_video_info(ffprobe: str, path: str) -> dict:
    """Return {'width', 'height', 'fps'} for the first video stream."""
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = result.stdout.strip().splitlines()
    if len(lines) < 3 or "/" not in lines[2]:
        raise ValueError(
            f"unexpected ffprobe stream output for {path!r}: {result.stdout!r}"
        )
    width_s, height_s, rate_s = lines[0], lines[1], lines[2]
    num, den = rate_s.split("/")
    return {
        "width": int(width_s),
        "height": int(height_s),
        "fps": float(num) / float(den),
    }


def percent_from_progress(out_time_us: int, total_us: int) -> int:
    """Clamp (out_time_us/total_us)*100 to an int in [0,100]; total_us<=0 -> 0."""
    if total_us <= 0:
        return 0
    percent = int(out_time_us / total_us * 100)
    if percent < 0:
        return 0
    if percent > 100:
        return 100
    return percent


def run_proxy(
    ffmpeg: str,
    src: str,
    dst: str,
    height: int = 720,
    font_path: str = "C:/Windows/Fonts/consola.ttf",
    video_codec: str = "libx264",
    ffprobe: str = "ffprobe",
    progress_cb: Optional[Callable[[int], None]] = None,
    parallel_workers: int = 1,
    chunk_min_seconds: float = 600.0,
) -> None:
    """Execute the proxy transcode, raising CalledProcessError on failure.

    When progress_cb is given, probe the source duration first and stream
    ffmpeg's -progress output, reporting integer percent (0-100) as it encodes.

    With parallel_workers > 1 and a source at least chunk_min_seconds long, the
    proxy is built as keyframe-aligned chunks encoded in parallel; any failure
    there falls back to the single-pass path below (so it is never wrong, only
    possibly as slow as single-pass).
    """
    cmd = build_proxy_command(ffmpeg, src, dst, height, font_path, video_codec)
    if progress_cb is None:
        subprocess.run(cmd, check=True)
        return

    # Probe the source duration once (guarded) and reuse it for both the
    # parallel-threshold decision and the single-pass progress total. If it
    # can't be probed, fall back to a plain blocking encode without progress.
    from event_video_cutter.ffmpeg_fade import probe_duration

    try:
        duration = probe_duration(ffprobe, src)
    except Exception:
        logger.warning(
            "could not probe duration; encoding single-pass without progress",
            exc_info=True,
        )
        subprocess.run(cmd, check=True)
        return

    if parallel_workers > 1 and duration >= chunk_min_seconds:
        from event_video_cutter import parallel_proxy

        try:
            parallel_proxy.run_parallel_proxy(
                ffmpeg, src, dst, height, font_path, video_codec,
                ffprobe, parallel_workers, progress_cb,
            )
            return
        except parallel_proxy.ParallelProxyError:
            logger.warning(
                "parallel proxy failed; falling back to single-pass", exc_info=True
            )
        except Exception:
            logger.warning(
                "parallel proxy errored; falling back to single-pass", exc_info=True
            )

    total_us = int(duration * 1_000_000)
    # Insert the progress flags immediately before the dst (last element).
    progress_cmd = cmd[:-1] + ["-progress", "pipe:1", "-nostats"] + cmd[-1:]
    proc = subprocess.Popen(
        progress_cmd,
        stdout=subprocess.PIPE,
        text=True,
    )
    last_percent = -1
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("out_time_us="):
                value = line.split("=", 1)[1]
                try:
                    out_time_us = int(value)
                except ValueError:
                    continue
                percent = percent_from_progress(out_time_us, total_us)
                if percent != last_percent:
                    last_percent = percent
                    progress_cb(percent)
    finally:
        proc.wait()
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd)
    progress_cb(100)
