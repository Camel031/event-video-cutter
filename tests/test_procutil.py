import subprocess

import pytest

from event_video_cutter import procutil

NOSLEEP = lambda *_: None  # noqa: E731 - don't actually wait in tests
LAUNCH = 3221225794  # 0xC0000142 STATUS_DLL_INIT_FAILED


def test_retries_transient_launch_failure_then_succeeds(monkeypatch):
    n = {"c": 0}

    def fake_run(cmd, **k):
        n["c"] += 1
        if n["c"] < 3:
            raise subprocess.CalledProcessError(LAUNCH, cmd)
        return "OK"

    monkeypatch.setattr(procutil.subprocess, "run", fake_run)
    assert procutil.run(["ffprobe"], sleep=NOSLEEP) == "OK"
    assert n["c"] == 3  # two transient failures, third attempt succeeds


def test_does_not_retry_a_genuine_error(monkeypatch):
    n = {"c": 0}

    def fake_run(cmd, **k):
        n["c"] += 1
        raise subprocess.CalledProcessError(1, cmd)  # real ffmpeg failure

    monkeypatch.setattr(procutil.subprocess, "run", fake_run)
    with pytest.raises(subprocess.CalledProcessError):
        procutil.run(["ffmpeg"], sleep=NOSLEEP)
    assert n["c"] == 1  # not retried


def test_gives_up_after_exhausting_retries(monkeypatch):
    n = {"c": 0}

    def fake_run(cmd, **k):
        n["c"] += 1
        raise subprocess.CalledProcessError(LAUNCH, cmd)

    monkeypatch.setattr(procutil.subprocess, "run", fake_run)
    with pytest.raises(subprocess.CalledProcessError):
        procutil.run(["ffprobe"], retries=2, sleep=NOSLEEP)
    assert n["c"] == 3  # initial + 2 retries


def test_passes_kwargs_and_returns_result(monkeypatch):
    captured = {}

    def fake_run(cmd, **k):
        captured["cmd"] = cmd
        captured.update(k)
        return "R"

    monkeypatch.setattr(procutil.subprocess, "run", fake_run)
    out = procutil.run(["ffmpeg", "-i", "x"], check=True, capture_output=True, text=True)
    assert out == "R"
    assert captured["cmd"] == ["ffmpeg", "-i", "x"]
    assert captured["check"] is True and captured["capture_output"] is True
    # the retry-control kwargs must NOT leak into subprocess.run
    assert "retries" not in captured and "sleep" not in captured
