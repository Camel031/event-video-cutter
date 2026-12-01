"""Frame and second conversions. Fade durations are specified in seconds."""


def seconds_to_frames(seconds: float, fps: float) -> int:
    """Convert a duration in seconds to whole frames, rounded to nearest."""
    return round(seconds * fps)


def frames_to_seconds(frames: int, fps: float) -> float:
    """Convert a frame count to seconds."""
    return frames / fps
