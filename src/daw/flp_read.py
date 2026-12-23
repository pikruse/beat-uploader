# src/daw/flp_read.py
"""Read an FL Studio project (.flp) into a plain-dict model.

Times are in beats (quarter notes) unless a name says otherwise. Levels stay in FL's own units;
fl_to_live.py turns them into gain. Tested on FL 20.8 to 2026 projects.
"""
import struct

from .flp import MUTED, PATTERN_BASE, TRACKS, events, stride

SAMPLER, PLUGIN, LAYER, CLIP, AUTOMATION = 0, 2, 3, 4, 5
SLIDE = 8                                  # note flag
STRETCH_UNIT = 192                         # an audio clip's stretched length counts 192 per beat


def text(v):
    return v.decode("utf-16-le", "replace").split("\0")[0]


def _u32(v, at=0, kind="I"):
    return struct.unpack_from("<" + kind, v, at)[0]


def _notes(v, ppq):
    out = []
    for o in range(0, len(v) - 23, 24):
        t, flags, chan, dur, key, _, fine, _, _, _, pan, vel, _, _ = struct.unpack_from("<IHHIHHBBBBBBBB", v, o)
        out.append({"channel": chan, "start": t / ppq, "length": dur / ppq, "key": key, "velocity": vel, "pan": (pan - 64) / 64,
                    "cents": (fine - 120) * 10, "slide": bool(flags & SLIDE)})
    return out


def _items(v, ppq, version, kinds):
    out, size = [], stride(v, version)
    for o in range(0, len(v), size):
        pos, _, index, length, track, _, _, flags = struct.unpack_from("<IHHIHHHH", v, o)
        it = {"start": pos / ppq, "length": length / ppq, "row": TRACKS - 1 - track, "muted": bool(flags & MUTED), "gain": 1.0, "fade_in": 0.0, "fade_out": 0.0}
        if index > PATTERN_BASE:
            it["pattern"] = index - PATTERN_BASE
            it["offset"] = max(0, _u32(v, o + 24, "i")) / ppq
        else:
            it["channel"] = index
            # where in the source the clip starts: milliseconds for audio, beats for automation, -1 for the beginning
            it["offset"] = max(0.0, _u32(v, o + 24, "f"))
            if kinds.get(index) == CLIP and size >= 80:
                it["fade_in"], it["fade_out"] = max(0.0, _u32(v, o + 36, "f")), max(0.0, _u32(v, o + 44, "f"))     # milliseconds, as heard
                it["gain"] = max(0.0, _u32(v, o + 52, "f"))
        out.append(it)
    return out


def _points(v):
    """Automation points as (beat, value 0-1, is the line to it curved)."""
    out, beat = [], 0.0
    for i in range(_u32(v, 17)):
        dx, value, tension, mode = struct.unpack_from("<ddfH", v, 21 + 24 * i)
        beat += dx
        out.append((beat, value, bool(mode) or abs(tension) > 1e-6))
    return out


def _params(v, song):
    """Mixer levels. FL 2025 moved these from 0x2000 to 0x7000 to make room for more inserts."""
    rows = [struct.unpack_from("<IIi", v, o)[1:] for o in range(0, len(v) - 11, 12)]
    base = 0x7000 if any(e >> 16 >= 0x7000 for e, _ in rows) else 0x2000
    for event, x in rows:
        group, pid = event >> 16, event & 0xFFFF
        if group == 0x4000 and pid == 0:
            song["volume"] = x
            continue
        ins = song["inserts"].get((group - base) >> 6)
        if group < base or ins is None:
            continue
        slot = ins["slots"].get((group - base) & 63)
        if pid == 0x1F00 and slot: slot["on"] = bool(x)
        elif pid == 0x1F01 and slot: slot["mix"] = x / 12800
        elif base == 0x2000 and 0x1F40 <= pid < 0x1FC0: ins["levels"][pid - 0x1F40] = x
        elif pid in range(0x2000, 0x2400): ins["levels"][pid - 0x2000] = x      # FL 2025 on: only levels that aren't 100%
        elif pid == 0x1FC0: ins["volume"] = x
        elif pid == 0x1FC1: ins["pan"] = x / 6400
        elif pid == 0x1FC2: ins["separation"] = x / 64
        elif 0x1FD0 <= pid <= 0x1FE2 and pid & 7 < 3: ins["eq"][pid & 7][(pid - 0x1FD0) >> 3] = x
    return base


def target(event, base):
    """What an automation clip drives: (kind, insert or channel, slot, parameter)."""
    group, pid = event >> 16, event & 0xFFFF
    if group == 0x4000:
        return {0: ("main volume",), 5: ("tempo",)}.get(pid, ("other",))
    if group < 0x2000:
        return ("channel", group, None, pid)
    if group < base:
        return ("other",)
    return ("slot" if pid < 0x1F40 or pid >= 0x8000 else "insert", (group - base) >> 6, (group - base) & 63, pid)


def read(blob):
    ppq = struct.unpack_from("<H", blob, 12)[0]
    song = {"version": "", "tempo": 120.0, "title": "", "signature": (4, 4), "volume": 12800, "swing": 0, "patterns": {}, "channels": {}, "arrangements": {},
            "current": 0, "inserts": {}, "links": []}
    new_insert = lambda: {"name": "", "color": None, "routes": [], "levels": {}, "on": True, "fx": True, "slots": {}, "volume": 12800, "pan": 0.0, "separation": 0.0,
                          "eq": [[0, 5777, 17500], [0, 33145, 17500], [0, 55825, 17500]]}
    part, chan, pat, arr, ins, plug, links = "head", None, None, None, new_insert(), None, []
    beats = song["signature"]
    for eid, v in events(blob):
        if eid == 199: song["version"] = v.rstrip(b"\0").decode("ascii", "replace")
        elif eid == 156: song["tempo"] = v / 1000
        elif eid == 17: beats = (v, beats[1])
        elif eid == 18: beats = (beats[0], v)
        elif eid == 11: song["swing"] = v
        elif eid == 194: song["title"] = text(v)
        elif eid == 227 and len(v) >= 12: links.append((_u32(v, 2, "H"), _u32(v, 8)))
        # ── patterns
        elif eid == 65: pat = song["patterns"].setdefault(v, {"name": "", "color": None, "notes": []})
        elif eid == 193: pat["name"] = text(v)
        elif eid == 150: pat["color"] = v & 0xFFFFFF
        elif eid == 224: pat["notes"] += _notes(v, ppq)
        # ── channels
        elif eid == 64 and part in ("head", "channels"):
            part, plug = "channels", None
            chan = song["channels"][v] = {"kind": SAMPLER, "name": "", "engine": "", "color": 0x565148, "insert": 0, "on": True, "pan": 0.0, "volume": 10000, "cents": 0,
                                          "mono": False, "cut": (0, 0), "root": 60, "sample": None, "plugin": None, "envelope": None, "reverse": False, "normalize": False,
                                          "stretch": 0.0, "stretch_cents": 0, "stretch_times": 1.0, "stretch_mode": 0, "points": [], "_env": 0}
        elif part == "channels" and eid in (0, 21, 22, 70, 104, 128, 132, 135, 196, 201, 203, 213, 215, 218, 219, 221, 234):
            if eid == 0: chan["on"] = bool(v)
            elif eid == 21: chan["kind"] = v
            elif eid == 22: chan["insert"] = v if v < 128 else None
            elif eid == 104: chan["insert"] = v if v < 0x8000 else None
            elif eid == 70: chan["reverse"] = bool(v & 2)
            elif eid == 128: chan["color"] = v & 0xFFFFFF
            elif eid == 132: chan["cut"] = (v & 0xFFFF, v >> 16)
            elif eid == 135: chan["root"] = v
            elif eid == 196: chan["sample"] = text(v) or None
            elif eid == 201: chan["engine"] = text(v)
            elif eid == 203: chan["name"] = text(v)
            elif eid == 213: chan["plugin"] = v
            elif eid == 219 and len(v) >= 12:
                pan, chan["volume"], chan["cents"] = struct.unpack_from("<iii", v)
                chan["pan"] = (pan - 6400) / 6400
            elif eid == 221: chan["mono"] = len(v) > 8 and bool(v[8] & 1)
            elif eid == 234: chan["points"] = _points(v)
            elif eid == 218:
                if chan["_env"] == 1 and _u32(v, 4):       # the second of five is the volume envelope
                    names = ("delay", "attack", "hold", "decay", "sustain", "release")
                    chan["envelope"] = {n: x / 128 if n == "sustain" else seconds(x) for n, x in zip(names, struct.unpack_from("<6i", v, 8))}
                chan["_env"] += 1
            elif eid == 215 and len(v) >= 112:
                chan["normalize"] = bool(v[80])
                length, chan["stretch_cents"], times, chan["stretch_mode"] = struct.unpack_from("<fiii", v, 96)
                chan["stretch"], chan["stretch_times"] = max(0.0, length) / STRETCH_UNIT, 2 ** (times / 10000)
        # ── arrangements
        elif eid == 99:
            part = "arrangement"
            arr = song["arrangements"][v] = {"name": "", "items": [], "rows": [], "markers": []}
        elif eid == 241 and arr: arr["name"] = text(v)
        elif eid == 233 and v and arr: arr["items"] = _items(v, ppq, song["version"], {i: c["kind"] for i, c in song["channels"].items()})
        elif eid == 238 and arr: arr["rows"].append({"name": "", "color": _u32(v, 4) & 0xFFFFFF, "on": bool(v[12])})
        elif eid == 239 and arr and arr["rows"]: arr["rows"][-1]["name"] = text(v)
        elif eid == 148 and arr: arr["markers"].append({"time": (v & 0xFFFFFF) / ppq, "kind": v >> 24, "name": ""})
        elif eid == 205 and arr and arr["markers"]: arr["markers"][-1]["name"] = text(v)
        elif eid == 100: part, song["current"] = "mixer", v
        # ── mixer
        elif part == "mixer":
            if eid == 204: ins["name"] = text(v)
            elif eid == 149: ins["color"] = v & 0xFFFFFF
            elif eid == 236: ins["on"], ins["fx"] = bool(_u32(v, 4) & 8), bool(_u32(v, 4) & 4)
            elif eid == 201: plug = {"engine": text(v), "name": "", "plugin": b"", "on": True, "mix": 1.0}
            elif eid == 203 and plug: plug["name"] = text(v)
            elif eid == 213 and plug: plug["plugin"] = v
            elif eid == 98:
                if plug: ins["slots"][v] = plug
                plug = None
            elif eid == 235: ins["routes"] = [i for i, b in enumerate(v) if b]
            elif eid == 147:
                song["inserts"][len(song["inserts"])] = ins
                ins = new_insert()
            elif eid == 225: song["base"] = _params(v, song)
    song["signature"] = beats
    song["links"] = [(c, target(e, song.get("base", 0x2000))) for c, e in links]
    return song


def seconds(units):
    """Envelope times: 0-65536 on FL's knobs, up to about 9.5 seconds."""
    return (3.66 * max(0, units) / 65535) ** 2.7 / 8 ** 0.6
