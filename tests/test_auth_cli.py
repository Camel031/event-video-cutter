import event_video_cutter.auth_cli as cli
from event_video_cutter.auth import verify_password
from event_video_cutter.store import Store


def test_cli_add_list_remove(tmp_path, monkeypatch, capsys):
    db = str(tmp_path / "db.sqlite")
    pws = iter(["pw123", "pw123"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda *a, **k: next(pws))

    assert cli.main(["--db", db, "add", "alice"]) == 0
    rec = Store(db).get_user("alice")
    assert rec and verify_password("pw123", rec)

    assert cli.main(["--db", db, "list"]) == 0
    assert "alice" in capsys.readouterr().out

    assert cli.main(["--db", db, "remove", "alice"]) == 0
    assert Store(db).get_user("alice") is None
    assert cli.main(["--db", db, "remove", "alice"]) == 1


def test_cli_add_rejects_mismatched_confirm(tmp_path, monkeypatch):
    db = str(tmp_path / "db.sqlite")
    pws = iter(["a", "b"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda *a, **k: next(pws))
    assert cli.main(["--db", db, "add", "alice"]) == 1
    assert Store(db).get_user("alice") is None
