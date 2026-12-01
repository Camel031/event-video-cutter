from fastapi.testclient import TestClient

from event_video_cutter.api import create_app


def _client(tmp_path):
    app = create_app(db_path=str(tmp_path / "db.sqlite"))
    app.state.source_exists = lambda p: True
    # No session secret is configured in tests; open the auth gate the same way
    # local dev does (CONSOLE_ALLOW_OPEN=1) so the request reaches the route.
    app.state.allow_open = True
    return TestClient(app)


def test_mobile_route_serves_html(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/m")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    # mobile.html carries a marker the desktop page does not
    assert "data-app=\"mobile\"" in resp.text


def test_desktop_index_has_mobile_redirect(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/")
    assert resp.status_code == 200
    # desktop page carries the redirect guard so narrow screens go to /m
    assert "evc_force_desktop" in resp.text
    assert "/m" in resp.text


def test_mobile_page_has_no_redirect_marker(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/m")
    # mobile page must not redirect back to desktop automatically
    assert "location.replace('/')" not in resp.text
