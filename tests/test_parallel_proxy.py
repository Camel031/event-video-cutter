import os
import shutil
import subprocess

import pytest

import event_video_cutter.parallel_proxy as pp


def test_plan_chunks_keyframe_aligned_and_contiguous():
    # 360 frames @30fps = 12s; keyframes every 1s (frames 0,30,...,330)
    kfs = [i for i in range(0, 12)]  # 0.0 .. 11.0 seconds
    chunks = pp.plan_chunks(kfs, total_frames=360, fps=30.0, n_chunks=2)
    assert len(chunks) == 2
    # boundary at 6s -> frame 180
    assert chunks[0]["start_time"] == 0.0
    assert chunks[0]["start_number"] == 0
    assert chunks[0]["frame_count"] == 180
    assert chunks[1]["start_time"] == 6.0
    assert chunks[1]["start_number"] == 180
    assert chunks[1]["frame_count"] == 180
    # frame_counts sum to the total; start_numbers contiguous
    assert sum(c["frame_count"] for c in chunks) == 360
    assert chunks[1]["start_number"] == chunks[0]["start_number"] + chunks[0]["frame_count"]


def test_plan_chunks_single_when_too_few_keyframes():
    assert len(pp.plan_chunks([0.0], total_frames=360, fps=30.0, n_chunks=2)) == 1
    assert len(pp.plan_chunks([], total_frames=360, fps=30.0, n_chunks=4)) == 1
    assert len(pp.plan_chunks([0.0, 6.0], total_frames=360, fps=30.0, n_chunks=1)) == 1


def test_plan_chunks_snaps_to_nearest_keyframe():
    # keyframes at 0,5,7s; target boundary for n=2 is 6s -> nearest is 5 or 7
    chunks = pp.plan_chunks([0.0, 5.0, 7.0], total_frames=360, fps=30.0, n_chunks=2)
    assert len(chunks) == 2
    assert chunks[1]["start_time"] in (5.0, 7.0)
    assert chunks[1]["start_number"] == round(chunks[1]["start_time"] * 30.0)


def test_list_keyframes_parses_K_flag(monkeypatch):
    out = "0.000000,K__\n0.033000,___\n1.000000,K__\n1.033000,___\n2.000000,K__\n"

    class R:
        stdout = out

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    assert pp.list_keyframes("ffprobe", "in.mp4") == [0.0, 1.0, 2.0]


def test_build_finalize_command():
    cmd = pp.build_finalize_command("ffmpeg", "L.txt", "src.mp4", "out.mp4")
    assert cmd[:1] == ["ffmpeg"]
    j = " ".join(cmd)
    assert "-f concat" in j and "-safe 0" in j
    # video copied from the concat (input 0), audio encoded from source (input 1)
    assert cmd.count("-i") == 2 and "L.txt" in cmd and "src.mp4" in cmd
    assert "0:v:0" in cmd and "1:a:0?" in cmd
    assert "-c:v" in cmd and "copy" in cmd and "-c:a" in cmd and "aac" in cmd
    assert "+faststart" in cmd and cmd[-1] == "out.mp4"


def test_count_video_frames_raises_on_non_numeric(monkeypatch):
    class R:
        stdout = "N/A\n"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    with pytest.raises(pp.FrameCountUnavailable):
        pp.count_video_frames("ffprobe", "x.mp4")


def test_count_video_frames_uses_count_packets(monkeypatch):
    captured = {}

    class R:
        stdout = "360\n"

    def fake(cmd, *a, **k):
        captured["cmd"] = cmd
        return R()

    monkeypatch.setattr(subprocess, "run", fake)
    assert pp.count_video_frames("ffprobe", "x.mp4") == 360
    assert "-count_packets" in captured["cmd"]
    assert "nb_read_packets" in " ".join(captured["cmd"])


def test_run_parallel_proxy_runs_chunks_concats_and_verifies(monkeypatch, tmp_path):
    # stub probe/keyframe/count so plan_chunks yields 2 chunks
    monkeypatch.setattr("event_video_cutter.ffmpeg_fade.probe_duration", lambda fp, s: 12.0)
    monkeypatch.setattr(pp, "probe_video_info", lambda fp, s: {"fps": 30.0, "width": 320, "height": 240})
    counts = iter([360, 360])  # source count, then output count (match -> ok)
    monkeypatch.setattr(pp, "count_video_frames", lambda fp, p: next(counts))
    monkeypatch.setattr(pp, "list_keyframes", lambda fp, s: [float(i) for i in range(12)])

    runs = {"popen": 0, "concat": 0}

    class FakeProc:
        returncode = 0

        def __init__(self):
            self.stdout = iter(["out_time_us=6000000\n"])

        def wait(self):
            pass

    def fake_popen(cmd, *a, **k):
        runs["popen"] += 1
        return FakeProc()

    def fake_run(cmd, *a, **k):
        runs["concat"] += 1  # the concat call

        class R:
            returncode = 0

        return R()

    monkeypatch.setattr(pp.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(pp.subprocess, "run", fake_run)
    seen = []
    pp.run_parallel_proxy("ffmpeg", "in.mp4", str(tmp_path / "o.mp4"),
                          ffprobe="ffprobe", n_workers=2, progress_cb=seen.append)
    assert runs["popen"] == 2   # two chunks encoded in parallel
    assert runs["concat"] == 1  # one concat
    assert seen[-1] == 100      # final progress


def test_run_parallel_proxy_raises_on_frame_mismatch(monkeypatch, tmp_path):
    monkeypatch.setattr("event_video_cutter.ffmpeg_fade.probe_duration", lambda fp, s: 12.0)
    monkeypatch.setattr(pp, "probe_video_info", lambda fp, s: {"fps": 30.0, "width": 320, "height": 240})
    counts = iter([360, 359])  # output != source -> mismatch
    monkeypatch.setattr(pp, "count_video_frames", lambda fp, p: next(counts))
    monkeypatch.setattr(pp, "list_keyframes", lambda fp, s: [float(i) for i in range(12)])

    class FakeProc:
        returncode = 0

        def __init__(self):
            self.stdout = iter([])

        def wait(self):
            pass

    monkeypatch.setattr(pp.subprocess, "Popen", lambda cmd, *a, **k: FakeProc())
    monkeypatch.setattr(pp.subprocess, "run", lambda cmd, *a, **k: type("R", (), {"returncode": 0})())
    with pytest.raises(pp.FrameCountMismatch):
        pp.run_parallel_proxy("ffmpeg", "in.mp4", str(tmp_path / "o.mp4"),
                              ffprobe="ffprobe", n_workers=2, progress_cb=lambda p: None)


def test_run_parallel_proxy_raises_when_single_chunk(monkeypatch, tmp_path):
    monkeypatch.setattr("event_video_cutter.ffmpeg_fade.probe_duration", lambda fp, s: 12.0)
    monkeypatch.setattr(pp, "probe_video_info", lambda fp, s: {"fps": 30.0, "width": 320, "height": 240})
    monkeypatch.setattr(pp, "count_video_frames", lambda fp, p: 360)
    monkeypatch.setattr(pp, "list_keyframes", lambda fp, s: [])  # no keyframes -> single chunk
    with pytest.raises(pp.NoParallelBenefit):
        pp.run_parallel_proxy("ffmpeg", "in.mp4", str(tmp_path / "o.mp4"),
                              ffprobe="ffprobe", n_workers=2, progress_cb=lambda p: None)


def test_run_parallel_proxy_raises_when_not_cfr(monkeypatch, tmp_path):
    # packet count far from duration*fps -> VFR/irregular -> refuse to parallelize
    monkeypatch.setattr("event_video_cutter.ffmpeg_fade.probe_duration", lambda fp, s: 12.0)
    monkeypatch.setattr(pp, "probe_video_info", lambda fp, s: {"fps": 30.0, "width": 320, "height": 240})
    monkeypatch.setattr(pp, "count_video_frames", lambda fp, p: 200)  # expected ~360
    monkeypatch.setattr(pp, "list_keyframes", lambda fp, s: [float(i) for i in range(12)])
    with pytest.raises(pp.NoParallelBenefit):
        pp.run_parallel_proxy("ffmpeg", "in.mp4", str(tmp_path / "o.mp4"),
                              ffprobe="ffprobe", n_workers=2, progress_cb=lambda p: None)


def test_run_parallel_proxy_survives_progress_cb_exception(monkeypatch, tmp_path):
    # A raising progress_cb must not abort the chunk / orphan ffmpeg.
    monkeypatch.setattr("event_video_cutter.ffmpeg_fade.probe_duration", lambda fp, s: 12.0)
    monkeypatch.setattr(pp, "probe_video_info", lambda fp, s: {"fps": 30.0, "width": 320, "height": 240})
    counts = iter([360, 360])
    monkeypatch.setattr(pp, "count_video_frames", lambda fp, p: next(counts))
    monkeypatch.setattr(pp, "list_keyframes", lambda fp, s: [float(i) for i in range(12)])

    waited = {"n": 0}

    class FakeProc:
        returncode = 0

        def __init__(self):
            self.stdout = iter(["out_time_us=6000000\n"])

        def wait(self):
            waited["n"] += 1

    monkeypatch.setattr(pp.subprocess, "Popen", lambda cmd, *a, **k: FakeProc())
    monkeypatch.setattr(pp.subprocess, "run", lambda cmd, *a, **k: type("R", (), {"returncode": 0})())

    def boom(_pct):
        raise KeyError("project deleted mid-transcode")

    # must NOT raise, and every chunk process must be waited on (no orphan)
    pp.run_parallel_proxy("ffmpeg", "in.mp4", str(tmp_path / "o.mp4"),
                          ffprobe="ffprobe", n_workers=2, progress_cb=boom)
    assert waited["n"] == 2


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_run_parallel_proxy_is_frame_exact(tmp_path):
    ffmpeg = "ffmpeg"
    src = str(tmp_path / "in.mp4")
    dst = str(tmp_path / "out.mp4")
    # 12s CFR @30fps = 360 frames, keyframe every 30 frames (1s) so a 2-way split
    # lands on a real keyframe at frame 180.
    subprocess.run([
        ffmpeg, "-hide_banner", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=12:size=320x240:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
        "-c:v", "libx264", "-g", "30", "-keyint_min", "30", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", src,
    ], check=True, capture_output=True)
    src_frames = pp.count_video_frames("ffprobe", src)

    pp.run_parallel_proxy(ffmpeg, src, dst, video_codec="libx264",
                          ffprobe="ffprobe", n_workers=2, progress_cb=lambda p: None)

    assert os.path.exists(dst)
    # frame-exact: the concatenated proxy has exactly as many frames as the source
    assert pp.count_video_frames("ffprobe", dst) == src_frames

    # the finalize step muxed one continuous audio track from the source; its
    # duration should match the video (no per-chunk truncation / seam gap)
    def stream_duration(stream):
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", stream,
             "-show_entries", "stream=duration", "-of",
             "default=nokey=1:noprint_wrappers=1", dst],
            capture_output=True, text=True,
        )
        return float(r.stdout.strip())
    assert abs(stream_duration("a:0") - stream_duration("v:0")) < 0.5
