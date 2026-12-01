import subprocess

import pytest

import event_video_cutter.audio_post as ap

CFG = {"enabled": True, "target_lufs": -14.0, "threshold_db": -18.0, "ratio": 3.0}

SAMPLE_STDERR = """\
[Parsed_loudnorm_0 @ 000]
{
	"input_i" : "-19.65",
	"input_tp" : "-3.46",
	"input_lra" : "5.30",
	"input_thresh" : "-30.08",
	"output_i" : "-14.00",
	"output_tp" : "-1.49",
	"output_lra" : "4.80",
	"output_thresh" : "-24.42",
	"normalization_type" : "dynamic",
	"target_offset" : "0.30"
}
"""


def test_acompressor_converts_db_to_linear():
    s = ap.acompressor_filter(CFG)
    # -18 dB -> 10 ** (-18/20) = 0.125893
    assert s.startswith("acompressor=threshold=0.125893")
    assert "ratio=3.0" in s
    assert "attack=20" in s and "release=250" in s


def test_build_measure_filter_has_compressor_fade_and_json():
    f = ap.build_measure_filter(CFG, duration=10.0, fade_seconds=1.0)
    assert f.startswith("acompressor=threshold=")
    assert "afade=t=in:st=0:d=1.0" in f
    assert "afade=t=out:st=9.0:d=1.0" in f
    assert "loudnorm=I=-14.0:TP=-1.0:LRA=11.0:print_format=json" in f


def test_parse_loudnorm_json_extracts_measured():
    m = ap.parse_loudnorm_json(SAMPLE_STDERR)
    assert m["input_i"] == "-19.65"
    assert m["target_offset"] == "0.30"


def test_parse_loudnorm_json_raises_when_absent():
    with pytest.raises(RuntimeError):
        ap.parse_loudnorm_json("no json here")


def test_build_apply_command_copies_video_with_measured_audio():
    measured = ap.parse_loudnorm_json(SAMPLE_STDERR)
    cmd = ap.build_apply_command(
        "ffmpeg", "in.mp4", "out.mp4", duration=10.0, fade_seconds=1.0,
        cfg=CFG, measured=measured,
    )
    joined = " ".join(cmd)
    assert cmd[0] == "ffmpeg" and cmd[-1] == "out.mp4"
    # Preset video is preserved: copy, no -vf, no video re-encode.
    assert "-c:v copy" in joined and "-vf" not in joined and "libx264" not in joined
    # Audio: compressor + audio fade + measured loudnorm.
    assert "afade=t=in:st=0:d=1.0,afade=t=out:st=9.0:d=1.0" in joined
    assert "measured_I=-19.65" in joined and "measured_TP=-3.46" in joined
    assert "measured_LRA=5.30" in joined and "measured_thresh=-30.08" in joined
    assert "offset=0.30" in joined and "linear=true" in joined
    assert "aac" in cmd and "256k" in cmd


def test_build_av_fade_command_joins_source_ch1_ch2_stereo():
    cmd = ap.build_av_fade_command("ffmpeg", "raw.mp4", "src.mp4", "out.mp4", 2.0, 10.0, 1.0)
    j = " ".join(cmd)
    assert "-c:v copy" in j
    assert "[1:a:0][1:a:1]join=inputs=2:channel_layout=stereo" in j
    assert "afade=t=in:st=0:d=1.0" in j and "afade=t=out:st=9.0:d=1.0" in j
    assert "-ar 48000" in j
    assert "-ss" in cmd  # source seeked to the segment in-point
    assert cmd[-1] == "out.mp4"


def test_build_av_apply_command_normalized_stereo():
    measured = ap.parse_loudnorm_json(SAMPLE_STDERR)
    cmd = ap.build_av_apply_command(
        "ffmpeg", "raw.mp4", "src.mp4", "out.mp4", 2.0, 10.0, CFG, 1.0, measured
    )
    j = " ".join(cmd)
    assert "-c:v copy" in j
    assert "[1:a:0][1:a:1]join=inputs=2:channel_layout=stereo" in j
    assert "measured_I=-19.65" in j and "linear=true" in j
    assert "alimiter=limit=0.8913:level=disabled" in j  # true-peak brickwall at -1 dBTP
    assert "-ar 48000" in j and cmd[-1] == "out.mp4"


def test_run_normalized_render_does_two_passes(monkeypatch):
    calls = []

    class R:
        stderr = SAMPLE_STDERR

    def fake_run(cmd, *a, **k):
        calls.append(cmd)
        return R()

    monkeypatch.setattr(subprocess, "run", fake_run)
    ap.run_normalized_render("ffmpeg", "in.mp4", "out.mp4", 10.0, 1.0, CFG)
    assert len(calls) == 2
    # pass 1: measure (-f null, print_format=json)
    assert "-f" in calls[0] and "null" in calls[0]
    assert "print_format=json" in " ".join(calls[0])
    # pass 2: apply (measured values + output file)
    assert "measured_I=-19.65" in " ".join(calls[1])
    assert calls[1][-1] == "out.mp4"


def test_parse_loudnorm_json_ignores_trailing_braces():
    # ffmpeg can print log lines with stray braces after the JSON block.
    noisy = SAMPLE_STDERR + "\n[afifo @ 0x1] {} EOF on input\nsize=N/A time=00:00:06\n"
    m = ap.parse_loudnorm_json(noisy)
    assert m["input_i"] == "-19.65" and m["target_offset"] == "0.30"


import os
import shutil


def _measure_integrated(ffmpeg, path):
    cmd = [ffmpeg, "-hide_banner", "-i", path,
           "-af", "loudnorm=print_format=json", "-f", "null", "-"]
    r = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return float(ap.parse_loudnorm_json(r.stderr)["input_i"])


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_run_normalized_render_hits_target(tmp_path):
    ffmpeg = "ffmpeg"
    src = str(tmp_path / "in.mp4")
    dst = str(tmp_path / "out.mp4")
    # 6s of video + a quiet 440 Hz tone (well below -14 LUFS so we can see it lifted)
    subprocess.run([
        ffmpeg, "-hide_banner", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=6:size=320x240:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-af", "volume=-30dB",
        "-c:v", "libx264", "-c:a", "aac", "-shortest", src,
    ], check=True, capture_output=True)
    cfg = {"enabled": True, "target_lufs": -14.0, "threshold_db": -18.0, "ratio": 3.0}
    ap.run_normalized_render(ffmpeg, src, dst, duration=6.0, fade_seconds=1.0, cfg=cfg)
    assert os.path.exists(dst)
    measured = _measure_integrated(ffmpeg, dst)
    # within 2 LU of the -14 LUFS target
    assert abs(measured - (-14.0)) <= 2.0
