from event_video_cutter.naming import sanitize_filename, dedupe_name


def test_sanitize_removes_illegal_chars():
    assert sanitize_filename('a/b:c*d?e"f<g>h|i\\j') == "abcdefghij"


def test_sanitize_trims_whitespace():
    assert sanitize_filename("  開場  ") == "開場"


def test_sanitize_keeps_cjk_and_digits():
    assert sanitize_filename("01_開場表演") == "01_開場表演"


def test_dedupe_name_no_collision_returns_same():
    assert dedupe_name("01_開場", set()) == "01_開場"


def test_dedupe_name_collision_adds_suffix():
    existing = {"01_開場"}
    assert dedupe_name("01_開場", existing) == "01_開場_2"


def test_dedupe_name_multiple_collisions():
    existing = {"01_開場", "01_開場_2"}
    assert dedupe_name("01_開場", existing) == "01_開場_3"
