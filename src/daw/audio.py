# src/daw/audio.py
"""Sample lookup and rendering for src/daw/convert.py."""
import functools
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np

from src.render import _ffmpeg_exe
from src.system import QUIET

from . import als

AUDIO_EXTS = {".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg", ".m4a"}
REPITCH = 3                   # Live's warp modes: 0 Beats, 1 Tones, 2 Texture, 3 Re-Pitch, 4 Complex, 6 Complex Pro
COMPLEX_PRO = 6               # the only mode that keeps formants in place


# ── ffmpeg ───────────────────────────────────────────────────

def _run(*args, data=None):
    p = subprocess.run([_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
                       input=data, stdin=subprocess.DEVNULL if data is None else None, capture_output=True, **QUIET)
    if p.returncode:
        raise RuntimeError("ffmpeg: " + p.stderr.decode(errors="replace").strip()[-300:])
    return p.stdout


@functools.lru_cache(256)
def _probe(path):
    """(sample rate, channels), read from ffmpeg's own banner: the bundled build has no ffprobe."""
    out = subprocess.run([_ffmpeg_exe(), "-hide_banner", "-i", f"file:{path}"], stdin=subprocess.DEVNULL,
                         capture_output=True, text=True, encoding="utf-8", errors="replace", **QUIET).stderr
    m = re.search(r"Audio: .*?(\d+) Hz, ([^,\n]+)", out)
    if not m:
        raise RuntimeError(f"{Path(path).name} has no readable audio")
    layout = m[2].strip().split("(")[0]
    named = {"mono": 1, "stereo": 2, "quad": 4, "5.1": 6, "7.1": 8}
    return int(m[1]), named.get(layout) or int((re.match(r"(\d+) channels", layout) or [0, 2])[1])


def _read(src, start, end, extra=""):
    """Seconds *start* to *end* of a file as float32 [frames, channels]."""
    rate, ch = _probe(str(src))
    chain = f"atrim=start={max(0.0, start):.9f}:end={max(0.0, end):.9f},asetpts=PTS-STARTPTS{extra}"
    raw = _run("-i", f"file:{src}", "-map", "0:a:0", "-af", chain, "-ar", rate, "-ac", ch, "-f", "f32le", "-")
    return np.frombuffer(raw, np.float32).reshape(-1, ch)


def _write(dst, audio, rate):
    _run("-f", "f32le", "-ar", rate, "-ac", audio.shape[1], "-i", "-", "-c:a", "pcm_f32le", f"file:{dst}", data=audio.astype(np.float32).tobytes())


# ── Finding samples ──────────────────────────────────────────

class Finder:
    """Find a set's samples: at the paths stored in the set, then by name + exact size in the
    project and in any extra folders. Folders are only read when something is missing."""

    def __init__(self, project, extra=()):
        self.project = Path(project)
        self.todo = [self.project] + [Path(p).expanduser() for p in extra]
        self.index = {}

    def __call__(self, ref):
        for path in (ref["relative"] and self.project / ref["relative"], ref["absolute"] and Path(ref["absolute"])):
            if path and path.suffix.lower() in AUDIO_EXTS and path.is_file():
                return path
        key = (Path(ref["relative"]).name, ref["size"])
        while key not in self.index and self.todo:
            for root, dirs, files in os.walk(self.todo.pop(0)):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for f in files:
                    if os.path.splitext(f)[1].lower() in AUDIO_EXTS:
                        p = os.path.join(root, f)
                        try:
                            self.index.setdefault((f, os.path.getsize(p)), Path(p))
                        except OSError:
                            pass
        return self.index.get(key)


# ── Rendering ────────────────────────────────────────────────

def _beat_to_sec(warp, beat):
    """Piecewise-linear warp map; the outer segments extend past their markers."""
    i = 0
    while i < len(warp) - 2 and beat >= warp[i + 1][1]:
        i += 1
    (s0, b0), (s1, b1) = warp[i], warp[i + 1]
    return s0 + (beat - b0) * (s1 - s0) / (b1 - b0)


def segments(clip, tempo):
    """[(source from, source to, seconds in the song)], merged where the speed is constant."""
    if not clip["warped"] or len(clip["warp"]) < 2:
        # Unwarped clips count their position in seconds, and transposing them changes their speed
        dur, start = (clip["end"] - clip["start"]) * 60 / tempo, clip["loop_start"] + clip["start_relative"]
        return [(start, start + dur * 2 ** (clip["semitones"] / 12), dur)]
    out = []
    for _, a, b in als.content_spans(clip):
        cuts = [a] + [m[1] for m in clip["warp"] if a + 1e-9 < m[1] < b - 1e-9] + [b]
        for x, y in zip(cuts, cuts[1:]):
            s0, s1, dur = _beat_to_sec(clip["warp"], x), _beat_to_sec(clip["warp"], y), (y - x) * 60 / tempo
            if out and abs(out[-1][1] - s0) < 1e-6 and abs((out[-1][1] - out[-1][0]) / out[-1][2] - (s1 - s0) / dur) < 1e-4:
                out[-1] = (out[-1][0], s1, out[-1][2] + dur)
            else:
                out.append((s0, s1, dur))
    return out


def render_clip(src, clip, tempo, dst):
    """One arrangement clip as its own file: trim, warp, pitch, gain and fades."""
    rate, ch = _probe(str(src))
    repitch = not clip["warped"] or clip["warp_mode"] == REPITCH
    parts = []
    for s0, s1, dur in segments(clip, tempo):
        speed, frames = (s1 - s0) / dur, round(dur * rate)
        shifted = abs(speed - 1) > 1e-4
        if repitch and shifted:
            y = _read(src, s0, s1, f",asetrate={round(rate * speed)},aresample={rate}")
        else:
            y = _read(src, s0, s1)
            if (shifted or clip["semitones"]) and not repitch and len(y):
                try:
                    from pedalboard import time_stretch
                except ImportError:
                    raise RuntimeError("warped clips need pedalboard. Run: pip install -r requirements.txt")
                y = time_stretch(np.ascontiguousarray(y.T), rate, stretch_factor=speed, pitch_shift_in_semitones=clip["semitones"],
                                 preserve_formants=clip["warp_mode"] == COMPLEX_PRO).T
        lead = min(frames, round(max(0.0, -s0) / speed * rate))      # the clip starts before the file does
        part = np.zeros((frames, ch), np.float32)
        y = y[:frames - lead]
        part[lead:lead + len(y)] = y
        parts.append(part)
    audio = np.concatenate(parts) * clip["gain"]
    n_in, n_out = (min(len(audio), round(clip[k] * 60 / tempo * rate)) for k in ("fade_in", "fade_out"))
    if n_in:
        audio[:n_in] *= np.linspace(0, 1, n_in, dtype=np.float32)[:, None]
    if n_out:
        audio[-n_out:] *= np.linspace(1, 0, n_out, dtype=np.float32)[:, None]
    _write(dst, audio, rate)


def simpler_sample(src, dev, folder):
    """Copy the sample untouched, or cut a trimmed copy when Simpler plays only part of it. Returns the file name."""
    whole = dev["start"] == 0 and dev["end"] >= dev["sample"]["frames"] - 1
    fades = dev["mode"] == "oneshot" and dev["fade_out_ms"] > 1
    if whole and not fades:
        dst = folder / src.name
        if not dst.exists():
            shutil.copyfile(src, dst)
        return dst.name
    rate, _ = _probe(str(src))
    y = _read(src, dev["start"] / dev["sample"]["rate"], (dev["end"] + 1) / dev["sample"]["rate"]).copy()
    if fades:
        n = min(len(y), round(dev["fade_out_ms"] / 1000 * rate))
        y[-n:] *= np.linspace(1, 0, n, dtype=np.float32)[:, None]
    n, dst = 1, folder / f"{src.stem} trim.wav"
    while dst.exists():                            # two Simplers can use different parts of one sample
        n += 1
        dst = folder / f"{src.stem} trim {n}.wav"
    _write(dst, y, rate)
    return dst.name
