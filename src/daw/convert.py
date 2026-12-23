# src/daw/convert.py
"""Ableton Live project → FL Studio project, and the entry point for both directions.

convert() looks at what it's given. An FL Studio zip or .flp goes to fl_to_live.py. A Live
project folder, a zip of one, or a bare .als is converted here, to either a folder (opens
straight in FL) or a zip (to send to someone). Loops and trims are flattened
into patterns so FL plays what Live plays, each audio clip is rendered with its warp and
pitch, and VST3 plugins keep their settings. What can't cross over is listed in the result
and in "Conversion report.md".

    python -m src.daw.convert "My Project" --save-to ~/Beats [--zip] [--samples FOLDER ...]
"""
import argparse
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from . import als, audio, flp, vstpreset, wrapper
from .common import Cancelled, clean, db, free_path, save_zip, unpack

MAX_INSERTS = 125             # FL's mixer, not counting the master
MAX_SLOTS = 10
# Live's internal device names → what the user sees in Live
LIVE_NAMES = {"Eq8": "EQ Eight", "AutoFilter2": "Auto Filter", "GlueCompressor": "Glue Compressor", "StereoGain": "Utility",
              "SpectrumAnalyzer": "Spectrum", "MidiArpeggiator": "Arpeggiator", "MxDeviceAudioEffect": "Max for Live effect",
              "MxDeviceInstrument": "Max for Live instrument", "MxDeviceMidiEffect": "Max for Live MIDI effect", "Compressor2": "Compressor",
              "FilterEQ3": "EQ Three", "InstrumentVector": "Wavetable", "UltraAnalog": "Analog", "MultiSampler": "Sampler"}


# ── Live model → FL song ─────────────────────────────────────

def _build(model, find, folder, templates, progress, should_stop):
    tracks, tempo = model["tracks"], model["tempo"]
    main = next(t for t in tracks if t["kind"] == "main")
    strips = [t for t in tracks if t["kind"] != "main"]
    if len(strips) > MAX_INSERTS:
        raise ValueError(f"this set has {len(strips)} tracks, and FL's mixer holds {MAX_INSERTS}")
    insert = {t["id"]: i for i, t in enumerate(strips, 1)}
    returns = [t for t in strips if t["kind"] == "return"]
    rep = {"missing": {}, "capped": [], "chain": [], "guessed": [], "absent": [], "rebuild": {}, "automation": [], "muted": 0, "rendered": 0, "plugins": 0}

    inserts = {0: {"name": "Master", "color": main["color"], "on": True, "gain": main["gain"], "pan": main["pan"], "routes": {}, "slots": []}}
    patterns, pattern_ids, channels, clip_ids, items = [], {}, [], {}, []
    found = wrapper.installed()
    where_is = lambda d: wrapper.locate(d["class_id"], d["name"], templates, found or {})
    plugin = lambda d, synth: wrapper.build(d["class_id"], d["name"], d["component"], d["controller"], synth, templates, where_is(d))
    n_clips = sum(len(t["clips"]) for t in strips) or 1
    done = 0

    def missing(ref, track):
        rep["missing"].setdefault(Path(ref["relative"]).name or ref["absolute"], []).append(track["name"])
        return Path(ref["relative"]).name

    for row, t in enumerate(strips):
        simpler = next((d for d in t["devices"] if d["kind"] == "simpler" and "sample" in d), None)
        synth = None if simpler or t["kind"] != "midi" else next((d for d in t["devices"] if d["kind"] == "vst3"), None)
        t["synth"] = synth
        level = t["gain"] * (10 ** (simpler["volume_db"] / 20) if simpler else 1)
        # A sampler channel at full volume is still 3 dB down in FL, so its mixer fader makes that up
        gain = level * (10 ** (flp.SAMPLER_LOSS_DB / 20) if simpler else 1)
        if gain > flp.fader_gain(16000) * 1.001:
            rep["capped"].append(f"{t['name']} ({db(level):+.1f} dB)")
        routes = {insert.get(t["parent"], 0): 1.0}
        for r, level in zip(returns, t["sends"]):
            if level > 0.001:                      # Live's send floor is -70 dB
                routes[insert[r["id"]]] = level
        inserts[insert[t["id"]]] = {"name": t["name"], "color": t["color"], "on": t["on"], "gain": gain, "pan": t["pan"], "routes": routes, "slots": []}
        rep["muted"] += sum(c["disabled"] for c in t["clips"])

        if t["kind"] == "midi":
            sample = None
            if simpler:
                src = find(simpler["sample"])
                sample = audio.simpler_sample(src, simpler, folder) if src else missing(simpler["sample"], t)
            chan = len(channels)
            channels.append({"name": t["name"], "color": t["color"], "insert": insert[t["id"]], "sample": sample, "kind": "synth" if synth else "sampler",
                             "gate": bool(simpler) and simpler["mode"] == "classic",
                             "mono": bool(simpler) and (simpler["mode"] == "oneshot" or simpler["voices"] == 0),
                             "plugin": plugin(synth, True) if synth else None})
            made = 0
            for c in t["clips"]:
                notes = als.flatten_notes(c)
                if simpler:                        # Simpler softens velocity; FL's sampler doesn't
                    k = simpler["vel_to_vol"]
                    notes = [(a, d, key + round(simpler["transpose"]), 100 + (v - 100) * k) for a, d, key, v in notes]
                key = (chan, tuple(notes))
                if key not in pattern_ids:
                    made += 1
                    pattern_ids[key] = len(patterns)
                    patterns.append({"name": f"{t['name']} {made}", "color": t["color"], "channel": chan, "notes": notes})
                items.append({"start": c["start"], "end": c["end"], "row": row, "muted": c["disabled"], "pattern": pattern_ids[key]})
        elif t["kind"] == "audio":
            made = 0
            for c in t["clips"]:
                if should_stop():
                    raise Cancelled("cancelled")
                ident = json.dumps([t["id"], {k: v for k, v in c.items() if k not in ("start", "end", "disabled", "name")}, round(c["end"] - c["start"], 6)], sort_keys=True)
                if ident not in clip_ids:
                    made += 1
                    src, name = find(c["sample"]), f"{clean(t['name'])} clip {made}"
                    if src:
                        audio.render_clip(src, c, tempo, folder / f"{name}.wav")
                        rep["rendered"] += 1
                    clip_ids[ident] = len(channels)
                    channels.append({"name": name if src else f"[missing] {name}", "color": t["color"], "insert": insert[t["id"]], "kind": "clip",
                                     "sample": f"{name}.wav" if src else missing(c["sample"], t)})
                items.append({"start": c["start"], "end": c["end"], "row": row, "muted": c["disabled"], "channel": clip_ids[ident]})
        done += len(t["clips"])
        progress(done / n_clips)

    files = {}
    for t in strips + [main]:
        n = insert.get(t["id"], 0)
        slots = inserts[n]["slots"]
        for d in [x for top in t["devices"] for x in [top] + top["nested"]]:
            where = "master" if t is main else f"insert {n}"
            if d["kind"] == "vst3":
                state = (d["class_id"], d["component"], d["controller"])
                if state not in files:
                    files[state] = f"{clean(d['name'])} {sum(k[0] == d['class_id'] for k in files) + 1:02d}.vstpreset"
                    (folder / "Plugin states").mkdir(exist_ok=True)
                    (folder / "Plugin states" / files[state]).write_bytes(vstpreset.build(*state))
                note = f"placed, copy in `{files[state]}`"
                if d["class_id"] not in templates and d["name"] not in rep["guessed"]:
                    rep["guessed"].append(d["name"])
                if found is not None and not where_is(d) and d["name"] not in rep["absent"]:
                    rep["absent"].append(d["name"])
                if d is t.get("synth"):
                    where = "channel"
                elif len(slots) == MAX_SLOTS:
                    note = f"no free slot, load `{files[state]}` by hand"
                else:
                    slots.append({"on": d["on"], "plugin": plugin(d, False)})
                    where += f", slot {len(slots)}"
                rep["plugins"] += not note.startswith("no free")
                if d["sidechain"] != "AudioIn/None":
                    src = next((x["name"] for x in tracks if d["sidechain"].startswith(f"AudioIn/Track.{x['id']}/")), "another track")
                    note += f", sidechain from {src} not connected"
                rep["chain"].append((t["name"], where, d["name"], note, d["on"]))
            elif d["kind"] != "simpler" and not d["tag"].endswith("GroupDevice"):
                name = LIVE_NAMES.get(d["tag"], re.sub(r"(?<=[a-z])(?=[A-Z])", " ", d["tag"]))
                rep["rebuild"][name] = rep["rebuild"].get(name, 0) + d["on"]
                rep["chain"].append((t["name"], where, name, "rebuild by hand", d["on"]))
        rep["automation"] += [(t["name"], a["target"], a["points"]) for a in t["automation"]]
    rep["rebuild"] = {k: v for k, v in rep["rebuild"].items() if v}

    song = {"title": model["title"], "comment": "Converted from an Ableton Live set by Beat Uploader. See Conversion report.md.", "tempo": tempo,
            "patterns": patterns, "channels": channels, "items": items, "inserts": inserts, "rows": [{"name": t["name"], "color": t["color"]} for t in strips]}
    return song, rep


def _report(model, song, rep):
    bar = lambda beat: f"{int(beat // 4) + 1}.{int(beat % 4) + 1}"
    L = [f"# {model['title']}: Ableton to FL Studio", "", f"{model['creator']}, {model['tempo']:g} BPM.", "", "## Carried over", "",
         f"- {len(song['patterns'])} patterns and {len(song['items'])} playlist clips ({rep['muted']} were deactivated in Live and are muted here)",
         f"- {len(song['channels'])} channels and {len(song['inserts']) - 1} mixer inserts, with groups, sends, levels, pans, mutes and colors",
         f"- {rep['rendered']} audio clips, rendered with their warp, pitch, gain and fades", f"- {rep['plugins']} VST3 plugins with their settings", ""]
    if model["groove_amount"] == 0 and any(c["groove_id"] != -1 for t in model["tracks"] for c in t["clips"]):
        L += ["Clips have a groove assigned, but the set's groove amount is 0%, so notes are straight, as in Live.", ""]
    L += ["## Missing samples", ""] + ([f"- {k} ({', '.join(dict.fromkeys(v))})" for k, v in sorted(rep["missing"].items())] or ["None."]) + [""]
    L += ["## Devices, in signal order", "", "If a plugin comes up empty, load its file from `Plugin states` through FL's wrapper menu.", ""]
    if rep["absent"]:
        L += [f"Not installed on this Mac: {', '.join(rep['absent'])}. FL keeps their place, and reopening this project after installing them brings the settings back.", ""]
    if rep["guessed"]:
        L += [f"No FL project showed how FL stores these, so check them first: {', '.join(rep['guessed'])}.", ""]
    L += ["| Track | Where | Device | Result | On |", "|---|---|---|---|---|"] + [f"| {a} | {b} | {c} | {d} | {'yes' if on else 'no'} |" for a, b, c, d, on in rep["chain"]] + [""]
    L += ["## Automation (not carried over)", ""] + ([f"- {n}: {tgt} ({', '.join(f'{bar(max(0, x))}={v}' for x, v in pts)})" for n, tgt, pts in rep["automation"]] or ["None."]) + [""]
    if rep["capped"]:
        L += ["## Louder than FL's faders allow", "", "Capped at about +5.6 dB:", ""] + [f"- {c}" for c in rep["capped"]] + [""]
    return "\n".join(L)


# ── Entry point ──────────────────────────────────────────────

def find_sets(folder):
    """The Live sets in a project folder, newest first, without Live's own backups."""
    found = [p for p in Path(folder).rglob("*.als") if "Backup" not in p.relative_to(folder).parts and not p.name.startswith("._")]
    return sorted(found, key=lambda p: -p.stat().st_mtime)


def is_fl(source):
    """Is this an FL Studio project rather than a Live one?"""
    if source.is_dir():
        names = [p.name for p in source.rglob("*")]
    elif source.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(source) as z:
                names = [n for n in z.namelist() if "__MACOSX" not in n]
        except (zipfile.BadZipFile, OSError):
            raise ValueError("this zip is damaged or isn't a zip")
    else:
        names = [source.name]
    names = [n.lower() for n in names]
    return any(n.endswith(".flp") for n in names) and not any(n.endswith(".als") for n in names)


def convert(source, save_to, title=None, pick=None, extra=(), as_zip=False, log=print, progress=lambda f: None, should_stop=lambda: False):
    """Convert one project, to the other program.

    source: Live project folder, zip or .als, or an FL Studio zip or .flp · pick: which .als when there are several (path inside the project)
    extra: more folders to search for missing samples
    Returns {to: "fl" or "live", output, open (the project file, or None for a zip), set, tempo, clips, plugins, missing, absent, rebuild, automation, capped}.
    """
    source, save_to = Path(source), Path(save_to).expanduser()
    if is_fl(source):
        from . import fl_to_live
        return fl_to_live.convert(source, save_to, title, extra, as_zip, log, progress, should_stop)
    with tempfile.TemporaryDirectory(prefix="live-to-fl-") as tmp:
        tmp = Path(tmp)
        if source.is_dir() or source.suffix.lower() == ".zip":
            root = source
            if source.is_file():
                root = tmp / "in"
                try:
                    unpack(source, root, audio.AUDIO_EXTS | {".als"})
                except zipfile.BadZipFile:
                    raise ValueError("this zip is damaged or isn't a zip")
            sets = find_sets(root) if root.exists() else []
            if not sets:
                raise ValueError("there's no Live set (.als) or FL Studio project (.flp) in here")
            if pick:
                sets = [p for p in sets if p.relative_to(root).as_posix() == pick] or sets
            if len(sets) > 1 and not pick:
                log(f"  {len(sets)} sets in this project, using the newest: {sets[0].name}")
            source = sets[0]
        try:
            model = als.read_als(source)
        except (OSError, EOFError, als.ET.ParseError, AttributeError) as e:
            raise ValueError(f"{source.name} couldn't be read as a Live set ({e})")
        model["title"] = title or source.stem
        name = clean(model["title"])

        out = tmp / "out"
        (out / "_bridge").mkdir(parents=True)
        song, rep = _build(model, audio.Finder(source.parent, extra), out, wrapper.load_templates(), progress, should_stop)
        save_to.mkdir(parents=True, exist_ok=True)
        dest = free_path(save_to, name, " - FL.zip" if as_zip else "")
        # FL looks a missing file up by name inside the zip, so there the folder only has to be a full path
        song["sample_root"] = f"/Users/Shared/live-to-fl/{name}" if as_zip else str(dest.resolve())
        (out / f"{name}.flp").write_bytes(flp.write(song))
        (out / "Conversion report.md").write_text(_report(model, song, rep), encoding="utf-8")
        shutil.copyfile(source, out / "_bridge" / "source.als")
        if as_zip:
            save_zip(out, dest)
        else:
            shutil.copytree(out, dest)
    log(f"  {len(song['patterns'])} patterns, {len(song['items'])} clips, {rep['plugins']} plugins, {len(rep['missing'])} missing samples → {dest}")
    return {"to": "fl", "output": str(dest), "open": None if as_zip else str(dest / f"{name}.flp"), "set": source.name, "tempo": model["tempo"],
            "clips": len(song["items"]), "plugins": rep["plugins"], "missing": sorted(rep["missing"]), "absent": rep["absent"],
            "rebuild": rep["rebuild"], "automation": len(rep["automation"]), "capped": rep["capped"]}


def main():
    ap = argparse.ArgumentParser(description="Convert between Ableton Live and FL Studio projects")
    ap.add_argument("source", help="Live project folder, zip or .als, or FL Studio zip or .flp")
    ap.add_argument("--save-to", default=".", help="folder to save in (default: here)")
    ap.add_argument("--zip", action="store_true", help="make a zip to send instead of a folder")
    ap.add_argument("--samples", nargs="*", default=[], metavar="FOLDER", help="more folders to search for missing samples")
    a = ap.parse_args()
    for name in convert(a.source, a.save_to, extra=a.samples, as_zip=a.zip)["missing"]:
        print(f"  missing: {name}")


if __name__ == "__main__":
    main()
