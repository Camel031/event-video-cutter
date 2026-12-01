import os

import pytest

from event_video_cutter.resolve_client import connect, ResolveHandles

TEST_SOURCE = os.environ.get("TEST_SOURCE", "")


@pytest.mark.resolve
def test_connect_returns_handles():
    if not TEST_SOURCE:
        pytest.skip("set TEST_SOURCE to enable Resolve integration tests")
    handles = connect()
    assert isinstance(handles, ResolveHandles)
    assert handles.resolve is not None
    assert handles.project is not None
    # Product name confirms Studio (external scripting only works on Studio)
    assert "Resolve" in handles.resolve.GetProductName()
