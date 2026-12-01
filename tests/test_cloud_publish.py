import json

import event_video_cutter.cloud_publish as cp


def test_annotation_link():
    assert cp.annotation_link("https://x.workers.dev", "abc") == (
        "https://x.workers.dev/?p=abc"
    )
    # trailing slash on base is tolerated
    assert cp.annotation_link("https://x.workers.dev/", "abc") == (
        "https://x.workers.dev/?p=abc"
    )


def test_make_s3_client_uses_r2_endpoint(monkeypatch):
    captured = {}

    def fake_client(service, **kwargs):
        captured["service"] = service
        captured.update(kwargs)
        return object()

    import boto3

    monkeypatch.setattr(boto3, "client", fake_client)
    cp.make_s3_client("acc123", "AK", "SECRET")
    assert captured["service"] == "s3"
    assert captured["endpoint_url"] == "https://acc123.r2.cloudflarestorage.com"
    assert captured["aws_access_key_id"] == "AK"
    assert captured["aws_secret_access_key"] == "SECRET"
    assert captured["region_name"] == "auto"


class _FakeS3:
    def __init__(self):
        self.calls = []

    def put_object(self, **k):
        body = k["Body"]
        size = len(body.read()) if hasattr(body, "read") else len(body)
        self.calls.append(("put", k["Key"], size, k.get("ContentType")))

    def create_multipart_upload(self, **k):
        self.calls.append(("create", k["Key"]))
        return {"UploadId": "UP1"}

    def upload_part(self, **k):
        self.calls.append(("part", k["PartNumber"], len(k["Body"])))
        return {"ETag": f"etag{k['PartNumber']}"}

    def complete_multipart_upload(self, **k):
        self.calls.append(("complete", [p["PartNumber"] for p in k["MultipartUpload"]["Parts"]]))

    def abort_multipart_upload(self, **k):
        self.calls.append(("abort", k["UploadId"]))


def test_upload_proxy_single_put_for_small_file(tmp_path):
    f = tmp_path / "proxy.mp4"
    f.write_bytes(b"x" * 100)
    s3 = _FakeS3()
    seen = []
    cp.upload_proxy(s3, "bkt", "id/proxy.mp4", str(f),
                    progress_cb=lambda u, t: seen.append((u, t)), part_size=1000)
    assert s3.calls == [("put", "id/proxy.mp4", 100, "video/mp4")]
    assert seen[-1] == (100, 100)


def test_upload_proxy_multipart_and_state(tmp_path):
    f = tmp_path / "proxy.mp4"
    f.write_bytes(b"abcdefghijklmnopqrstuvwxy")  # 25 bytes
    state = tmp_path / "s.json"
    s3 = _FakeS3()
    cp.upload_proxy(s3, "bkt", "k", str(f), part_size=10, state_path=str(state))
    kinds = [c[0] for c in s3.calls]
    assert kinds == ["create", "part", "part", "part", "complete"]
    assert [c[1] for c in s3.calls if c[0] == "part"] == [1, 2, 3]
    assert s3.calls[-1] == ("complete", [1, 2, 3])
    assert not state.exists()  # state cleared on success


def test_upload_proxy_resumes_from_state(tmp_path):
    f = tmp_path / "proxy.mp4"
    f.write_bytes(b"abcdefghijklmnopqrstuvwxy")  # 25 bytes, 3 parts at size 10
    state = tmp_path / "s.json"
    state.write_text(json.dumps(
        {"key": "k", "upload_id": "UPRESUME", "part_size": 10, "total": 25,
         "parts": [{"PartNumber": 1, "ETag": "etag1"}]}
    ), encoding="utf-8")
    s3 = _FakeS3()
    cp.upload_proxy(s3, "bkt", "k", str(f), part_size=10, state_path=str(state))
    # part 1 already done -> only parts 2 and 3 uploaded; no new create
    assert [c[0] for c in s3.calls] == ["part", "part", "complete"]
    assert [c[1] for c in s3.calls if c[0] == "part"] == [2, 3]
    assert s3.calls[-1] == ("complete", [1, 2, 3])


def test_upload_proxy_default_state_path_resumes(tmp_path):
    # The production caller (api._real_upload) does NOT pass state_path, so the
    # resumable state machine must engage via the default <file>.upload.json.
    f = tmp_path / "proxy.mp4"
    f.write_bytes(b"abcdefghijklmnopqrstuvwxy")  # 25 bytes, 3 parts at size 10
    state = tmp_path / "proxy.mp4.upload.json"  # the default location
    state.write_text(json.dumps(
        {"key": "k", "upload_id": "UPRESUME", "part_size": 10, "total": 25,
         "parts": [{"PartNumber": 1, "ETag": "etag1"}]}
    ), encoding="utf-8")
    s3 = _FakeS3()
    cp.upload_proxy(s3, "bkt", "k", str(f), part_size=10)  # no state_path
    # part 1 already done -> resumed from the default state file, not restarted
    assert [c[0] for c in s3.calls] == ["part", "part", "complete"]
    assert [c[1] for c in s3.calls if c[0] == "part"] == [2, 3]
    assert not state.exists()  # cleared on success


def test_upload_proxy_discards_mismatched_state(tmp_path):
    f = tmp_path / "proxy.mp4"
    f.write_bytes(b"abcdefghijklmnopqrstuvwxy")  # 25 bytes
    state = tmp_path / "s.json"
    # saved state was cut at a different part_size -> must not be reused
    state.write_text(json.dumps(
        {"key": "k", "upload_id": "STALE", "part_size": 5, "total": 25,
         "parts": [{"PartNumber": 1, "ETag": "old1"}]}
    ), encoding="utf-8")
    s3 = _FakeS3()
    cp.upload_proxy(s3, "bkt", "k", str(f), part_size=10, state_path=str(state))
    kinds = [c[0] for c in s3.calls]
    # stale upload aborted, fresh multipart, all 3 parts re-uploaded
    assert kinds == ["abort", "create", "part", "part", "part", "complete"]
    assert ("abort", "STALE") in s3.calls
    assert [c[1] for c in s3.calls if c[0] == "part"] == [1, 2, 3]


def test_delete_cloud_project(monkeypatch):
    captured = {}

    class R:
        def read(self): return json.dumps({"deleted": True}).encode("utf-8")
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, *a, **k):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["ua"] = req.headers.get("User-agent")
        return R()

    monkeypatch.setattr(cp.urllib.request, "urlopen", fake_urlopen)
    assert cp.delete_cloud_project("https://x.dev", "p1") == {"deleted": True}
    assert captured["url"] == "https://x.dev/api/projects/p1"
    assert captured["method"] == "DELETE"
    assert captured["ua"] and "urllib" not in captured["ua"].lower()


def test_set_cloud_rundown(monkeypatch):
    captured = {}

    class R:
        def read(self): return json.dumps({"ok": True}).encode("utf-8")
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, *a, **k):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return R()

    monkeypatch.setattr(cp.urllib.request, "urlopen", fake_urlopen)
    cp.set_cloud_rundown("https://x.dev", "p1", [{"no": "01", "name": "開場"}])
    assert captured["url"] == "https://x.dev/api/projects/p1/rundown"
    assert captured["method"] == "PUT"
    assert captured["body"]["rundown"] == [{"no": "01", "name": "開場"}]


def test_seed_cloud_project_posts_payload(monkeypatch):
    captured = {}

    class FakeResp:
        def read(self):
            return json.dumps({"id": "seed-id"}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, *a, **k):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["ctype"] = req.headers.get("Content-type")
        captured["ua"] = req.headers.get("User-agent")
        return FakeResp()

    monkeypatch.setattr(cp.urllib.request, "urlopen", fake_urlopen)
    pid = cp.seed_cloud_project(
        "https://x.workers.dev",
        {"id": "abc", "source_file": "a.mp4", "fps": 59.94, "proxy_key": "abc/proxy.mp4"},
    )
    assert pid == "seed-id"
    assert captured["url"] == "https://x.workers.dev/api/projects"
    assert captured["method"] == "POST"
    assert captured["body"]["id"] == "abc"
    assert captured["ctype"] == "application/json"
    # Cloudflare blocks the default Python-urllib UA with 403; send a real one.
    assert captured["ua"] and "urllib" not in captured["ua"].lower()


def test_parse_rundown_handles_commas_and_blanks():
    text = "01,開場\n02，頒獎\n\n  03\t壓軸表演  \n獨白"
    assert cp.parse_rundown(text) == [
        {"no": "01", "name": "開場"},
        {"no": "02", "name": "頒獎"},
        {"no": "03", "name": "壓軸表演"},
        {"no": "", "name": "獨白"},
    ]
    assert cp.parse_rundown("") == []
    assert cp.parse_rundown(None) == []


def test_fetch_segments_gets_and_parses(monkeypatch):
    captured = {}

    class FakeResp:
        def read(self):
            return json.dumps(
                [{"in_frame": 10, "out_frame": 20, "name_source": "custom",
                  "custom_name": "x"}]
            ).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, *a, **k):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["ua"] = req.headers.get("User-agent")
        return FakeResp()

    monkeypatch.setattr(cp.urllib.request, "urlopen", fake_urlopen)
    segs = cp.fetch_segments("https://x.workers.dev", "proj1")
    assert captured["url"] == "https://x.workers.dev/api/projects/proj1/segments"
    assert captured["method"] == "GET"
    assert captured["ua"] and "urllib" not in captured["ua"].lower()
    assert len(segs) == 1
    assert segs[0]["custom_name"] == "x"


def test_add_cloud_part(monkeypatch):
    captured = {}

    class R:
        def read(self): return json.dumps({"id": "np"}).encode("utf-8")
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, *a, **k):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return R()

    monkeypatch.setattr(cp.urllib.request, "urlopen", fake_urlopen)
    out = cp.add_cloud_part(
        "https://x.dev", "proj",
        {"id": "pX", "seq": 0, "proxy_key": "proj/pX.mp4", "fps": 30},
    )
    assert out == {"id": "np"}
    assert captured["url"] == "https://x.dev/api/projects/proj/parts"
    assert captured["method"] == "POST"
    assert captured["body"]["proxy_key"] == "proj/pX.mp4"


def test_delete_and_reorder_cloud_part(monkeypatch):
    seen = []

    class R:
        def read(self): return b"{}"
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, *a, **k):
        seen.append((req.full_url, req.get_method()))
        return R()

    monkeypatch.setattr(cp.urllib.request, "urlopen", fake_urlopen)
    cp.delete_cloud_part("https://x.dev", "proj", "pX")
    cp.set_cloud_parts_order("https://x.dev", "proj", [{"id": "pB", "seq": 0}])
    assert ("https://x.dev/api/projects/proj/parts/pX", "DELETE") in seen
    assert ("https://x.dev/api/projects/proj/parts", "PUT") in seen


def test_set_cloud_name(monkeypatch):
    captured = {}

    class R:
        def read(self): return b"{}"
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, *a, **k):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return R()

    monkeypatch.setattr(cp.urllib.request, "urlopen", fake_urlopen)
    cp.set_cloud_name("https://x.dev", "p1", "年度晚會")
    assert captured["url"] == "https://x.dev/api/projects/p1/name"
    assert captured["method"] == "PUT"
    assert captured["body"] == {"name": "年度晚會"}


def test_update_cloud_segment(monkeypatch):
    captured = {}

    class R:
        def read(self): return b"{}"
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, *a, **k):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return R()

    monkeypatch.setattr(cp.urllib.request, "urlopen", fake_urlopen)
    cp.update_cloud_segment(
        "https://x.dev", "p1", "s9",
        {"in_frame": 120, "out_frame": 280,
         "name_source": "custom", "custom_name": "改名"},
    )
    assert captured["url"] == "https://x.dev/api/projects/p1/segments/s9"
    assert captured["method"] == "PUT"
    assert captured["body"]["custom_name"] == "改名"
