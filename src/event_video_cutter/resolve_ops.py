"""Resolve operations: import media, build timelines, grade, fade, queue renders."""
import os
import time
from typing import Any

from event_video_cutter import resolve_fade


def import_source(handles, file_path: str) -> Any:
    """Import a media file into the media pool, return its MediaPoolItem."""
    items = handles.media_pool.ImportMedia([file_path])
    if not items:
        raise RuntimeError(f"Failed to import {file_path}")
    return items[0]


def create_segment_timeline(
    handles, media_item, name: str, in_frame: int, out_frame: int
) -> Any:
    """Create a timeline holding exactly one segment [in_frame, out_frame]."""
    clip_info = {
        "mediaPoolItem": media_item,
        "startFrame": int(in_frame),
        "endFrame": int(out_frame),
    }
    timeline = handles.media_pool.CreateTimelineFromClips(name, [clip_info])
    if timeline is None:
        raise RuntimeError(f"Failed to create timeline {name}")
    return timeline


def get_timeline_video_items(timeline) -> list:
    """Return all video timeline items on track 1."""
    return timeline.GetItemListInTrack("video", 1)


def copy_grade_to_timeline(reference_item, timeline) -> None:
    """Copy the grade from reference_item to every video item in the timeline.

    Uses TimelineItem.CopyGrades, which copies the current node-stack layer grade
    from the source item to the given target items.
    """
    targets = get_timeline_video_items(timeline)
    if not targets:
        raise RuntimeError("Timeline has no video items to grade")
    if not reference_item.CopyGrades(targets):
        raise RuntimeError("CopyGrades returned False")


def render_timeline_h264(handles, timeline, target_dir: str, name: str) -> str:
    """Render the given timeline to a single H.264 mp4 file. Returns the output path."""
    handles.project.SetCurrentTimeline(timeline)
    handles.resolve.OpenPage("deliver")
    if not handles.project.SetCurrentRenderFormatAndCodec("mp4", "H264"):
        raise RuntimeError("Failed to set render format/codec to mp4/H264")
    handles.project.SetRenderSettings(
        {
            "SelectAllFrames": True,
            "TargetDir": target_dir,
            "CustomName": name,
            "ExportVideo": True,
            "ExportAudio": True,
        }
    )
    job_id = handles.project.AddRenderJob()
    if not job_id:
        raise RuntimeError("AddRenderJob returned empty job id")
    handles.project.StartRendering(job_id)
    while handles.project.IsRenderingInProgress():
        time.sleep(1)
    status = handles.project.GetRenderJobStatus(job_id)
    if status.get("JobStatus") != "Complete":
        raise RuntimeError(f"Render did not complete: {status}")
    handles.project.DeleteRenderJob(job_id)
    return os.path.join(target_dir, f"{name}.mp4")


# --------------------------------------------------------- Model-2 batch render ---
# Build ONE timeline holding every annotated segment as its own clip, copy the
# reference grade to all clips, add an in-Resolve Fusion fade per clip, load the
# render preset, then queue one render job per clip (rendered to the preset format).


def build_clip_infos(planned: list, part_media: dict):
    """Map plan_outputs result to Resolve clip_info dicts. Pure (no Resolve calls).

    planned is [(segment, name), ...]; part_media is {part_id: MediaPoolItem}.
    Returns (clip_infos, names): clip_infos for CreateTimelineFromClips and a
    parallel name list. Segments whose part has no media are skipped.
    """
    clip_infos, names = [], []
    for seg, name in planned:
        mpi = part_media.get(seg.get("part_id"))
        if mpi is None:
            continue
        clip_infos.append({
            "mediaPoolItem": mpi,
            "startFrame": int(seg["in_frame"]),
            "endFrame": int(seg["out_frame"]),
        })
        names.append(name)
    return clip_infos, names


def import_part_media(handles, part_sources: dict) -> dict:
    """Import each part's source into the media pool. Returns {part_id: MediaPoolItem}."""
    return {pid: import_source(handles, path) for pid, path in part_sources.items()}


def _unique_timeline_name(project, base: str) -> str:
    """Return `base`, or `base N` if a timeline of that name already exists, so a
    repeat batch never collides with a previous run's timeline in the project."""
    existing = set()
    count = project.GetTimelineCount() or 0
    for i in range(1, count + 1):
        tl = project.GetTimelineByIndex(i)
        if tl:
            existing.add(tl.GetName())
    if base not in existing:
        return base
    i = 2
    while f"{base} {i}" in existing:
        i += 1
    return f"{base} {i}"


def build_segments_timeline(handles, planned: list, part_media: dict,
                            timeline_name: str = "Event Video Cutter",
                            index_by_name: dict = None):
    """Create one timeline with every segment as a clip. Returns (timeline, segs),
    segs = [{item, name, mark_in, mark_out, index}] in timeline order.

    index_by_name maps a segment's output name to its stable plan index; it is
    threaded onto each seg so queue_segment_renders names the raw seg<NNNN> file by
    the stable index, letting a resumed batch reuse renders an interrupted run made.
    """
    clip_infos, names = build_clip_infos(planned, part_media)
    if not clip_infos:
        raise RuntimeError("no renderable segments (no media for any part)")
    timeline_name = _unique_timeline_name(handles.project, timeline_name)
    # Create an empty timeline then append every clip. CreateTimelineFromClips
    # collapses multiple sub-clips of the SAME source into a single clip;
    # AppendToTimeline reliably lays each annotated segment as its own clip.
    timeline = handles.media_pool.CreateEmptyTimeline(timeline_name)
    if timeline is None:
        raise RuntimeError(f"CreateEmptyTimeline failed for {timeline_name!r}")
    handles.project.SetCurrentTimeline(timeline)
    appended = handles.media_pool.AppendToTimeline(clip_infos)
    if not appended or len(appended) != len(names):
        raise RuntimeError(
            f"AppendToTimeline added {len(appended or [])} of {len(names)} clips"
        )
    # AppendToTimeline returns the appended AUDIO items even when no video is laid
    # down -- which happens when Resolve's Edit-page video destination/patch is
    # disconnected -- so the count check above passes on an audio-only timeline.
    # Verify the video track actually received the clips, otherwise every segment
    # queues with no picture and the batch dies later at AddRenderJob with an opaque
    # "AddRenderJob failed" message.
    video_items = timeline.GetItemListInTrack("video", 1) or []
    if len(video_items) != len(names):
        raise RuntimeError(
            f"timeline has {len(video_items)} video clips for {len(names)} segments "
            "-- Resolve laid down audio but no video. The Edit-page video "
            "destination/patch is disconnected; reconnect the source video to "
            "timeline track V1 (or reset Resolve preferences), then retry."
        )
    index_by_name = index_by_name or {}
    # Parallel to clip_infos/names: build_clip_infos skips segments without media.
    part_ids = [seg.get("part_id") for seg, _ in planned
                if part_media.get(seg.get("part_id")) is not None]
    segs = []
    for k, (item, name, part_id) in enumerate(zip(appended, names, part_ids), 1):
        segs.append({
            "item": item, "name": name, "part_id": part_id,
            "mark_in": int(item.GetStart()), "mark_out": int(item.GetEnd()) - 1,
            "index": index_by_name.get(name, k),
        })
    return timeline, segs


# Edit-page Transform ("sizing") properties. CopyGrades carries the colour grade but
# NOT these, so a horizon/leveling correction (rotation + the zoom/position that fills
# the frame) set on the reference clip would otherwise be lost. Copying them to every
# segment mirrors the grade workflow: set the correction once on the reference clip and
# every segment inherits it.
_TRANSFORM_KEYS = (
    "ZoomX", "ZoomY", "Pan", "Tilt", "RotationAngle",
    "AnchorPointX", "AnchorPointY", "Pitch", "Yaw", "FlipX", "FlipY",
)


def copy_transform(reference_item, targets) -> None:
    """Copy the reference clip's Edit-page transform (rotation/zoom/position/flip) to
    every target item. A reference with a default transform copies no-op defaults, so
    this is safe when no correction was applied."""
    vals = {}
    for key in _TRANSFORM_KEYS:
        v = reference_item.GetProperty(key)
        if v is not None:
            vals[key] = v
    for item in targets:
        for key, v in vals.items():
            item.SetProperty(key, v)


def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def transform_refs_by_part(timeline, part_sources: dict) -> dict:
    """Map part_id -> the reference-timeline clip showing that part's source file.

    The camera can move between source files, so each needs its own leveling. The
    operator puts one clip per camera position on the reference timeline and sets its
    transform; segments from that source inherit it. Parts with no clip there are left
    out (they fall back to the first reference clip).
    """
    by_path = {}
    for item in timeline.GetItemListInTrack("video", 1) or []:
        mpi = item.GetMediaPoolItem()
        path = mpi.GetClipProperty("File Path") if mpi else None
        if path:
            by_path.setdefault(_norm_path(path), item)
    return {
        pid: by_path[_norm_path(src)]
        for pid, src in part_sources.items()
        if src and _norm_path(src) in by_path
    }


def grade_and_fade_segments(reference_item, segs: list, fps: float, fade_seconds: float,
                            transform_refs: dict = None) -> None:
    """Copy the reference grade to every segment clip, the transform of the segment's
    own part (transform_refs, else the reference clip's), and add a Fusion fade."""
    targets = [s["item"] for s in segs]
    if not targets:
        return
    if not reference_item.CopyGrades(targets):
        raise RuntimeError("CopyGrades returned False")
    transform_refs = transform_refs or {}
    for s in segs:
        copy_transform(transform_refs.get(s.get("part_id"), reference_item), [s["item"]])
    for s in segs:
        f = resolve_fade.fade_frames(s["item"], fps, fade_seconds)
        resolve_fade.animate(s["item"], f, f)


def load_render_preset(handles, name: str) -> bool:
    """Load a saved Deliver render preset by name. Returns whether it was found."""
    return bool(handles.project.LoadRenderPreset(name))


def _job_output_path(handles, job_id: str, target_dir: str):
    for j in handles.project.GetRenderJobList() or []:
        if j.get("JobId") == job_id:
            return os.path.join(j.get("TargetDir", target_dir), j.get("OutputFilename", ""))
    return None


def queue_segment_renders(handles, segs: list, target_dir: str) -> list:
    """Queue one render job per segment (MarkIn/MarkOut range). Returns
    [{job_id, name, render_name, output}]. Render settings (format/codec) come
    from the loaded preset.

    Each job renders to a short, safe CustomName (seg0001, seg0002, ...) rather
    than the segment's display name. Resolve's AddRenderJob rejects an over-long
    or unusual-Unicode CustomName (a name with 《》【】•；… is legal in the final
    file but trips the renderer), which previously failed the whole batch. The
    audio pass writes the final file under the real (sanitised) name kept in
    `name`, so the on-disk output is unchanged.
    """
    # Drop any jobs left in the queue by a previous run, so re-queueing the same
    # segments cannot collide on a duplicate output already in Resolve's queue.
    try:
        handles.project.DeleteAllRenderJobs()
    except Exception:
        pass
    jobs = []
    for idx, s in enumerate(segs, 1):
        # Stable plan index (set by build_segments_timeline via index_by_name) keeps
        # a segment's raw filename constant across runs so a resumed batch can find
        # the renders an interrupted run already produced; falls back to enumerate.
        render_name = f"seg{s.get('index', idx):04d}"
        ok = handles.project.SetRenderSettings({
            "SelectAllFrames": False,
            "MarkIn": s["mark_in"],
            "MarkOut": s["mark_out"],
            "TargetDir": target_dir,
            "CustomName": render_name,
        })
        if not ok:
            raise RuntimeError(f"SetRenderSettings failed for {s['name']!r}")
        job_id = handles.project.AddRenderJob()
        if not job_id:
            raise RuntimeError(f"AddRenderJob failed for {s['name']!r}")
        jobs.append({
            "job_id": job_id, "name": s["name"], "render_name": render_name,
            "output": _job_output_path(handles, job_id, target_dir),
        })
    return jobs


def prepare_batch(handles, reference_item, planned: list, part_sources: dict,
                  target_dir: str, fps: float, fade_seconds: float,
                  preset_name: str, timeline_name: str = "Event Video Cutter",
                  index_by_name: dict = None) -> list:
    """Import media, build the segments timeline, grade + fade every clip, load the
    render preset, and queue one render job per segment. Returns the job list.

    index_by_name (name -> stable plan index) is threaded through so a resumed batch
    renders only the missing segments to their original seg<NNNN> raw filenames.
    """
    # Read per-part transforms from the reference timeline before building the new
    # timeline makes that one current.
    ref_timeline = handles.project.GetCurrentTimeline()
    transform_refs = transform_refs_by_part(ref_timeline, part_sources) if ref_timeline else {}
    part_media = import_part_media(handles, part_sources)
    _timeline, segs = build_segments_timeline(
        handles, planned, part_media, timeline_name, index_by_name=index_by_name
    )
    grade_and_fade_segments(reference_item, segs, fps, fade_seconds,
                            transform_refs=transform_refs)
    if preset_name and not load_render_preset(handles, preset_name):
        raise RuntimeError(f"render preset not found: {preset_name!r}")
    jobs = queue_segment_renders(handles, segs, target_dir)
    # Attach each segment's source + frame range so the audio pass can pull the
    # original source audio channels (the Resolve render's audio is a collapsed mix).
    seg_by_name = {name: seg for seg, name in planned}
    for job in jobs:
        seg = seg_by_name.get(job["name"])
        if seg:
            job["src"] = part_sources.get(seg.get("part_id"))
            job["in_frame"] = int(seg["in_frame"])
            job["out_frame"] = int(seg["out_frame"])
            job["fps"] = fps
    return jobs


def render_jobs(handles, jobs: list, on_complete, poll_seconds: float = 1.0) -> None:
    """Start all queued render jobs and call on_complete(job) as each finishes.

    A failed/cancelled job gets an 'error' key before on_complete. Resolve renders
    on the GPU while on_complete (ffmpeg audio) runs on the CPU, so they overlap.
    """
    project = handles.project
    project.StartRendering([j["job_id"] for j in jobs])
    pending = {j["job_id"]: j for j in jobs}
    while pending:
        in_progress = project.IsRenderingInProgress()
        for jid in list(pending):
            status = project.GetRenderJobStatus(jid) or {}
            st = status.get("JobStatus")
            if st == "Complete":
                on_complete(pending.pop(jid))
            elif st in ("Failed", "Cancelled"):
                job = pending.pop(jid)
                job["error"] = status.get("Error") or st
                on_complete(job)
        if pending and not in_progress:
            for jid in list(pending):
                status = project.GetRenderJobStatus(jid) or {}
                job = pending.pop(jid)
                if status.get("JobStatus") != "Complete":
                    job["error"] = status.get("Error") or status.get("JobStatus") or "render did not complete"
                on_complete(job)
            break
        if pending:
            time.sleep(poll_seconds)
