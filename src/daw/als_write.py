# src/daw/als_write.py
"""Write an Ableton Live 12 set (.als: gzipped XML).

Every track, clip and device is a copy of an empty one saved by Live 12.3 (live12.xml.gz, with all
names, paths and content removed), so the many settings that don't matter here keep Live's own values.
Times are in beats, levels are linear gain.
"""
import copy
import gzip
import xml.etree.ElementTree as ET
from pathlib import Path

from .als import PALETTE

BLOCKS = Path(__file__).with_name("live12.xml.gz")
FLOOR, CEILING = 0.0003162277571, 1.99526238         # Live's faders: -70 to +6 dB
CLIP_CEILING = 15.8489332                            # clip gain: +24 dB
START = -63072000                                    # where Live anchors the first point of every envelope
BEND = 8192 / 48                                     # one semitone of per-note pitch
VOICES = (1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 24, 32)
WARP = {"beats": 0, "tones": 1, "texture": 2, "repitch": 3, "complex": 4, "complex pro": 6}
PARAMS = 128                                         # parameter slots of a plugin device
_RGB = [tuple(bytes.fromhex(c)) for c in PALETTE]


def color_index(rgb):
    """Live's nearest color. *rgb* is 0xBBGGRR, the way FL stores it."""
    c = (rgb & 255, rgb >> 8 & 255, rgb >> 16 & 255)
    return min(range(len(_RGB)), key=lambda i: sum(w * (a - b) ** 2 for w, a, b in zip((3, 6, 1), c, _RGB[i])))


def _fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return v if isinstance(v, str) else f"{v:.17g}" if isinstance(v, float) else str(v)


def _put(el, **values):
    """Set child values: _put(el, Loop__LoopEnd=4) sets <Loop><LoopEnd Value="4"/></Loop>."""
    for path, v in values.items():
        el.find(path.replace("__", "/")).set("Value", _fmt(v))


def _sub(parent, tag, value=None, **attrs):
    el = ET.SubElement(parent, tag, {k: _fmt(v) for k, v in attrs.items()})
    if value is not None:
        el.set("Value", _fmt(value))
    return el


def _is_pointee(tag):
    return tag in ("AutomationTarget", "Pointee") or tag.endswith("ModulationTarget") or tag == "ModulationTarget" or tag.startswith("ControllerTargets.")


class Writer:
    def __init__(self, live):
        blocks = ET.fromstring(gzip.decompress(BLOCKS.read_bytes()))
        self.block = {b.tag: b for b in blocks}
        self.live, self.envelopes = live, []

    def new(self, tag, **attrs):
        el = copy.deepcopy(self.block[tag])
        for k, v in attrs.items():
            el.set(k, _fmt(v))
        return el

    # ── clips ────────────────────────────────────────────────

    def _clip(self, tag, n, c):
        length = c["end"] - c["start"]
        el = self.new(tag, Id=n, Time=c["start"])
        a, b = c.get("loop", (0.0, length))
        _put(el, CurrentStart=c["start"], CurrentEnd=c["end"], Loop__LoopStart=a, Loop__LoopEnd=b, Loop__StartRelative=0, Loop__LoopOn=tag == "MidiClip", Loop__OutMarker=b,
             Loop__HiddenLoopStart=a, Loop__HiddenLoopEnd=b, Name=c.get("name", ""), Color=c["color"], Disabled=c.get("muted", False), TakeId=1,
             ScrollerTimePreserver__LeftTime=a, ScrollerTimePreserver__RightTime=b, TimeSelection__AnchorTime=a, TimeSelection__OtherTime=a)
        self._signature(el.find("TimeSignature/TimeSignatures/RemoteableTimeSignature"))
        return el

    def _signature(self, el):
        _put(el, Numerator=self.live["signature"][0], Denominator=self.live["signature"][1])

    def midi_clip(self, n, c):
        """notes: [{start, length, key, velocity, bend: [(beats into the note, semitones)]}], relative to the clip."""
        el = self._clip("MidiClip", n, c)
        keys, lists, ident = {}, el.find("Notes/PerNoteEventStore/EventLists"), 0
        for note in sorted(c["notes"], key=lambda x: (x["key"], x["start"])):
            ident += 1
            keys.setdefault(note["key"], []).append((note, ident))
            if note.get("bend"):
                events = _sub(_sub(lists, "PerNoteEventList", Id=len(lists), NoteId=ident, CC=-2), "Events")
                for t, semitones in note["bend"]:
                    _sub(events, "PerNoteEvent", TimeOffset=float(t), Value=semitones * BEND, CurveControl1X=0.5, CurveControl1Y=0.5, CurveControl2X=0.5, CurveControl2Y=0.5)
        tracks = el.find("Notes/KeyTracks")
        for key, notes in sorted(keys.items()):
            kt = _sub(tracks, "KeyTrack", Id=len(tracks))
            out = _sub(kt, "Notes")
            for note, i in notes:
                _sub(out, "MidiNoteEvent", Time=float(note["start"]), Duration=float(note["length"]), Velocity=max(1, min(127, note["velocity"])), OffVelocity=64, NoteId=i)
            _sub(kt, "MidiKey", key)
        _put(el, Notes__NoteIdGenerator__NextId=ident + 1)
        return el

    def _sample(self, ref, s):
        _put(ref, FileRef__RelativePath=s["relative"], FileRef__Path=s["path"], FileRef__RelativePathType=3, DefaultDuration=s["frames"], DefaultSampleRate=s["rate"], LastModDate=s.get("modified", 0))

    def audio_clip(self, n, c):
        """sample, loop (from, to: beats when warped, else seconds), warp [(seconds, beats)] or None, mode, semitones, cents, gain, fade_in, fade_out"""
        el = self._clip("AudioClip", n, c)
        self._sample(el.find("SampleRef"), c["sample"])
        _put(el, IsWarped=bool(c["warp"]), WarpMode=WARP[c["mode"]], PitchCoarse=c["semitones"], PitchFine=c["cents"], SampleVolume=max(FLOOR, min(CLIP_CEILING, c["gain"])),
             Fades__FadeInLength=c["fade_in"], Fades__FadeOutLength=c["fade_out"], Fades__IsDefaultFadeIn=not c["fade_in"], Fades__IsDefaultFadeOut=not c["fade_out"])
        for i, (sec, beat) in enumerate(c["warp"] or [(0.0, 0.0), (60 / self.live["tempo"], 1.0)]):
            _sub(el.find("WarpMarkers"), "WarpMarker", Id=i, SecTime=float(sec), BeatTime=float(beat))
        return el

    # ── devices ──────────────────────────────────────────────

    def device(self, n, d):
        el = getattr(self, "_" + d["kind"])(d)
        el.set("Id", str(n))
        _put(el, On__Manual=d.get("on", True), UserName=d.get("label", ""))
        for path, points in d.get("auto", {}).items():
            self.envelopes.append((el.find(f"{path}/AutomationTarget"), points))
        return el

    def _vst3(self, d):
        el = self.new("PluginDevice")
        info = el.find("PluginDesc/Vst3PluginInfo")
        preset = info.find("Preset/Vst3Preset")
        cid = d["class_id"]
        for uid in (info.find("Uid"), preset.find("Uid")):
            for i, field in enumerate(uid):
                v = int(cid[8 * i:8 * i + 8], 16)
                field.set("Value", str(v - (1 << 32) if v >> 31 else v))
        kind = 1 if d["synth"] else 2
        _put(info, Name=d["name"], DeviceType=kind, NumAudioInputs=int(not d["synth"]), NumAudioOutputs=1)
        _put(preset, DeviceType=kind)
        _put(el, MpeEnabled=False)
        for tag, state in (("ProcessorState", d["component"]), ("ControllerState", d["controller"])):
            text = state.hex().upper()
            preset.find(tag).text = "\n".join([""] + [text[i:i + 80] for i in range(0, len(text), 80)] + [""]) if text else None
        ident = f"{cid[:8]}-{cid[8:12]}-{cid[12:16]}-{cid[16:20]}-{cid[20:]}".lower()
        src = _sub(el.find("SourceContext/Value"), "BranchSourceContext", Id=0)
        _sub(src, "OriginalFileRef"), _sub(src, "BrowserContentPath", ""), _sub(src, "LocalFiltersJson", ""), _sub(src, "PresetRef")
        _sub(src, "BranchDeviceId", f"device:vst3:{'instr' if d['synth'] else 'audiofx'}:{ident}")
        params = el.find("ParameterList")
        for i in range(1, PARAMS):
            p = copy.deepcopy(params[0])
            p.set("Id", str(i))
            params.append(p)
        return el

    def _simpler(self, d):
        """sample, name, root, mode oneshot|classic, voices, volume_db, pan, velocity (0-1), attack/decay/release ms, sustain, reverse, semitones, cents"""
        el = self.new("OriginalSimpler")
        part, s = next(el.iter("MultiSamplePart")), d["sample"]
        last = max(0, s["frames"] - 1)
        self._sample(part.find("SampleRef"), s)
        _put(part, Name=d["name"], RootKey=d["root"], SampleStart=0, SampleEnd=last, SustainLoop__End=last, ReleaseLoop__End=last)
        amp = "VolumeAndPan__Envelope__"
        _put(el, Globals__PlaybackMode=int(d["mode"] == "oneshot"), Globals__NumVoices=VOICES.index(d["voices"]), Player__Reverse__Manual=d["reverse"], Pitch__TransposeKey__Manual=d["semitones"],
             Pitch__TransposeFine__Manual=d["cents"], VolumeAndPan__Volume__Manual=max(-36.0, min(36.0, d["volume_db"])), VolumeAndPan__Panorama__Manual=d["pan"],
             VolumeAndPan__VolumeVelScale__Manual=d["velocity"], Filter__IsOn__Manual=False,
             **{amp + "AttackTime__Manual": max(0.1, min(20000.0, d["attack"])), amp + "DecayTime__Manual": max(1.0, min(60000.0, d["decay"])),
                amp + "SustainLevel__Manual": max(FLOOR, min(1.0, d["sustain"])), amp + "ReleaseTime__Manual": max(1.0, min(60000.0, d["release"]))})
        return el

    def _eq8(self, d):
        """bands [{mode, freq, gain, q}] · gain (dB) · scale (0-1)"""
        el = self.new("Eq8")
        _put(el, GlobalGain__Manual=max(-12.0, min(12.0, d["gain"])), Scale__Manual=d["scale"], AdaptiveQ__Manual=False)
        for i in range(8):
            b = d["bands"][i] if i < len(d["bands"]) else None
            a = el.find(f"Bands.{i}/ParameterA")
            _put(a, IsOn__Manual=bool(b))
            if b:
                _put(a, Mode__Manual=b["mode"], Freq__Manual=max(10.0, min(22000.0, b["freq"])), Gain__Manual=max(-15.0, min(15.0, b["gain"])), Q__Manual=max(0.1, min(18.0, b["q"])))
        return el

    def _utility(self, d):
        el = self.new("StereoGain")
        _put(el, Gain__Manual=max(FLOOR, min(56.2341309, d.get("gain", 1.0))), Balance__Manual=d.get("pan", 0.0), StereoWidth__Manual=max(0.0, min(4.0, d.get("width", 1.0))))
        return el

    def _rack(self, d):
        """A plugin with a mix knob: one empty chain, one with the plugin. inner · mix (0-1) · mixing: automation of it"""
        el = self.new("AudioEffectGroupDevice")
        for i, (name, share) in enumerate((("Dry", lambda m: 1 - m), ("Wet", lambda m: m))):
            level = lambda m: max(FLOOR, min(1.0, share(m)))
            b = self.new("AudioEffectBranch", Id=i)
            _put(b, Name__EffectiveName=name, Name__UserName=name, IsSelected=i == 1, MixerDevice__Volume__Manual=level(d["mix"]))
            if i:
                b.find("DeviceChain/AudioToAudioDeviceChain/Devices").append(self.device(0, d["inner"]))
            if d.get("mixing"):
                self.envelopes.append((b.find("MixerDevice/Volume/AutomationTarget"), [(t, level(m)) for t, m in d["mixing"]]))
            el.find("Branches").append(b)
        return el

    # ── tracks ───────────────────────────────────────────────

    def _strip(self, el, t):
        mixer = el.find("DeviceChain/Mixer")
        _put(el, Name__EffectiveName=t["name"], Name__UserName=t["name"], Color=t["color"])
        _put(mixer, Volume__Manual=max(FLOOR, min(CEILING, t["gain"])), Pan__Manual=max(-1.0, min(1.0, t["pan"])), Speaker__Manual=t["on"])
        for i, level in enumerate(t["sends"]):
            holder = self.new("TrackSendHolder", Id=i)
            _put(holder, Send__Manual=max(FLOOR, min(1.0, level)), EnabledByUser=t["kind"] != "return" or level > FLOOR)
            mixer.find("Sends").append(holder)
        devices = el.find("DeviceChain/DeviceChain/Devices")
        for n, d in enumerate(t["devices"]):
            devices.append(self.device(n, d))
        for path, points in t.get("auto", {}).items():
            where = mixer.find(f"Sends/TrackSendHolder[{int(path[5:]) + 1}]/Send") if path.startswith("Send:") else mixer.find(path)
            self.envelopes.append((where.find("AutomationTarget"), points))
        self._write_envelopes(el)

    def _write_envelopes(self, el):
        """Envelopes belong to the track that holds their target. Targets get their numbers at the very end."""
        box = el.find("AutomationEnvelopes/Envelopes")
        for target, points in self.envelopes:
            env = _sub(box, "AutomationEnvelope", Id=len(box))
            self.links.append((_sub(_sub(env, "EnvelopeTarget"), "PointeeId", 0), target))
            auto = _sub(env, "Automation")
            events = _sub(auto, "Events")
            tag = {bool: "BoolEvent", int: "EnumEvent"}.get(type(points[0][1]), "FloatEvent")
            for i, (time, v) in enumerate([(START, points[0][1])] + (points if len(points) > 1 else [])):
                _sub(events, tag, Id=i, Time=time if i == 0 else float(time), Value=v)
            view = _sub(auto, "AutomationTransformViewState")
            _sub(view, "IsTransformPending", False), _sub(view, "TimeAndValueTransforms")
        self.envelopes = []

    def track(self, ident, t, ids):
        el = self.new({"midi": "MidiTrack", "audio": "AudioTrack", "group": "GroupTrack", "return": "ReturnTrack"}[t["kind"]], Id=ident)
        out = el.find("DeviceChain/AudioOutputRouting")
        if t.get("parent") is not None:
            _put(el, TrackGroupId=ids[t["parent"]])
        where = t.get("output") or ("group" if t.get("parent") is not None else "main")
        _put(out, Target={"group": "AudioOut/GroupTrack", "main": "AudioOut/Main", "none": "AudioOut/None"}[where], UpperDisplayString={"group": "Group", "main": "Main", "none": "Sends Only"}[where])
        self._strip(el, t)
        for i, c in enumerate(sorted(t.get("clips", []), key=lambda c: c["start"])):
            path = "DeviceChain/MainSequencer/" + ("ClipTimeable" if t["kind"] == "midi" else "Sample") + "/ArrangerAutomation/Events"
            el.find(path).append((self.midi_clip if t["kind"] == "midi" else self.audio_clip)(i, c))
        return el

    def build(self):
        live, self.links = self.live, []
        root = self.new("Ableton")
        doc = root.find("LiveSet")
        num, den = live["signature"]
        code = num - 1 + 99 * {1: 0, 2: 1, 4: 2, 8: 3, 16: 4}.get(den, 2)
        main = doc.find("MainTrack")
        mixer = main.find("DeviceChain/Mixer")
        _put(mixer, Tempo__Manual=live["tempo"], TimeSignature__Manual=code)
        auto = live["main"].get("auto", {})
        self.envelopes = [(mixer.find("TimeSignature/AutomationTarget"), [])] + [(mixer.find("Tempo/AutomationTarget"), auto.pop("Tempo", []))]
        first = [code, float(live["tempo"])]
        self.envelopes = [(t, pts or [(0.0, v)]) for (t, pts), v in zip(self.envelopes, first)]
        self._strip(main, {**live["main"], "kind": "main", "name": "Main", "sends": [], "auto": auto})
        _put(main, Name__UserName="")
        everything = live["tracks"] + live["returns"]
        ids = {i: 10 + i for i in range(len(everything))}
        for i, t in enumerate(everything):
            doc.find("Tracks").append(self.track(ids[i], t, ids))
        for i in range(len(live["returns"])):
            _sub(doc.find("SendsPre"), "SendPreBool", Id=i, Value=False)
        for i, (time, name) in enumerate(live["locators"]):
            loc = _sub(doc.find("Locators/Locators"), "Locator", Id=i)
            _sub(loc, "LomId", 0), _sub(loc, "Time", float(time)), _sub(loc, "Name", name), _sub(loc, "Annotation", ""), _sub(loc, "IsSongStart", False)
        for scene in doc.find("Scenes"):
            _put(scene, TimeSignatureId=code)
        # number everything an envelope can point at; each needs an id of its own
        n = 0
        for el in root.iter():
            if _is_pointee(el.tag):
                n += 1
                el.set("Id", str(n))
        for ref, target in self.links:
            ref.set("Value", target.get("Id"))
        _put(doc, NextPointeeId=n + 1)
        return root


def write(live):
    root = Writer(live).build()
    ET.indent(root, "\t")
    return gzip.compress(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8"), 6)
