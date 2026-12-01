from event_video_cutter.timecode import seconds_to_frames, frames_to_seconds


def test_seconds_to_frames_5994_rounds_to_nearest():
    # 1 second at 59.94 fps = 59.94 frames -> 60 after rounding
    assert seconds_to_frames(1.0, 59.94) == 60


def test_seconds_to_frames_half_second():
    assert seconds_to_frames(0.5, 59.94) == 30


def test_frames_to_seconds_inverse():
    assert frames_to_seconds(60, 59.94) == 60 / 59.94


def test_seconds_to_frames_zero():
    assert seconds_to_frames(0.0, 59.94) == 0
