"""Parallel chunked proxy transcode: keyframe-aligned chunks, encoded concurrently."""
import logging
import os
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from event_video_cutter.proxy_transcode import build_proxy_command, probe_video_info

logger = logging.getLogger("event_video_cutter.proxy")


class ParallelProxyError(Exception):
    """Base for recoverable parallel-proxy failures (caller falls back to single-pass)."""


class NoParallelBenefit(ParallelProxyError):
    """Too few keyframes/chunks to split usefully, or the source is not clean CFR."""


class ChunkFailed(ParallelProxyError):
    """A chunk's ffmpeg exited non-zero."""


class FrameCountMismatch(ParallelProxyError):
    """The concatenated proxy frame count does not match the source."""


class FrameCountUnavailable(ParallelProxyError):
    """ffprobe did not return a numeric frame count for a stream."""


def list_keyframes(ffprobe: str, src: str) -> list:
    """Return sorted keyframe presentation times (seconds). MP4 uses the stss index."""
    result = subprocess.run(
        [
            ffprobe, "-v", "error", "-select_streams", "v:0",
            "-show_packets", "-show_entries", "packet=pts_time,flags",
            "-of", "csv=p=0", src,
        ],
        check=True, capture_output=True, text=True,
    )
    times = []
    for line in result.stdout.splitlines():
        parts = line.split(",")
        if len(parts) < 2:
            continue
        pts, flags = parts[0], parts[1]
        if "K" in flags:
            try:
                times.append(float(pts))
            except ValueError:
                continue
    return sorted(times)


def count_video_frames(ffprobe: str, path: str) -> int:
    """Count coded video frames via packet count (no decode; index-based for MP4)."""
    result = subprocess.run(
        [
            ffprobe, "-v", "error", "-select_streams", "v:0",
            "-count_packets", "-show_entries", "stream=nb_read_packets",
            "-of", "default=nokey=1:noprint_wrappers=1", path,
        ],
        check=True, capture_output=True, text=True,
    )
    out = result.stdout.strip()
    try:
        return int(out)
    except ValueError:
        raise FrameCountUnavailable(
            f"ffprobe returned non-numeric frame count {out!r} for {path!r}"
        )


def plan_chunks(keyframe_times: list, total_frames: int, fps: float,
                n_chunks: int) -> list:
    """Split [0, total_frames) into <=n_chunks contiguous keyframe-aligned chunks.

    Each chunk starts on a real keyframe so its decode begins with no discarded
    frames; start_number = round(start_time*fps) (exact for CFR). Returns a single
    full-range chunk when there are too few keyframes to split usefully.
    """
    if n_chunks <= 1 or total_frames <= 0 or not keyframe_times:
        return [{"start_time": 0.0, "frame_count": total_frames, "start_number": 0}]
    kfs = sorted(set(keyframe_times))
    duration = total_frames / fps
    boundaries = [0.0]
    for k in range(1, n_chunks):
        target = k * duration / n_chunks
        kf = min(kfs, key=lambda x: abs(x - target))
        if kf > boundaries[-1] + 1e-6 and kf < duration - 1e-6:
            boundaries.append(kf)
    chunks = []
    for i, start_t in enumerate(boundaries):
        start_number = round(start_t * fps)
        end_number = (
            round(boundaries[i + 1] * fps) if i + 1 < len(boundaries) else total_frames
        )
        frame_count = end_number - start_number
        if frame_count > 0:
            chunks.append({
                "start_time": start_t,
                "frame_count": frame_count,
                "start_number": start_number,
            })
    if len(chunks) < n_chunks:
        logger.info(
            "plan_chunks: %d chunk(s) from %d requested (keyframes clustered)",
            len(chunks), n_chunks,
        )
    return chunks


def build_finalize_command(ffmpeg: str, list_path: str, src: str, dst: str) -> list:
    """Concat the video-only chunks (copy) and add one continuous audio track.

    Video comes from the chunk list (input 0, stream-copied so it stays
    frame-exact); audio is encoded once from the original source (input 1), which
    avoids any per-chunk audio truncation drifting across the concat seam.
    """
    return [
        ffmpeg, "-y",
        "-f", "concat", "-safe", "0", "-i", list_path,
        "-i", src,
        "-map", "0:v:0", "-map", "1:a:0?",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", dst,
    ]


def run_parallel_proxy(
    ffmpeg: str,
    src: str,
    dst: str,
    height: int = 720,
    font_path: str = "C:/Windows/Fonts/consola.ttf",
    video_codec: str = "libx264",
    ffprobe: str = "ffprobe",
    n_workers: int = 2,
    progress_cb: Optional[Callable[[int], None]] = None,
) -> None:
    """Encode the proxy as keyframe-aligned chunks in parallel, concat, verify.

    Raises a ParallelProxyError subclass on any recoverable failure so the caller
    can fall back to the single-pass path; never leaves a wrong-length proxy.
    """
    from event_video_cutter.ffmpeg_fade import probe_duration

    duration = probe_duration(ffprobe, src)
    fps = probe_video_info(ffprobe, src)["fps"]
    total_frames = count_video_frames(ffprobe, src)
    # Chunk frame indexing assumes constant frame rate (start_number =
    # round(time*fps)). If the packet count diverges from duration*fps the
    # source is VFR / irregular, so refuse to parallelize and let the caller
    # fall back to the proven single-pass encode.
    if abs(total_frames - round(duration * fps)) > 2:
        raise NoParallelBenefit(
            f"source not clean CFR (packets={total_frames}, "
            f"duration*fps={round(duration * fps)}); using single-pass"
        )
    keyframes = list_keyframes(ffprobe, src)
    chunks = plan_chunks(keyframes, total_frames, fps, n_workers)
    if len(chunks) <= 1:
        raise NoParallelBenefit("not enough keyframes to split into parallel chunks")

    done: dict = {}
    lock = threading.Lock()

    with tempfile.TemporaryDirectory() as tmp:
        paths = [os.path.join(tmp, f"chunk_{i}.mp4") for i in range(len(chunks))]

        def run_chunk(i: int) -> None:
            c = chunks[i]
            # Video-only chunk: audio is added once, continuously, by the
            # finalize step (no per-chunk audio to drift across the seam).
            cmd = build_proxy_command(
                ffmpeg, src, paths[i], height, font_path, video_codec,
                start_number=c["start_number"], seek=c["start_time"],
                frames=c["frame_count"], with_audio=False,
            )
            cmd = cmd[:-1] + ["-progress", "pipe:1", "-nostats"] + cmd[-1:]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    line = line.strip()
                    if not line.startswith("out_time_us="):
                        continue
                    try:
                        out_time_us = int(line.split("=", 1)[1])
                    except ValueError:
                        continue
                    with lock:
                        done[i] = out_time_us / 1_000_000
                        if progress_cb is not None and duration > 0:
                            pct = min(int(sum(done.values()) / duration * 100), 100)
                            # A failing progress callback must not abort the chunk
                            # (it would leave ffmpeg un-waited / orphaned).
                            try:
                                progress_cb(pct)
                            except Exception:
                                logger.warning(
                                    "progress callback failed", exc_info=True
                                )
            finally:
                # Always reap the process so it cannot keep writing into the
                # temp dir after this thread (and the dir) goes away.
                proc.wait()
            if proc.returncode != 0:
                raise ChunkFailed(f"chunk {i} ffmpeg exited {proc.returncode}")

        with ThreadPoolExecutor(max_workers=n_workers) as ex:
            for fut in [ex.submit(run_chunk, i) for i in range(len(chunks))]:
                fut.result()  # propagate the first chunk failure

        list_path = os.path.join(tmp, "list.txt")
        with open(list_path, "w", encoding="utf-8") as fh:
            for p in paths:
                fh.write(f"file '{p.replace(chr(92), '/')}'\n")
        subprocess.run(build_finalize_command(ffmpeg, list_path, src, dst), check=True)

        out_frames = count_video_frames(ffprobe, dst)
        if out_frames != total_frames:
            raise FrameCountMismatch(
                f"proxy has {out_frames} frames, source has {total_frames}"
            )

    if progress_cb is not None:
        try:
            progress_cb(100)
        except Exception:
            logger.warning("progress callback failed", exc_info=True)
