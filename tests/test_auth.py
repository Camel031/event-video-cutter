import json

from event_video_cutter import auth


def test_hash_verify_roundtrip():
    rec = auth.hash_password("s3cret")
    assert rec["salt"] and rec["hash"] and rec["iterations"] >= 100_000
    assert auth.verify_password("s3cret", rec) is True
    assert auth.verify_password("wrong", rec) is False


def test_hash_password_uses_fresh_salt_each_time():
    a = auth.hash_password("pw")
    b = auth.hash_password("pw")
    assert a["salt"] != b["salt"] and a["hash"] != b["hash"]


def test_verify_password_rejects_tampered_or_malformed():
    rec = auth.hash_password("pw")
    bad = dict(rec)
    bad["hash"] = "00" * 32
    assert auth.verify_password("pw", bad) is False
    assert auth.verify_password("pw", {}) is False
    assert auth.verify_password("pw", {"salt": "zz", "hash": "zz", "iterations": 1}) is False


def test_session_sign_verify_roundtrip():
    t = auth.sign_session("secretkey", "alice", 100, now=1000)
    assert auth.verify_session("secretkey", t, now=1050) == "alice"


def test_session_rejects_expired():
    t = auth.sign_session("secretkey", "alice", 100, now=1000)
    assert auth.verify_session("secretkey", t, now=2000) is None


def test_session_rejects_wrong_secret_and_tampered_sig():
    t = auth.sign_session("secretkey", "alice", 100, now=1000)
    assert auth.verify_session("otherkey", t, now=1050) is None
    body, _, sig = t.partition(".")
    forged_sig = sig[:-1] + ("A" if sig[-1] != "A" else "B")
    assert auth.verify_session("secretkey", f"{body}.{forged_sig}", now=1050) is None


def test_session_rejects_tampered_payload():
    t = auth.sign_session("secretkey", "alice", 100, now=1000)
    _, _, sig = t.partition(".")
    forged_body = auth._b64e(json.dumps({"u": "admin", "exp": 9_999_999_999}).encode("utf-8"))
    assert auth.verify_session("secretkey", f"{forged_body}.{sig}", now=1050) is None


def test_session_rejects_garbage():
    assert auth.verify_session("k", "", now=1) is None
    assert auth.verify_session("k", "nodot", now=1) is None
    assert auth.verify_session("k", "a.b.c", now=1) is None


def test_empty_secret_is_refused():
    import pytest

    with pytest.raises(ValueError):
        auth.sign_session("", "u", 100)
    # even a token forged with an empty key is rejected on verify
    t = auth.sign_session("k", "u", 100, now=1000)
    assert auth.verify_session("", t, now=1050) is None
