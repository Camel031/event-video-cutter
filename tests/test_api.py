import time
import urllib.error

import pytest
from fastapi.testclient import TestClient

from event_video_cutter.api import create_app
from event_video_cutter.auth import hash_password


def _auth_app(tmp_path, db="db.sqlite"):
    """App with login active + one user, but NOT logged in (for gate tests)."""
    app = create_app(db_path=str(tmp_path / db))
    app.state.source_exists = lambda p: True
    app.state.session_secret = "test-secret"
    app.state.cookie_secure = False  # TestClient speaks http; keep the cookie
    app.state.login_fail_delay = 0
    app.state.store.upsert_user("tester", hash_password("pw"))
    return app


@pytest.fixture
def client(tmp_path):
    # Login is active in these tests; the fixture logs in so existing tests run
    # authenticated. Gate-specific tests build their own un-logged-in client.
    app = _auth_app(tmp_path)
    c = TestClient(app)
    r = c.post("/api/login", json={"username": "tester", "password": "pw"})
    assert r.status_code == 200
    return c


def test_create_project_returns_id(client):
    resp = client.post(
        "/api/projects", json={"source_file": "a.mp4", "fade_seconds": 1.0}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] > 0
    assert body["status"] == "created"


def test_list_projects(client):
    client.post("/api/projects", json={"source_file": "a.mp4", "fade_seconds": 1.0})
    resp = client.get("/api/projects")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


def test_get_missing_project_404(client):
    resp = client.get("/api/projects/999")
    assert resp.status_code == 404


def test_create_multi_and_status_rollup(client):
    r = client.post(
        "/api/projects",
        json={"sources": ["D:/a.mp4", "D:/b.mp4"], "fade_seconds": 1.0},
    )
    assert r.status_code == 200
    body = r.json()
    assert len(body["parts"]) == 2
    assert body["status"] == "created"


def test_create_requires_a_source(client):
    r = client.post("/api/projects", json={"fade_seconds": 1.0})
    assert r.status_code == 400


def test_startup_resets_orphaned_processing(tmp_path):
    # A crash mid-render leaves a project stuck in "processing" with no worker; the
    # next create_app() must demote it to process_error so it is re-triggerable.
    db = str(tmp_path / "orphan.sqlite")
    app1 = create_app(db_path=db)
    pid = app1.state.store.create_project_multi(["a.mp4"], 1.0).id
    app1.state.store.update_project(pid, status="processing")
    assert app1.state.store.get_project(pid).status == "processing"

    app2 = create_app(db_path=db)
    assert app2.state.store.get_project(pid).status == "process_error"


def test_startup_resets_orphaned_transcoding_parts(tmp_path):
    # A console crash mid-transcode leaves a part stuck in "transcoding" with no
    # worker; the transcode endpoint only picks created/error parts, so the next
    # create_app() must demote it to error to make it re-triggerable.
    db = str(tmp_path / "orphan.sqlite")
    app1 = create_app(db_path=db)
    store1 = app1.state.store
    proj = store1.create_project_multi(["a.mp4", "b.mp4"], 1.0)
    stuck, done = (pt["part_id"] for pt in proj.parts)
    store1.update_part(proj.id, stuck, status="transcoding", progress=53)
    store1.update_part(proj.id, done, status="proxy_ready", progress=100)

    app2 = create_app(db_path=db)
    parts = {pt["part_id"]: pt for pt in app2.state.store.get_project(proj.id).parts}
    assert parts[stuck]["status"] == "error"
    assert parts[stuck]["progress"] == 0
    assert parts[stuck]["error"]
    assert parts[done]["status"] == "proxy_ready"


def test_add_and_delete_part(client):
    pid = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()["id"]
    add = client.post(f"/api/projects/{pid}/parts", json={"source_file": "b.mp4"})
    assert add.status_code == 200
    part_id = add.json()["part_id"]
    assert len(client.get(f"/api/projects/{pid}").json()["parts"]) == 2
    client.app.state.cloud_base_url = ""  # skip cloud sync (project unpublished)
    d = client.delete(f"/api/projects/{pid}/parts/{part_id}")
    assert d.status_code == 200
    assert len(client.get(f"/api/projects/{pid}").json()["parts"]) == 1


def test_reorder_parts(client):
    pid = client.post(
        "/api/projects",
        json={"sources": ["a.mp4", "b.mp4"], "fade_seconds": 1.0},
    ).json()["id"]
    proj = client.get(f"/api/projects/{pid}").json()
    ids = [pt["part_id"] for pt in proj["parts"]]
    client.app.state.cloud_base_url = ""  # skip cloud sync
    r = client.put(f"/api/projects/{pid}/parts", json={"order": [ids[1], ids[0]]})
    assert r.status_code == 200
    reordered = client.get(f"/api/projects/{pid}").json()["parts"]
    assert [pt["part_id"] for pt in reordered] == [ids[1], ids[0]]


def test_reorder_rejects_partial_order(client):
    pid = client.post(
        "/api/projects",
        json={"sources": ["a.mp4", "b.mp4"], "fade_seconds": 1.0},
    ).json()["id"]
    ids = [pt["part_id"] for pt in client.get(f"/api/projects/{pid}").json()["parts"]]
    r = client.put(f"/api/projects/{pid}/parts", json={"order": [ids[0]]})
    assert r.status_code == 400
    # both parts survive the rejected reorder
    assert len(client.get(f"/api/projects/{pid}").json()["parts"]) == 2


def test_add_part_rejects_empty_source(client):
    pid = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()["id"]
    r = client.post(f"/api/projects/{pid}/parts", json={"source_file": "   "})
    assert r.status_code == 400
    assert len(client.get(f"/api/projects/{pid}").json()["parts"]) == 1


def test_delete_part_502_when_cloud_fails(client):
    pid = _published(client)
    store = client.app.state.store
    part_id = store.add_part(pid, "D:/x/b.mp4")
    client.app.state.cloud_base_url = "https://x.dev"

    def boom(aid, pid_):
        raise RuntimeError("cloud 500")

    client.app.state.delete_cloud_part = boom
    r = client.delete(f"/api/projects/{pid}/parts/{part_id}")
    assert r.status_code == 502
    # the part is NOT deleted locally, so it stays consistent with the cloud
    ids = [pt["part_id"] for pt in client.get(f"/api/projects/{pid}").json()["parts"]]
    assert part_id in ids


def test_delete_part_proceeds_on_cloud_404(client):
    pid = _published(client)
    store = client.app.state.store
    part_id = store.add_part(pid, "D:/x/b.mp4")
    client.app.state.cloud_base_url = "https://x.dev"

    def gone(aid, pid_):
        raise urllib.error.HTTPError("http://x", 404, "Not Found", {}, None)

    client.app.state.delete_cloud_part = gone
    r = client.delete(f"/api/projects/{pid}/parts/{part_id}")
    assert r.status_code == 200
    ids = [pt["part_id"] for pt in client.get(f"/api/projects/{pid}").json()["parts"]]
    assert part_id not in ids


def test_reorder_502_when_cloud_fails(client):
    pid = _published(client)
    store = client.app.state.store
    new_id = store.add_part(pid, "D:/x/b.mp4")
    ids = [pt["part_id"] for pt in client.get(f"/api/projects/{pid}").json()["parts"]]
    client.app.state.cloud_base_url = "https://x.dev"

    def boom(aid, order):
        raise RuntimeError("cloud 500")

    client.app.state.set_cloud_parts_order = boom
    r = client.put(f"/api/projects/{pid}/parts", json={"order": list(reversed(ids))})
    assert r.status_code == 502
    # local order is left unchanged when the cloud sync fails
    after = [pt["part_id"] for pt in client.get(f"/api/projects/{pid}").json()["parts"]]
    assert after == ids


def test_part_crud_blocked_while_busy(client):
    pid = client.post(
        "/api/projects",
        json={"sources": ["a.mp4", "b.mp4"], "fade_seconds": 1.0},
    ).json()["id"]
    store = client.app.state.store
    ids = [pt["part_id"] for pt in store.get_project(pid).parts]
    # a part mid-transcode marks the project busy
    store.update_part(pid, ids[0], status="transcoding")
    assert client.post(f"/api/projects/{pid}/parts", json={"source_file": "c.mp4"}).status_code == 409
    assert client.delete(f"/api/projects/{pid}/parts/{ids[1]}").status_code == 409
    assert client.put(f"/api/projects/{pid}/parts", json={"order": list(reversed(ids))}).status_code == 409
    # nothing was mutated while busy
    assert len(client.get(f"/api/projects/{pid}").json()["parts"]) == 2


def test_part_delete_blocked_while_publishing(client):
    pid = _published(client)
    store = client.app.state.store
    part_id = store.add_part(pid, "D:/x/b.mp4")
    store.update_project(pid, status="publishing")
    assert client.delete(f"/api/projects/{pid}/parts/{part_id}").status_code == 409
    assert len(client.get(f"/api/projects/{pid}").json()["parts"]) == 2


def test_publish_incremental_keeps_done_parts_on_partial_failure(client):
    pid = _published(client)  # original part already published
    store = client.app.state.store
    a = store.add_part(pid, "D:/x/a2.mp4")
    b = store.add_part(pid, "D:/x/b2.mp4")
    store.update_part(pid, a, status="proxy_ready", proxy_path="a2_p.mp4", fps=30)
    store.update_part(pid, b, status="proxy_ready", proxy_path="b2_p.mp4", fps=30)
    client.app.state.cloud_base_url = "https://x.dev"
    client.app.state.upload_proxy = lambda key, path, progress_cb=None: None
    added = []

    def add_cloud(aid, part):
        added.append(part["id"])
        if part["id"] == b:  # the second new part fails to register
            raise RuntimeError("cloud 500")

    client.app.state.add_cloud_part = add_cloud
    r = client.post(f"/api/projects/{pid}/publish")
    assert r.status_code == 200
    for _ in range(60):
        if client.get(f"/api/projects/{pid}").json()["status"] == "published":
            break
        time.sleep(0.05)
    proj = client.get(f"/api/projects/{pid}").json()
    parts = {pt["part_id"]: pt for pt in proj["parts"]}
    # 'a' registered and marked before 'b' failed; the failure must not undo it
    assert parts[a].get("published") is True
    assert not parts[b].get("published")
    # an incremental failure leaves the project still published, not errored
    assert proj["status"] == "published"


def test_incremental_publish_failure_surfaces_error_detail(client):
    # An incremental publish failure keeps the project published, but the
    # operator must still get user-visible feedback: the project payload
    # carries publish_error_detail until a later publish attempt clears it.
    pid = _published(client)
    store = client.app.state.store
    a = store.add_part(pid, "D:/x/a2.mp4")
    store.update_part(pid, a, status="proxy_ready", proxy_path="a2_p.mp4", fps=30)
    client.app.state.cloud_base_url = "https://x.dev"
    client.app.state.upload_proxy = lambda key, path, progress_cb=None: None

    def add_cloud_fail(aid, part):
        raise RuntimeError("cloud 500")

    client.app.state.add_cloud_part = add_cloud_fail
    assert client.post(f"/api/projects/{pid}/publish").status_code == 200
    assert _poll_status(client, pid, ("published",)) == "published"
    proj = client.get(f"/api/projects/{pid}").json()
    assert "cloud 500" in (proj.get("publish_error_detail") or "")

    # a successful retry clears the surfaced error
    client.app.state.add_cloud_part = lambda aid, part: None
    assert client.post(f"/api/projects/{pid}/publish").status_code == 200
    for _ in range(60):
        proj = client.get(f"/api/projects/{pid}").json()
        if proj["status"] == "published" and all(
            pt.get("published") for pt in proj["parts"]
        ):
            break
        time.sleep(0.05)
    assert all(pt.get("published") for pt in proj["parts"])
    assert not proj.get("publish_error_detail")


def test_full_publish_failure_surfaces_error_detail(client):
    pid = client.post(
        "/api/projects", json={"sources": ["D:/x/a.mp4"], "fade_seconds": 1.0}
    ).json()["id"]
    store = client.app.state.store
    for pt in store.get_project(pid).parts:
        store.update_part(
            pid, pt["part_id"], status="proxy_ready", proxy_path="p.mp4", fps=30
        )
    client.app.state.gen_annotate_id = lambda: "aidE"

    def upload_fail(key, path, progress_cb=None):
        raise RuntimeError("R2 upload refused")

    client.app.state.upload_proxy = upload_fail
    assert client.post(f"/api/projects/{pid}/publish").status_code == 200
    assert _poll_status(client, pid, ("publish_error",)) == "publish_error"
    proj = client.get(f"/api/projects/{pid}").json()
    assert "R2 upload refused" in (proj.get("publish_error_detail") or "")


def test_transcode_sets_status(client):
    created = client.post(
        "/api/projects", json={"sources": ["D:/x/a.mp4"], "fade_seconds": 1.0}
    ).json()
    calls = {}

    def fake_run_proxy(ffmpeg, src, dst, *a, **k):
        calls["src"] = src
        calls["dst"] = dst
        calls["video_codec"] = k.get("video_codec")

    client.app.state.run_proxy = fake_run_proxy
    client.app.state.probe_fps = lambda path: 30
    resp = client.post(f"/api/projects/{created['id']}/transcode")
    assert resp.status_code == 200
    for _ in range(60):
        p = client.get(f"/api/projects/{created['id']}").json()
        if p["status"] == "proxy_ready":
            break
        time.sleep(0.05)
    assert p["status"] == "proxy_ready"
    assert p["parts"][0]["status"] == "proxy_ready"
    assert p["parts"][0]["proxy_path"].endswith("_proxy.mp4")
    assert p["parts"][0]["fps"] == 30
    assert calls["src"] == "D:/x/a.mp4"
    assert calls["video_codec"] == "libx264"  # portable default


def test_transcode_passes_parallel_params(client):
    created = client.post(
        "/api/projects", json={"sources": ["D:/x/a.mp4"], "fade_seconds": 1.0}
    ).json()
    client.app.state.proxy_workers = 3
    client.app.state.proxy_chunk_min = 123.0
    seen = {}
    client.app.state.probe_fps = lambda path: 30

    def fake_run_proxy(ffmpeg, src, dst, *a, **k):
        seen["workers"] = k.get("parallel_workers")
        seen["chunk_min"] = k.get("chunk_min_seconds")

    client.app.state.run_proxy = fake_run_proxy
    client.post(f"/api/projects/{created['id']}/transcode")
    for _ in range(60):
        if client.get(f"/api/projects/{created['id']}").json()["status"] == "proxy_ready":
            break
        time.sleep(0.05)
    assert seen["workers"] == 3
    assert seen["chunk_min"] == 123.0


def test_transcode_uses_configured_proxy_codec(client):
    created = client.post(
        "/api/projects", json={"sources": ["D:/x/a.mp4"], "fade_seconds": 1.0}
    ).json()
    seen = {}
    client.app.state.proxy_codec = "h264_nvenc"
    client.app.state.probe_fps = lambda path: 30
    client.app.state.run_proxy = (
        lambda ffmpeg, src, dst, *a, **k: seen.update(codec=k.get("video_codec"))
    )
    client.post(f"/api/projects/{created['id']}/transcode")
    for _ in range(60):
        if client.get(f"/api/projects/{created['id']}").json()["status"] == "proxy_ready":
            break
        time.sleep(0.05)
    assert seen["codec"] == "h264_nvenc"


def test_home_serves_html(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "剪輯系統" in resp.text


def test_config_endpoint(client):
    client.app.state.cloud_base_url = "https://x.workers.dev"
    resp = client.get("/api/config")
    assert resp.status_code == 200
    assert resp.json()["cloud_base_url"] == "https://x.workers.dev"


def test_publish_requires_proxy_ready(client):
    created = client.post(
        "/api/projects", json={"source_file": "a.mp4", "fade_seconds": 1.0}
    ).json()
    resp = client.post(f"/api/projects/{created['id']}/publish")
    assert resp.status_code == 409


def test_publish_uploads_each_part_and_seeds_parts(client):
    pid = client.post(
        "/api/projects",
        json={"sources": ["D:/x/a.mp4", "D:/x/b.mp4"], "fade_seconds": 1.0},
    ).json()["id"]
    store = client.app.state.store
    proj = store.get_project(pid)
    for pt in proj.parts:
        store.update_part(
            pid, pt["part_id"], status="proxy_ready",
            proxy_path=pt["source_file"] + "_p.mp4", fps=30,
        )
    calls = {}
    client.app.state.gen_annotate_id = lambda: "aid9"
    client.app.state.upload_proxy = (
        lambda key, path, progress_cb=None: calls.setdefault("keys", []).append(key)
    )
    client.app.state.seed_project = lambda project: calls.update(seed=project)

    resp = client.post(f"/api/projects/{pid}/publish")
    assert resp.status_code == 200
    assert resp.json()["annotate_id"] == "aid9"
    for _ in range(60):
        if client.get(f"/api/projects/{pid}").json()["status"] == "published":
            break
        time.sleep(0.05)
    assert client.get(f"/api/projects/{pid}").json()["status"] == "published"
    assert len(calls["keys"]) == 2
    assert all(k.startswith("aid9/") for k in calls["keys"])
    seeded_parts = calls["seed"]["parts"]
    assert len(seeded_parts) == 2
    assert seeded_parts[0]["source_name"] == "a.mp4"
    assert seeded_parts[0]["fps"] == 30
    assert calls["seed"]["id"] == "aid9"


def _published(client):
    created = client.post(
        "/api/projects", json={"sources": ["D:/x/a.mp4"], "fade_seconds": 1.0}
    ).json()
    store = client.app.state.store
    pid = created["id"]
    store.update_part(
        pid, created["parts"][0]["part_id"],
        status="proxy_ready", proxy_path="D:/x/a_proxy.mp4", fps=30, published=True,
    )
    store.update_project(pid, status="published", annotate_id="aid-1")
    return pid


def test_create_with_rundown_text_is_parsed_and_stored(client):
    created = client.post(
        "/api/projects",
        json={"source_file": "a.mp4", "fade_seconds": 1.0, "rundown": "01,開場\n02,頒獎"},
    ).json()
    p = client.app.state.store.get_project(created["id"])
    assert p.rundown == [
        {"no": "01", "name": "開場"},
        {"no": "02", "name": "頒獎"},
    ]


def test_publish_seeds_stored_rundown(client):
    created = client.post(
        "/api/projects",
        json={"sources": ["a.mp4"], "fade_seconds": 1.0, "rundown": "01,開場"},
    ).json()
    store = client.app.state.store
    store.update_part(
        created["id"], created["parts"][0]["part_id"],
        status="proxy_ready", proxy_path="a_proxy.mp4", fps=30,
    )
    calls = {}
    client.app.state.gen_annotate_id = lambda: "tok"
    client.app.state.upload_proxy = lambda key, path, progress_cb=None: None
    client.app.state.seed_project = lambda project: calls.update(seed=project)
    client.post(f"/api/projects/{created['id']}/publish")
    for _ in range(60):
        if client.get(f"/api/projects/{created['id']}").json()["status"] == "published":
            break
        time.sleep(0.05)
    assert calls["seed"]["rundown"] == [{"no": "01", "name": "開場"}]


def test_publish_retry_clears_stale_cloud_copy_before_seed(client):
    # A project stuck in publish_error with an existing annotate_id: a re-publish
    # must delete the stale cloud copy before seeding, else the re-INSERT collides.
    created = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()
    pid = created["id"]
    store = client.app.state.store
    store.update_part(
        pid, created["parts"][0]["part_id"],
        status="proxy_ready", proxy_path="a_proxy.mp4", fps=30,
    )
    store.update_project(pid, status="publish_error", annotate_id="aidX")
    calls = []
    client.app.state.upload_proxy = lambda key, path, progress_cb=None: None
    client.app.state.delete_cloud = lambda aid: calls.append(("delete", aid))
    client.app.state.seed_project = lambda project: calls.append(("seed", project["id"]))
    client.post(f"/api/projects/{pid}/publish")
    for _ in range(60):
        if client.get(f"/api/projects/{pid}").json()["status"] == "published":
            break
        time.sleep(0.05)
    assert ("delete", "aidX") in calls
    assert ("seed", "aidX") in calls
    assert calls.index(("delete", "aidX")) < calls.index(("seed", "aidX"))


def test_publish_first_time_does_not_delete_cloud(client):
    # A fresh publish (no prior annotate_id) must NOT touch the cloud delete path.
    created = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()
    pid = created["id"]
    store = client.app.state.store
    store.update_part(
        pid, created["parts"][0]["part_id"],
        status="proxy_ready", proxy_path="a_proxy.mp4", fps=30,
    )
    deleted = []
    client.app.state.gen_annotate_id = lambda: "fresh1"
    client.app.state.upload_proxy = lambda key, path, progress_cb=None: None
    client.app.state.delete_cloud = lambda aid: deleted.append(aid)
    client.app.state.seed_project = lambda project: None
    client.post(f"/api/projects/{pid}/publish")
    for _ in range(60):
        if client.get(f"/api/projects/{pid}").json()["status"] == "published":
            break
        time.sleep(0.05)
    assert deleted == []


def _poll_status(client, pid, wanted, tries=60):
    for _ in range(tries):
        p = client.get(f"/api/projects/{pid}").json()
        if p["status"] in wanted:
            return p["status"]
        time.sleep(0.05)
    return client.get(f"/api/projects/{pid}").json()["status"]


def test_transcode_404_and_status_guard(client):
    assert client.post("/api/projects/999/transcode").status_code == 404
    pid = _published(client)
    assert client.post(f"/api/projects/{pid}/transcode").status_code == 409


def test_process_requires_published(client):
    created = client.post(
        "/api/projects", json={"source_file": "a.mp4", "fade_seconds": 1.0}
    ).json()
    resp = client.post(f"/api/projects/{created['id']}/process")
    assert resp.status_code == 409


def test_process_flow_runs_batch_and_reports(client, tmp_path):
    pid = _published(client)
    seen = {}
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)

    def fake_fetch(aid):
        seen["aid"] = aid
        return [
            {"in_frame": 10, "out_frame": 20, "name_source": "custom", "custom_name": "x"}
        ]

    client.app.state.fetch_segments = fake_fetch
    client.app.state.connect_resolve = lambda: "handles"
    client.app.state.get_reference = lambda handles: "ref"
    client.app.state.batch_process = lambda *a, **k: [
        {"name": "x", "ok": True, "output": "out/x.mp4"}
    ]

    resp = client.post(f"/api/projects/{pid}/process")
    assert resp.status_code == 200
    assert _poll_status(client, pid, ("done",)) == "done"
    assert seen["aid"] == "aid-1"
    results = client.get(f"/api/projects/{pid}/results").json()
    assert results == [{"name": "x", "ok": True, "output": "out/x.mp4"}]


def test_process_marks_partial_when_a_segment_fails(client, tmp_path):
    pid = _published(client)
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.fetch_segments = lambda aid: [
        {"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x"}
    ]
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    client.app.state.batch_process = lambda *a, **k: [
        {"name": "x", "ok": False, "error": "render failed"}
    ]
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("process_partial", "process_error")) == "process_partial"


def test_process_disk_check_blocks(client, tmp_path):
    pid = _published(client)
    client.app.state.output_dir = str(tmp_path)

    def boom(out_dir, min_gb):
        raise RuntimeError("low space")

    client.app.state.check_free_space = boom
    resp = client.post(f"/api/projects/{pid}/process")
    assert resp.status_code == 409
    assert "low space" in resp.json()["detail"]
    # project is untouched (still published), no job started
    assert client.get(f"/api/projects/{pid}").json()["status"] == "published"


def test_process_resolve_precheck_blocks(client, tmp_path):
    pid = _published(client)
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)

    def fail():
        raise RuntimeError("Cannot reach Resolve")

    client.app.state.connect_resolve = fail
    resp = client.post(f"/api/projects/{pid}/process")
    assert resp.status_code == 409
    assert "Resolve" in resp.json()["detail"]


def test_process_retry_only_failed(client, tmp_path):
    pid = _published(client)
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    client.app.state.fetch_segments = lambda aid: [
        {"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "a"},
        {"in_frame": 3, "out_frame": 4, "name_source": "custom", "custom_name": "b"},
    ]
    runs = []

    def bp(*, only_names=None, **k):
        runs.append(only_names)
        if only_names is None:
            return [
                {"name": "a", "ok": True, "output": "a.mp4"},
                {"name": "b", "ok": False, "error": "x"},
            ]
        return [{"name": "b", "ok": True, "output": "b.mp4"}]

    client.app.state.batch_process = bp

    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("process_partial",)) == "process_partial"
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("done",)) == "done"
    assert runs == [None, {"b"}]
    results = client.get(f"/api/projects/{pid}/results").json()
    names = {r["name"]: r["ok"] for r in results}
    assert names == {"a": True, "b": True}


def test_annotations_endpoint(client):
    pid = _published(client)
    client.app.state.fetch_segments = lambda aid: [
        {"in_frame": 1, "out_frame": 2, "annotator": "Amy"},
        {"in_frame": 3, "out_frame": 4, "annotator": "Amy"},
        {"in_frame": 5, "out_frame": 6, "annotator": "Bob"},
        {"in_frame": 7, "out_frame": 8, "annotator": None},
    ]
    body = client.get(f"/api/projects/{pid}/annotations").json()
    assert body["count"] == 4
    assert body["annotators"] == ["Amy", "Bob"]


def test_publish_retry_from_publish_error(client):
    created = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()
    store = client.app.state.store
    store.update_part(
        created["id"], created["parts"][0]["part_id"],
        status="proxy_ready", proxy_path="a_proxy.mp4", fps=30,
    )
    store.update_project(created["id"], status="publish_error", annotate_id="keep-id")
    calls = {}
    client.app.state.upload_proxy = lambda key, path, progress_cb=None: calls.update(key=key)
    client.app.state.seed_project = lambda project: calls.update(seed=project)
    resp = client.post(f"/api/projects/{created['id']}/publish")
    assert resp.status_code == 200
    assert resp.json()["annotate_id"] == "keep-id"  # reuse existing id
    for _ in range(60):
        if client.get(f"/api/projects/{created['id']}").json()["status"] == "published":
            break
        time.sleep(0.05)
    assert client.get(f"/api/projects/{created['id']}").json()["status"] == "published"
    assert calls["key"].startswith("keep-id/")


def test_delete_published_project_cascades(client):
    pid = _published(client)
    client.app.state.cloud_base_url = "https://x.dev"
    deleted = {}
    client.app.state.delete_cloud = lambda aid: deleted.update(aid=aid)
    resp = client.delete(f"/api/projects/{pid}")
    assert resp.status_code == 200
    assert deleted["aid"] == "aid-1"
    assert client.get(f"/api/projects/{pid}").status_code == 404


def test_delete_unpublished_skips_cloud(client):
    created = client.post(
        "/api/projects", json={"source_file": "a.mp4", "fade_seconds": 1.0}
    ).json()
    n = {"calls": 0}
    client.app.state.delete_cloud = lambda aid: n.update(calls=n["calls"] + 1)
    resp = client.delete(f"/api/projects/{created['id']}")
    assert resp.status_code == 200
    assert n["calls"] == 0
    assert client.get(f"/api/projects/{created['id']}").status_code == 404


def test_transcode_allowed_for_new_part_after_publish(client):
    pid = _published(client)  # 1 part, proxy_ready + published, project published
    store = client.app.state.store
    new_id = store.add_part(pid, "D:/x/b.mp4")
    calls = {}
    client.app.state.probe_fps = lambda path: 24
    client.app.state.run_proxy = lambda ffmpeg, src, dst, *a, **k: calls.update(src=src)
    r = client.post(f"/api/projects/{pid}/transcode")
    assert r.status_code == 200
    np = None
    for _ in range(60):
        proj = client.get(f"/api/projects/{pid}").json()
        np = next(pt for pt in proj["parts"] if pt["part_id"] == new_id)
        if np["status"] == "proxy_ready":
            break
        time.sleep(0.05)
    assert np["status"] == "proxy_ready"
    assert calls["src"] == "D:/x/b.mp4"  # only the new part is transcoded
    # the project stays published throughout
    assert client.get(f"/api/projects/{pid}").json()["status"] == "published"


def test_publish_new_part_incrementally(client):
    pid = _published(client)  # original part already published
    store = client.app.state.store
    new_id = store.add_part(pid, "D:/x/b.mp4")
    store.update_part(pid, new_id, status="proxy_ready", proxy_path="D:/x/b_p.mp4", fps=30)
    calls = {"uploaded": [], "added": []}
    client.app.state.cloud_base_url = "https://x.dev"
    client.app.state.upload_proxy = (
        lambda key, path, progress_cb=None: calls["uploaded"].append(key)
    )
    client.app.state.add_cloud_part = lambda aid, part: calls["added"].append((aid, part))
    client.app.state.seed_project = lambda project: calls.update(seed=project)
    r = client.post(f"/api/projects/{pid}/publish")
    assert r.status_code == 200
    for _ in range(60):
        if client.get(f"/api/projects/{pid}").json()["status"] == "published":
            break
        time.sleep(0.05)
    proj = client.get(f"/api/projects/{pid}").json()
    assert proj["status"] == "published"
    # only the new part is uploaded and registered; no full re-seed
    assert calls["uploaded"] == [f"aid-1/{new_id}.mp4"]
    assert len(calls["added"]) == 1 and calls["added"][0][0] == "aid-1"
    assert "seed" not in calls
    np = next(pt for pt in proj["parts"] if pt["part_id"] == new_id)
    assert np["published"] is True


def test_publish_reports_upload_progress(client, tmp_path):
    # a real proxy file so the worker can size it for the progress fraction
    f = tmp_path / "p.mp4"
    f.write_bytes(b"x" * 1000)
    pid = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()["id"]
    store = client.app.state.store
    part_id = store.get_project(pid).parts[0]["part_id"]
    store.update_part(pid, part_id, status="proxy_ready", proxy_path=str(f), fps=30)
    seen = {}
    client.app.state.gen_annotate_id = lambda: "aid"
    client.app.state.seed_project = lambda project: None

    def fake_upload(key, path, progress_cb=None):
        seen["had_cb"] = progress_cb is not None
        if progress_cb:
            progress_cb(500, 1000)  # 50% of this 1000-byte part
            seen["mid"] = store.get_project(pid).progress

    client.app.state.upload_proxy = fake_upload
    client.post(f"/api/projects/{pid}/publish")
    for _ in range(60):
        if client.get(f"/api/projects/{pid}").json()["status"] == "published":
            break
        time.sleep(0.05)
    assert seen.get("had_cb") is True
    assert seen.get("mid") == 50  # progress moved during the upload, not stuck at 0


def test_publish_409_when_no_new_parts(client):
    pid = _published(client)  # the only part is already published
    r = client.post(f"/api/projects/{pid}/publish")
    assert r.status_code == 409


def test_rename_updates_and_validates(client):
    pid = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()["id"]
    r = client.put(f"/api/projects/{pid}/name", json={"name": "  年度晚會 機A  "})
    assert r.status_code == 200
    assert client.get(f"/api/projects/{pid}").json()["name"] == "年度晚會 機A"  # trimmed
    assert client.put(f"/api/projects/{pid}/name", json={"name": "   "}).status_code == 400
    assert client.put("/api/projects/999/name", json={"name": "x"}).status_code == 404


def test_rename_published_syncs_cloud(client):
    pid = _published(client)
    client.app.state.cloud_base_url = "https://x.dev"
    seen = {}
    client.app.state.set_cloud_name = lambda aid, name: seen.update(aid=aid, name=name)
    r = client.put(f"/api/projects/{pid}/name", json={"name": "期末公演"})
    assert r.status_code == 200
    assert seen == {"aid": "aid-1", "name": "期末公演"}


def test_publish_seeds_name(client):
    pid = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()["id"]
    store = client.app.state.store
    store.update_project(pid, name="年度晚會")
    store.update_part(
        pid, store.get_project(pid).parts[0]["part_id"],
        status="proxy_ready", proxy_path="a_p.mp4", fps=30,
    )
    calls = {}
    client.app.state.gen_annotate_id = lambda: "tok"
    client.app.state.upload_proxy = lambda key, path, progress_cb=None: None
    client.app.state.seed_project = lambda project: calls.update(seed=project)
    client.post(f"/api/projects/{pid}/publish")
    for _ in range(60):
        if client.get(f"/api/projects/{pid}").json()["status"] == "published":
            break
        time.sleep(0.05)
    assert calls["seed"]["name"] == "年度晚會"


def test_console_set_rundown_stores_and_seeds(client):
    pid = _published(client)
    client.app.state.cloud_base_url = "https://x.dev"
    seeded = {}
    client.app.state.set_rundown = lambda aid, items: seeded.update(aid=aid, items=items)
    resp = client.put(
        f"/api/projects/{pid}/rundown", json={"rundown": "01,開場\n02,頒獎"}
    )
    assert resp.status_code == 200
    assert resp.json()["rundown"] == [
        {"no": "01", "name": "開場"},
        {"no": "02", "name": "頒獎"},
    ]
    assert client.app.state.store.get_project(pid).rundown[1]["name"] == "頒獎"
    assert seeded["aid"] == "aid-1"
    assert seeded["items"][0]["no"] == "01"


def test_create_with_audio_and_default_off(client):
    off = client.post("/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}).json()
    assert off["audio"]["enabled"] is False
    on = client.post("/api/projects", json={
        "sources": ["b.mp4"], "fade_seconds": 1.0,
        "audio": {"enabled": True, "target_lufs": -14, "threshold_db": -18, "ratio": 3},
    }).json()
    assert on["audio"]["enabled"] is True


def test_put_audio_updates_config(client):
    pid = client.post("/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}).json()["id"]
    r = client.put(f"/api/projects/{pid}/audio", json={
        "enabled": True, "target_lufs": -16, "threshold_db": -20, "ratio": 4,
    })
    assert r.status_code == 200
    assert client.get(f"/api/projects/{pid}").json()["audio"]["target_lufs"] == -16


def test_put_audio_rejects_out_of_range(client):
    pid = client.post("/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}).json()["id"]
    # target_lufs must be within -24..-9
    r = client.put(f"/api/projects/{pid}/audio", json={
        "enabled": True, "target_lufs": 5, "threshold_db": -18, "ratio": 3,
    })
    assert r.status_code == 422


def test_process_passes_audio_to_batch(client, tmp_path):
    pid = _published(client)
    client.app.state.store.set_audio(pid, {
        "enabled": True, "target_lufs": -14, "threshold_db": -18, "ratio": 3,
    })
    seen = {}
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    client.app.state.fetch_segments = lambda aid: [
        {"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x", "part_id": "P"}
    ]

    def bp(*, audio=None, **k):
        seen["audio"] = audio
        return [{"name": "x", "ok": True, "output": "x.mp4"}]

    client.app.state.batch_process = bp
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("done",)) == "done"
    assert seen["audio"]["enabled"] is True


def test_process_reports_segment_progress(client, tmp_path):
    pid = _published(client)
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    client.app.state.fetch_segments = lambda aid: [
        {"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x"}
    ]

    def bp(*, progress_cb=None, **k):
        if progress_cb:
            progress_cb(1, 1)
        return [{"name": "x", "ok": True, "output": "x.mp4"}]

    client.app.state.batch_process = bp
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("done",)) == "done"
    assert client.get(f"/api/projects/{pid}").json().get("process_progress") == {"done": 1, "total": 1}


def test_create_project_with_output_dir(client):
    pid = client.post(
        "/api/projects",
        json={"sources": ["a.mp4"], "fade_seconds": 1.0, "output_dir": "D:/ev"},
    ).json()["id"]
    assert client.app.state.store.get_project(pid).output_dir == "D:/ev"


def test_list_dir_endpoint(client):
    client.app.state.list_dir = lambda path="": {
        "path": path, "parent": "", "dirs": ["x"], "drives": [],
    }
    r = client.get("/api/list_dir", params={"path": "D:/x"})
    assert r.status_code == 200
    body = r.json()
    assert body["path"] == "D:/x" and body["dirs"] == ["x"]


def test_set_output_dir(client):
    pid = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()["id"]
    r = client.put(f"/api/projects/{pid}/output_dir", json={"output_dir": "D:/events/gala"})
    assert r.status_code == 200
    assert client.app.state.store.get_project(pid).output_dir == "D:/events/gala"


def test_effective_output_dir_resolution():
    import os
    from event_video_cutter.api import effective_output_dir

    class P:  # explicit per-project dir wins
        output_dir = "D:/events/x"
        parts = [{"source_file": "D:/media/clip.mp4"}]

    class P2:  # empty -> an "輸出" folder next to the source media
        output_dir = ""
        parts = [{"source_file": "D:/media/sub/clip.mp4"}]

    class P3:  # empty + no source -> global default
        output_dir = ""
        parts = []

    assert effective_output_dir(P(), "D:/default") == "D:/events/x"
    assert effective_output_dir(P2(), "D:/default") == os.path.join("D:/media/sub", "輸出")
    assert effective_output_dir(P3(), "D:/default") == "D:/default"


# --- transcode error surfacing + source validation (prevention) ---


def test_transcode_error_detail_prefers_subprocess_stderr():
    import subprocess

    from event_video_cutter.api import _transcode_error_detail

    exc = subprocess.CalledProcessError(
        1, ["ffprobe", "x.mp4"], stderr="x.mp4: No such file or directory\n"
    )
    assert _transcode_error_detail(exc) == "x.mp4: No such file or directory"


def test_transcode_error_detail_falls_back_to_exception_message():
    from event_video_cutter.api import _transcode_error_detail

    assert _transcode_error_detail(RuntimeError("boom while probing")) == "boom while probing"


def test_transcode_stores_error_detail_on_failure(client):
    created = client.post(
        "/api/projects", json={"sources": ["D:/x/a.mp4"], "fade_seconds": 1.0}
    ).json()

    def boom_probe(path):
        raise RuntimeError("ffprobe exploded")

    client.app.state.probe_fps = boom_probe
    client.post(f"/api/projects/{created['id']}/transcode")
    for _ in range(60):
        p = client.get(f"/api/projects/{created['id']}").json()
        if p["parts"][0]["status"] == "error":
            break
        time.sleep(0.05)
    assert p["parts"][0]["status"] == "error"
    assert "ffprobe exploded" in (p["parts"][0].get("error") or "")


def test_create_rejects_nonexistent_source(client):
    client.app.state.source_exists = lambda p: False
    r = client.post(
        "/api/projects",
        json={"sources": ["D:/missing/clip.mp4"], "fade_seconds": 1.0},
    )
    assert r.status_code == 400
    assert "D:/missing/clip.mp4" in r.json()["detail"]


def test_add_part_rejects_nonexistent_source(client):
    pid = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()["id"]
    client.app.state.source_exists = lambda p: False
    r = client.post(
        f"/api/projects/{pid}/parts", json={"source_file": "D:/missing/b.mp4"}
    )
    assert r.status_code == 400
    assert "D:/missing/b.mp4" in r.json()["detail"]


# --- segment edit (PUT) + stale-output detection ---


def test_edit_segment_proxies_valid_edit_to_cloud(client):
    pid = _published(client)
    captured = {}
    client.app.state.update_segment = lambda aid, sid, fields: captured.update(
        aid=aid, sid=sid, fields=fields
    ) or {"ok": True}
    resp = client.put(
        f"/api/projects/{pid}/segments/seg9",
        json={
            "in_frame": 120, "out_frame": 280,
            "name_source": "custom", "custom_name": "改名",
            "category": "頒獎", "note": "備註",
        },
    )
    assert resp.status_code == 200
    assert captured["aid"] == "aid-1" and captured["sid"] == "seg9"
    assert captured["fields"]["custom_name"] == "改名"
    assert captured["fields"]["in_frame"] == 120


def test_edit_segment_404_for_unknown_project(client):
    resp = client.put(
        "/api/projects/999/segments/x",
        json={"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x"},
    )
    assert resp.status_code == 404


def test_edit_segment_409_when_unpublished(client):
    created = client.post(
        "/api/projects", json={"sources": ["a.mp4"], "fade_seconds": 1.0}
    ).json()
    resp = client.put(
        f"/api/projects/{created['id']}/segments/x",
        json={"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x"},
    )
    assert resp.status_code == 409


def test_edit_segment_400_on_invalid_range(client):
    pid = _published(client)
    client.app.state.update_segment = lambda *a, **k: {}
    resp = client.put(
        f"/api/projects/{pid}/segments/x",
        json={"in_frame": 300, "out_frame": 100, "name_source": "custom", "custom_name": "x"},
    )
    assert resp.status_code == 400


def test_edit_segment_400_custom_without_name(client):
    pid = _published(client)
    client.app.state.update_segment = lambda *a, **k: {}
    resp = client.put(
        f"/api/projects/{pid}/segments/x",
        json={"in_frame": 1, "out_frame": 2, "name_source": "custom"},
    )
    assert resp.status_code == 400


def test_edit_segment_maps_cloud_404(client):
    import urllib.error

    pid = _published(client)

    def gone(aid, sid, fields):
        raise urllib.error.HTTPError("u", 404, "nf", {}, None)

    client.app.state.update_segment = gone
    resp = client.put(
        f"/api/projects/{pid}/segments/x",
        json={"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x"},
    )
    assert resp.status_code == 404


def test_edit_segment_maps_cloud_error_to_502(client):
    pid = _published(client)

    def boom(aid, sid, fields):
        raise RuntimeError("cloud down")

    client.app.state.update_segment = boom
    resp = client.put(
        f"/api/projects/{pid}/segments/x",
        json={"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x"},
    )
    assert resp.status_code == 502


def test_annotations_report_output_stale(client):
    from event_video_cutter.batch_process import segment_signature

    pid = _published(client)
    segs = [{"part_id": None, "in_frame": 10, "out_frame": 20,
             "name_source": "custom", "custom_name": "x"}]
    client.app.state.fetch_segments = lambda aid: segs
    store = client.app.state.store
    # Done, but the stored signature predates an edit -> stale.
    store.update_project(pid, status="done", output_signature="oldsig")
    body = client.get(f"/api/projects/{pid}/annotations").json()
    assert body["output_stale"] is True
    # Stamp the matching signature -> not stale.
    store.update_project(pid, output_signature=segment_signature(segs))
    body = client.get(f"/api/projects/{pid}/annotations").json()
    assert body["output_stale"] is False


def test_annotations_not_stale_before_first_output(client):
    pid = _published(client)  # status published, never processed
    client.app.state.fetch_segments = lambda aid: [
        {"in_frame": 1, "out_frame": 2, "name_source": "custom", "custom_name": "x"}
    ]
    body = client.get(f"/api/projects/{pid}/annotations").json()
    assert body["output_stale"] is False


def _seg(sid, inf, outf, name):
    return {"id": sid, "in_frame": inf, "out_frame": outf,
            "name_source": "custom", "custom_name": name}


def test_retry_forces_full_render_when_segments_edited(client, tmp_path):
    pid = _published(client)
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    client.app.state.fetch_segments = lambda aid: [_seg("a", 10, 20, "A"), _seg("b", 30, 40, "B")]
    client.app.state.batch_process = lambda *a, **k: [
        {"name": "A", "ok": True, "output": "A.mp4"},
        {"name": "B", "ok": False, "error": "x"},
    ]
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("process_partial",)) == "process_partial"

    # Edit A's in/out -> the segment set no longer matches the stored signature.
    client.app.state.fetch_segments = lambda aid: [_seg("a", 11, 25, "A"), _seg("b", 30, 40, "B")]
    captured = {}

    def cap(*a, **k):
        captured["only_names"] = k.get("only_names")
        return [{"name": "A", "ok": True, "output": "A.mp4"},
                {"name": "B", "ok": True, "output": "B.mp4"}]

    client.app.state.batch_process = cap
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("done",)) == "done"
    # An edit forces a full re-render, not just the previously-failed B.
    assert captured["only_names"] is None


def test_retry_stays_partial_when_segments_unchanged(client, tmp_path):
    pid = _published(client)
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    segs = [_seg("a", 10, 20, "A"), _seg("b", 30, 40, "B")]
    client.app.state.fetch_segments = lambda aid: segs
    client.app.state.batch_process = lambda *a, **k: [
        {"name": "A", "ok": True, "output": "A.mp4"},
        {"name": "B", "ok": False, "error": "x"},
    ]
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("process_partial",)) == "process_partial"

    captured = {}

    def cap(*a, **k):
        captured["only_names"] = k.get("only_names")
        return [{"name": "B", "ok": True, "output": "B.mp4"}]

    client.app.state.batch_process = cap
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("done",)) == "done"
    # Unchanged segments -> cheap retry of only the failure.
    assert captured["only_names"] == {"B"}


def test_process_selected_renders_only_selected_and_keeps_rest(client, tmp_path):
    pid = _published(client)
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    segs = [_seg("a", 10, 20, "A"), _seg("b", 30, 40, "B"), _seg("c", 50, 60, "C")]
    client.app.state.fetch_segments = lambda aid: segs
    # Full first render so prior holds all three.
    client.app.state.batch_process = lambda *a, **k: [
        {"name": "A", "ok": True, "output": "A.mp4"},
        {"name": "B", "ok": True, "output": "B.mp4"},
        {"name": "C", "ok": True, "output": "C.mp4"},
    ]
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("done",)) == "done"
    sig_after_full = client.app.state.store.get_project(pid).output_signature
    assert sig_after_full

    captured = {}

    def cap(*a, **k):
        captured["only_names"] = k.get("only_names")
        return [{"name": n, "ok": True, "output": n + "_v2.mp4"}
                for n in sorted(k.get("only_names"))]

    client.app.state.batch_process = cap
    r = client.post(f"/api/projects/{pid}/process", json={"segment_ids": ["a", "c"]})
    assert r.status_code == 200
    assert _poll_status(client, pid, ("done",)) == "done"
    assert captured["only_names"] == {"A", "C"}
    results = {x["name"]: x["output"] for x in client.get(f"/api/projects/{pid}/results").json()}
    assert results["A"] == "A_v2.mp4" and results["C"] == "C_v2.mp4"  # replaced
    assert results["B"] == "B.mp4"  # untouched, preserved
    # A selective render must NOT refresh the signature (banner cleared only by full).
    assert client.app.state.store.get_project(pid).output_signature == sig_after_full


def test_process_selected_unknown_ids_errors_without_rendering(client, tmp_path):
    pid = _published(client)
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    client.app.state.fetch_segments = lambda aid: [_seg("a", 10, 20, "A")]
    called = {"n": 0}

    def cap(*a, **k):
        called["n"] += 1
        return []

    client.app.state.batch_process = cap
    client.post(f"/api/projects/{pid}/process", json={"segment_ids": ["zzz"]})
    assert _poll_status(client, pid, ("process_error",)) == "process_error"
    assert called["n"] == 0  # selection resolved to nothing -> never rendered


def test_process_stamps_output_signature(client, tmp_path):
    from event_video_cutter.batch_process import segment_signature

    pid = _published(client)
    segs = [{"in_frame": 10, "out_frame": 20, "name_source": "custom", "custom_name": "x"}]
    client.app.state.check_free_space = lambda *a, **k: None
    client.app.state.output_dir = str(tmp_path)
    client.app.state.fetch_segments = lambda aid: segs
    client.app.state.connect_resolve = lambda: "h"
    client.app.state.get_reference = lambda handles: "ref"
    client.app.state.batch_process = lambda *a, **k: [
        {"name": "x", "ok": True, "output": "out/x.mp4"}
    ]
    client.post(f"/api/projects/{pid}/process")
    assert _poll_status(client, pid, ("done",)) == "done"
    p = client.app.state.store.get_project(pid)
    assert p.output_signature == segment_signature(segs)


# --- login gate -----------------------------------------------------------------


def test_unauthenticated_api_is_401(tmp_path):
    c = TestClient(_auth_app(tmp_path))
    assert c.get("/api/projects").status_code == 401


def test_unauthenticated_html_redirects_to_login(tmp_path):
    c = TestClient(_auth_app(tmp_path))
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/login"


def test_health_and_login_are_open_without_auth(tmp_path):
    c = TestClient(_auth_app(tmp_path))
    assert c.get("/api/health").status_code == 200


def test_login_logout_flow(tmp_path):
    c = TestClient(_auth_app(tmp_path))
    assert c.post("/api/login", json={"username": "tester", "password": "bad"}).status_code == 401
    assert c.get("/api/projects").status_code == 401
    assert c.post("/api/login", json={"username": "tester", "password": "pw"}).status_code == 200
    assert c.get("/api/projects").status_code == 200
    assert c.get("/api/me").json()["username"] == "tester"
    assert c.post("/api/logout").status_code == 200
    assert c.get("/api/projects").status_code == 401


def test_login_unknown_user_is_401(tmp_path):
    c = TestClient(_auth_app(tmp_path))
    assert c.post("/api/login", json={"username": "ghost", "password": "pw"}).status_code == 401


def test_login_rate_limit_locks_out(tmp_path):
    c = TestClient(_auth_app(tmp_path))
    for _ in range(5):
        assert c.post("/api/login", json={"username": "tester", "password": "bad"}).status_code == 401
    # locked now: even the correct password is refused with 429
    assert c.post("/api/login", json={"username": "tester", "password": "pw"}).status_code == 429


def test_no_secret_fails_closed(tmp_path):
    # No session secret + no explicit opt-out: the gate refuses everything (503),
    # so a misconfigured deploy is never silently unauthenticated.
    app = create_app(db_path=str(tmp_path / "closed.sqlite"))
    app.state.source_exists = lambda p: True
    app.state.session_secret = ""
    app.state.allow_open = False
    c = TestClient(app)
    assert c.get("/api/projects").status_code == 503
    assert c.get("/api/health").status_code == 200  # health stays reachable


def test_no_secret_with_allow_open_is_open(tmp_path):
    # Explicit CONSOLE_ALLOW_OPEN opt-out keeps the console open for local dev.
    app = create_app(db_path=str(tmp_path / "open.sqlite"))
    app.state.source_exists = lambda p: True
    app.state.session_secret = ""
    app.state.allow_open = True
    c = TestClient(app)
    assert c.get("/api/projects").status_code == 200


def test_login_global_cap_across_rotating_ips(tmp_path):
    # Rotating the spoofable CF-Connecting-IP dodges the per-IP bucket, but the
    # header-independent global cap must still lock out brute force.
    c = TestClient(_auth_app(tmp_path))
    for i in range(20):
        r = c.post(
            "/api/login", json={"username": "tester", "password": "bad"},
            headers={"CF-Connecting-IP": f"10.0.0.{i}"},
        )
        assert r.status_code == 401
    r = c.post(
        "/api/login", json={"username": "tester", "password": "pw"},
        headers={"CF-Connecting-IP": "10.0.99.1"},
    )
    assert r.status_code == 429
