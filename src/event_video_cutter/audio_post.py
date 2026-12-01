"""Per-segment audio post: acompressor + two-pass loudnorm to a YouTube target."""
import json
import subprocess

from event_video_cutter import procutil

from event_video_cutter.ffmpeg_fade import audio_fade_filter

# Stored per-project; absent column -> these defaults (audio processing off).
DEFAULT_AUDIO = {
    "enabled": False,
    "target_lufs": -14.0,
    "threshold_db": -18.0,
    "ratio": 3.0,
}

# Fixed (not exposed in the UI). YouTube true-peak ceiling, EBU default LRA,
# and acompressor envelope. makeup stays at ffmpeg's default 1 (loudnorm sets
# the final level, so the compressor needs no make-up gain).
TRUE_PEAK = -1.0
LRA = 11.0
ATTACK_MS = 20
RELEASE_MS = 250


def _db_to_linear(db: float) -> float:
    """Convert dBFS to linear amplitude (acompressor threshold is linear)."""
    return 10 ** (db / 20.0)


def acompressor_filter(cfg: dict) -> str:
    """Build the acompressor filter string from a config dict."""
    thr = _db_to_linear(cfg["threshold_db"])
    return (
        f"acompressor=threshold={thr:.6f}:ratio={float(cfg['ratio'])}:"
        f"attack={ATTACK_MS}:release={RELEASE_MS}"
    )


def _loudnorm_base(cfg: dict) -> str:
    return f"loudnorm=I={float(cfg['target_lufs'])}:TP={TRUE_PEAK}:LRA={LRA}"


def build_measure_filter(cfg: dict, duration: float, fade_seconds: float) -> str:
    """Pass-1 -af: compressor + fade, then loudnorm measuring to JSON.

    The compressor and fade are included so the measurement reflects exactly the
    audio that pass 2 will normalise (two-pass loudnorm requires identical pre-chain).
    """
    return (
        f"{acompressor_filter(cfg)},"
        f"{audio_fade_filter(duration, fade_seconds)},"
        f"{_loudnorm_base(cfg)}:print_format=json"
    )


def parse_loudnorm_json(stderr: str) -> dict:
    """Extract the loudnorm JSON object ffmpeg prints to stderr.

    Anchors on the "input_i" key, then takes the enclosing braces, so trailing
    log lines that happen to contain stray braces cannot displace the search
    onto the wrong block.
    """
    key = stderr.rfind('"input_i"')
    if key == -1:
        raise RuntimeError("could not find loudnorm JSON in ffmpeg output")
    start = stderr.rfind("{", 0, key)
    end = stderr.find("}", key)
    if start == -1 or end == -1:
        raise RuntimeError("could not find loudnorm JSON in ffmpeg output")
    return json.loads(stderr[start:end + 1])


def measure_loudness(ffmpeg: str, src: str, cfg: dict, duration: float,
                     fade_seconds: float) -> dict:
    """Run the measurement pass and return the parsed loudnorm measurements."""
    cmd = [
        ffmpeg, "-hide_banner", "-i", src,
        "-af", build_measure_filter(cfg, duration, fade_seconds),
        "-f", "null", "-",
    ]
    result = procutil.run(cmd, check=True, capture_output=True, text=True)
    return parse_loudnorm_json(result.stderr)


def build_apply_command(ffmpeg: str, src: str, dst: str, duration: float,
                        fade_seconds: float, cfg: dict, measured: dict) -> list[str]:
    """Pass-2 argv: copy the preset-rendered video untouched (-c:v copy) and apply
    compressor + audio fade + measured linear loudnorm to the audio only.

    The video already carries the Resolve render preset and its in-Resolve fade, so
    it must NOT be re-encoded here; only the audio is processed.
    """
    af = (
        f"{acompressor_filter(cfg)},"
        f"{audio_fade_filter(duration, fade_seconds)},"
        f"{_loudnorm_base(cfg)}:"
        f"measured_I={measured['input_i']}:measured_TP={measured['input_tp']}:"
        f"measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}:"
        f"offset={measured['target_offset']}:linear=true"
    )
    return [
        ffmpeg, "-y", "-i", src,
        "-c:v", "copy",
        "-af", af,
        "-c:a", "aac", "-b:a", "256k",
        dst,
    ]


def run_normalized_render(ffmpeg: str, src: str, dst: str, duration: float,
                          fade_seconds: float, cfg: dict) -> None:
    """Two-pass: measure, then apply compressor + linear loudnorm + fades.

    cfg requires keys: target_lufs, threshold_db, ratio. The caller is
    responsible for checking cfg["enabled"] before calling this.
    """
    measured = measure_loudness(ffmpeg, src, cfg, duration, fade_seconds)
    cmd = build_apply_command(ffmpeg, src, dst, duration, fade_seconds, cfg, measured)
    procutil.run(cmd, check=True)


# --- Source-audio AV pass -------------------------------------------------------
# The camera records each mic as a SEPARATE mono stream. The Resolve render
# collapses them to an unusable mix, so we take the video from the Resolve render
# (-c:v copy) and pull audio from the ORIGINAL SOURCE: streams ch1 -> L, ch2 -> R
# joined into a stereo pair, seeked to the segment's in-point.


def _stereo_join(idx: int) -> str:
    """Join source mic streams ch1+ch2 of ffmpeg input `idx` into a stereo pair."""
    return f"[{idx}:a:0][{idx}:a:1]join=inputs=2:channel_layout=stereo"


def build_av_fade_command(ffmpeg: str, raw: str, src: str, dst: str,
                          in_sec: float, dur: float, fade_seconds: float) -> list[str]:
    """No normalization: copy preset video from `raw`; audio = source ch1/ch2 stereo + fade @48k."""
    af = f"{_stereo_join(1)},{audio_fade_filter(dur, fade_seconds)}[a]"
    return [
        ffmpeg, "-y", "-i", raw, "-ss", f"{in_sec:.3f}", "-i", src,
        "-map", "0:v:0", "-c:v", "copy",
        "-filter_complex", af, "-map", "[a]",
        "-t", f"{dur:.3f}", "-c:a", "aac", "-b:a", "256k", "-ar", "48000", dst,
    ]


def build_av_measure_command(ffmpeg: str, src: str, in_sec: float, dur: float,
                             cfg: dict, fade_seconds: float) -> list[str]:
    """Measurement pass over the joined source stereo (source is the only input)."""
    af = (
        f"{_stereo_join(0)},{acompressor_filter(cfg)},"
        f"{audio_fade_filter(dur, fade_seconds)},{_loudnorm_base(cfg)}:print_format=json[a]"
    )
    return [
        ffmpeg, "-hide_banner", "-ss", f"{in_sec:.3f}", "-i", src,
        "-filter_complex", af, "-map", "[a]", "-t", f"{dur:.3f}", "-f", "null", "-",
    ]


def build_av_apply_command(ffmpeg: str, raw: str, src: str, dst: str, in_sec: float,
                           dur: float, cfg: dict, fade_seconds: float, measured: dict) -> list[str]:
    """Apply pass: preset video copied; source ch1/ch2 stereo + compressor + fade + linear loudnorm @48k."""
    # alimiter after loudnorm brickwalls the true peak at TRUE_PEAK dBTP: linear-mode
    # loudnorm preserves dynamics but doesn't hard-limit, so peaks can creep above the
    # ceiling. level=disabled keeps it a peak limiter only (no auto loudness change).
    tp_limit = 10 ** (TRUE_PEAK / 20)
    af = (
        f"{_stereo_join(1)},{acompressor_filter(cfg)},"
        f"{audio_fade_filter(dur, fade_seconds)},{_loudnorm_base(cfg)}:"
        f"measured_I={measured['input_i']}:measured_TP={measured['input_tp']}:"
        f"measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}:"
        f"offset={measured['target_offset']}:linear=true,"
        f"alimiter=limit={tp_limit:.4f}:level=disabled[a]"
    )
    return [
        ffmpeg, "-y", "-i", raw, "-ss", f"{in_sec:.3f}", "-i", src,
        "-map", "0:v:0", "-c:v", "copy",
        "-filter_complex", af, "-map", "[a]",
        "-t", f"{dur:.3f}", "-c:a", "aac", "-b:a", "256k", "-ar", "48000", dst,
    ]


def run_av(ffmpeg: str, raw: str, src: str, dst: str, in_sec: float, dur: float,
           fade_seconds: float, cfg: dict) -> None:
    """Mux preset video (`raw`) with source ch1/ch2 stereo audio + fade, normalising
    to the YouTube target when cfg['enabled']. cfg may be empty/None for fade-only."""
    if cfg and cfg.get("enabled"):
        mcmd = build_av_measure_command(ffmpeg, src, in_sec, dur, cfg, fade_seconds)
        measured = parse_loudnorm_json(
            procutil.run(mcmd, check=True, capture_output=True, text=True).stderr
        )
        cmd = build_av_apply_command(ffmpeg, raw, src, dst, in_sec, dur, cfg, fade_seconds, measured)
    else:
        cmd = build_av_fade_command(ffmpeg, raw, src, dst, in_sec, dur, fade_seconds)
    procutil.run(cmd, check=True)
