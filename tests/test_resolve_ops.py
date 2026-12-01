import os

import pytest

from event_video_cutter.resolve_client import connect
from event_video_cutter.resolve_ops import (
    import_source,
    create_segment_timeline,
    get_timeline_video_items,
    copy_grade_to_timeline,
    render_timeline_h264,
)

TEST_SOURCE = os.environ.get("TEST_SOURCE", "")


@pytest.mark.resolve
def test_create_segment_timeline_has_expected_length():
    if not TEST_SOURCE:
        pytest.skip("set TEST_SOURCE env var to a test media file")
    handles = connect()
    item = import_source(handles, TEST_SOURCE)
    timeline = create_segment_timeline(handles, item, "seg_test", 0, 119)
    # 0..119 inclusive -> 120 frames; tolerate exclusive endFrame (119)
    length = timeline.GetEndFrame() - timeline.GetStartFrame()
    assert length in (119, 120)


@pytest.mark.resolve
def test_copy_grade_runs_without_error():
    if not TEST_SOURCE:
        pytest.skip("set TEST_SOURCE env var to a test media file")
    handles = connect()
    item = import_source(handles, TEST_SOURCE)
    timeline = create_segment_timeline(handles, item, "seg_grade", 0, 59)
    handles.project.SetCurrentTimeline(timeline)
    handles.resolve.OpenPage("color")
    reference = get_timeline_video_items(timeline)[0]
    copy_grade_to_timeline(reference, timeline)


@pytest.mark.resolve
def test_render_produces_file(tmp_path):
    if not TEST_SOURCE:
        pytest.skip("set TEST_SOURCE env var to a test media file")
    handles = connect()
    item = import_source(handles, TEST_SOURCE)
    timeline = create_segment_timeline(handles, item, "seg_render", 0, 59)
    out = render_timeline_h264(handles, timeline, str(tmp_path), "seg_render")
    assert os.path.exists(out)
    assert os.path.getsize(out) > 0


def test_build_clip_infos_maps_parts_and_skips_missing_media():
    from event_video_cutter.resolve_ops import build_clip_infos

    m1, m2 = object(), object()
    part_media = {"P1": m1, "P2": m2}
    planned = [
        ({"in_frame": 100, "out_frame": 200, "part_id": "P1"}, "a"),
        ({"in_frame": 300, "out_frame": 400, "part_id": "P2"}, "b"),
        # part has no imported media (e.g. deleted) -> skipped, not crashed
        ({"in_frame": 500, "out_frame": 600, "part_id": "GONE"}, "c"),
    ]
    clip_infos, names = build_clip_infos(planned, part_media)
    assert names == ["a", "b"]
    assert clip_infos[0] == {"mediaPoolItem": m1, "startFrame": 100, "endFrame": 200}
    assert clip_infos[1] == {"mediaPoolItem": m2, "startFrame": 300, "endFrame": 400}


def test_queue_segment_renders_uses_safe_names_and_clears_queue():
    from event_video_cutter.resolve_ops import queue_segment_renders

    class Proj:
        def __init__(self):
            self.deleted = False
            self.set_calls = []
            self._n = 0
            self._jobs = {}
            self._last = None

        def DeleteAllRenderJobs(self):
            self.deleted = True
            self._jobs = {}

        def SetRenderSettings(self, d):
            self.set_calls.append(dict(d))
            self._last = d
            return True

        def AddRenderJob(self):
            self._n += 1
            jid = f"job{self._n}"
            self._jobs[jid] = {
                "JobId": jid,
                "TargetDir": self._last["TargetDir"],
                "OutputFilename": self._last["CustomName"] + ".mp4",
            }
            return jid

        def GetRenderJobList(self):
            return list(self._jobs.values())

    class H:
        def __init__(self):
            self.project = Proj()

    h = H()
    long_name = "2026 期末成果發表《聲音 • 傳承》│【人聲樂團】第三首；Everybody Wants to be a Cat"
    segs = [
        {"name": "開場", "mark_in": 0, "mark_out": 100},
        {"name": long_name, "mark_in": 200, "mark_out": 300},
    ]
    jobs = queue_segment_renders(h, segs, "D:/out/_raw")

    assert h.project.deleted is True  # stale queue cleared first
    # Resolve only ever sees the short safe token, never the long display name.
    assert [c["CustomName"] for c in h.project.set_calls] == ["seg0001", "seg0002"]
    # The job keeps the real display name (for the final file) + safe raw output.
    assert jobs[1]["name"] == long_name
    assert jobs[1]["render_name"] == "seg0002"
    assert jobs[0]["output"].replace("\\", "/").endswith("/seg0001.mp4")
    assert jobs[1]["output"].replace("\\", "/").endswith("/seg0002.mp4")


def test_unique_timeline_name_dedupes_against_existing():
    from event_video_cutter.resolve_ops import _unique_timeline_name

    class TL:
        def __init__(self, name):
            self._n = name

        def GetName(self):
            return self._n

    class Proj:
        def __init__(self, names):
            self._tls = [TL(n) for n in names]

        def GetTimelineCount(self):
            return len(self._tls)

        def GetTimelineByIndex(self, i):  # Resolve is 1-based
            return self._tls[i - 1]

    assert _unique_timeline_name(Proj([]), "Event Video Cutter") == "Event Video Cutter"
    assert _unique_timeline_name(Proj(["Event Video Cutter"]), "Event Video Cutter") == "Event Video Cutter 2"
    assert _unique_timeline_name(
        Proj(["Event Video Cutter", "Event Video Cutter 2"]), "Event Video Cutter"
    ) == "Event Video Cutter 3"


class _Item:
    def __init__(self, start, end):
        self._s, self._e = start, end

    def GetStart(self):
        return self._s

    def GetEnd(self):
        return self._e


def _fake_handles(append_items, video_items):
    """Build fake handles whose timeline returns the given video items."""
    class Timeline:
        def GetItemListInTrack(self, kind, idx):
            return video_items if kind == "video" else append_items

    class MediaPool:
        def CreateEmptyTimeline(self, name):
            return Timeline()

        def AppendToTimeline(self, clip_infos):
            return append_items

    class Proj:
        def SetCurrentTimeline(self, tl):
            pass

        def GetTimelineCount(self):
            return 0

        def GetTimelineByIndex(self, i):
            return None

    class H:
        def __init__(self):
            self.project = Proj()
            self.media_pool = MediaPool()

    return H()


_PLANNED2 = [
    ({"in_frame": 1, "out_frame": 2, "part_id": "P"}, "a"),
    ({"in_frame": 3, "out_frame": 4, "part_id": "P"}, "b"),
]


def test_build_segments_timeline_raises_when_video_track_empty():
    from event_video_cutter.resolve_ops import build_segments_timeline

    # Patch panel disconnected: AppendToTimeline returns the two AUDIO items (so the
    # count check passes) but the video track stays empty.
    h = _fake_handles(append_items=[_Item(0, 10), _Item(20, 30)], video_items=[])
    with pytest.raises(RuntimeError, match="audio but no video"):
        build_segments_timeline(h, _PLANNED2, {"P": object()})


def test_build_segments_timeline_attaches_stable_index_when_video_present():
    from event_video_cutter.resolve_ops import build_segments_timeline

    items = [_Item(0, 11), _Item(20, 31)]
    h = _fake_handles(append_items=items, video_items=items)
    _tl, segs = build_segments_timeline(
        h, _PLANNED2, {"P": object()}, index_by_name={"a": 7, "b": 9}
    )
    assert [s["index"] for s in segs] == [7, 9]
    assert [s["mark_in"] for s in segs] == [0, 20]
    assert [s["mark_out"] for s in segs] == [10, 30]  # GetEnd() - 1


def test_queue_segment_renders_honours_stable_index():
    from event_video_cutter.resolve_ops import queue_segment_renders

    class Proj:
        def __init__(self):
            self._n = 0
            self._last = None
            self._jobs = {}

        def DeleteAllRenderJobs(self):
            pass

        def SetRenderSettings(self, d):
            self._last = d
            return True

        def AddRenderJob(self):
            self._n += 1
            jid = f"j{self._n}"
            self._jobs[jid] = {"JobId": jid, "TargetDir": self._last["TargetDir"],
                               "OutputFilename": self._last["CustomName"] + ".mp4"}
            return jid

        def GetRenderJobList(self):
            return list(self._jobs.values())

    class H:
        def __init__(self):
            self.project = Proj()

    h = H()
    segs = [{"name": "x", "mark_in": 0, "mark_out": 1, "index": 5},
            {"name": "y", "mark_in": 2, "mark_out": 3, "index": 9}]
    jobs = queue_segment_renders(h, segs, "D:/o/_raw")
    assert [j["render_name"] for j in jobs] == ["seg0005", "seg0009"]
    assert jobs[0]["output"].replace("\\", "/").endswith("/seg0005.mp4")


class _PropItem:
    def __init__(self, props=None):
        self._props = dict(props or {})
        self.set_calls = {}

    def GetProperty(self, key):
        return self._props.get(key)

    def SetProperty(self, key, value):
        self.set_calls[key] = value
        self._props[key] = value


def test_copy_transform_propagates_reference_sizing_to_all_targets():
    from event_video_cutter.resolve_ops import copy_transform

    ref = _PropItem({
        "RotationAngle": 1.5, "ZoomX": 1.05, "ZoomY": 1.05, "Pan": 4.0, "Tilt": -2.0,
        "AnchorPointX": 0.0, "AnchorPointY": 0.0, "Pitch": 0.0, "Yaw": 0.0,
        "FlipX": 0, "FlipY": 0,
    })
    t1, t2 = _PropItem(), _PropItem()
    copy_transform(ref, [t1, t2])
    for t in (t1, t2):
        assert t.set_calls["RotationAngle"] == 1.5
        assert t.set_calls["ZoomX"] == 1.05 and t.set_calls["ZoomY"] == 1.05
        assert t.set_calls["Pan"] == 4.0 and t.set_calls["Tilt"] == -2.0


def test_copy_transform_skips_keys_the_reference_cannot_report():
    from event_video_cutter.resolve_ops import copy_transform

    # An older API may return None for some keys; only readable ones are copied.
    ref = _PropItem({"RotationAngle": 2.0})
    t = _PropItem()
    copy_transform(ref, [t])
    assert t.set_calls == {"RotationAngle": 2.0}


class _RefClip(_PropItem):
    """A reference-timeline clip: transform props + the source file it shows."""

    def __init__(self, path, props=None):
        super().__init__(props)
        self._path = path

    def GetMediaPoolItem(self):
        path = self._path

        class Mpi:
            def GetClipProperty(self, key):
                return path if key == "File Path" else None

        return Mpi()


def test_transform_refs_by_part_matches_reference_clips_to_parts_by_source():
    from event_video_cutter.resolve_ops import transform_refs_by_part

    a = _RefClip(r"D:\cam\C0016.MP4")
    b = _RefClip(r"D:\cam\C0018.MP4")

    class Timeline:
        def GetItemListInTrack(self, kind, idx):
            return [a, b] if kind == "video" else []

    refs = transform_refs_by_part(
        Timeline(), {"P16": "D:/cam/C0016.MP4", "P18": r"d:\CAM\c0018.mp4", "P20": r"D:\cam\C0020.MP4"}
    )
    assert refs == {"P16": a, "P18": b}  # path compare ignores slash style and case


def test_grade_and_fade_uses_each_parts_own_transform(monkeypatch):
    # The camera moved between source files, so each part needs its own leveling:
    # grade from the first reference clip, transform from the part's own clip, and
    # the first reference clip's transform for parts without one.
    from event_video_cutter import resolve_ops

    monkeypatch.setattr(resolve_ops.resolve_fade, "fade_frames", lambda *a: 1)
    monkeypatch.setattr(resolve_ops.resolve_fade, "animate", lambda *a: None)

    class Ref(_PropItem):
        def CopyGrades(self, targets):
            self.graded = list(targets)
            return True

    first = Ref({"RotationAngle": 1.4, "ZoomX": 1.04})
    own = _PropItem({"RotationAngle": 0.7, "ZoomX": 1.02})
    t1, t2 = _PropItem(), _PropItem()
    segs = [{"item": t1, "part_id": "P16"}, {"item": t2, "part_id": "P20"}]
    resolve_ops.grade_and_fade_segments(first, segs, 59.94, 1.0, transform_refs={"P16": own})
    assert first.graded == [t1, t2]
    assert t1.set_calls == {"RotationAngle": 0.7, "ZoomX": 1.02}
    assert t2.set_calls == {"RotationAngle": 1.4, "ZoomX": 1.04}


def test_build_segments_timeline_tags_each_seg_with_its_part():
    from event_video_cutter.resolve_ops import build_segments_timeline

    items = [_Item(0, 11), _Item(20, 31)]
    h = _fake_handles(append_items=items, video_items=items)
    planned = [({"in_frame": 1, "out_frame": 2, "part_id": "P"}, "a"),
               ({"in_frame": 3, "out_frame": 4, "part_id": "Q"}, "b")]
    _tl, segs = build_segments_timeline(h, planned, {"P": object(), "Q": object()})
    assert [s["part_id"] for s in segs] == ["P", "Q"]
