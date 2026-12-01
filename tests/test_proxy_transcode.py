import os

import pytest

from event_video_cutter.proxy_transcode import (
    build_proxy_command,
    percent_from_progress,
    run_proxy,
    probe_video_info,
)

TEST_SOURCE = os.environ.get("TEST_SOURCE", "")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")


class _FakeProgressProc:
    """Stub Popen for the single-pass -progress path."""

    returncode = 0

    def __init__(self):
        self.stdout = iter(["out_time_us=1000000\n"])

    def wait(self):
        pass


def test_proxy_command_scales_to_720():
    cmd = build_proxy_command("ffmpeg", "in.mp4", "out.mp4")
    assert "scale=-2:720" in " ".join(cmd)


def test_proxy_command_burns_frame_number():
    joined = " ".join(build_proxy_command("ffmpeg", "in.mp4", "out.mp4"))
    assert "drawtext" in joined
    assert "%{n}" in joined


def test_proxy_command_default_libx264():
    assert "libx264" in build_proxy_command("ffmpeg", "in.mp4", "out.mp4")


def test_proxy_command_enables_faststart():
    # The browser annotation tool streams the proxy via HTTP Range; without the
    # moov atom up front (faststart) HTML5 video stalls at readyState 0.
    cmd = build_proxy_command("ffmpeg", "in.mp4", "out.mp4")
    assert "-movflags" in cmd
    assert "+faststart" in cmd
    # faststart is a muxer option and must precede the output path.
    assert cmd.index("+faststart") < cmd.index("out.mp4")


def test_proxy_command_forces_8bit_420():
    # Source footage is 10-bit 4:2:2 (yuv422p10le); browsers only decode H.264
    # up to 8-bit 4:2:0. Force yuv420p so the proxy plays in the annotation tool.
    cmd = build_proxy_command("ffmpeg", "in.mp4", "out.mp4")
    assert "-pix_fmt" in cmd
    assert "yuv420p" in cmd


def test_proxy_command_escapes_font_colon():
    joined = " ".join(
        build_proxy_command(
            "ffmpeg", "in.mp4", "out.mp4", font_path="C:/Windows/Fonts/consola.ttf"
        )
    )
    assert "C\\:/Windows/Fonts/consola.ttf" in joined


def test_proxy_command_can_opt_into_nvenc():
    cmd = build_proxy_command("ffmpeg", "in.mp4", "out.mp4", video_codec="h264_nvenc")
    assert "h264_nvenc" in cmd


def test_proxy_command_default_start_number_zero():
    joined = " ".join(build_proxy_command("ffmpeg", "in.mp4", "out.mp4"))
    assert "start_number=0" in joined
    # default single-pass has no seek / frame-limit / shortest
    cmd = build_proxy_command("ffmpeg", "in.mp4", "out.mp4")
    assert "-ss" not in cmd and "-frames:v" not in cmd and "-shortest" not in cmd


def test_proxy_command_chunk_params():
    cmd = build_proxy_command(
        "ffmpeg", "in.mp4", "out.mp4", start_number=180, seek=6.006, frames=180,
        with_audio=False,
    )
    joined = " ".join(cmd)
    assert "start_number=180" in joined
    # -ss must precede -i (input seek)
    assert "-ss" in cmd and cmd.index("-ss") < cmd.index("-i")
    assert cmd[cmd.index("-ss") + 1] == "6.006"
    # -frames:v bounds the video and precedes the dst
    assert "-frames:v" in cmd and cmd[cmd.index("-frames:v") + 1] == "180"
    assert cmd.index("-frames:v") < cmd.index("out.mp4")
    # video-only chunk: no audio, no -shortest (audio is added by the finalize step)
    assert "-an" in cmd
    assert "-c:a" not in cmd and "-shortest" not in cmd


def test_proxy_command_default_has_audio():
    cmd = build_proxy_command("ffmpeg", "in.mp4", "out.mp4")
    assert "-c:a" in cmd and "aac" in cmd
    assert "-an" not in cmd


def test_probe_video_info_raises_on_malformed_output(monkeypatch):
    import subprocess as _sp

    class R:
        stdout = "1920\n"  # missing height + rate lines

    monkeypatch.setattr(_sp, "run", lambda *a, **k: R())
    with pytest.raises(ValueError):
        probe_video_info("ffprobe", "in.mp4")


def test_percent_from_progress_zero():
    assert percent_from_progress(0, 10_000_000) == 0


def test_percent_from_progress_half():
    assert percent_from_progress(5_000_000, 10_000_000) == 50


def test_percent_from_progress_full():
    assert percent_from_progress(10_000_000, 10_000_000) == 100


def test_percent_from_progress_clamps_above_100():
    assert percent_from_progress(20_000_000, 10_000_000) == 100


def test_percent_from_progress_total_non_positive():
    assert percent_from_progress(5_000_000, 0) == 0
    assert percent_from_progress(5_000_000, -1) == 0


def test_run_proxy_delegates_to_parallel_when_enabled(monkeypatch):
    import event_video_cutter.parallel_proxy as pp
    monkeypatch.setattr("event_video_cutter.ffmpeg_fade.probe_duration", lambda fp, s: 1200.0)
    called = {}
    monkeypatch.setattr(pp, "run_parallel_proxy",
                        lambda *a, **k: called.setdefault("parallel", True))
    # if it delegated, the single-pass subprocess path must NOT run
    monkeypatch.setattr("event_video_cutter.proxy_transcode.subprocess.Popen",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("single-pass ran")))
    run_proxy("ffmpeg", "in.mp4", "out.mp4", progress_cb=lambda p: None,
              parallel_workers=2, chunk_min_seconds=600.0)
    assert called.get("parallel")


def test_run_proxy_falls_back_when_parallel_errors(monkeypatch):
    import event_video_cutter.parallel_proxy as pp
    monkeypatch.setattr("event_video_cutter.ffmpeg_fade.probe_duration", lambda fp, s: 1200.0)

    def boom(*a, **k):
        raise pp.ChunkFailed("nope")

    monkeypatch.setattr(pp, "run_parallel_proxy", boom)
    fellback = {}
    monkeypatch.setattr("event_video_cutter.proxy_transcode.subprocess.Popen",
                        lambda cmd, *a, **k: fellback.setdefault("proc", _FakeProgressProc()))
    run_proxy("ffmpeg", "in.mp4", "out.mp4", progress_cb=lambda p: None,
              parallel_workers=2, chunk_min_seconds=600.0)
    assert fellback.get("proc")  # single-pass path executed after fallback


def test_run_proxy_single_pass_when_short(monkeypatch):
    import event_video_cutter.parallel_proxy as pp
    monkeypatch.setattr("event_video_cutter.ffmpeg_fade.probe_duration", lambda fp, s: 60.0)
    monkeypatch.setattr(pp, "run_parallel_proxy",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not parallelize short clip")))
    ran = {}
    monkeypatch.setattr("event_video_cutter.proxy_transcode.subprocess.Popen",
                        lambda cmd, *a, **k: ran.setdefault("proc", _FakeProgressProc()))
    run_proxy("ffmpeg", "in.mp4", "out.mp4", progress_cb=lambda p: None,
              parallel_workers=2, chunk_min_seconds=600.0)
    assert ran.get("proc")


@pytest.mark.resolve
def test_run_proxy_outputs_720p(tmp_path):
    if not TEST_SOURCE:
        pytest.skip("set TEST_SOURCE")
    dst = str(tmp_path / "proxy.mp4")
    run_proxy(FFMPEG, TEST_SOURCE, dst)
    info = probe_video_info(FFPROBE, dst)
    assert info["height"] == 720
    assert info["width"] % 2 == 0
