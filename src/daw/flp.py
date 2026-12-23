# src/daw/flp.py
"""FL Studio .flp events: a small writer and an independent reader.

An .flp is a header plus a flat list of (id, value) events. The id range fixes the size:
0-63 one byte, 64-127 two, 128-191 four, 192-255 a varint length followed by data.

The writer targets the FL 20.8 layout on purpose: 32-byte playlist records, the smallest
and longest-documented variant. (FL 21 uses 60 bytes, 2024/25 80, 2026 88.) FL Studio 2026
opens it. Event order and default values follow a project saved by FL 20.8.4.
"""
import math
import struct

VERSION, BUILD, PPQ = "20.8.4.2576", 2576, 960
INSERTS, TRACKS = 127, 500
CURRENT = INSERTS - 1         # FL's "Current" mixer track: gets a copy of whichever track is selected
PATTERN_BASE = 20480
MUTED = 0x2000


def fader(gain):
    """Linear gain -> FL mixer units. 12800 is 0 dB and 16000 the top, about +5.6 dB."""
    return max(0, min(16000, round(12800 * math.log(10 * max(gain, 0.0) + 1) / math.log(11))))


def fader_gain(units):
    return (11 ** (units / 12800) - 1) / 10


# FL's channels don't play at the original level by default. Per its manual, the default volume
# (10000) takes 5.2 dB off and the default pan law another 3 dB, third-party plugins get 6 dB
# added back, and audio clips are left alone. These volumes put synths and clips at 0 dB; samplers
# are still 3 dB down at full volume, which their mixer fader has to make up.
SAMPLER_LOSS_DB = 3.0
CHANNEL_VOLUME = {"sampler": 12800, "synth": fader(10 ** (-3 / 20)), "clip": 10000}


def rgb(hex_color):
    return int.from_bytes(bytes.fromhex(hex_color) + b"\0", "little")


class Events:
    def __init__(self):
        self.buf = bytearray()

    def num(self, eid, value):
        size = 1 if eid < 64 else 2 if eid < 128 else 4
        self.buf += bytes([eid]) + (int(value) & (1 << 8 * size) - 1).to_bytes(size, "little")

    def data(self, eid, blob):
        self.buf.append(eid)
        n = len(blob)
        while True:
            self.buf.append((n & 0x7F) | (0x80 if n > 0x7F else 0))
            n >>= 7
            if not n:
                break
        self.buf += blob

    def text(self, eid, s):
        self.data(eid, s.encode("utf-16-le") + b"\0\0")


def ticks(beats):
    return round(beats * PPQ)


# Records FL Studio 20.8.4 itself writes for an untouched sampler, audio clip and playlist track.
_PARAMS_TAIL = "0004000030000000 00000100a7050000 0000000000010000 00000000000000{clip}00000000 0000000001000000 0000000000000000 0000000000000000 02000000feffffff ffffffff00000000 0000000000000000 000000000000f03f 0000000000000000 ffffffff0101"
_FIVE_ONES = "0000803f" * 5
PARAMS = {
    "sampler": bytes.fromhex("ffffffff0000000001000001ffffffff3c000000" + _FIVE_ONES + "0000000001000000ffffffff" + _PARAMS_TAIL.format(clip="00")),
    "clip": bytes.fromhex("8c0000000000000001000000ffffffff3c000000" + _FIVE_ONES + "000000000300000000000000" + _PARAMS_TAIL.format(clip="01")),
}
TRACK = bytes.fromhex("00000000485156000000000001 0000803f f0ffffff 00 00000000 00000000 05000000 00000000 01000000 00000000 00000000 000000ff ffffffff ffffff01 00000000")


def envelope(kind, gate=False):
    """One of a channel's five envelopes. gate=True: full level while the note is held, about 50 ms release."""
    shape = (100, 100, 100, 128, 9400) if gate else (20000, 20000, 30000, 50, 20000)
    return struct.pack("<Ii6IiIIiIIiii", 4 if kind == 1 else 0, -1 if gate else 0, 100, *shape, 0, 100, 20000, 0, 32950, 0, 0, 0, -101 if kind == 1 else 0)


def write(song):
    """song: {title, comment, tempo, sample_root, patterns[], channels[], items[], rows[], inserts{}} -> bytes

    channels: {name, color, insert, kind: sampler|clip|synth, sample, gate, mono, plugin}
    inserts:  {n: {name, color, on, gain, pan, routes{}, slots[{on, plugin}]}}
    """
    from .wrapper import place

    e = Events()
    e.data(199, VERSION.encode() + b"\0")
    e.num(159, BUILD)
    e.num(37, 1)
    e.num(156, round(song["tempo"] * 1000))
    for eid, v in ((67, 1), (9, 1), (11, 0), (80, 0), (17, 4), (18, 4), (35, 1), (23, 0), (30, 1), (10, 0)):
        e.num(eid, v)
    e.text(194, song["title"])
    e.text(202, "")
    e.text(195, song["comment"])
    for name in ("Audio", "Generators", "Unsorted"):
        e.text(231, name)
    e.num(146, 0xFFFFFFFF)
    e.data(216, b"")

    for i, p in enumerate(song["patterns"], 1):
        e.num(65, i)
        e.data(224, b"".join(
            struct.pack("<IHHIHHBBBBBBBB", ticks(t), 0x4000, p["channel"], max(1, ticks(d)), key, 0, 120, 0, 64, 0, 64,
                        max(1, min(128, round(vel))), 128, 128) for t, d, key, vel in p["notes"]))

    for i, c in enumerate(song["channels"]):
        synth, clip = c["kind"] == "synth", c["kind"] == "clip"
        e.num(64, i)
        e.num(21, 2 if synth else 4 if clip else 0)
        e.text(201, "Fruity Wrapper" if synth else "")
        e.data(212, place(0, 0, True) if synth else struct.pack("<13I", 0, 0, 0xFFFFFFFF, 0, 80, 0, 0, 0, 0, 100, 100, 0, 0))
        e.text(203, c["name"])
        e.num(155, 0)
        e.num(128, rgb(c["color"]))
        if synth:
            e.data(213, c["plugin"])
        e.num(0, 1)
        e.data(209, struct.pack("<5I", 0, 6400, 0, 4, 144))
        for eid, v in ((138, 8388736), (139, 65536), (89, 0), (97, 128), (69, 128), (86, 256), (71, 1024), (83, 0), (74, 0), (75, 0),
                       (76, 0), (85, 2048), (131, 8388608), (70, 0), (22, c["insert"])):
            e.num(eid, v)
        e.data(219, struct.pack("<iiiiii", 6400, c.get("volume", CHANNEL_VOLUME[c["kind"]]), 0, 256, 0, 0))
        e.data(229, struct.pack("<5I", 0, 12800, 0, 0, 0))
        e.data(221, struct.pack("<IIB", 0, 500, int(c.get("mono", False))))   # voice limit, slide time, Mono switch
        e.data(215, PARAMS["clip" if clip else "sampler"])
        for eid, v in ((132, 0), (144, 0), (145, 0 if clip else 1 if synth else 2), (32, 0)):
            e.num(eid, v)
        e.data(228, struct.pack("<4I", 100, 0, 0, 0))
        e.data(228, struct.pack("<4I", 60, 0, 0, 0))
        for kind in range(5):
            e.data(218, envelope(kind, kind == 1 and c.get("gate", False)))
        e.num(143, 2 if c.get("sample") else 10)
        e.num(20, 0)
        if c.get("sample"):
            # Always a full path: FL looks a missing file up by name in the project's own folder or zip,
            # but it does not do that for a bare file name.
            e.text(196, song["sample_root"].rstrip("/") + "/" + c["sample"])

    for i, p in enumerate(song["patterns"], 1):
        e.num(65, i)
        e.text(193, p["name"])
        e.num(150, rgb(p["color"]))
        e.num(157, 0xFFFFFFFF)
        e.num(158, 0xFFFFFFFF)
        e.num(164, 0)

    e.num(99, 0)
    e.text(241, "Arrangement")
    e.num(36, 0)
    rec = b""
    for it in sorted(song["items"], key=lambda x: x["start"]):
        index = it["channel"] if "channel" in it else PATTERN_BASE + it["pattern"] + 1
        offsets = struct.pack("<ff", -1.0, -1.0) if "channel" in it else struct.pack("<ii", -1, -1)
        rec += struct.pack("<IHHIHHHH4s", ticks(it["start"]), PATTERN_BASE, index, ticks(it["end"]) - ticks(it["start"]),
                           TRACKS - 1 - it["row"], 0, 120, 64 | (MUTED if it["muted"] else 0), bytes([64, 100, 128, 128])) + offsets
    e.data(233, rec)
    for i in range(TRACKS):
        row = song["rows"][i] if i < len(song["rows"]) else None
        e.data(238, struct.pack("<II", i + 1, rgb(row["color"] if row else "485156")) + TRACK[8:])
        if row:
            e.text(239, row["name"])
    for eid, v in ((100, 0), (29, 1), (39, 1), (31, 0), (38, 1)):
        e.num(eid, v)

    params = b""
    for i in range(INSERTS):
        ins = song["inserts"].get(i)
        if ins:
            e.num(149, rgb(ins["color"]))
            e.text(204, ins["name"])
        e.data(236, struct.pack("<III", 0, 4 | (64 if i not in (0, CURRENT) else 0) | (8 if ins is None or ins["on"] else 0), 0))
        base = (0x2000 + (i << 6)) << 16
        put = lambda pid, v, slot=0: struct.pack("<IIi", 0, base | slot << 16 | 0x1F00 | pid, v)
        slots = ins["slots"] if ins else []
        for n in range(10):
            if n < len(slots):
                e.text(201, "Fruity Wrapper")
                e.data(212, place(i, n, False))
                e.num(155, 0)
                e.num(128, 6972764)
                e.data(213, slots[n]["plugin"])
                params += put(0, int(slots[n]["on"]), n) + put(1, 12800, n)
            e.num(98, n)
        # Current must not reach the master, or the selected track plays twice
        routes = {} if i in (0, CURRENT) else (ins["routes"] if ins else {0: 1.0})
        e.data(235, bytes(1 if r in routes else 0 for r in range(INSERTS)))
        e.num(154, 0xFFFFFFFF)
        e.num(147, 0 if i == 0 else 0xFFFFFFFF)
        params += put(0xC0, fader(ins["gain"]) if ins else 12800) + put(0xC1, round((ins["pan"] if ins else 0) * 6400)) + put(0xC2, 0)
        for dest, g in routes.items():
            params += put(0x40 + dest, min(12800, fader(g)))
    e.data(225, params)

    return b"FLhd" + struct.pack("<IHHH", 6, 0, len(song["channels"]), PPQ) + b"FLdt" + struct.pack("<I", len(e.buf)) + bytes(e.buf)


def events(blob):
    if blob[:4] != b"FLhd" or blob[14:18] != b"FLdt":
        raise ValueError("not an .flp")
    size = struct.unpack_from("<I", blob, 18)[0]
    pos, stop = 22, 22 + size
    if stop != len(blob):
        raise ValueError("data chunk length does not match the file")
    while pos < stop:
        eid = blob[pos]
        pos += 1
        if eid < 192:
            n = 1 if eid < 64 else 2 if eid < 128 else 4
            value = int.from_bytes(blob[pos:pos + n], "little")
        else:
            n = shift = 0
            while True:
                b = blob[pos]
                pos += 1
                n |= (b & 0x7F) << shift
                shift += 7
                if b < 0x80:
                    break
            value = blob[pos:pos + n]
        pos += n
        if pos > stop:
            raise ValueError("event runs past the end of the data chunk")
        yield eid, value


def stride(blob, version):
    """Playlist record size, found by the constant that sits at offset 4 of every record."""
    for size in (88, 80, 60, 32):
        if blob and len(blob) % size == 0 and all(blob[o + 4:o + 6] == b"\0\x50" for o in range(0, len(blob), size)):
            return size
    raise ValueError(f"unknown playlist record size in FL {version}")


def read(blob):
    """The start of the FL -> Ableton direction: enough of an .flp to rebuild an arrangement."""
    ppq = struct.unpack_from("<H", blob, 12)[0]
    song = {"ppq": ppq, "version": "", "tempo": None, "patterns": {}, "channels": {}, "items": [], "inserts": {}, "header_channels": struct.unpack_from("<H", blob, 10)[0]}
    text = lambda v: v.decode("utf-16-le").rstrip("\0")
    pat = chan = None
    pending, in_mixer = None, False
    ins, cur = 0, {"name": "", "routes": [], "on": True, "slots": {}}
    for eid, v in events(blob):
        if eid == 199: song["version"] = v.rstrip(b"\0").decode("ascii")
        elif eid == 156: song["tempo"] = v / 1000
        elif eid == 65: pat = song["patterns"].setdefault(v, {"name": "", "notes": []})
        elif eid == 193: pat["name"] = text(v)
        elif eid == 224:
            for o in range(0, len(v), 24):
                t, _, ch, d, key, _, _, _, _, _, _, vel, _, _ = struct.unpack_from("<IHHIHHBBBBBBBB", v, o)
                pat["notes"].append((t / ppq, d / ppq, key, vel, ch))
        elif eid == 64: chan = song["channels"].setdefault(v, {"name": "", "type": 0, "insert": 0, "sample": None})
        elif eid == 21: chan["type"] = v
        elif eid == 22: chan["insert"] = v
        elif eid == 203 and chan is not None and not in_mixer: chan["name"] = text(v)
        elif eid == 213 and in_mixer: pending = v
        elif eid == 213 and chan is not None: chan["plugin"] = v
        elif eid == 218 and chan is not None: chan.setdefault("envelopes", []).append(v)
        elif eid == 100: in_mixer = True
        elif eid == 98:
            if pending is not None: cur["slots"][v] = pending
            pending = None
        elif eid == 196: chan["sample"] = text(v)
        elif eid == 233 and v:
            size = stride(v, song["version"])
            for o in range(0, len(v), size):
                pos, _, idx, length, track, _, _, flags = struct.unpack_from("<IHHIHHHH", v, o)
                song["items"].append({"start": pos / ppq, "end": (pos + length) / ppq, "row": TRACKS - 1 - track, "muted": bool(flags & MUTED),
                                      **({"pattern": idx - PATTERN_BASE} if idx > PATTERN_BASE else {"channel": idx})})
        elif eid == 204: cur["name"] = text(v)
        elif eid == 236: cur["on"] = bool(struct.unpack_from("<I", v, 4)[0] & 8)
        elif eid == 235: cur["routes"] = [i for i, b in enumerate(v) if b]
        elif eid == 147:
            song["inserts"][ins] = cur
            ins, cur = ins + 1, {"name": "", "routes": [], "on": True, "slots": {}}
        elif eid == 225:
            for o in range(0, len(v), 12):
                _, event, x = struct.unpack_from("<IIi", v, o)
                target = song["inserts"].get((event >> 22) & 0x7F)
                if target is not None:
                    slot, pid = (event >> 16) & 0x3F, event & 0xFFFF
                    target.setdefault("params", {})[pid if pid >= 0x1F40 else (slot, pid)] = x
    return song
