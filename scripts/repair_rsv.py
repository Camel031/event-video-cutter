"""Rebuild a playable MP4 from a Sony XAVC .RSV (unfinalized mdat payload).

The RSV holds the raw mdat payload laid out in groups, identical to a finalized
clip from the same camera:  rtmd chunk (60 x 19456 B) | video chunk (60 HEVC
access units, each starting with an AUD) | 4 x PCM chunk (48048 samples x 3 B).
A reference MP4 from the same camera/settings supplies the moov template (stsd,
handlers, edit lists) and the per-GOP composition-offset pattern.

Pick a reference whose video stsd matches the RSV: clips recorded in the same
camera mode share it (compare PPS ids used by the slices if unsure). Always run
`verify` on the reference first; it rebuilds the reference's own index from its
mdat and checks it against the real moov.

  py -I scripts/repair_rsv.py verify <reference.mp4>
  py -I scripts/repair_rsv.py repair <reference.mp4> <input.RSV> <output.MP4>

The output omits the Sony NRT XML (top-level meta box), so timecode may start at
zero, and the moov creation time is the reference's. The trailing incomplete
group of the RSV is dropped.
"""
from __future__ import annotations

import os
import struct
import sys
from collections.abc import Iterator

RTMD_SIZE = 19456
GOP = 60
AUDIO_TRACKS = 4
AUDIO_BYTES_PER_SAMPLE = 3
SAMPLES_PER_GOP = 48048  # 60 frames at 59.94p = 1.001 s at 48 kHz
SIG_A = bytes.fromhex("001c0100")  # rtmd sample header bytes 0-3
SIG_B = bytes.fromhex("f0010010")  # rtmd sample header bytes 8-11
SIG_SPAN = RTMD_SIZE + 12


def is_rtmd(b: bytes) -> bool:
    """b starts at a candidate rtmd chunk; check it and the following sample."""
    return (len(b) >= SIG_SPAN and b[0:4] == SIG_A and b[8:12] == SIG_B
            and b[RTMD_SIZE:RTMD_SIZE + 4] == SIG_A
            and b[RTMD_SIZE + 8:RTMD_SIZE + 12] == SIG_B)

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf"}


# ---------------------------------------------------------------- box tree ---
def parse_boxes(buf: bytes) -> list:
    out, off = [], 0
    while off < len(buf):
        size, typ = struct.unpack(">I4s", buf[off:off + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", buf[off + 8:off + 16])[0]
            hdr = 16
        payload = buf[off + hdr:off + size]
        out.append([typ, parse_boxes(payload) if typ in CONTAINERS else payload])
        off += size
    return out


def serialize(boxes: list) -> bytes:
    out = bytearray()
    for typ, body in boxes:
        payload = serialize(body) if isinstance(body, list) else body
        out += struct.pack(">I4s", 8 + len(payload), typ) + payload
    return bytes(out)


def find(boxes: list, typ: bytes) -> list:
    return next(b for b in boxes if b[0] == typ)


def full(version_flags: int, data: bytes) -> bytes:
    return struct.pack(">I", version_flags) + data


def read_top_level(path: str) -> dict[bytes, tuple[int, int, int]]:
    """Return {type: (offset, header_len, size)} for top-level boxes."""
    res, size_total = {}, os.path.getsize(path)
    with open(path, "rb") as f:
        off = 0
        while off < size_total:
            f.seek(off)
            h = f.read(16)
            size, typ = struct.unpack(">I4s", h[:8])
            hdr = 8
            if size == 1:
                size = struct.unpack(">Q", h[8:16])[0]
                hdr = 16
            elif size == 0:
                size = size_total - off
            res[typ] = (off, hdr, size)
            off += size
    return res


def track_tables(trak: list) -> dict:
    stbl = find(find(find(trak[1], b"mdia")[1], b"minf")[1], b"stbl")[1]
    tabs = {}
    for typ, body in stbl:
        if typ == b"stsz":
            ssize, count = struct.unpack(">II", body[4:12])
            tabs["stsz"] = (
                [ssize] * count if ssize
                else list(struct.unpack(f">{count}I", body[12:12 + 4 * count]))
            )
        elif typ == b"stco":
            n = struct.unpack(">I", body[4:8])[0]
            tabs["co"] = list(struct.unpack(f">{n}I", body[8:8 + 4 * n]))
        elif typ == b"co64":
            n = struct.unpack(">I", body[4:8])[0]
            tabs["co"] = list(struct.unpack(f">{n}Q", body[8:8 + 8 * n]))
        elif typ == b"ctts":
            n = struct.unpack(">I", body[4:8])[0]
            vals = []
            for i in range(n):
                cnt, off = struct.unpack(">Ii", body[8 + 8 * i:16 + 8 * i])
                vals += [off] * cnt
            tabs["ctts"] = vals
    return tabs


def handler(trak: list) -> bytes:
    return find(find(trak[1], b"mdia")[1], b"hdlr")[1][8:12]


# ----------------------------------------------------------------- scanner ---
class ScanError(Exception):
    pass


def scan(path: str, start: int, end: int) -> Iterator[dict]:
    """Yield one dict per complete group found in [start, end)."""
    with open(path, "rb") as f:
        def at(pos: int, n: int) -> bytes:
            f.seek(pos)
            return f.read(n)

        pos = start
        while pos + GOP * RTMD_SIZE <= end:
            if not is_rtmd(at(pos, SIG_SPAN)):
                raise ScanError(f"no rtmd signature at {pos}")
            vpos = pos + GOP * RTMD_SIZE
            buf = at(vpos, min(48 << 20, end - vpos))
            o, frames, vcl_types = 0, [], []
            group = None
            while group is None:
                if o + 6 > len(buf):
                    return  # truncated group at end of data
                n = struct.unpack(">I", buf[o:o + 4])[0]
                t = (buf[o + 4] >> 1) & 0x3F
                if n == 0 or o + 4 + n > len(buf):
                    if vpos + o + 4 + n > end:
                        return  # truncated group at end of data
                    raise ScanError(f"bad NAL length {n} at {vpos + o}")
                if t == 35:
                    if len(frames) >= GOP:
                        raise ScanError(f"more than {GOP} frames in group at {pos}")
                    frames.append(0)
                    vcl_types.append(None)
                elif not frames:
                    raise ScanError(f"video chunk does not start with AUD at {vpos}")
                if t < 32 and vcl_types[-1] is None:
                    vcl_types[-1] = t
                frames[-1] += 4 + n
                o += 4 + n
                k = len(frames)
                # The chunk may end after any NAL of a frame whose count gives a whole
                # number of audio samples; confirm by the next group's rtmd signature.
                # (Do not use "next NAL is not an AUD": PCM bytes can mimic one.)
                if (k * SAMPLES_PER_GOP) % GOP:
                    continue
                samples = k * SAMPLES_PER_GOP // GOP
                arel = o + AUDIO_TRACKS * samples * AUDIO_BYTES_PER_SAMPLE
                aend = vpos + arel
                nxt = (buf[arel:arel + SIG_SPAN] if arel + SIG_SPAN <= len(buf)
                       else at(aend, SIG_SPAN))
                if aend == end or is_rtmd(nxt):
                    group = {
                        "rtmd": pos, "video": vpos, "frames": frames,
                        "vcl": tuple(vcl_types), "audio": vpos + o,
                        "samples": samples, "end": aend,
                    }
            yield group
            pos = group["end"]


# ------------------------------------------------------------ moov rebuild ---
def ctts_runs(values: list[int]) -> bytes:
    runs = []
    for v in values:
        if runs and runs[-1][1] == v:
            runs[-1][0] += 1
        else:
            runs.append([1, v])
    return full(0, struct.pack(">I", len(runs)) + b"".join(struct.pack(">Ii", c, v) for c, v in runs))


def set_u32(body: bytes, offset: int, value: int) -> bytes:
    if value >= 1 << 32:
        raise ValueError("duration overflows a version-0 box")
    return body[:offset] + struct.pack(">I", value) + body[offset + 4:]


def build_moov(ref_moov: list, groups: list[dict], ctts_gop: list[int], base: int) -> bytes:
    n_frames = sum(len(g["frames"]) for g in groups)
    n_samples = sum(g["samples"] for g in groups)
    movie_dur = n_frames * 1001  # movie timescale is 60000
    moov = [list(b) for b in ref_moov]
    mvhd = find(moov, b"mvhd")
    mvhd[1] = set_u32(mvhd[1], 16, movie_dur)
    audio_idx = 0
    for trak in (b for b in moov if b[0] == b"trak"):
        hd = handler(trak)
        tkhd = find(trak[1], b"tkhd")
        tkhd[1] = set_u32(tkhd[1], 20, movie_dur)
        elst = find(find(trak[1], b"edts")[1], b"elst")
        elst[1] = set_u32(elst[1], 8, movie_dur)
        mdia = find(trak[1], b"mdia")[1]
        mdhd = find(mdia, b"mdhd")
        stbl_box = find(find(mdia, b"minf")[1], b"stbl")
        stsd = find(stbl_box[1], b"stsd")
        if hd == b"vide":
            mdhd[1] = set_u32(mdhd[1], 16, n_frames * 1001)
            sizes = [s for g in groups for s in g["frames"]]
            offs = [base + g["video"] for g in groups]
            ctts = []
            for g in groups:
                ctts += ctts_gop[:len(g["frames"])]
            new = [
                stsd,
                [b"stts", full(0, struct.pack(">III", 1, n_frames, 1001))],
                [b"ctts", ctts_runs(ctts)],
                [b"stsc", full(0, struct.pack(">IIII", 1, 1, GOP, 1))],
                [b"stsz", full(0, struct.pack(">II", 0, n_frames) + struct.pack(f">{n_frames}I", *sizes))],
                [b"co64", full(0, struct.pack(">I", len(offs)) + struct.pack(f">{len(offs)}Q", *offs))],
                [b"stss", full(0, struct.pack(">I", len(groups)) + struct.pack(
                    f">{len(groups)}I", *[1 + GOP * i for i in range(len(groups))]))],
            ]
        elif hd == b"soun":
            mdhd[1] = set_u32(mdhd[1], 16, n_samples)
            offs = [base + g["audio"] + audio_idx * g["samples"] * AUDIO_BYTES_PER_SAMPLE for g in groups]
            audio_idx += 1
            new = [
                stsd,
                [b"stts", full(0, struct.pack(">III", 1, n_samples, 1))],
                [b"stsc", full(0, struct.pack(">IIII", 1, 1, SAMPLES_PER_GOP, 1))],
                [b"stsz", full(0, struct.pack(">II", AUDIO_BYTES_PER_SAMPLE, n_samples))],
                [b"co64", full(0, struct.pack(">I", len(offs)) + struct.pack(f">{len(offs)}Q", *offs))],
            ]
        elif hd == b"meta":
            mdhd[1] = set_u32(mdhd[1], 16, n_frames * 1001)
            offs = [base + g["rtmd"] for g in groups]
            new = [
                stsd,
                [b"stts", full(0, struct.pack(">III", 1, n_frames, 1001))],
                [b"stsc", full(0, struct.pack(">IIII", 1, 1, GOP, 1))],
                [b"stsz", full(0, struct.pack(">II", RTMD_SIZE, n_frames))],
                [b"co64", full(0, struct.pack(">I", len(offs)) + struct.pack(f">{len(offs)}Q", *offs))],
            ]
        else:
            raise ValueError(f"unexpected handler {hd!r}")
        stbl_box[1] = new
    return serialize([[b"moov", moov]])


# ---------------------------------------------------------------- commands ---
def load_reference(ref: str) -> dict:
    top = read_top_level(ref)
    with open(ref, "rb") as f:
        off, hdr, size = top[b"moov"]
        f.seek(off + hdr)
        moov = parse_boxes(f.read(size - hdr))
        mdat_off, mdat_hdr, mdat_size = top[b"mdat"]
        f.seek(0)
        head = f.read(mdat_off)
    traks = [b for b in moov if b[0] == b"trak"]
    tabs = {i: (handler(t), track_tables(t)) for i, t in enumerate(traks)}
    vtab = next(t for h, t in tabs.values() if h == b"vide")
    ctts = vtab["ctts"]
    full_gops = len(ctts) // GOP
    pattern = ctts[:GOP]
    periodic = all(ctts[i * GOP:(i + 1) * GOP] == pattern for i in range(full_gops))
    return {
        "moov": moov, "head": head, "tabs": tabs, "pattern": pattern, "periodic": periodic,
        "payload": (mdat_off + mdat_hdr, mdat_off + mdat_size),
    }


def verify(ref: str) -> int:
    r = load_reference(ref)
    start, end = r["payload"]
    groups = list(scan(ref, start, end))
    print(f"ctts per-GOP pattern periodic across reference: {r['periodic']}")
    vtab = next(t for h, t in r["tabs"].values() if h == b"vide")
    ng = len(groups)
    sizes = [s for g in groups for s in g["frames"]]
    print(f"scanned groups={ng} frames={len(sizes)} of reference {len(vtab['co'])} groups "
          f"(a short final group is not scanned)")
    ok = sizes == vtab["stsz"][:len(sizes)] and [g["video"] for g in groups] == vtab["co"][:ng]
    print(f"video sizes+offsets match: {ok}")
    audio = [t for h, t in r["tabs"].values() if h == b"soun"]
    for i, t in enumerate(audio):
        offs = [g["audio"] + i * g["samples"] * AUDIO_BYTES_PER_SAMPLE for g in groups]
        a_ok = offs == t["co"][:ng]
        ok = ok and a_ok
        print(f"audio track {i} offsets match: {a_ok}")
    meta = next(t for h, t in r["tabs"].values() if h == b"meta")
    m_ok = [g["rtmd"] for g in groups] == meta["co"][:ng]
    ok = ok and m_ok
    print(f"rtmd offsets match: {m_ok}")
    print(f"distinct GOP frame-type sequences: {len({g['vcl'] for g in groups if len(g['frames']) == GOP})}")
    # Round-trip: rebuilt moov from the scan must reproduce the reference tables.
    rebuilt = parse_boxes(build_moov(r["moov"], groups, r["pattern"], 0)[8:])
    rt = [track_tables(t) for t in rebuilt if t[0] == b"trak"]
    n = len(sizes)
    same = all(
        rt[i]["stsz"] == r["tabs"][i][1]["stsz"][:len(rt[i]["stsz"])]
        and rt[i]["co"] == r["tabs"][i][1]["co"][:ng]
        for i in range(len(rt))
    ) and rt[0].get("ctts") == vtab["ctts"][:n]
    print(f"rebuilt moov tables identical to reference prefix: {same}")
    return 0 if ok and same and r["periodic"] else 1


def repair(ref: str, rsv: str, out: str) -> int:
    r = load_reference(ref)
    if not r["periodic"]:
        print("reference GOP pattern is not periodic; aborting")
        return 1
    size = os.path.getsize(rsv)
    groups, types = [], set()
    ref_start, ref_end = r["payload"]
    ref_types = {g["vcl"] for g in scan(ref, ref_start, ref_end) if len(g["frames"]) == GOP}
    try:
        for g in scan(rsv, 0, size):
            groups.append(g)
            types.add(g["vcl"])
            if len(groups) % 500 == 0:
                print(f"  scanned {len(groups)} groups ({g['end'] / size:.1%})", flush=True)
    except ScanError as e:
        print(f"scan stopped early: {e}")
    data_end = groups[-1]["end"]
    print(f"groups={len(groups)} frames={sum(len(g['frames']) for g in groups)} "
          f"data used={data_end} of {size} (dropped {size - data_end} B)")
    print(f"GOP frame-type sequences in RSV: {len(types)}, all seen in reference: {types <= ref_types}")
    if not types <= ref_types:
        print("GOP structure differs from reference; ctts pattern unsafe; aborting")
        return 1
    head = r["head"]
    base = len(head) + 16
    moov = build_moov(r["moov"], groups, r["pattern"], base)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out + ".part", "wb") as w, open(rsv, "rb") as f:
        w.write(head)
        w.write(struct.pack(">I4sQ", 1, b"mdat", 16 + data_end))
        left, done = data_end, 0
        while left:
            chunk = f.read(min(64 << 20, left))
            if not chunk:
                raise IOError("RSV ended early")
            w.write(chunk)
            left -= len(chunk)
            done += len(chunk)
            if done % (4 << 30) < (64 << 20):
                print(f"  copied {done / data_end:.1%}", flush=True)
        w.write(moov)
    os.replace(out + ".part", out)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "verify":
        sys.exit(verify(sys.argv[2]))
    if cmd == "repair":
        sys.exit(repair(sys.argv[2], sys.argv[3], sys.argv[4]))
    sys.exit(__doc__)
