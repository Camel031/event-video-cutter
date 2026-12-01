import os

from event_video_cutter.dir_picker import list_dir


def test_list_dir_lists_subdirs_only(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "f.txt").write_text("x")
    res = list_dir(str(tmp_path))
    assert res["dirs"] == ["a", "b"]  # files excluded, sorted
    assert res["drives"] == []
    assert res["parent"] == os.path.dirname(os.path.abspath(str(tmp_path)))


def test_list_dir_empty_lists_drives():
    res = list_dir("")
    assert res["parent"] is None
    assert res["dirs"] == []
    assert res["drives"]  # at least one drive root on Windows
    assert all(d.endswith(":\\") for d in res["drives"])


def test_list_dir_bad_path_returns_error(tmp_path):
    res = list_dir(str(tmp_path / "does_not_exist"))
    assert res["dirs"] == []
    assert "error" in res
