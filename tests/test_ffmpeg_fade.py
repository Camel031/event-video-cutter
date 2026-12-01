import os

import pytest

from event_video_cutter.ffmpeg_fade import (
    build_fade_command,
    probe_duration,
    video_fade_filter,
    audio_fade_filter,
)

TEST_SOURCE = os.environ.get("TEST_SOURCE", "")


def test_fade_command_structure():
    cmd = build_fade_command(
        ffmpeg="ffmpeg",
        src="in.mp4",
        dst="out.mp4",
        duration_seconds=10.0,
        fade_seconds=1.0,
    )
    assert cmd[0] == "ffmpeg"
    assert "-i" in cmd
    assert "in.mp4" in cmd
    assert cmd[-1] == "out.mp4"


def test_fade_filters_use_correct_out_start():
    # fade out should start at duration - fade_seconds = 9.0
    cmd = build_fade_command("ffmpeg", "in.mp4", "out.mp4", 10.0, 1.0)
    joined = " ".join(cmd)
    assert "fade=t=in:st=0:d=1.0" in joined
    assert "fade=t=out:st=9.0:d=1.0" in joined
    assert "afade=t=in:st=0:d=1.0" in joined
    assert "afade=t=out:st=9.0:d=1.0" in joined


def test_fade_default_codec_is_libx264():
    cmd = build_fade_command("ffmpeg", "in.mp4", "out.mp4", 10.0, 1.0)
    assert "libx264" in cmd


def test_fade_can_opt_into_nvenc():
    cmd = build_fade_command(
        "ffmpeg", "in.mp4", "out.mp4", 10.0, 1.0, video_codec="h264_nvenc"
    )
    assert "h264_nvenc" in cmd


@pytest.mark.resolve
def test_probe_duration_positive():
    if not TEST_SOURCE:
        pytest.skip("set TEST_SOURCE env var to a media file")
    assert probe_duration("ffprobe", TEST_SOURCE) > 0


def test_video_and_audio_fade_filter_strings():
    assert video_fade_filter(10.0, 1.0) == "fade=t=in:st=0:d=1.0,fade=t=out:st=9.0:d=1.0"
    assert audio_fade_filter(10.0, 1.0) == "afade=t=in:st=0:d=1.0,afade=t=out:st=9.0:d=1.0"


def test_audio_only_fade_command_copies_video():
    from event_video_cutter.ffmpeg_fade import build_audio_fade_command

    cmd = build_audio_fade_command("ffmpeg", "in.mp4", "out.mp4", 10.0, 1.0)
    j = " ".join(cmd)
    assert "-c:v copy" in j
    assert "afade=t=in:st=0:d=1.0" in j and "afade=t=out:st=9.0:d=1.0" in j
    assert "-vf" not in j  # no video filter, no video re-encode
    assert "libx264" not in j
