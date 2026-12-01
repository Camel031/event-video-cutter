import sqlite3

import pytest

from event_video_cutter.store import Store


def test_create_and_get_project(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project(source_file="D:/x/clip.mp4", fade_seconds=1.0)
    assert p.id > 0
    assert p.status == "created"
    fetched = store.get_project(p.id)
    assert fetched.source_file == "D:/x/clip.mp4"
    assert fetched.fade_seconds == 1.0


def test_list_projects(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    store.create_project(source_file="a.mp4", fade_seconds=1.0)
    store.create_project(source_file="b.mp4", fade_seconds=2.0)
    assert len(store.list_projects()) == 2


def test_update_status_and_proxy(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project(source_file="a.mp4", fade_seconds=1.0)
    store.update_project(p.id, status="proxy_ready", proxy_path="D:/x/proxy.mp4")
    fetched = store.get_project(p.id)
    assert fetched.status == "proxy_ready"
    assert fetched.proxy_path == "D:/x/proxy.mp4"


def test_annotate_id_roundtrip(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project(source_file="a.mp4", fade_seconds=1.0)
    assert p.annotate_id is None
    store.update_project(p.id, annotate_id="tok123", status="published")
    fetched = store.get_project(p.id)
    assert fetched.annotate_id == "tok123"
    assert fetched.status == "published"


def test_rundown_roundtrip(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project(
        source_file="a.mp4", fade_seconds=1.0,
        rundown=[{"no": "01", "name": "開場"}, {"no": "02", "name": "頒獎"}],
    )
    assert p.rundown == [{"no": "01", "name": "開場"}, {"no": "02", "name": "頒獎"}]
    assert store.get_project(p.id).rundown[1]["name"] == "頒獎"
    # default is empty list
    q = store.create_project(source_file="b.mp4", fade_seconds=1.0)
    assert q.rundown == []
    assert store.get_project(q.id).rundown == []


def test_progress_defaults_and_update(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project(source_file="a.mp4", fade_seconds=1.0)
    assert p.progress == 0
    store.update_project(p.id, progress=42)
    assert store.get_project(p.id).progress == 42


def test_delete_project(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project(source_file="a.mp4", fade_seconds=1.0)
    store.delete_project(p.id)
    with pytest.raises(KeyError):
        store.get_project(p.id)
    assert all(proj.id != p.id for proj in store.list_projects())


def test_create_project_with_parts(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project_multi(
        sources=["D:/a.mp4", "D:/b.mp4"], fade_seconds=1.0, rundown=[]
    )
    assert len(p.parts) == 2
    assert p.parts[0]["seq"] == 0 and p.parts[0]["source_file"] == "D:/a.mp4"
    assert p.parts[1]["source_file"] == "D:/b.mp4"
    assert all(pt["status"] == "created" for pt in p.parts)
    assert p.parts[0]["part_id"] != p.parts[1]["part_id"]


def test_update_part_and_rollup(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project_multi(sources=["a", "b"], fade_seconds=1.0)
    pid0 = p.parts[0]["part_id"]
    store.update_part(p.id, pid0, status="proxy_ready", proxy_path="a_proxy.mp4", fps=30)
    fetched = store.get_project(p.id)
    pt0 = next(x for x in fetched.parts if x["part_id"] == pid0)
    assert pt0["status"] == "proxy_ready" and pt0["fps"] == 30
    assert store.project_status(fetched) == "created"
    store.update_part(p.id, fetched.parts[1]["part_id"], status="proxy_ready")
    assert store.project_status(store.get_project(p.id)) == "proxy_ready"


def test_parts_crud(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project_multi(sources=["a"], fade_seconds=1.0)
    pid = store.add_part(p.id, "c.mp4")
    assert len(store.get_project(p.id).parts) == 2
    store.set_parts_order(p.id, [pid, p.parts[0]["part_id"]])
    assert store.get_project(p.id).parts[0]["part_id"] == pid
    store.delete_part(p.id, pid)
    assert len(store.get_project(p.id).parts) == 1


def test_set_parts_order_rejects_non_permutation(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project_multi(sources=["a", "b"], fade_seconds=1.0)
    ids = [pt["part_id"] for pt in p.parts]
    # A partial list must be refused, not silently drop the omitted part.
    with pytest.raises(ValueError):
        store.set_parts_order(p.id, [ids[0]])
    # An unknown id must be refused too.
    with pytest.raises(ValueError):
        store.set_parts_order(p.id, [ids[0], "ghost"])
    # The stored parts are untouched after a rejected reorder.
    assert len(store.get_project(p.id).parts) == 2


def test_audio_defaults_off_when_absent(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project_multi(sources=["a"], fade_seconds=1.0)
    assert p.audio["enabled"] is False
    assert p.audio["target_lufs"] == -14.0


def test_create_with_audio_and_set_audio(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    cfg = {"enabled": True, "target_lufs": -16.0, "threshold_db": -20.0, "ratio": 4.0}
    p = store.create_project_multi(sources=["a"], fade_seconds=1.0, audio=cfg)
    assert store.get_project(p.id).audio == cfg
    new = {"enabled": True, "target_lufs": -14.0, "threshold_db": -18.0, "ratio": 3.0}
    store.set_audio(p.id, new)
    assert store.get_project(p.id).audio == new


def test_name_defaults_empty_and_round_trips(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project_multi(sources=["D:/x/clip.mp4"], fade_seconds=1.0)
    assert p.name == ""
    store.update_project(p.id, name="年度晚會 攝影機A")
    assert store.get_project(p.id).name == "年度晚會 攝影機A"


def test_migrates_legacy_db_missing_name_column(tmp_path):
    # A database created before the display-name feature has no `name` column.
    # Opening a Store on it must add the column (via _ensure_columns) so a
    # later rename works, instead of raising "no such column: name".
    db = str(tmp_path / "legacy.sqlite")
    legacy_schema = """
        CREATE TABLE projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file TEXT NOT NULL,
            fade_seconds REAL NOT NULL,
            status TEXT NOT NULL,
            proxy_path TEXT,
            annotate_id TEXT,
            rundown TEXT,
            progress INTEGER,
            parts TEXT,
            audio TEXT
        )
    """
    with sqlite3.connect(db) as conn:
        conn.execute(legacy_schema)
        conn.execute(
            "INSERT INTO projects (source_file, fade_seconds, status) "
            "VALUES ('a.mp4', 1.0, 'published')"
        )
        pid = conn.execute("SELECT id FROM projects").fetchone()[0]

    store = Store(db)
    store.update_project(pid, name="年度晚會 攝影機A")
    assert store.get_project(pid).name == "年度晚會 攝影機A"


def test_output_dir_defaults_empty_and_round_trips(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project_multi(sources=["a.mp4"], fade_seconds=1.0)
    assert p.output_dir == ""
    store.update_project(p.id, output_dir="D:/events/gala")
    assert store.get_project(p.id).output_dir == "D:/events/gala"


def test_migrates_legacy_db_missing_output_dir_column(tmp_path):
    db = str(tmp_path / "legacy_out.sqlite")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE projects ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, source_file TEXT NOT NULL, "
            "fade_seconds REAL NOT NULL, status TEXT NOT NULL, proxy_path TEXT, "
            "annotate_id TEXT, rundown TEXT, progress INTEGER, parts TEXT, "
            "audio TEXT, name TEXT)"
        )
        conn.execute(
            "INSERT INTO projects (source_file, fade_seconds, status) "
            "VALUES ('a.mp4', 1.0, 'published')"
        )
        pid = conn.execute("SELECT id FROM projects").fetchone()[0]

    store = Store(db)
    store.update_project(pid, output_dir="D:/x")
    assert store.get_project(pid).output_dir == "D:/x"


def test_output_signature_defaults_empty_and_round_trips(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    p = store.create_project_multi(sources=["a.mp4"], fade_seconds=1.0)
    assert p.output_signature == ""
    store.update_project(p.id, output_signature="abc123")
    assert store.get_project(p.id).output_signature == "abc123"


def test_migrates_legacy_db_missing_output_signature_column(tmp_path):
    # A database produced before stale-output detection has no output_signature
    # column; opening a Store on it must add the column so a later process run
    # can stamp the signature, instead of raising "no such column".
    db = str(tmp_path / "legacy_sig.sqlite")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE projects ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, source_file TEXT NOT NULL, "
            "fade_seconds REAL NOT NULL, status TEXT NOT NULL, proxy_path TEXT, "
            "annotate_id TEXT, rundown TEXT, progress INTEGER, parts TEXT, "
            "audio TEXT, name TEXT, output_dir TEXT)"
        )
        conn.execute(
            "INSERT INTO projects (source_file, fade_seconds, status) "
            "VALUES ('a.mp4', 1.0, 'done')"
        )
        pid = conn.execute("SELECT id FROM projects").fetchone()[0]

    store = Store(db)
    store.update_project(pid, output_signature="sig")
    assert store.get_project(pid).output_signature == "sig"


def test_users_crud(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"))
    assert store.get_user("alice") is None
    store.upsert_user("alice", {"salt": "aa", "hash": "bb", "iterations": 200000})
    u = store.get_user("alice")
    assert u["salt"] == "aa" and u["hash"] == "bb" and u["iterations"] == 200000
    assert [x["username"] for x in store.list_users()] == ["alice"]
    # update replaces credentials, keeps the row
    store.upsert_user("alice", {"salt": "cc", "hash": "dd", "iterations": 200000})
    assert store.get_user("alice")["hash"] == "dd"
    assert len(store.list_users()) == 1
    assert store.delete_user("alice") is True
    assert store.get_user("alice") is None
    assert store.delete_user("alice") is False


def test_users_table_added_to_legacy_db(tmp_path):
    # A database created before login has no users table; opening a Store must add it.
    db = str(tmp_path / "legacy_users.sqlite")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE projects (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "source_file TEXT NOT NULL, fade_seconds REAL NOT NULL, status TEXT NOT NULL)"
        )
    store = Store(db)
    store.upsert_user("x", {"salt": "a", "hash": "b", "iterations": 1})
    assert store.get_user("x")["hash"] == "b"
