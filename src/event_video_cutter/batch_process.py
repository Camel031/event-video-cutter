"""Pull-driven batch processing: turn cloud annotations into rendered segments."""
import hashlib
import json
import os
import shutil
from typing import Callable, Optional

from event_video_cutter.naming import sanitize_filename, dedupe_name
from event_video_cutter.segment_pipeline import process_segment


def check_free_space(out_dir: str, min_gb: float) -> None:
    """Raise RuntimeError if the output drive has less than min_gb free."""
    free_gb = shutil.disk_usage(out_dir).free / (1024 ** 3)
    if free_gb < min_gb:
        raise RuntimeError(
            f"Output drive low on space: {free_gb:.1f} GB free, "
            f"need at least {min_gb:.0f} GB"
        )


def segment_name(seg: dict) -> str:
    """Output base name from a segment's naming source."""
    if seg.get("name_source") == "rundown":
        no = seg.get("program_no")
        name = seg.get("program_name") or ""
        return f"{no}_{name}" if no else name
    return seg.get("custom_name") or ""


def segment_signature(segments: list) -> str:
    """Stable hash of the output-affecting fields of a segment set.

    Captures only what changes the rendered output: each segment's part, in/out
    frames, and resolved name. Category and note are annotation metadata that do
    not alter the cut, so they are excluded -- editing them must not mark the
    existing output as stale. Sorted, so reordering the input list yields the
    same signature.
    """
    rows = sorted(
        [
            seg.get("part_id") or "",
            int(seg["in_frame"]),
            int(seg["out_frame"]),
            segment_name(seg),
        ]
        for seg in segments
    )
    payload = json.dumps(rows, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def plan_outputs(segments: list, part_seq: Optional[dict] = None) -> list:
    """Sort by (part seq, in_frame), then assign sanitised, collision-free names.

    part_seq maps part_id -> display order. Segments whose part_id is missing or
    not in part_seq (e.g. a part deleted after the segment was made) sort after
    every known part, deterministically, rather than colliding at the front.
    Returns a list of (segment, unique_name) in render order.
    """
    def key(s):
        ps = (part_seq or {}).get(s.get("part_id"))
        # Unknown/deleted part ids sort deterministically after every known
        # part, instead of colliding at 0 with genuinely part-less segments.
        if ps is None:
            ps = float("inf")
        return (ps, s["in_frame"])

    ordered = sorted(segments, key=key)
    used: set[str] = set()
    planned = []
    for seg in ordered:
        name = dedupe_name(sanitize_filename(segment_name(seg)), used)
        used.add(name)
        planned.append((seg, name))
    return planned


def batch_process(
    handles,
    reference_item,
    segments: list,
    out_dir: str,
    fade_seconds: float,
    part_sources: dict,
    part_seq: Optional[dict] = None,
    audio: Optional[dict] = None,
    process_fn: Callable = process_segment,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    only_names: Optional[set] = None,
) -> list:
    """Render every segment from its part's source file.

    part_sources maps part_id -> source file path. A single failure is recorded
    but does not stop the batch. If only_names is given, only segments whose
    output name is in the set are rendered (used to retry failed segments).
    """
    results = []
    for seg, name in plan_outputs(segments, part_seq=part_seq):
        if only_names is not None and name not in only_names:
            continue
        src = part_sources.get(seg.get("part_id"))
        try:
            if not src:
                raise RuntimeError(
                    f"segment references unknown or deleted part "
                    f"{seg.get('part_id')!r} (no source file)"
                )
            out = process_fn(
                handles=handles,
                source_path=src,
                reference_item=reference_item,
                in_frame=int(seg["in_frame"]),
                out_frame=int(seg["out_frame"]),
                name=name,
                out_dir=out_dir,
                fade_seconds=fade_seconds,
                audio=audio,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
            )
            results.append({"name": name, "ok": True, "output": out})
        except Exception as e:
            results.append({"name": name, "ok": False, "error": str(e)})
    return results


_RUN_MARKER = ".batch_active"


def _clear_raws(raw_dir: str) -> None:
    """Delete leftover seg<NNNN> renders so a fresh run cannot mistake them for its own."""
    try:
        for n in os.listdir(raw_dir):
            if n.startswith("seg") and n.endswith(".mp4"):
                try:
                    os.remove(os.path.join(raw_dir, n))
                except OSError:
                    pass
    except OSError:
        pass


def batch_process_v2(
    *,
    handles,
    resolve_ops,
    audio_fn: Callable,
    reference_item,
    segments: list,
    out_dir: str,
    fade_seconds: float,
    part_sources: dict,
    fps: float,
    part_seq: Optional[dict] = None,
    audio: Optional[dict] = None,
    preset_name: str = "",
    only_names: Optional[set] = None,
    progress_cb: Optional[Callable] = None,
) -> list:
    """Model-2 batch render: queue every segment on one timeline (graded + Fusion
    fade + render preset, via resolve_ops.prepare_batch), then run each segment's
    audio pass the moment its render completes. Resolve renders on the GPU while
    audio_fn runs on the CPU, so they overlap. Per-segment failures are isolated.

    resolve_ops provides prepare_batch(handles, reference_item, planned, part_sources,
    target_dir, fps, fade_seconds, preset_name) -> jobs and render_jobs(handles, jobs,
    on_complete). audio_fn(job, out_dir, fade_seconds, audio) -> final output path.
    """
    raw_dir = os.path.join(out_dir, "_raw")
    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    # Stable 1-based plan index per segment -> raw seg<NNNN> filename.
    indexed = list(enumerate(plan_outputs(segments, part_seq=part_seq), 1))
    if only_names is not None:
        indexed = [(i, (s, n)) for i, (s, n) in indexed if n in only_names]
    total = len(indexed)

    # Crash-resume only CONTINUES an interrupted run. A full batch drops a marker when
    # it starts and removes it on clean completion, so a leftover marker means the
    # previous run died mid-way -- then reuse finished work (a kept final, or a leftover
    # raw that only needs its ffmpeg audio pass) and re-render only the rest. A
    # deliberate re-output finds no marker: it clears any stale renders and renders
    # everything fresh, so leftover raws never block it and a changed grade/transform is
    # always re-applied.
    full = only_names is None
    marker = os.path.join(raw_dir, _RUN_MARKER)
    resume = full and os.path.isfile(marker)
    if full and not resume:
        _clear_raws(raw_dir)
    if full:
        try:
            open(marker, "w").close()
        except OSError:
            pass

    results = []

    def run_audio(job, name):
        try:
            output = audio_fn(job, out_dir, fade_seconds, audio)
            results.append({"name": name, "ok": True, "output": output})
            # The final copies the raw's video stream, so keeping the raw would double
            # the disk a batch needs. A failed audio pass keeps it for retry/resume.
            raw = job.get("output")
            if raw and os.path.dirname(os.path.abspath(raw)) == os.path.abspath(raw_dir):
                try:
                    os.remove(raw)
                except OSError:
                    pass
        except Exception as e:
            results.append({"name": name, "ok": False, "error": str(e)})
        if progress_cb:
            progress_cb(len(results), total)

    pending = []  # [(index, seg, name)] still needing a Resolve render
    for i, (seg, name) in indexed:
        final = os.path.join(out_dir, f"{name}.mp4")
        raw = os.path.join(raw_dir, f"seg{i:04d}.mp4")
        if resume and os.path.isfile(final):
            results.append({"name": name, "ok": True, "output": final})
            if progress_cb:
                progress_cb(len(results), total)
        elif resume and os.path.isfile(raw):
            run_audio(
                {"output": raw, "name": name,
                 "src": part_sources.get(seg.get("part_id")),
                 "in_frame": int(seg["in_frame"]), "fps": fps},
                name,
            )
        else:
            pending.append((i, seg, name))

    if pending:
        pending_planned = [(seg, name) for _, seg, name in pending]
        index_by_name = {name: i for i, _, name in pending}
        jobs = resolve_ops.prepare_batch(
            handles, reference_item, pending_planned, part_sources,
            raw_dir, fps, fade_seconds, preset_name, index_by_name=index_by_name,
        )

        def on_complete(job):
            name = job["name"]
            if job.get("error"):
                results.append({"name": name, "ok": False, "error": str(job["error"])})
                if progress_cb:
                    progress_cb(len(results), total)
            else:
                run_audio(job, name)

        resolve_ops.render_jobs(handles, jobs, on_complete)

    # Clean completion: drop the marker so a later re-output renders fresh. A crash or
    # exception before this point leaves it, so the next trigger resumes.
    if full:
        try:
            os.remove(marker)
        except OSError:
            pass
    return results
