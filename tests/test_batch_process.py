import pytest

from event_video_cutter.batch_process import (
    segment_name,
    segment_signature,
    plan_outputs,
    batch_process,
    check_free_space,
)


def test_segment_signature_is_stable_and_order_independent():
    a = [
        {"part_id": "p1", "in_frame": 100, "out_frame": 300,
         "name_source": "custom", "custom_name": "甲"},
        {"part_id": "p1", "in_frame": 400, "out_frame": 600,
         "name_source": "rundown", "program_no": "01", "program_name": "開場"},
    ]
    assert segment_signature(a) == segment_signature(list(reversed(a)))


def test_segment_signature_changes_on_inout_part_or_name():
    base = {"part_id": "p1", "in_frame": 100, "out_frame": 300,
            "name_source": "custom", "custom_name": "甲"}
    sig = segment_signature([base])
    assert segment_signature([{**base, "out_frame": 320}]) != sig
    assert segment_signature([{**base, "in_frame": 90}]) != sig
    assert segment_signature([{**base, "part_id": "p2"}]) != sig
    assert segment_signature([{**base, "custom_name": "乙"}]) != sig


def test_segment_signature_ignores_category_and_note():
    base = {"part_id": "p1", "in_frame": 100, "out_frame": 300,
            "name_source": "custom", "custom_name": "甲"}
    sig = segment_signature([base])
    assert segment_signature([{**base, "category": "表演", "note": "備註"}]) == sig


def test_check_free_space(monkeypatch, tmp_path):
    import shutil
    from collections import namedtuple

    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(0, 0, 20 * 1024**3))
    check_free_space(str(tmp_path), 10)  # 20 GB free, need 10 -> ok

    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(0, 0, 3 * 1024**3))
    with pytest.raises(RuntimeError) as exc:
        check_free_space(str(tmp_path), 10)
    assert "3" in str(exc.value) and "10" in str(exc.value)


def test_batch_process_only_names_subset():
    calls = []

    def fake(*, name, **k):
        calls.append(name)
        return f"/out/{name}.mp4"

    segs = [
        {"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "a", "part_id": "P"},
        {"in_frame": 3, "out_frame": 4, "name_source": "custom", "custom_name": "b", "part_id": "P"},
    ]
    res = batch_process(
        handles=None, reference_item=None, segments=segs,
        out_dir="/out", fade_seconds=1.0, part_sources={"P": "s"},
        process_fn=fake, only_names={"b"},
    )
    assert calls == ["b"]
    assert len(res) == 1 and res[0]["name"] == "b"


def test_segment_name_rundown_and_custom():
    assert segment_name(
        {"name_source": "rundown", "program_no": "01", "program_name": "開場"}
    ) == "01_開場"
    assert segment_name(
        {"name_source": "custom", "custom_name": "安可"}
    ) == "安可"


def test_plan_outputs_sorts_sanitises_and_dedupes():
    segs = [
        {"in_frame": 500, "out_frame": 800, "name_source": "custom", "custom_name": "A"},
        {"in_frame": 100, "out_frame": 300, "name_source": "custom", "custom_name": "A"},
        {"in_frame": 900, "out_frame": 950, "name_source": "custom", "custom_name": 'b/d:e'},
    ]
    planned = plan_outputs(segs)
    # sorted by in_frame
    assert [s["in_frame"] for s, _ in planned] == [100, 500, 900]
    # first "A" keeps name, second collides -> A_2
    assert planned[0][1] == "A"
    assert planned[1][1] == "A_2"
    # illegal characters stripped
    assert planned[2][1] == "bde"


def test_batch_process_calls_process_fn_and_isolates_failures():
    calls = []

    def fake_process(*, handles, source_path, reference_item, in_frame,
                     out_frame, name, out_dir, fade_seconds, audio, ffmpeg, ffprobe):
        calls.append((name, in_frame, out_frame))
        if name == "boom":
            raise RuntimeError("render failed")
        return f"{out_dir}/{name}.mp4"

    segs = [
        {"in_frame": 100, "out_frame": 200, "name_source": "custom", "custom_name": "ok1", "part_id": "P"},
        {"in_frame": 300, "out_frame": 400, "name_source": "custom", "custom_name": "boom", "part_id": "P"},
        {"in_frame": 500, "out_frame": 600, "name_source": "custom", "custom_name": "ok2", "part_id": "P"},
    ]
    results = batch_process(
        handles=object(),
        reference_item=object(),
        segments=segs,
        out_dir="D:/out",
        fade_seconds=1.0,
        part_sources={"P": "D:/src.mp4"},
        process_fn=fake_process,
    )
    # all three attempted, in sorted order
    assert [c[0] for c in calls] == ["ok1", "boom", "ok2"]
    assert results[0] == {"name": "ok1", "ok": True, "output": "D:/out/ok1.mp4"}
    assert results[1]["ok"] is False
    assert "render failed" in results[1]["error"]
    assert results[2]["ok"] is True


def test_plan_outputs_sorts_by_part_seq_then_in_frame():
    segs = [
        {"in_frame": 100, "out_frame": 200, "name_source": "custom", "custom_name": "b", "part_id": "P2"},
        {"in_frame": 50, "out_frame": 90, "name_source": "custom", "custom_name": "a", "part_id": "P1"},
        {"in_frame": 10, "out_frame": 20, "name_source": "custom", "custom_name": "c", "part_id": "P2"},
    ]
    part_seq = {"P1": 0, "P2": 1}
    planned = plan_outputs(segs, part_seq=part_seq)
    # P1 segment first (seq 0), then P2 segments by in_frame
    assert [s["custom_name"] for s, _ in planned] == ["a", "c", "b"]


def test_batch_process_uses_part_source():
    calls = []

    def fake(*, handles, source_path, reference_item, in_frame, out_frame,
             name, out_dir, fade_seconds, audio, ffmpeg, ffprobe):
        calls.append((name, source_path))
        return f"{out_dir}/{name}.mp4"

    segs = [
        {"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x", "part_id": "P1"},
        {"in_frame": 3, "out_frame": 4, "name_source": "custom", "custom_name": "y", "part_id": "P2"},
    ]
    res = batch_process(
        handles=None, reference_item=None, segments=segs, out_dir="/o", fade_seconds=1.0,
        part_sources={"P1": "D:/a.mp4", "P2": "D:/b.mp4"},
        part_seq={"P1": 0, "P2": 1}, process_fn=fake,
    )
    assert ("x", "D:/a.mp4") in calls and ("y", "D:/b.mp4") in calls
    assert all(r["ok"] for r in res)


def test_batch_process_passes_audio_to_process_fn():
    seen = {}

    def fake(*, handles, source_path, reference_item, in_frame, out_frame,
             name, out_dir, fade_seconds, audio, ffmpeg, ffprobe):
        seen["audio"] = audio
        return f"{out_dir}/{name}.mp4"

    segs = [{"in_frame": 1, "out_frame": 2, "name_source": "custom",
             "custom_name": "x", "part_id": "P"}]
    cfg = {"enabled": True, "target_lufs": -14.0, "threshold_db": -18.0, "ratio": 3.0}
    res = batch_process(
        handles=None, reference_item=None, segments=segs, out_dir="/o",
        fade_seconds=1.0, part_sources={"P": "s.mp4"}, audio=cfg, process_fn=fake,
    )
    assert seen["audio"] == cfg
    assert res[0]["ok"]


def test_batch_process_v2_audio_per_segment_with_failure_isolation(tmp_path):
    from event_video_cutter.batch_process import batch_process_v2

    events = []

    class FakeResolveOps:
        def prepare_batch(self, handles, reference_item, planned, part_sources,
                          target_dir, fps, fade_seconds, preset_name, index_by_name=None):
            return [{"job_id": n, "name": n, "output": f"{target_dir}/{n}.mp4"} for _, n in planned]

        def render_jobs(self, handles, jobs, on_complete):
            for j in jobs:
                events.append(("render", j["name"]))
                on_complete(j)

    def fake_audio(job, out_dir, fade_seconds, audio):
        events.append(("audio", job["name"]))
        if job["name"] == "boom":
            raise RuntimeError("ffmpeg failed")
        return f"{out_dir}/{job['name']}.mp4"

    segs = [
        {"in_frame": 100, "out_frame": 200, "name_source": "custom", "custom_name": "ok1", "part_id": "P"},
        {"in_frame": 300, "out_frame": 400, "name_source": "custom", "custom_name": "boom", "part_id": "P"},
        {"in_frame": 500, "out_frame": 600, "name_source": "custom", "custom_name": "ok2", "part_id": "P"},
    ]
    res = batch_process_v2(
        handles=None, resolve_ops=FakeResolveOps(), audio_fn=fake_audio,
        reference_item=None, segments=segs, out_dir=str(tmp_path), fade_seconds=1.0,
        part_sources={"P": "s"}, fps=30.0,
    )
    by = {r["name"]: r for r in res}
    assert by["ok1"]["ok"] is True
    assert by["boom"]["ok"] is False and "ffmpeg failed" in by["boom"]["error"]
    assert by["ok2"]["ok"] is True
    # each segment's audio runs right after its render completes (overlap model)
    assert events == [
        ("render", "ok1"), ("audio", "ok1"),
        ("render", "boom"), ("audio", "boom"),
        ("render", "ok2"), ("audio", "ok2"),
    ]


def test_batch_process_v2_render_failure_skips_audio(tmp_path):
    from event_video_cutter.batch_process import batch_process_v2

    events = []

    class FakeResolveOps:
        def prepare_batch(self, *a, **k):
            return [{"job_id": "x", "name": "x", "output": "x"}]

        def render_jobs(self, handles, jobs, on_complete):
            job = jobs[0]
            job["error"] = "render did not complete"
            on_complete(job)

    def fake_audio(job, out_dir, fade_seconds, audio):
        events.append("audio")
        return "x"

    segs = [{"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x", "part_id": "P"}]
    res = batch_process_v2(
        handles=None, resolve_ops=FakeResolveOps(), audio_fn=fake_audio,
        reference_item=None, segments=segs, out_dir=str(tmp_path), fade_seconds=1.0,
        part_sources={"P": "s"}, fps=30.0,
    )
    assert res[0]["ok"] is False and "render did not complete" in res[0]["error"]
    assert events == []  # a failed render must not attempt the audio pass


def test_batch_process_v2_resume_reuses_raws_and_finals(tmp_path):
    import os
    from event_video_cutter.batch_process import batch_process_v2

    rendered, audioed = [], []

    class FakeResolveOps:
        def prepare_batch(self, handles, reference_item, planned, part_sources,
                          target_dir, fps, fade_seconds, preset_name, index_by_name=None):
            # only pending segments reach Resolve; raw is named by the stable index
            return [{"job_id": n, "name": n,
                     "output": os.path.join(target_dir, f"seg{index_by_name[n]:04d}.mp4")}
                    for _, n in planned]

        def render_jobs(self, handles, jobs, on_complete):
            for j in jobs:
                rendered.append(j["name"])
                on_complete(j)

    def fake_audio(job, out_dir, fade_seconds, audio):
        audioed.append(job["name"])
        return os.path.join(out_dir, f"{job['name']}.mp4")

    segs = [
        {"in_frame": 100, "out_frame": 200, "name_source": "custom", "custom_name": "a", "part_id": "P"},
        {"in_frame": 300, "out_frame": 400, "name_source": "custom", "custom_name": "b", "part_id": "P"},
        {"in_frame": 500, "out_frame": 600, "name_source": "custom", "custom_name": "c", "part_id": "P"},
    ]
    raw_dir = tmp_path / "_raw"
    raw_dir.mkdir()
    # interrupted-run state: marker present (run died mid-way), a finished (final
    # exists), b rendered (raw exists), c neither
    (raw_dir / ".batch_active").write_bytes(b"")
    (tmp_path / "a.mp4").write_bytes(b"final")
    (raw_dir / "seg0002.mp4").write_bytes(b"raw")

    res = batch_process_v2(
        handles=None, resolve_ops=FakeResolveOps(), audio_fn=fake_audio,
        reference_item=None, segments=segs, out_dir=str(tmp_path), fade_seconds=1.0,
        part_sources={"P": "s"}, fps=30.0,
    )
    by = {r["name"]: r for r in res}
    assert by["a"]["ok"] and by["a"]["output"].endswith("a.mp4")  # reused final, untouched
    assert by["b"]["ok"] and by["c"]["ok"]
    assert rendered == ["c"]            # only the segment with no render is sent to Resolve
    assert "a" not in audioed           # finished final reused without an audio pass
    assert set(audioed) == {"b", "c"}   # b reused-raw + c freshly-rendered both get audio


def test_batch_process_v2_no_marker_re_renders_and_clears_stale_raws(tmp_path):
    import os
    from event_video_cutter.batch_process import batch_process_v2

    rendered = []

    class FakeResolveOps:
        def prepare_batch(self, handles, reference_item, planned, part_sources,
                          target_dir, fps, fade_seconds, preset_name, index_by_name=None):
            return [{"job_id": n, "name": n, "output": os.path.join(target_dir, "x.mp4")}
                    for _, n in planned]

        def render_jobs(self, handles, jobs, on_complete):
            for j in jobs:
                rendered.append(j["name"])
                on_complete(j)

    def fake_audio(job, out_dir, fade_seconds, audio):
        return os.path.join(out_dir, f"{job['name']}.mp4")

    segs = [{"in_frame": 100, "out_frame": 200, "name_source": "custom", "custom_name": "a", "part_id": "P"}]
    raw_dir = tmp_path / "_raw"
    raw_dir.mkdir()
    # A prior output left a final AND a leftover raw, but there is NO active marker:
    # a deliberate re-output must re-render (so a changed grade/transform re-applies)
    # and clear the stale raw, not silently reuse it.
    (tmp_path / "a.mp4").write_bytes(b"old final")
    (raw_dir / "seg0001.mp4").write_bytes(b"stale raw")

    res = batch_process_v2(
        handles=None, resolve_ops=FakeResolveOps(), audio_fn=fake_audio,
        reference_item=None, segments=segs, out_dir=str(tmp_path), fade_seconds=1.0,
        part_sources={"P": "s"}, fps=30.0,
    )
    assert rendered == ["a"]                          # re-rendered despite final + leftover raw
    assert not (raw_dir / "seg0001.mp4").exists()     # stale raw cleared before the fresh run
    assert not (raw_dir / ".batch_active").exists()   # marker removed on clean completion
    assert res[0]["ok"]


def test_batch_process_v2_deletes_raw_after_successful_audio_pass(tmp_path):
    # The final copies the raw's video stream, so keeping the raw doubles the disk
    # needed for a batch. Drop it once its final is written; keep it when the audio
    # pass fails so a retry/resume can reuse the render.
    import os
    from event_video_cutter.batch_process import batch_process_v2

    class FakeResolveOps:
        def prepare_batch(self, handles, reference_item, planned, part_sources,
                          target_dir, fps, fade_seconds, preset_name, index_by_name=None):
            jobs = []
            for _, n in planned:
                raw = os.path.join(target_dir, f"seg{index_by_name[n]:04d}.mp4")
                with open(raw, "wb") as f:
                    f.write(b"raw")
                jobs.append({"job_id": n, "name": n, "output": raw})
            return jobs

        def render_jobs(self, handles, jobs, on_complete):
            for j in jobs:
                on_complete(j)

    def fake_audio(job, out_dir, fade_seconds, audio):
        if job["name"] == "boom":
            raise RuntimeError("ffmpeg failed")
        final = os.path.join(out_dir, f"{job['name']}.mp4")
        with open(final, "wb") as f:
            f.write(b"final")
        return final

    segs = [
        {"in_frame": 100, "out_frame": 200, "name_source": "custom", "custom_name": "ok", "part_id": "P"},
        {"in_frame": 300, "out_frame": 400, "name_source": "custom", "custom_name": "boom", "part_id": "P"},
    ]
    res = batch_process_v2(
        handles=None, resolve_ops=FakeResolveOps(), audio_fn=fake_audio,
        reference_item=None, segments=segs, out_dir=str(tmp_path), fade_seconds=1.0,
        part_sources={"P": "s"}, fps=30.0,
    )
    by = {r["name"]: r for r in res}
    assert by["ok"]["ok"] and (tmp_path / "ok.mp4").exists()
    assert not (tmp_path / "_raw" / "seg0001.mp4").exists()   # raw dropped after its final
    assert not by["boom"]["ok"]
    assert (tmp_path / "_raw" / "seg0002.mp4").exists()       # kept for retry
