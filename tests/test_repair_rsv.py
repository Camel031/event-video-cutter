import importlib.util
import struct
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "repair_rsv", Path(__file__).resolve().parents[1] / "scripts" / "repair_rsv.py"
)
R = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(R)

AUDIO_CHUNK = R.SAMPLES_PER_GOP * R.AUDIO_BYTES_PER_SAMPLE


def _nal(nal_type: int, payload_len: int) -> bytes:
    body = bytes([nal_type << 1, 0x01]) + b"\xaa" * payload_len
    return struct.pack(">I", len(body)) + body


def _rtmd_chunk() -> bytes:
    sample = R.SIG_A + b"\x20\xee\x2a\xf6" + R.SIG_B
    sample += b"\x00" * (R.RTMD_SIZE - len(sample))
    return sample * R.GOP


def _group(seed: int) -> tuple[bytes, list[int]]:
    frames = []
    for i in range(R.GOP):
        vcl = _nal(19 if i == 0 else 1, 100 + seed * 7 + i)
        frames.append(_nal(35, 1) + vcl)
    audio = bytearray(b"\x11" * (AUDIO_CHUNK * R.AUDIO_TRACKS))
    # PCM that mimics an AUD NAL header right after the video chunk: the scanner
    # must still find the chunk end from the next group's rtmd signature.
    audio[4] = 35 << 1
    return _rtmd_chunk() + b"".join(frames) + bytes(audio), [len(f) for f in frames]


@pytest.fixture
def rsv(tmp_path):
    g1, s1 = _group(1)
    g2, s2 = _group(2)
    g3, _ = _group(3)
    path = tmp_path / "clip.RSV"
    path.write_bytes(g1 + g2 + g3[: len(g3) // 2])  # third group truncated
    return path, len(g1), (s1, s2)


def test_scan_finds_complete_groups_and_drops_truncated_tail(rsv):
    path, g1_len, (s1, s2) = rsv
    groups = list(R.scan(str(path), 0, path.stat().st_size))
    assert len(groups) == 2
    assert [g["frames"] for g in groups] == [s1, s2]
    assert groups[0]["rtmd"] == 0
    assert groups[0]["video"] == R.GOP * R.RTMD_SIZE
    assert groups[0]["audio"] == R.GOP * R.RTMD_SIZE + sum(s1)
    assert groups[0]["samples"] == R.SAMPLES_PER_GOP
    assert groups[1]["rtmd"] == g1_len == groups[0]["end"]


def test_scan_rejects_data_without_rtmd(tmp_path):
    path = tmp_path / "junk.RSV"
    path.write_bytes(b"\x00" * (R.GOP * R.RTMD_SIZE + 1024))
    with pytest.raises(R.ScanError):
        list(R.scan(str(path), 0, path.stat().st_size))


def _box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def _trak(handler: bytes) -> bytes:
    tkhd = _box(b"tkhd", b"\x00" * 80)
    elst = _box(b"elst", struct.pack(">IIIiI", 0, 1, 0, 0, 0x10000))
    mdhd = _box(b"mdhd", b"\x00" * 24)
    hdlr = _box(b"hdlr", b"\x00" * 8 + handler + b"\x00" * 13)
    stsd = _box(b"stsd", b"\x00" * 8 + handler)
    stbl = _box(b"stbl", stsd + _box(b"stts", b"\x00" * 8))
    minf = _box(b"minf", stbl)
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    return _box(b"trak", tkhd + _box(b"edts", elst) + mdia)


def test_box_tree_round_trips():
    buf = _box(b"mvhd", b"\x00" * 100) + _trak(b"vide") + _trak(b"soun")
    assert R.serialize(R.parse_boxes(buf)) == buf


def test_build_moov_writes_scanned_index(rsv):
    path, _, (s1, s2) = rsv
    groups = list(R.scan(str(path), 0, path.stat().st_size))
    ref = R.parse_boxes(
        _box(b"mvhd", b"\x00" * 100)
        + _trak(b"vide") + b"".join(_trak(b"soun") for _ in range(4)) + _trak(b"meta")
    )
    pattern = [1001 * (i % 4) for i in range(R.GOP)]
    base = 1000
    moov = R.parse_boxes(R.build_moov(ref, groups, pattern, base)[8:])
    traks = [b for b in moov if b[0] == b"trak"]
    tabs = [R.track_tables(t) for t in traks]

    assert tabs[0]["stsz"] == s1 + s2
    assert tabs[0]["co"] == [base + g["video"] for g in groups]
    assert tabs[0]["ctts"] == pattern * 2
    for i in range(4):
        assert tabs[1 + i]["co"] == [base + g["audio"] + i * AUDIO_CHUNK for g in groups]
        assert len(tabs[1 + i]["stsz"]) == 2 * R.SAMPLES_PER_GOP
    assert tabs[5]["co"] == [base + g["rtmd"] for g in groups]
    mvhd = R.find(moov, b"mvhd")[1]
    assert struct.unpack(">I", mvhd[16:20])[0] == 2 * R.GOP * 1001
