from event_video_cutter.resolve_fade import fade_frames


class _Item:
    """Minimal stand-in for a Resolve TimelineItem (only GetDuration is used)."""

    def __init__(self, duration: int) -> None:
        self._d = duration

    def GetDuration(self) -> int:
        return self._d


def test_fade_frames_caps_at_half_segment():
    # 30 fps, 2.5 s fade -> want 75 frames, but a 100-frame clip caps at (100-1)//2.
    assert fade_frames(_Item(100), 30.0, 2.5) == 49


def test_fade_frames_uses_requested_length_on_long_clips():
    # round(2.5 * 30) = 75, well under the half-segment cap on a 1000-frame clip.
    assert fade_frames(_Item(1000), 30.0, 2.5) == 75


def test_fade_frames_minimum_one_frame():
    assert fade_frames(_Item(3), 30.0, 2.5) == 1
