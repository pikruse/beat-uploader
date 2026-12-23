# src/daw/fl_to_live.py
"""FL Studio project → Ableton Live 12 project.

convert() takes an FL zip or a bare .flp and writes a Live project folder (or a zip of one), with one
set per FL arrangement. Each FL channel becomes a track. A mixer insert with one source folds into that
track, an insert with several becomes a group, and one that others send to becomes a return.

    python -m src.daw.convert "My Beat.zip" --save-to ~/Beats [--zip] [--samples FOLDER ...]
"""
import glob
import math
import os
import re
import shutil
import struct
import tempfile
from collections import defaultdict
from pathlib import Path

import numpy as np

from . import als_write, audio, flp_read, states, vstpreset
from .common import Cancelled, clean, db, free_path, save_zip, unpack
from .flp import SAMPLER_LOSS_DB, fader_gain
from .flp_read import AUTOMATION, CLIP, PLUGIN, SAMPLER

MAX_RETURNS = 12
STEP = 0.25                               # a step-sequencer note has no length of its own: one step
EPS = 1e-6
QUICKEST = 5.0                            # shortest release in ms, so a cut-off sample doesn't click
RING_OUT = 60000.0                        # Simpler's longest release, for samples that play on after the key is up
SYNTH_BOOST = 10 ** (3 / 20)              # FL adds 6 dB back to plugin channels, less 3 dB of pan law
SAMPLER_LOSS = 10 ** (-SAMPLER_LOSS_DB / 20)
CLIP_UNITY = fader_gain(10000)            # audio clips play at their own level at FL's default volume
FACTORY = "/Applications/FL Studio*.app/Contents/Resources/FL"
EQ_HZ = ((0, 5777, 33145, 55825, 65536), (10, 90, 1500, 8000, 16000))       # the mixer's own three-band EQ
DIRECT = -1                               # an empty return, for tracks that go to a bus and to the master
VOLUME, PAN, SLOT_ON, SLOT_MIX = 0x1FC0, 0x1FC1, 0x1F00, 0x1F01


def snap(beat):
    """FL stores clip offsets as rounded milliseconds; put the ones that were on the grid back on it."""
    grid = round(beat * 960) / 960
    return grid if abs(grid - beat) < 2e-4 else beat


# ── Samples ──────────────────────────────────────────────────

class Samples:
    """Finds the project's samples and copies the ones that are used into the Live project."""

    def __init__(self, project, extra, folder, home):
        self.folder, self.home, self.missing = folder, home, {}
        self.todo = [Path(project)] + [Path(p).expanduser() for p in extra]
        self.index, self.used = {}, {}

    def find(self, path):
        path = path.replace("\\", "/")
        if "%FLStudioFactoryData%" in path:
            for root in sorted(glob.glob(FACTORY), reverse=True):
                hit = Path(path.replace("%FLStudioFactoryData%", root))
                if hit.is_file():
                    return hit
        if path.startswith("/") and Path(path).is_file():
            return Path(path)
        name = path.split("/")[-1]
        while name not in self.index and self.todo:
            for root, dirs, files in os.walk(self.todo.pop(0)):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for f in files:
                    self.index.setdefault(f, Path(root) / f)
        return self.index.get(name)

    def stretched(self, channel, tempo):
        """A sampler's time-stretched or pitch-shifted sample as a file of its own, since Simpler has no such setting."""
        c, s = channel, self.get(channel)
        if not s["seconds"]:
            return s
        length = c["stretch"] * c["stretch_times"] * 60 / tempo or s["seconds"]
        speed, semitones, key = s["seconds"] / length, c["stretch_cents"] / 100, (c["sample"], round(length, 4), c["stretch_cents"], c["stretch_mode"])
        if key not in self.used:
            src, rate = self.folder / s["relative"], s["rate"]
            if c["stretch_mode"] == 0:         # resampling: speed and pitch move together
                y = audio._read(src, 0, 1e6, f",asetrate={round(rate * speed)},aresample={rate}")
            else:
                from pedalboard import time_stretch
                y = time_stretch(np.ascontiguousarray(audio._read(src, 0, 1e6).T), rate, stretch_factor=speed, pitch_shift_in_semitones=semitones).T
            n = sum(isinstance(k, tuple) and len(k) == 4 for k in self.used) + 1
            out = self.folder / "Samples" / "Processed" / "Stretch" / f"{s['name']} {n}.wav"
            out.parent.mkdir(parents=True, exist_ok=True)
            audio._write(out, y, rate)
            name = f"Samples/Processed/Stretch/{out.name}"
            self.used[key] = {**s, "name": out.stem, "relative": name, "path": f"{self.home}/{name}", "frames": len(y), "seconds": len(y) / rate, "peak": float(np.abs(y).max(initial=0)) or 1.0}
        return self.used[key]

    def get(self, channel, reverse=False):
        """The sample as Live needs it, or a stand-in when the file can't be found."""
        path = channel["sample"] or ""
        key = (path, reverse)
        if key in self.used:
            return self.used[key]
        src = self.find(path) if path else None
        name = path.replace("\\", "/").split("/")[-1] or channel["name"]
        if src is None:
            self.missing.setdefault(name, []).append(channel["name"])
            s = {"name": Path(name).stem, "relative": f"Samples/Imported/{name}", "frames": 0, "rate": 44100, "seconds": 0.0, "peak": 1.0}
        else:
            rate, _ = audio._probe(str(src))
            y = audio._read(src, 0, 1e6)
            where = "Processed/Reverse" if reverse else "Imported"
            out = self.folder / "Samples" / where / (f"{src.stem} R.wav" if reverse else src.name)
            out.parent.mkdir(parents=True, exist_ok=True)
            audio._write(out, y[::-1], rate) if reverse else shutil.copyfile(src, out)
            s = {"name": out.stem, "relative": f"Samples/{where}/{out.name}", "frames": len(y), "rate": rate, "seconds": len(y) / rate, "peak": float(np.abs(y).max(initial=0)) or 1.0}
        s["path"] = f"{self.home}/{s['relative']}"
        self.used[key] = s
        return s


# ── Notes ────────────────────────────────────────────────────

def _slides(notes, slides, rings):
    """FL's slide notes bend the note that is sounding; Live does that with per-note pitch."""
    lost = 0
    for s in slides:
        held = [n for n in notes if n["start"] <= s["start"] + EPS and s["start"] < n["start"] + max(n["length"], rings(n)) - EPS]
        if not held:
            lost += 1
        for n in held:
            at, end = s["start"] - n["start"], s["start"] - n["start"] + max(s["length"], 1 / 32)
            bend = n.setdefault("bend", [(0.0, 0.0)])
            bend += [(at, bend[-1][1]), (end, s["key"] - n["key"])]
            n["length"] = max(n["length"], end) if rings(n) else n["length"]
    return lost


def _tidy(notes, length):
    """Live plays one note per key at a time: shorten a note where the next one on its key starts, and drop doubles."""
    out, by_key = [], defaultdict(list)
    for n in notes:
        by_key[n["key"]].append(n)
    for same in by_key.values():
        same.sort(key=lambda n: (n["start"], -n["velocity"]))
        kept = [n for i, n in enumerate(same) if i == 0 or n["start"] > same[i - 1]["start"] + EPS]
        for n, after in zip(kept, kept[1:] + [None]):
            room = (after["start"] if after else length) - n["start"]
            out.append({**n, "length": max(1 / 128, min(n["length"], room))})
    return sorted(out, key=lambda n: (n["start"], n["key"]))


def _midi_clips(song, items, index):
    """One channel's notes from every pattern clip. Overlapping clips are merged; muted ones stay, deactivated, where there's room."""
    parts, dropped = [], 0
    for it in items:
        pattern = song["patterns"].get(it.get("pattern"))
        notes = [n for n in pattern["notes"] if n["channel"] == index and it["offset"] - EPS <= n["start"] < it["offset"] + it["length"] - EPS] if pattern else []
        if notes:
            shift = it["start"] - it["offset"]
            parts.append({"start": it["start"], "end": it["start"] + it["length"], "muted": it["muted"], "name": pattern["name"],
                          "notes": [{**n, "start": n["start"] + shift} for n in notes]})
    clips = []
    for p in sorted((p for p in parts if not p["muted"]), key=lambda p: p["start"]):
        if clips and p["start"] < clips[-1]["end"] - EPS:
            clips[-1]["end"] = max(clips[-1]["end"], p["end"])
            clips[-1]["notes"] += p["notes"]
        else:
            clips.append(p)
    for p in (p for p in parts if p["muted"]):
        if any(p["start"] < c["end"] - EPS and c["start"] < p["end"] - EPS for c in clips):
            dropped += 1
        else:
            clips.append(p)
    return sorted(clips, key=lambda c: c["start"]), dropped


# ── Automation ───────────────────────────────────────────────

def _value(points, beat):
    if beat <= points[0][0]:
        return points[0][1]
    for (x0, y0, _), (x1, y1, _) in zip(points, points[1:]):
        if x0 <= beat < x1:
            return y0 + (y1 - y0) * (beat - x0) / (x1 - x0)
    return points[-1][1]


def _curve(clips, rest):
    """[(beat, 0-1)] for everything that drives one control. Between clips it stays where the last one left it."""
    out = []
    clips = sorted(clips, key=lambda c: c[0]["start"])
    for n, (it, points) in enumerate(clips):
        length = min(it["length"], clips[n + 1][0]["start"] - it["start"]) if n + 1 < len(clips) else it["length"]
        if length <= EPS:
            continue
        a, b, t = it["offset"], it["offset"] + length, it["start"] - it["offset"]
        out.append((it["start"], out[-1][1] if out else rest))
        out.append((it["start"], _value(points, a)))
        out += [(x + t, y) for x, y, _ in points if a + EPS < x < b - EPS or abs(x - b) <= EPS]
        out.append((it["start"] + length, _value(points, b)))
    return [p for i, p in enumerate(out) if i == 0 or p != out[i - 1]]


def _shape(points, f):
    """Map 0-1 to Live's values, adding points on slopes because FL's faders aren't linear."""
    out = []
    for (t0, y0), (t1, y1) in zip(points, points[1:] + [(points[-1][0], points[-1][1])]):
        out.append((t0, float(f(y0))))
        n = min(48, math.ceil((t1 - t0) * 4)) if abs(y1 - y0) > 1e-4 else 0
        out += [(t0 + (t1 - t0) * i / n, float(f(y0 + (y1 - y0) * i / n))) for i in range(1, n)]
    return out


def _switch(points):
    """On/off points, or None when the control moves through values in between."""
    if any(EPS < y < 1 - EPS for _, y in points) or any(t1 - t0 > EPS and abs(y1 - y0) > EPS for (t0, y0), (t1, y1) in zip(points, points[1:])):
        return None
    out = []
    for t, y in points:
        if not out or out[-1][1] != (y > 0.5):
            out = [p for p in out if p[0] < t - EPS] + [(t, y > 0.5)]
    return out


# ── Devices ──────────────────────────────────────────────────

def _eq2(blob):
    """Fruity Parametric EQ 2 → EQ Eight."""
    v = struct.unpack_from("<37i", blob)
    bands = []
    for i in range(7):
        gain, freq, width, kind, order = v[1 + i] / 100, 20 * 1000 ** (v[8 + i] / 65536), v[15 + i] / 65536, v[22 + i], v[29 + i]
        steep = abs(order) >= 2
        mode = {1: 7 if steep else 6, 3: 0 if steep else 1, 4: 4, 5: 2, 6: 3, 7: 5}.get(kind)
        if mode is None or mode in (2, 3, 5) and abs(gain) < 0.05:
            continue
        if kind in (1, 3):
            q = max(0.4, min(6.0, 2 ** (5 * (1 - 2 * width))))
        elif kind in (5, 7):
            q = max(0.3, 1.2 * (1 - width))
        else:
            octaves = max(0.05, 3 * width)
            q = 2 ** (octaves / 2) / (2 ** octaves - 1)
        bands.append({"mode": mode, "freq": freq, "gain": gain if mode in (2, 3, 5) else 0.0, "q": q})
    return {"kind": "eq8", "bands": bands, "gain": v[36] / 100, "scale": 1.0}


def _insert_eq(eq):
    hz = lambda x: math.exp(np.interp(x, EQ_HZ[0], np.log(EQ_HZ[1])))
    bands = [{"mode": m, "freq": hz(f), "gain": g / 100, "q": max(0.3, q / 17500 * 0.7)} for m, (g, f, q) in zip((2, 3, 5), eq) if abs(g) > 5]
    return {"kind": "eq8", "bands": bands, "gain": 0.0, "scale": 1.0, "label": "Insert EQ"} if bands else None


# ── FL project → Live set ────────────────────────────────────

class Arrangement:
    def __init__(self, song, key, samples, ids, tick=lambda: None):
        self.song, self.samples, self.ids, self.tick = song, samples, ids, tick
        self.arr, self.tempo = song["arrangements"][key], song["tempo"]
        self.items = [{**it, "muted": it["muted"] or not self._row_on(it["row"])} for it in self.arr["items"]]
        self.rep = {"devices": [], "rebuild": {}, "automation": [], "curved": 0, "slides": 0, "lost_slides": 0, "merged_mutes": 0, "capped": [], "sidechain": [], "notes": [], "moved": 0,
                    "stuck": [], "guessed": [], "missing": samples.missing, "midi": 0, "audio": 0, "bent": 0}
        self.strips, self.slots, self.faders, self.presets = {}, {}, {}, {}

    def _row_on(self, row):
        return self.arr["rows"][row]["on"] if row < len(self.arr["rows"]) else True

    # ── sources ──────────────────────────────────────────────

    def _sampler(self, c, clips):
        """The Simpler for one sampler channel, set up to play its notes the way FL does."""
        bent = c["stretch"] or c["stretch_times"] != 1 or c["stretch_cents"] and c["stretch_mode"] != 0
        s = self.samples.stretched(c, self.tempo) if bent else self.samples.get(c)
        env, notes = c["envelope"], sorted((n for k in clips for n in k["notes"] if not n["slide"]), key=lambda n: n["start"])
        beats = lambda n: s["seconds"] * 2 ** ((c["root"] - n["key"]) / 12) * self.tempo / 60
        chokes = c["mono"] or bool(c["cut"][0] and c["cut"][0] == c["cut"][1])
        rings = any(b["start"] - a["start"] < beats(a) - EPS for a, b in zip(notes, notes[1:]))
        oneshot = env is None and (chokes or not rings)
        speeds = {n["velocity"] for n in notes}
        gain = fader_gain(c["volume"]) * SAMPLER_LOSS / (s["peak"] if c["normalize"] else 1)
        if len(speeds) <= 1:                       # one velocity throughout: fold it into the volume, exactly
            follow, gain = 0.0, gain * (speeds.pop() if speeds else 100) / 100
        else:                                      # full level at velocity 100, as in FL
            follow, gain = 1.0, gain * 127 / 100
        cents = c["cents"] + (c["stretch_cents"] if c["stretch_mode"] == 0 else 0)
        semitones = round(cents / 100)
        if c["cut"][0] != c["cut"][1] and any(c["cut"]):
            self.rep["notes"].append(f"{c['name']}: its cut group with other channels isn't carried over (a Drum Rack choke group does the same)")
        if env and (env["hold"] > 2 or env["sustain"] > 0.99):
            decay, sustain = 600.0, 1.0            # FL's "hold until the key is up"
        elif env:
            decay, sustain = (env["hold"] + env["decay"]) * 1000, env["sustain"]
        else:
            decay, sustain = 600.0, 1.0
        return {"kind": "simpler", "name": s["name"], "sample": s, "root": c["root"], "mode": "oneshot" if oneshot else "classic", "voices": 1 if chokes else 32,
                "volume_db": max(-36.0, db(gain)), "pan": c["pan"], "velocity": follow, "attack": env["attack"] * 1000 if env else 0.1, "decay": decay, "sustain": sustain,
                "release": max(QUICKEST, env["release"] * 1000) if env else RING_OUT, "reverse": c["reverse"], "semitones": semitones, "cents": cents - 100 * semitones}, (lambda n: 0.0 if env else beats(n))

    def _instrument(self, index, c):
        """A sampler or plugin channel as a MIDI track, or None when it plays nothing here."""
        clips, dropped = _midi_clips(self.song, self.items, index)
        if not clips:
            return None
        self.rep["merged_mutes"] += dropped
        color = als_write.color_index(c["color"])
        t = {"kind": "midi", "name": c["name"], "color": color, "insert": c["insert"] or 0, "on": c["on"], "pan": c["pan"], "level": 1.0, "devices": [], "order": index, "channel": index}
        rings = lambda n: 0.0
        if c["kind"] == SAMPLER and c["sample"]:
            device, rings = self._sampler(c, clips)
            t["pan"] = 0.0
            t["devices"].append(device)
        elif c["engine"] == "Fruity Wrapper" and c["plugin"]:
            t["level"] = fader_gain(c["volume"]) * SYNTH_BOOST
            d = self._plugin(t, c["name"], c["plugin"], "instrument", True)
            t["generic"] = bool(d) and states.plain(re.sub(r"( #\d+)?$", "", c["name"])) == states.plain(d["name"])
        else:
            t["level"] = fader_gain(c["volume"]) * SYNTH_BOOST
            self._by_hand(t, "instrument", c["engine"] or {SAMPLER: "empty sampler"}.get(c["kind"], "FL channel"), True)
        for k in clips:
            slides = sorted((n for n in k["notes"] if n["slide"]), key=lambda n: n["start"])
            notes = [dict(n) for n in k["notes"] if not n["slide"]]
            for n in notes:
                n["length"] = n["length"] or STEP
            if slides and c["kind"] == SAMPLER:     # plugins ignore slide notes in FL too
                self.rep["lost_slides"] += _slides(notes, slides, rings)
                self.rep["slides"] += len(slides)
            self.rep["bent"] += sum(bool(n["cents"]) for n in notes)
            for n in notes:
                n["start"] -= k["start"]
            k["notes"], k["color"] = _tidy(notes, k["end"] - k["start"]), color
            k["name"] = k["name"] if k["name"] != c["name"] else ""
            self.rep["midi"] += 1
        t["clips"] = clips
        return t

    def _audio_clip(self, it, c):
        s = self.samples.get(c, c["reverse"])
        length, stretched = it["length"], c["stretch"] * c["stretch_times"]
        seconds = s["seconds"] or max(1.0, (it["offset"] / 1000 + length * 60 / self.tempo))
        cents = c["stretch_cents"] + c["cents"]
        start = it["offset"] / 1000
        if stretched or c["stretch_mode"] != 0 and cents or c["stretch_times"] != 1:
            total = stretched or seconds * c["stretch_times"] * self.tempo / 60          # beats the whole file takes
            warp, a = [(0.0, 0.0), (seconds, total)], start * total / seconds
            a = snap(a)
            length = snap(min(length, total - a)) if s["seconds"] else length
            loop = (a, a + length)
            mode = {0: "repitch", 2: "tones", 8: "tones", 3: "beats", 4: "beats"}.get(c["stretch_mode"], "complex pro")
        else:                                       # plays at its own speed: no warping
            speed = 2 ** (cents / 1200)
            length = snap(min(length, (seconds - start) / speed * self.tempo / 60)) if s["seconds"] else length
            warp, loop, mode = None, (start, start + length * 60 / self.tempo * speed), "complex"
        if length <= 1 / 64:
            return None
        gain = fader_gain(c["volume"]) / CLIP_UNITY * it["gain"] / (s["peak"] if c["normalize"] else 1)
        if gain > als_write.CLIP_CEILING * 1.01:
            self.rep["capped"].append(f"{c['name']} ({db(gain):+.1f} dB clip gain)")
        semitones = round(cents / 100)
        fade = lambda ms: min(length, ms / 1000 * self.tempo / 60)
        fade_in = fade(it["fade_in"])
        return {"start": it["start"], "end": it["start"] + length, "muted": it["muted"], "name": c["name"], "color": als_write.color_index(c["color"]), "sample": s, "loop": loop, "warp": warp,
                "mode": mode, "semitones": semitones, "cents": cents - 100 * semitones, "gain": gain, "fade_in": fade_in, "fade_out": min(fade(it["fade_out"]), length - fade_in)}

    def _audio_tracks(self):
        """Audio clips, one track per mixer insert and playlist row (more where clips overlap)."""
        rows = defaultdict(list)
        for it in self.items:
            c = self.song["channels"].get(it.get("channel"))
            if c and c["kind"] == CLIP:
                rows[(c["insert"] or 0, it["row"], round(c["pan"], 3), c["on"])].append((it, c))
        free = lambda lane, clip: all(clip["start"] >= k["end"] - EPS or clip["end"] <= k["start"] + EPS for k, _ in lane)
        lanes = []
        for (insert, row, pan, on), pairs in sorted(rows.items(), key=lambda kv: kv[0]):
            mine = []
            for it, c in sorted(pairs, key=lambda p: (p[0]["muted"], p[0]["start"])):
                self.tick()
                clip = self._audio_clip(it, c)
                if clip is None:
                    continue
                self.rep["audio"] += 1
                lane = next((x for x in mine if free(x["clips"], clip)), None)
                if lane is None:
                    mine.append(lane := {"insert": insert, "row": row, "pan": pan, "on": on, "clips": []})
                lane["clips"].append((clip, c))
            for lane in mine:                         # the same sample spread over several rows is still one track
                same = lambda x: {id(c) for _, c in x["clips"]}
                home = next((x for x in lanes if (x["insert"], x["pan"], x["on"]) == (insert, pan, on) and same(x) == same(lane) and all(free(x["clips"], k) for k, _ in lane["clips"])), None)
                home["clips"].extend(lane["clips"]) if home else lanes.append(lane)
        out, order, taken = [], {id(c): i for i, c in self.song["channels"].items()}, defaultdict(int)
        for lane in lanes:
            row, insert, names = lane["row"], lane["insert"], {c["name"] for _, c in lane["clips"]}
            label = self.arr["rows"][row]["name"] if row < len(self.arr["rows"]) else ""
            name = label or (names.pop() if len(names) == 1 else self.song["inserts"].get(insert, {}).get("name") or f"Audio {row + 1}")
            taken[name] += 1
            out.append({"kind": "audio", "name": name if taken[name] == 1 else f"{name} ({taken[name]})", "color": lane["clips"][0][0]["color"], "insert": insert, "on": lane["on"], "pan": lane["pan"],
                        "level": 1.0, "devices": [], "order": min(order[id(c)] for _, c in lane["clips"]), "channel": None, "clips": [k for k, _ in lane["clips"]]})
        return out

    # ── effects ──────────────────────────────────────────────

    def _by_hand(self, t, where, name, on):
        self.rep["rebuild"][name] = self.rep["rebuild"].get(name, 0) + bool(on)
        self.rep["devices"].append((t, where, name, "rebuild by hand", on))

    def _plugin(self, t, label, blob, where, on):
        p = states.to_vst3(blob, self.ids, label)
        if not p["class_id"]:
            if p["preset"]:
                self.presets[f"{clean(t['name'])} - {clean(p['name'])}.aupreset"] = p["preset"]
            self.rep["stuck"].append(p["name"])
            self.rep["devices"].append((t, where, p["name"], f"{p['format']} settings can't move to VST3" + (", preset saved" if p["preset"] else ""), on))
            return None
        d = {"kind": "vst3", "name": p["name"], "class_id": p["class_id"], "synth": p["synth"], "component": p["component"], "controller": p["controller"], "on": on}
        self.presets[f"{clean(t['name'])} - {clean(p['name'])}.vstpreset"] = vstpreset.build(p["class_id"], p["component"], p["controller"])
        if p["guessed"] and p["name"] not in self.rep["guessed"]:
            self.rep["guessed"].append(p["name"])
        t["devices"].append(d)
        self.rep["moved"] += 1
        self.rep["devices"].append((t, where, p["name"], "placed" + ("" if p["format"] == "VST3" else f", settings from its {p['format']} version"), on))
        return d

    def _effects(self, t, i):
        ins = self.song["inserts"][i]
        name = "master" if i == 0 else f"insert {i}"
        for n, slot in sorted(ins["slots"].items()):
            on, where, device = slot["on"] and ins["fx"], f"{name}, slot {n + 1}", None
            if slot["engine"] == "Fruity Wrapper":
                device = self._plugin(t, slot["name"], slot["plugin"], where, on)
            elif slot["engine"] == "Fruity Parametric EQ 2" and len(slot["plugin"]) >= 148:
                device = {**_eq2(slot["plugin"]), "on": on, "scale": slot["mix"]}
                t["devices"].append(device)
                self.rep["devices"].append((t, where, "Fruity Parametric EQ 2", "rebuilt as EQ Eight", on))
            else:
                self._by_hand(t, where, slot["engine"] or "effect", on)
            if device:
                self.slots[(i, n)] = device
                if slot["mix"] < 0.995 and device["kind"] != "eq8":
                    self._wrap(device, slot["mix"])
        eq = _insert_eq(ins["eq"])
        if eq:
            t["devices"].append(eq)
        if abs(ins["separation"]) > 0.01:
            t["devices"].append({"kind": "utility", "width": 1 - ins["separation"], "label": "Stereo separation"})

    def _wrap(self, device, mix):
        """FL can mix any effect with the dry signal. In Live that takes a rack with a dry and a wet chain."""
        inner = {**device, "on": True}
        on = device["on"]
        device.clear()
        device.update(kind="rack", inner=inner, name=inner["name"], label=inner["name"], on=on, mix=mix)

    # ── mixer ────────────────────────────────────────────────

    def _plan(self, sources):
        """Which inserts are used, where each mainly goes, and which ones are returns."""
        inserts = self.song["inserts"]
        routes, seen, todo = {}, set(), [t["insert"] for t in sources]
        while todo:
            i = todo.pop()
            if i in seen or i not in inserts:
                continue
            seen.add(i)
            routes[i] = {}
            for d in inserts[i]["routes"] if i else []:
                level = fader_gain(inserts[i]["levels"].get(d, 12800))
                if level > 0.001:
                    routes[i][d] = level
                    todo.append(d)
                else:
                    self.rep["sidechain"].append((self._insert_name(i), self._insert_name(d)))
        into, alone = defaultdict(int), defaultdict(int)
        for r in routes.values():
            for d in r:
                into[d] += 1
                alone[d] += len(r) == 1
        # Live tracks have one output. With several routes, stay in the bus others use exclusively, else go
        # to the master; every other route becomes a send to a return.
        main, returns = {}, []
        for i, r in sorted(routes.items()):
            main[i] = max(r, key=lambda d: (d != 0 and alone[d] > 0, d == 0, into[d], -d)) if r else None
            if main[i] and 0 in r:
                r[DIRECT] = r.pop(0)
            returns += [d for d in r if d != main[i] and d not in returns]
        for d in returns[MAX_RETURNS:]:
            self.rep["notes"].append(f"Live allows {MAX_RETURNS} returns, so sends to {self._insert_name(d)} are left out")
        returns = returns[:MAX_RETURNS]
        for d in returns:                      # grows while it runs
            # a return can't play into a group, only into another return, so its bus has to be one as well
            if main.get(d) and main[d] not in returns and len(returns) < MAX_RETURNS:
                returns.append(main[d])
        returns.sort()
        for d in returns:
            if main.get(d) and main[d] not in returns:
                self.rep["notes"].append(f"{self._insert_name(d)} is a return here and goes to the master. In FL it goes on to {self._insert_name(main[d])}")
        return routes, main, returns

    def _insert_name(self, i):
        return self.song["inserts"][i]["name"] or f"Insert {i}"

    def _fade(self, t, i, level=1.0):
        """Give a Live track an insert's fader, pan, effects and sends."""
        ins, r = self.song["inserts"][i], self.routes[i]
        to = self.main[i]
        level *= r.get(to, 1.0) if to is not None and to not in self.returns else 1.0
        gain = level * fader_gain(ins["volume"])
        if gain > als_write.CEILING * 1.01:
            self.rep["capped"].append(f"{t['name']} ({db(gain):+.1f} dB)")
        t.update(gain=gain, on=t["on"] and ins["on"], pan=ins["pan"])
        t["sends"] = [r.get(d, 0.0) / (1.0 if to in self.returns else r.get(to, 1.0)) for d in self.returns]
        if to is None or to in self.returns:
            t["output"] = "none"
        self.strips[i], self.faders[i] = t, level

    def _bare(self, t):
        """A track with no insert of its own: straight to the master, or into a group or return."""
        t.update(gain=t["level"], sends=[1.0 if d == t["insert"] else 0.0 for d in self.returns])
        if t["insert"] in self.returns:
            t["output"] = "none"

    def _place(self, i, parent):
        """Append insert *i* and everything that feeds it."""
        kids = [t for t in self.sources if t["insert"] == i]
        buses = sorted(j for j in self.main if self.main[j] == i and j not in self.returns)
        ins = self.song["inserts"][i]
        if len(kids) == 1 and not buses:
            t = kids[0]
            if ins["name"] and t.get("generic"):      # "Serum 2 #4" on an insert called "bells"
                t["name"] = ins["name"]
            level, pan = t["level"], t["pan"]
            before = {}
            if ins["slots"] and level > 0 and abs(db(level)) > 0.1:
                before["gain"], level = level, 1.0    # effects should hear the channel's level, so set it before them
            if abs(pan) > 0.005 and (abs(ins["pan"]) > 0.005 or before):
                before["pan"], pan = pan, 0.0
            if before:
                t["devices"].append({"kind": "utility", "label": "Channel level", **before})
            t["parent"] = parent
            self._fade(t, i, level)
            t["pan"] = ins["pan"] or pan
            self._effects(t, i)
            self.tracks.append(t)
            return
        color = als_write.color_index(ins["color"]) if ins["color"] else kids[0]["color"] if kids else 13
        g = {"kind": "group", "name": self._insert_name(i), "color": color, "on": True, "devices": [], "parent": parent}
        self._fade(g, i)
        self._effects(g, i)
        self.tracks.append(g)
        me = len(self.tracks) - 1
        for j in buses:
            self._place(j, me)
        for t in sorted(kids, key=lambda t: t["order"]):
            self._bare(t)
            t["parent"] = me
            self.tracks.append(t)

    # ── automation ───────────────────────────────────────────

    def _automate(self):
        channels, driven = self.song["channels"], defaultdict(list)
        for index, target in self.song["links"]:
            c = channels.get(index)
            if c and c["kind"] == AUTOMATION and c["points"]:
                for it in self.items:
                    if it.get("channel") == index and not it["muted"]:
                        driven[target].append((it, c["points"], c["name"]))
        for target, uses in driven.items():
            name = uses[0][2]
            points = lambda rest: _curve([(it, p) for it, p, _ in uses], rest)
            curved = any(bend for _, p, _ in uses for *_, bend in p)
            done = self._drive(target, points)
            self.rep["curved"] += bool(done and curved)
            self.rep["automation"].append((name, done or "not carried over"))

    def _drive(self, target, points):
        """Attach one automation curve to its Live control. Returns what it became, or None."""
        kind, song = target[0], self.song

        def add(holder, path, pts):
            holder.setdefault("auto", {})[path] = pts

        if kind == "tempo":
            add(self.live_main, "Tempo", _shape(points((song["tempo"] - 10) / 512), lambda y: 10 + 512 * y))
            return "Tempo"
        if kind == "main volume" or target[:2] == ("insert", 0) and target[3] == VOLUME:
            whole = kind == "main volume"
            other = fader_gain(song["inserts"][0]["volume"] if whole else song["volume"])
            rest = (song["volume"] if whole else song["inserts"][0]["volume"]) / 16000
            add(self.live_main, "Volume", _shape(points(rest), lambda y: min(als_write.CEILING, max(als_write.FLOOR, other * fader_gain(16000 * y)))))
            return "Main volume"
        if kind == "insert":
            _, i, _, pid = target
            t = self.strips.get(i)
            ins = song["inserts"].get(i)
            if t is None:
                return None
            if pid == VOLUME:
                k = self.faders[i]
                add(t, "Volume", _shape(points(ins["volume"] / 16000), lambda y: min(als_write.CEILING, max(als_write.FLOOR, k * fader_gain(16000 * y)))))
                return f"{t['name']}: volume"
            if pid == PAN:
                add(t, "Pan", _shape(points((ins["pan"] + 1) / 2), lambda y: 2 * y - 1))
                return f"{t['name']}: pan"
            base = 0x1F40 if song.get("base") == 0x2000 else 0x2000
            if pid - base in self.returns:
                n = self.returns.index(pid - base)
                add(t, f"Send:{n}", _shape(points(ins["levels"].get(pid - base, 12800) / 12800), lambda y: min(1.0, max(als_write.FLOOR, fader_gain(12800 * y)))))
                return f"{t['name']}: send {n + 1}"
        if kind == "slot" and (target[1], target[2]) in self.slots and target[3] in (SLOT_ON, SLOT_MIX):
            d, slot = self.slots[target[1:3]], song["inserts"][target[1]]["slots"][target[2]]
            label = d.get("name", "EQ Eight")
            if target[3] == SLOT_MIX and d["kind"] == "eq8":
                add(d, "Scale", _shape(points(slot["mix"]), float))
                return f"{label}: amount"
            curve = points(slot["mix"] if target[3] == SLOT_MIX else float(slot["on"]))
            on = _switch(curve)
            if on and d["kind"] != "rack":
                add(d, "On", on)
                return f"{label}: on/off"
            if target[3] == SLOT_MIX:
                if d["kind"] != "rack":
                    self._wrap(d, slot["mix"])
                d["mixing"] = _shape(curve, float)
                return f"{label}: dry/wet"
            if on:
                add(d, "On", on)
                return f"{label}: on/off"
        if kind == "channel" and target[3] == 0:
            t = next((t for t in self.sources if t["channel"] == target[1]), None)
            simpler = t and next((d for d in t["devices"] if d["kind"] == "simpler"), None)
            if simpler:
                now = song["channels"][target[1]]["volume"]
                offset = simpler["volume_db"] - db(fader_gain(now))
                add(simpler, "VolumeAndPan/Volume", _shape(points(now / 12800), lambda y: max(-36.0, min(36.0, db(fader_gain(12800 * y)) + offset))))
                return f"{t['name']}: Simpler volume"
        return None

    # ── everything ───────────────────────────────────────────

    def build(self):
        song = self.song
        self.sources, idle = [], []
        for index, c in song["channels"].items():
            self.tick()
            if c["kind"] in (SAMPLER, PLUGIN):
                t = self._instrument(index, c)
                self.sources.append(t) if t else idle.append(c["name"])
        self.sources += self._audio_tracks()
        used = {it.get("channel") for it in self.items}
        self.rep["idle"] = idle + [c["name"] for i, c in song["channels"].items() if c["kind"] == CLIP and i not in used]
        self.routes, self.main, self.returns = self._plan(self.sources)
        self.main.pop(0, None)

        master = song["inserts"][0]
        self.live_main = {"color": 13, "gain": fader_gain(master["volume"]) * fader_gain(song["volume"]), "pan": master["pan"], "on": master["on"], "devices": []}
        self.tracks = []
        for i in sorted(j for j, d in self.main.items() if d in (0, None) or d in self.returns):
            if i not in self.returns:
                self._place(i, None)
        for t in sorted((t for t in self.sources if t["insert"] == 0 or t["insert"] in self.returns or t["insert"] not in song["inserts"]), key=lambda t: t["order"]):
            self._bare(t)
            t["parent"] = None
            self.tracks.append(t)
        returns = []
        for i in self.returns:
            if i == DIRECT:
                returns.append({"kind": "return", "name": "Straight to main", "color": 13, "on": True, "devices": [], "gain": 1.0, "pan": 0.0, "sends": [0.0] * len(self.returns)})
                continue
            ins = song["inserts"][i]
            t = {"kind": "return", "name": self._insert_name(i), "color": als_write.color_index(ins["color"]) if ins["color"] else 13, "on": True, "devices": []}
            self._fade(t, i)
            self._effects(t, i)
            returns.append(t)
        self._effects({**self.live_main, "name": "Main"}, 0)      # shares the devices list
        self._automate()
        self.rep["devices"] = [(t["name"], *row) for t, *row in self.rep["devices"]]
        markers = [(m["time"], m["name"]) for m in self.arr["markers"] if m["name"]]
        return {"tempo": self.tempo, "signature": song["signature"], "main": self.live_main, "tracks": self.tracks, "returns": returns, "locators": markers}


def _report(title, song, results):
    L = [f"# {title}: FL Studio to Ableton Live", "", f"FL Studio {song['version']}, {song['tempo']:g} BPM. Needs Live 12.", ""]
    rep = results[0][1]
    if rep["missing"]:
        L += ["## Missing samples", ""] + [f"- {k} ({', '.join(dict.fromkeys(v))})" for k, v in sorted(rep["missing"].items())] + [""]
    for name, rep in results:
        L += [f"## {name}.als", "", f"- {rep['midi']} MIDI clips and {rep['audio']} audio clips", f"- {rep['moved']} plugins with their settings"]
        if rep["slides"]:
            L += [f"- {rep['slides']} slide notes became pitch bends inside the notes they slide" + (f" ({rep['lost_slides']} had no note to slide)" if rep["lost_slides"] else "")]
        L += [""]
        if rep["devices"]:
            L += ["| Track | Where | FL | In Live | On |", "|---|---|---|---|---|"] + [f"| {a} | {b} | {c} | {d} | {'yes' if on else 'no'} |" for a, b, c, d, on in rep["devices"]] + [""]
        if rep["automation"]:
            L += ["### Automation", ""] + [f"- {n}: {what}" for n, what in rep["automation"]] + ([f"- {rep['curved']} of these have curved lines, which are straight in Live"] if rep["curved"] else []) + [""]
        notes = list(dict.fromkeys(rep["notes"]))
        if rep["sidechain"]:
            notes += [f"{a} feeds {b} as a sidechain. Pick it as the sidechain source in the plugin on that track" for a, b in dict.fromkeys(rep["sidechain"])]
        if rep["guessed"]:
            notes += [f"Check these first, their VST3 id was worked out rather than known: {', '.join(rep['guessed'])}"]
        if rep["merged_mutes"]:
            notes += [f"{rep['merged_mutes']} muted pattern clips sat under playing ones and were left out"]
        if rep["bent"]:
            notes += [f"{rep['bent']} notes were fine-tuned in FL and are at normal pitch here"]
        if rep["idle"]:
            notes += [f"Not used in this arrangement, so left out: {', '.join(rep['idle'])}"]
        if rep["capped"]:
            notes += [f"Louder than Live's faders go, capped at the top: {', '.join(rep['capped'])}"]
        if song["swing"]:
            notes += ["The project uses FL's swing, which isn't carried over"]
        L += (["### Good to know", ""] + [f"- {n}." for n in notes] + [""]) if notes else []
    L += ["If a plugin comes up with its default sound, load its file from `Plugin states` by hand."]
    return "\n".join(L) + "\n"


def _read_me(name, results):
    """Goes at the top of a zip: a set opened from inside one can't find its samples."""
    L = ["Extract this whole zip before you open anything. If you open the set from inside the zip,", "Live can't find the samples.", "",
         f'Then go into "{name} Project" and open "{results[0][0]}.als" in Live 12.']
    if len(results) > 1:
        L += ["", "The other sets are the FL project's other arrangements:"] + [f"- {label}.als" for label, _ in results[1:]]
    return "\r\n".join(L) + "\r\n"


def convert(source, save_to, title=None, extra=(), as_zip=False, log=print, progress=lambda f: None, should_stop=lambda: False):
    """Convert one FL project. See src/daw/convert.py for the arguments and what comes back."""
    source, save_to = Path(source), Path(save_to).expanduser()
    with tempfile.TemporaryDirectory(prefix="fl-to-live-") as tmp:
        tmp = Path(tmp)
        root = source if source.is_dir() else source.parent
        if source.suffix.lower() == ".zip":
            root = tmp / "in"
            unpack(source, root, audio.AUDIO_EXTS | {".flp"})
        projects = [source] if source.suffix.lower() == ".flp" else find_projects(root)
        flp = projects[0]
        if len(projects) > 1:
            log(f"  {len(projects)} FL projects in here, using the newest: {flp.name}")
        try:
            song = flp_read.read(flp.read_bytes())
        except (ValueError, IndexError, KeyError, struct.error) as e:
            raise ValueError(f"{flp.name} couldn't be read as an FL Studio project ({e})")
        name = clean(title or source.stem)
        out = tmp / "out"
        out.mkdir()
        (out / "Ableton Project Info").mkdir()                # this folder is what makes it a Live project
        (out / "Ableton Project Info" / "Converted from FL Studio.txt").write_text(f"{flp.name}, FL Studio {song['version']}\n", encoding="utf-8")
        save_to.mkdir(parents=True, exist_ok=True)
        dest = free_path(save_to, name, " - Live.zip" if as_zip else " Project")
        home = f"/Users/Shared/{name} Project" if as_zip else str(dest.resolve())
        samples, ids = Samples(root, extra, out, home), states.known_ids()
        keys = [k for k, a in song["arrangements"].items() if a["items"]]
        if not keys:
            raise ValueError("this project's playlist is empty, so there's nothing to convert")
        keys.sort(key=lambda k: (k != song["current"], k))
        done, results, presets = [0], [], {}

        def tick():
            if should_stop():
                raise Cancelled("cancelled")
            done[0] += 1
            progress(min(0.99, done[0] / total))

        total = sum(len(song["channels"]) + sum(song["channels"].get(i.get("channel"), {}).get("kind") == CLIP for i in song["arrangements"][k]["items"]) for k in keys)
        for k in keys:
            work = Arrangement(song, k, samples, ids, tick)
            live = work.build()
            label = name if k == keys[0] else clean(f"{name} - {song['arrangements'][k]['name'] or k}")
            while (out / f"{label}.als").exists():
                label += " 2"
            (out / f"{label}.als").write_bytes(als_write.write(live))
            presets.update(work.presets)
            results.append((label, work.rep))
        for file, blob in presets.items():
            (out / "Plugin states").mkdir(exist_ok=True)
            (out / "Plugin states" / file).write_bytes(blob)
        (out / "Conversion report.md").write_text(_report(name, song, results), encoding="utf-8")
        (out / "_bridge").mkdir()
        shutil.copyfile(flp, out / "_bridge" / "source.flp")
        if as_zip:
            save_zip(out, dest, f"{name} Project", {"READ ME FIRST.txt": _read_me(name, results)})
        else:
            shutil.copytree(out, dest)
    rep = results[0][1]
    clips = rep["midi"] + rep["audio"]
    log(f"  {clips} clips, {rep['moved']} plugins, {len(samples.missing)} missing samples, {len(results)} set{'s' * (len(results) > 1)} → {dest}")
    return {"to": "live", "output": str(dest), "open": None if as_zip else str(dest / f"{name}.als"), "set": flp.name, "tempo": song["tempo"], "clips": clips, "plugins": rep["moved"],
            "main": f"{results[0][0]}.als", "missing": sorted(samples.missing), "absent": sorted(set(rep["stuck"])), "rebuild": {k: v for k, v in rep["rebuild"].items() if v},
            "automation": sum(what == "not carried over" for _, what in rep["automation"]), "capped": rep["capped"], "sets": len(results)}


def find_projects(folder):
    """The FL projects in a folder, newest first."""
    found = [p for p in Path(folder).rglob("*") if p.suffix.lower() == ".flp" and not p.name.startswith("._")] if Path(folder).exists() else []
    return sorted(found, key=lambda p: -p.stat().st_mtime)
