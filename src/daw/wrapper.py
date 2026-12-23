# src/daw/wrapper.py
"""FL Studio's plugin wrapper record (event 213) for VST3 plugins.

    u32 wrapper version, then {u32 id, u64 size, data}...
      50 plugin kind (7 effect, 8 instrument)   52 class id     54 name   55 path   56 vendor
      53 state = u32 1, then {u32 id, u64 size, data}...
           1 host info   3 component state   2 controller state   4 list of parameter ids

Live stores the same component and controller states, so a conversion keeps FL's own record
for that plugin (learned from any project that uses it) and swaps in Live's two states.
wrappers.json holds a few plugins to start with; learn() adds everything in your own projects.
"""
import base64
import json
import os
import struct
import zipfile
from pathlib import Path

from . import flp

BUNDLED = Path(__file__).with_name("wrappers.json")
LEARNED = Path("~/Library/Application Support/Beat Uploader/plugins.json").expanduser()
HOST_INFO = struct.pack("<I", 1).ljust(64, b"\0")


def split(blob, pos):
    out = []
    while pos < len(blob):
        cid, size = struct.unpack_from("<IQ", blob, pos)
        pos += 12
        if size > len(blob) - pos:
            raise ValueError("chunk runs past the end")
        out.append((cid, blob[pos:pos + size]))
        pos += size
    return out


def join(chunks):
    return b"".join(struct.pack("<IQ", c, len(d)) + d for c, d in chunks)


def guid_to_id(g):
    return "%08X%04X%04X" % struct.unpack("<IHH", g[:8]) + g[8:].hex().upper()


def id_to_guid(cid):
    return struct.pack("<IHH", int(cid[:8], 16), int(cid[8:12], 16), int(cid[12:16], 16)) + bytes.fromhex(cid[16:])


def parse(blob):
    """-> {class_id, name, path, component, controller, fields, extra} or None when it is not a VST3 with split state."""
    try:
        fields = split(blob, 4)
        d = dict(fields)
        state = split(d[53], 4)
    except (KeyError, ValueError, struct.error):
        return None
    s = dict(state)
    if len(d.get(52, b"")) != 16 or 3 not in s or not set(s) <= {1, 2, 3, 4}:
        return None
    return {"class_id": guid_to_id(d[52]), "name": d.get(54, b"").decode("latin1"), "path": d.get(55, b"").decode("latin1"), "component": s[3],
            "controller": s.get(2, b""), "version": struct.unpack_from("<I", blob)[0], "fields": [f for f in fields if f[0] != 53],
            "extra": [c for c in state if c[0] in (1, 4)]}


def _read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def load_templates():
    un = lambda rows: [(i, base64.b64decode(x)) for i, x in rows]
    return {cid: {**t, "fields": un(t["fields"]), "extra": un(t["extra"])} for cid, t in {**_read(BUNDLED), **_read(LEARNED)}.items()}


def known_plugins():
    return sorted({t["name"] for t in {**_read(BUNDLED), **_read(LEARNED)}.values()}, key=str.lower)


VST3_DIRS = [Path("/Library/Audio/Plug-Ins/VST3"), Path("~/Library/Audio/Plug-Ins/VST3").expanduser()]


def installed():
    """{lower-case plugin name: path} for this Mac's VST3s, or None where that can't be told."""
    dirs = [d for d in VST3_DIRS if d.is_dir()]
    if not dirs:
        return None
    return {p.stem.lower(): str(p) for d in dirs for pattern in ("*.vst3", "*/*.vst3") for p in d.glob(pattern)}


def locate(class_id, name, templates, found):
    """Where a plugin is installed, or None. Looks at the path FL last used, then by name."""
    t = templates.get(class_id)
    if t:
        path = dict(t["fields"]).get(55, b"").decode("latin1")
        if path and os.path.exists(path):
            return path
    return found.get(name.lower()) or (found.get(t["name"].lower()) if t else None)


def build(class_id, name, component, controller, synth, templates, path=None):
    """The wrapper record for one plugin. *path* is only used when no template knows the plugin;
    FL finds it by class id and name anyway."""
    t = templates.get(class_id)
    if t:
        version, fields, extra = t["version"], t["fields"], dict(t["extra"])
    else:
        bus = struct.pack("<III", 0x80000001, 1, 0)
        fields = [(1, struct.pack("<iiIII", -1, -1, 12, 0, 0)), (2, bytes.fromhex("00a0000000190000008c7d20a4000000000100000000000000")),
                  (30, struct.pack("<IIII", 0 if synth else 1, 1, 0, 0))] + ([] if synth else [(31, bus)]) + [
                  (32, bus), (50, struct.pack("<IIII", 8 if synth else 7, 0, 0, 0)), (52, id_to_guid(class_id)), (54, name.encode("latin1", "replace")),
                  (55, (path or f"{VST3_DIRS[0]}/{name}.vst3").encode("latin1", "replace")), (56, b"")]
        version, extra = 13, {1: HOST_INFO}
    state = [(1, extra[1]), (3, component)] + ([(2, controller)] if controller else []) + ([(4, extra[4])] if 4 in extra else [])
    return struct.pack("<I", version) + join(fields + [(53, struct.pack("<I", 1) + join(state))])


def place(insert, slot, synth):
    """Event 212: which insert and slot the plugin sits in, and where its (closed) window goes."""
    return struct.pack("<13I", insert, slot, 2, 0, 0x154 if synth else 0x144, 0, 0, 0, 0, 80 + 24 * slot, 80 + 24 * slot, 0, 0)


def learn(folder, progress=lambda f: None, should_stop=lambda: False):
    """Read every FL project under *folder* (newest first) and remember each VST3 it uses.
    Returns the names that are new."""
    found, before = {}, set(known_plugins())
    files = sorted((p for p in Path(folder).expanduser().rglob("*") if p.suffix.lower() in (".flp", ".zip")), key=lambda p: -p.stat().st_mtime)
    if not files:
        raise ValueError(f"no FL Studio projects in {folder}")
    for n, p in enumerate(files):
        if should_stop():
            break
        progress(n / len(files))
        try:
            if p.suffix.lower() == ".zip":
                with zipfile.ZipFile(p) as z:
                    blob = z.read(next(n for n in z.namelist() if n.lower().endswith(".flp")))
            else:
                blob = p.read_bytes()
            for eid, v in flp.events(blob):
                w = parse(v) if eid == 213 and len(v) > 40 else None
                if w and w["class_id"] not in found:
                    b64 = lambda rows: [[i, base64.b64encode(x).decode()] for i, x in rows]
                    found[w["class_id"]] = {"name": w["name"], "version": w["version"], "fields": b64(w["fields"]), "extra": b64(w["extra"])}
        except (OSError, ValueError, IndexError, StopIteration, zipfile.BadZipFile, struct.error):
            continue                       # a damaged or very old project: skip it
    LEARNED.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEARNED.with_suffix(".tmp")
    tmp.write_text(json.dumps({**_read(LEARNED), **found}))
    os.replace(tmp, LEARNED)
    return sorted({t["name"] for t in found.values()} - before, key=str.lower)
