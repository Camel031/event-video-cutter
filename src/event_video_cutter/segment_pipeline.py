"""End-to-end processing of a single segment: cut, grade, render, fade."""
import os
import tempfile

from event_video_cutter import audio_post
from event_video_cutter.ffmpeg_fade import probe_duration, run_fade
from event_video_cutter.naming import sanitize_filename
from event_video_cutter.resolve_ops import (
    import_source,
    create_segment_timeline,
    copy_grade_to_timeline,
    render_timeline_h264,
)


def process_segment(
    handles,
    source_path: str,
    reference_item,
    in_frame: int,
    out_frame: int,
    name: str,
    out_dir: str,
    fade_seconds: float,
    audio: dict | None = None,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> str:
    """Cut [in_frame, out_frame] from source, grade it, render H.264, add fades.

    Returns the final output file path. Raises on any stage failure.
    """
    safe = sanitize_filename(name)
    item = import_source(handles, source_path)
    timeline = create_segment_timeline(handles, item, safe, in_frame, out_frame)
    copy_grade_to_timeline(reference_item, timeline)

    with tempfile.TemporaryDirectory() as tmp:
        graded = render_timeline_h264(handles, timeline, tmp, safe)
        duration = probe_duration(ffprobe, graded)
        final = os.path.join(out_dir, f"{safe}.mp4")
        if audio and audio.get("enabled"):
            # Two-pass: compressor + loudnorm to the YouTube target, fades folded
            # into the single apply encode (audio is encoded once).
            audio_post.run_normalized_render(
                ffmpeg, graded, final, duration, fade_seconds, audio
            )
        else:
            run_fade(ffmpeg, graded, final, duration, fade_seconds)
    return final
