# src/daw/states.py
"""Turn any plugin FL Studio has loaded (VST3, Audio Unit or VST2) into VST3 state for Live.

Plugin makers store the same settings in every format and only wrap them differently, so a preset
made in the Audio Unit opens in the VST3. The wrappings below were worked out by comparing projects
that use both formats of the same plugin. Where a plugin isn't covered, to_vst3() returns None.
"""
import json
import plistlib
import re
import struct
from pathlib import Path

from . import wrapper

IDS = Path(__file__).with_name("vst3_ids.json")
EFFECT, SYNTH = 7, 8                      # FL's plugin kinds: 0/4 VST2 effect/synth, 7/8 VST3, 9/10 Audio Unit
VST2_KINDS, UNIT_KINDS, SYNTH_KINDS = (0, 4), (9, 10), (4, 8, 10)
ALIASES = {"spire15": "spire", "proq4": "fabfilterproq4", "proq3": "fabfilterproq3"}
VALHALLA = b"oDin"


def plain(name):
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    return ALIASES.get(key, key)


def known_ids():
    """{plain name: VST3 class id}: the bundled list, plugins learned from FL projects, and what's installed here."""
    ids = {plain(n): i for n, i in json.loads(IDS.read_text()).items()}
    ids.update({plain(t["name"]): i for i, t in wrapper.load_templates().items() if t["name"] and not t["name"].startswith("WaveShell")})
    for path in (wrapper.installed() or {}).values():
        try:                              # newer VST3s list their ids in a text file (with trailing commas)
            info = json.loads(re.sub(r",(\s*[}\]])", r"\1", (Path(path) / "Contents/Resources/moduleinfo.json").read_text()))
            for c in info["Classes"]:
                if "Component" not in c.get("Category", "") and "Audio Module" in c["Category"]:
                    ids.setdefault(plain(c["Name"]), c["CID"].upper())
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return ids


def _fxb(code, chunk, bypass=0):
    """The VST2 bank some makers keep inside their VST3 state, so that one can replace the other."""
    bank = struct.pack(">4sI4sIII128s", b"FBCh", 2, code, 1, 1, 0, b"") [:148] + struct.pack(">I", len(chunk)) + chunk
    return struct.pack(">4sIII", b"VstW", 8, 1, bypass) + struct.pack(">4sI", b"CcnK", len(bank)) + bank


def _repack(name, raw, class_id, juce=False):
    """(component, controller) from the settings block of the VST2 or Audio Unit version, or None."""
    if raw[:4] == b"FFBS":                # FabFilter: parameters, then the preset's name and tags
        end = 12 + 4 * struct.unpack_from("<I", raw, 8)[0]
        return raw[:end] + b"FFpr" + struct.pack("<II", 1, 0), raw[end:] + b"FFed" + struct.pack("<If", 0, 1.0)
    if raw[:4] == b"PK\3\4" or name == "freshair":           # Kilohearts, Slate
        return struct.pack("<II", 1, len(raw)) + raw, b""
    if juce or raw[:4] in (b"VC2!", b"#zip"):
        return (_fxb(bytes.fromhex(class_id[6:14]), raw) if class_id.startswith("565354") else raw), b""
    if name == "zenology":
        return struct.pack(">I", len(raw)) + raw, b""
    if name == "hive":
        state = struct.pack("<I", len(raw)) + raw
        return state, state
    if name in ("serum", "looperator", "effectrix2") or raw[:4] == b"\xde\x8a\x68\x00":      # the last is iZotope
        return raw, b""
    return None


def _unit(plist, name):
    """(settings block, component, controller) from an Audio Unit's saved state."""
    if "Processor State" in plist:        # built with Steinberg's own wrapper: this is the VST3 state
        return None, plist["Processor State"], plist.get("Controller State", b"")
    for key in ("jucePluginState", "FabFilterPluginState", "Effectrix2-DATA-KEY", "jp.co.roland.ZENOLOGY.data"):
        if plist.get(key):
            return plist[key], None, None
    data = plist.get("vstdata", b"")
    if name == "ott" and data[:4] == b"CcnK" and data[8:12] == b"FxCk":
        n = struct.unpack_from(">I", data, 24)[0]
        return None, struct.pack(f"<{n + 1}f", *struct.unpack_from(f">{n}f", data, 56), 0.0), b""
    return plist.get("data") or None, None, None


def _unit_id(plist, name):
    """JUCE builds a VST3's class id from the same two four-letter codes as its Audio Unit's."""
    maker, code = (struct.pack(">I", plist.get(k, 0) & 0xFFFFFFFF) for k in ("manufacturer", "subtype"))
    if maker == VALHALLA:
        return (b"VST" + code + name.encode()[:9].ljust(9, b"\0")).hex().upper()
    return "ABCDEF019182FAEB" + (maker + code).hex().upper()


def to_vst3(blob, ids, label=""):
    """-> {name, class_id, component, controller, synth, format, guessed, preset}; class_id is None when it can't move.

    preset: an Audio Unit's own state, which is a valid .aupreset file, to load by hand if all else fails."""
    out = {"name": label or "Plugin", "class_id": None, "component": b"", "controller": b"", "synth": False, "format": "?", "guessed": False, "preset": None}
    try:
        d = dict(wrapper.split(blob, 4))
        kind = struct.unpack_from("<I", d[50])[0]
    except (KeyError, ValueError, struct.error):
        return out
    name = d.get(54, b"").decode("latin1")
    out.update(name=label if name.startswith("WaveShell") and label else name or out["name"], synth=kind in SYNTH_KINDS,
               format="VST2" if kind in VST2_KINDS else "AU" if kind in UNIT_KINDS else "VST3")
    state, key = d.get(53, b""), plain(name)
    if kind in (EFFECT, SYNTH):
        w = wrapper.parse(blob)
        if w:
            out.update(class_id=w["class_id"], component=w["component"], controller=w["controller"])
        return out
    juce = False
    try:
        if kind in UNIT_KINDS:
            out["preset"] = state[12:12 + struct.unpack_from("<Q", state, 4)[0]]
            plist = plistlib.loads(out["preset"])
            raw, component, controller = _unit(plist, key)
            juce = "jucePluginState" in plist
            class_id = ids.get(key) or ids.get("fabfilter" + key)
            if not class_id and juce:
                class_id, out["guessed"] = _unit_id(plist, key), True
        else:
            flavor, size = struct.unpack_from("<i", state, 4)[0], struct.unpack_from("<I", state, 9)[0]
            class_id, component, controller = ids.get(key), None, None
            raw = state[21:21 + size] if flavor in (-499, -500) else None
            if key == "ott" and flavor == -507:              # saved as plain parameters
                n = struct.unpack_from("<I", state, 21)[0]
                component, controller = state[25:25 + 4 * n] + bytes(4), b""
    except (ValueError, struct.error, IndexError, plistlib.InvalidFileException):
        return out
    if component is None and raw and class_id:
        component, controller = _repack(key, raw, class_id, juce) or (None, None)
    if component is not None and class_id:
        out.update(class_id=class_id, component=component, controller=controller)
    return out
