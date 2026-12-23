# src/daw/als.py
"""Read an Ableton .als (gzipped XML) into a plain-dict project model.

Times are in beats (quarter notes). Nothing is approximated here: clip loops, warp
markers and plugin state are kept raw, so every writer can make its own trade-offs.
"""
import gzip
import xml.etree.ElementTree as ET
from pathlib import Path

MAX_XML = 1 << 30  # refuse absurd decompressed sizes

PALETTE = """FF94A6 FFA529 CC9927 F7F47C BFFB00 1AFF2F 25FFA8 5CFFE8 8BC5FF 5480E4 92A7FF D86CE4 E553A0 FFFFFF
FF3636 F66C03 99724B FFF034 87FF67 3DC300 00BFAF 19E9FF 10A4EE 007DC0 886CE4 B677C6 FF39D4 D0D0D0
E2675A FFA374 D3AD71 EDFFAE D2E498 BAD074 9BC48D D4FDE1 CDF1F8 B9C1E3 CDBBE4 AE98E5 E5DCE1 A9A9A9
C6928B B78256 99836A BFBA69 A6BE00 7DB04D 88C2BA 9BB3C4 85A5C2 8393CC A595B5 BF9FBE BC7196 7B7B7B
AF3333 A95131 724F41 DBC300 85961F 539F31 0A9C8E 236384 1A2F96 2F52A2 624BAD A34BAD CC2E6E 3C3C3C""".split()


def val(el, path, cast=str, default=None):
    hit = el.find(path) if el is not None else None
    if hit is None or hit.get("Value") is None:
        return default
    raw = hit.get("Value")
    return raw == "true" if cast is bool else cast(raw)


def hexblob(el):
    return bytes.fromhex("".join(el.text.split())) if el is not None and el.text else b""


def fileref(sample_ref):
    fr = sample_ref.find("FileRef")
    return {
        "relative": val(fr, "RelativePath", default=""),
        "absolute": val(fr, "Path", default=""),
        "size": val(fr, "OriginalFileSize", int, 0),
        "frames": val(sample_ref, "DefaultDuration", int, 0),
        "rate": val(sample_ref, "DefaultSampleRate", int, 44100),
    }


def read_device(d, deep=True):
    out = {"tag": d.tag, "name": val(d, "UserName", default="") or d.tag, "on": val(d, "On/Manual", bool, True)}
    info = d.find("PluginDesc/Vst3PluginInfo")
    if info is not None:
        uid = [int(x.get("Value")) & 0xFFFFFFFF for x in info.find("Uid")]
        preset = info.find("Preset/Vst3Preset")
        out.update(kind="vst3", name=val(info, "Name"), class_id="".join(f"{u:08X}" for u in uid),
                   component=hexblob(preset.find("ProcessorState")), controller=hexblob(preset.find("ControllerState")),
                   sidechain=val(d, "SideChain/RoutedInput/Routable/Target", default="AudioIn/None"))
    elif d.tag == "PluginDevice" or d.tag == "AuPluginDevice":
        out["kind"] = "plugin-other"
    elif d.tag == "OriginalSimpler":
        part = next(d.iter("MultiSamplePart"), None)
        out["kind"] = "simpler"
        if part is not None:
            out.update(
                sample=fileref(part.find("SampleRef")), start=val(part, "SampleStart", int, 0),
                end=val(part, "SampleEnd", int, 0), root=val(part, "RootKey", int, 60),
                mode={0: "classic", 1: "oneshot", 2: "slice"}.get(val(d, "Globals/PlaybackMode", int, 0)),
                voices=val(d, "Globals/NumVoices", int, 5),   # position in Live's voice menu, so 0 is one voice
                transpose=val(d, "Pitch/TransposeKey/Manual", float, 0.0), volume_db=val(d, "VolumeAndPan/Volume/Manual", float, 0.0),
                fade_out_ms=val(d, "VolumeAndPan/OneShotEnvelope/FadeOutTime/Manual", float, 0.0),
                vel_to_vol=val(d, "VolumeAndPan/VolumeVelScale/Manual", float, 0.0))
    elif d.tag.startswith("MxDevice"):
        out["kind"] = "max"
    else:
        out["kind"] = "native"
    # racks: every device inside, at any depth, listed once in signal order
    out["nested"] = [read_device(x, False) for branch in d.iter("Devices") for x in branch] if deep and d.tag.endswith("GroupDevice") else []
    return out


def read_clip(c):
    out = {
        "type": "midi" if c.tag == "MidiClip" else "audio", "name": val(c, "Name", default=""),
        "start": val(c, "CurrentStart", float), "end": val(c, "CurrentEnd", float), "disabled": val(c, "Disabled", bool, False),
        "loop_on": val(c, "Loop/LoopOn", bool, False), "loop_start": val(c, "Loop/LoopStart", float, 0.0),
        "loop_end": val(c, "Loop/LoopEnd", float, 0.0), "start_relative": val(c, "Loop/StartRelative", float, 0.0),
        "groove_id": val(c, "GrooveSettings/GrooveId", int, -1),
    }
    if c.tag == "MidiClip":
        out["notes"] = sorted(
            [float(n.get("Time")), float(n.get("Duration")), int(kt.find("MidiKey").get("Value")), float(n.get("Velocity"))]
            for kt in c.iter("KeyTrack") for n in kt.iter("MidiNoteEvent") if n.get("IsEnabled", "true") == "true")
    else:
        fades = c.find("Fades")
        out.update(sample=fileref(c.find("SampleRef")), warped=val(c, "IsWarped", bool, False), warp_mode=val(c, "WarpMode", int, 0),
                   semitones=val(c, "PitchCoarse", float, 0.0) + val(c, "PitchFine", float, 0.0) / 100,
                   gain=val(c, "SampleVolume", float, 1.0),
                   fade_in=val(fades, "FadeInLength", float, 0.0), fade_out=val(fades, "FadeOutLength", float, 0.0),
                   warp=sorted([float(m.get("SecTime")), float(m.get("BeatTime"))] for m in c.iter("WarpMarker")))
    return out


def read_als(path):
    with gzip.open(path) as fh:
        raw = fh.read(MAX_XML + 1)
    if len(raw) > MAX_XML:
        raise ValueError("set is implausibly large")
    root = ET.fromstring(raw)
    live = root.find("LiveSet")
    main = live.find("MainTrack") if live.find("MainTrack") is not None else live.find("MasterTrack")

    targets, tracks = {}, []
    for t in list(live.find("Tracks")) + [main]:
        mixer = t.find("DeviceChain/Mixer")
        chain = t.find("DeviceChain/DeviceChain/Devices")
        clips = [read_clip(c) for area in t.iter("ArrangerAutomation") for c in area.iter() if c.tag in ("MidiClip", "AudioClip")]
        autos = [{"target": val(e, "EnvelopeTarget/PointeeId"), "points": [[float(p.get("Time")), p.get("Value")] for p in e.find("Automation/Events")]}
                 for e in t.iter("AutomationEnvelope")]
        color = val(t, "Color", int, 0)
        tracks.append({
            "id": int(t.get("Id", -100)), "kind": {"MidiTrack": "midi", "AudioTrack": "audio", "GroupTrack": "group", "ReturnTrack": "return"}.get(t.tag, "main"),
            "name": val(t, "Name/EffectiveName", default=t.tag), "parent": val(t, "TrackGroupId", int, -1), "color": PALETTE[color % len(PALETTE)],
            "gain": val(mixer, "Volume/Manual", float, 1.0), "pan": val(mixer, "Pan/Manual", float, 0.0), "on": val(mixer, "Speaker/Manual", bool, True),
            "sends": [val(h, "Send/Manual", float, 0.0) for h in mixer.iter("TrackSendHolder")],
            "devices": [read_device(d) for d in chain] if chain is not None else [],
            "clips": sorted(clips, key=lambda c: c["start"]), "automation": autos,
        })
        # name every automatable parameter so the report can say what an envelope drives
        def walk(el, trail):
            for ch in el:
                if ch.tag == "AutomationTarget" and ch.get("Id"):
                    targets[ch.get("Id")] = "/".join(trail[-2:])
                walk(ch, trail + [ch.tag])
        walk(t, [t.tag])
    for t in tracks:
        t["automation"] = [dict(a, target=targets.get(a["target"], a["target"])) for a in t["automation"] if len(a["points"]) > 1]

    return {"source": Path(path).stem, "creator": root.get("Creator"), "tempo": val(main, "DeviceChain/Mixer/Tempo/Manual", float, 120.0),
            "groove_amount": val(main, "DeviceChain/Mixer/GlobalGrooveAmount/Manual", float, 100.0), "tracks": tracks}


def content_spans(clip):
    """Yield (offset_in_clip, content_from, content_to) covering a clip, unrolling its loop."""
    length, pos = clip["end"] - clip["start"], 0.0
    head = clip["loop_start"] + clip["start_relative"]
    while pos < length - 1e-9:
        room = clip["loop_end"] - head if clip["loop_on"] else length - pos
        take = min(room, length - pos)
        if take <= 1e-9:
            return
        yield pos, head, head + take
        pos, head = pos + take, clip["loop_start"]


def flatten_notes(clip):
    """Notes exactly as the arrangement plays them, relative to the clip's left edge."""
    out = []
    for offset, a, b in content_spans(clip):
        for t, dur, key, vel in clip["notes"]:
            if a - 1e-9 <= t < b - 1e-9:
                out.append((round(offset + t - a, 6), round(min(dur, b - t), 6), key, vel))
    return sorted(out)
