import os

import pytest

from event_video_cutter.resolve_client import connect
from event_video_cutter.resolve_ops import (
    import_source,
    create_segment_timeline,
    get_timeline_video_items,
)
from event_video_cutter.segment_pipeline import process_segment
from event_video_cutter.ffmpeg_fade import probe_duration

TEST_SOURCE = os.environ.get("TEST_SOURCE", "")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")


@pytest.mark.resolve
def test_process_segment_end_to_end(tmp_path):
    if not TEST_SOURCE:
        pytest.skip("set TEST_SOURCE env var to a test media file")
    handles = connect()
    # Use an item from a scratch timeline as the reference grade for this smoke test
    seed_item = import_source(handles, TEST_SOURCE)
    seed_tl = create_segment_timeline(handles, seed_item, "seed", 0, 59)
    reference = get_timeline_video_items(seed_tl)[0]

    out = process_segment(
        handles=handles,
        source_path=TEST_SOURCE,
        reference_item=reference,
        in_frame=0,
        out_frame=119,
        name="01_開場",
        out_dir=str(tmp_path),
        fade_seconds=1.0,
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    assert os.path.exists(out)
    # Final duration should be close to 120 frames worth of seconds
    assert probe_duration(FFPROBE, out) > 1.5


import event_video_cutter.segment_pipeline as sp


def _stub_resolve(monkeypatch):
    monkeypatch.setattr(sp, "import_source", lambda h, s: "item")
    monkeypatch.setattr(sp, "create_segment_timeline", lambda h, i, n, a, b: "tl")
    monkeypatch.setattr(sp, "copy_grade_to_timeline", lambda r, tl: None)
    monkeypatch.setattr(sp, "render_timeline_h264", lambda h, tl, d, n: d + "/g.mp4")
    monkeypatch.setattr(sp, "probe_duration", lambda fp, p: 10.0)


def test_process_segment_uses_audio_post_when_enabled(monkeypatch, tmp_path):
    _stub_resolve(monkeypatch)
    seen = {}
    monkeypatch.setattr(sp, "run_fade", lambda *a, **k: seen.setdefault("fade", True))
    monkeypatch.setattr(
        sp.audio_post, "run_normalized_render",
        lambda *a, **k: seen.setdefault("audio", True),
    )
    sp.process_segment(
        handles="h", source_path="s.mp4", reference_item="ref",
        in_frame=0, out_frame=59, name="x", out_dir=str(tmp_path),
        fade_seconds=1.0, audio={"enabled": True, "target_lufs": -14.0,
                                 "threshold_db": -18.0, "ratio": 3.0},
    )
    assert seen.get("audio") and not seen.get("fade")


def test_process_segment_uses_plain_fade_when_audio_off(monkeypatch, tmp_path):
    _stub_resolve(monkeypatch)
    seen = {}
    monkeypatch.setattr(sp, "run_fade", lambda *a, **k: seen.setdefault("fade", True))
    monkeypatch.setattr(
        sp.audio_post, "run_normalized_render",
        lambda *a, **k: seen.setdefault("audio", True),
    )
    sp.process_segment(
        handles="h", source_path="s.mp4", reference_item="ref",
        in_frame=0, out_frame=59, name="x", out_dir=str(tmp_path),
        fade_seconds=1.0, audio=None,
    )
    assert seen.get("fade") and not seen.get("audio")


def test_process_segment_plain_fade_when_audio_disabled_dict(monkeypatch, tmp_path):
    _stub_resolve(monkeypatch)
    seen = {}
    monkeypatch.setattr(sp, "run_fade", lambda *a, **k: seen.setdefault("fade", True))
    monkeypatch.setattr(
        sp.audio_post, "run_normalized_render",
        lambda *a, **k: seen.setdefault("audio", True),
    )
    sp.process_segment(
        handles="h", source_path="s.mp4", reference_item="ref",
        in_frame=0, out_frame=59, name="x", out_dir=str(tmp_path),
        fade_seconds=1.0, audio={"enabled": False, "target_lufs": -14.0,
                                 "threshold_db": -18.0, "ratio": 3.0},
    )
    assert seen.get("fade") and not seen.get("audio")
