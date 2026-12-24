# src/audio.py
import subprocess

import librosa
import numpy as np

from src.system import QUIET

RATE = 22050


def _load(path):
    """The song as mono samples. What librosa can't open (m4a on Windows) goes through the ffmpeg we ship."""
    try:
        return librosa.load(path, sr=RATE, mono=True)[0]
    except Exception:
        from src.render import _ffmpeg_exe
        out = subprocess.run([_ffmpeg_exe(), "-loglevel", "error", "-i", f"file:{path}", "-map", "0:a:0", "-ac", "1", "-ar", str(RATE),
                              "-f", "f32le", "-"], stdin=subprocess.DEVNULL, capture_output=True, **QUIET).stdout
        if not out:
            raise ValueError("this file has no audio the app can read")
        return np.frombuffer(out, np.float32).copy()


class AudioAnalyzer:
    def __init__(self, audio_path, fps, duration_limit=None):
        self.fps = fps

        self.y, self.sr = _load(audio_path), RATE
        self.duration = librosa.get_duration(y=self.y, sr=self.sr)
        if duration_limit:
            self.duration = min(self.duration, duration_limit)

        # ── Spectrum (one STFT hop per video frame) ──
        self.D = np.abs(librosa.stft(self.y, n_fft=2048, hop_length=int(self.sr / fps)))

        # ── BPM ──
        tempo, _ = librosa.beat.beat_track(y=self.y, sr=self.sr)
        # tempo can be an ndarray in newer librosa; grab scalar
        self.bpm = float(np.atleast_1d(tempo)[0])

        # ── Key (Krumhansl-Schmuckler) ──
        y_harm = librosa.effects.harmonic(self.y)
        chroma = librosa.feature.chroma_cqt(y=y_harm, sr=self.sr)
        chroma_avg = np.mean(chroma, axis=1)  # 12-bin pitch profile

        # Krumhansl-Kessler major/minor profiles
        major_profile = np.array([6.35,2.23,3.48,2.33,4.38,4.09,2.52,5.19,2.39,3.66,2.29,2.88])
        minor_profile = np.array([6.33,2.68,3.52,5.38,2.60,3.53,2.54,4.75,3.98,2.69,3.34,3.17])
        pitch_names = ['C','C#','D','D#','E','F','F#','G','G#','A','A#','B']

        best_corr = -1
        best_key = 'C'
        best_mode = 'maj'
        for shift in range(12):
            rolled = np.roll(chroma_avg, -shift)
            for profile, mode in [(major_profile, 'maj'), (minor_profile, 'min')]:
                corr = np.corrcoef(rolled, profile)[0, 1]
                if corr > best_corr:
                    best_corr = corr
                    best_key = pitch_names[shift]
                    best_mode = mode
        self.key = best_key
        self.mode = best_mode  # 'maj' or 'min'
        self.key_label = f"{best_key}{'m' if best_mode == 'min' else ''}"

        self._analyze_structure()

    # ── Song structure (drives the video's scenes) ───────────

    N_BANDS = 48

    def _analyze_structure(self):
        """Per-frame arrays the visualizer animates from:

        bands     (frames, N_BANDS)  log-spaced spectrum, each band scaled to
                                     its own range so highs move as much as lows
        kicks     [frame, ...]       low-end hits
        drop      (frames,)          1 while the bass/drums are in, else 0;
                                     switches land on a hit
        bar       frames per 4/4 bar
        overview  (320,)             loudness across the whole beat
        """
        n = int(self.duration * self.fps) + 1
        freqs = np.linspace(0, self.sr / 2, self.D.shape[0])

        def at_frames(x):                      # STFT hop == one video frame
            hop_t = int(self.sr / self.fps) / self.sr
            pos = np.arange(n) / self.fps / hop_t
            return np.interp(pos, np.arange(x.shape[-1]), x)

        edges = np.geomspace(35, 10000, self.N_BANDS + 1)
        centers = np.sqrt(edges[:-1] * edges[1:])
        db = librosa.amplitude_to_db(self.D, ref=np.max)
        rows = []
        for lo, hi, mid in zip(edges[:-1], edges[1:], centers):
            idx = np.flatnonzero((freqs >= lo) & (freqs < hi))
            if len(idx) == 0:                  # low bands are narrower than a bin
                idx = [int(np.argmin(np.abs(freqs - mid)))]
            row = at_frames(db[idx].max(axis=0))
            p20, p98 = np.percentile(row, (20, 98))
            rows.append(np.clip((row - p20) / max(p98 - p20, 12.0), 0, 1.15))
        self.bands = np.array(rows).T.astype(np.float32)

        # Low-end hits: sharp rises in energy below 150 Hz
        low = at_frames(np.sqrt((self.D[(freqs > 25) & (freqs < 150)] ** 2).sum(axis=0)))
        low = low / (np.percentile(low, 99) + 1e-9)
        rise = np.clip(low - np.concatenate(([0, 0], low[:-2])), 0, None)
        self.kicks, last = [], -99
        for i in range(1, n - 1):
            if rise[i] > 0.22 and rise[i] >= rise[i - 1] and rise[i] >= rise[i + 1] \
                    and i - last >= 0.14 * self.fps:
                self.kicks.append(i)
                last = i

        # Drop sections: sustained low end, with hysteresis and an 8 s minimum
        win = max(3, int(self.fps * 2.5))
        level = np.convolve(np.pad(low, win // 2, mode="edge"), np.ones(win) / win, "same")
        level = level[win // 2:win // 2 + n]
        ref = np.percentile(level, 85) + 1e-9
        on, state = np.zeros(n), level[0] > 0.5 * ref
        for i in range(n):
            state = level[i] > (0.35 if state else 0.55) * ref
            on[i] = state
        min_len = int(8 * self.fps)
        while True:
            cuts = np.concatenate(([0], np.flatnonzero(np.diff(on)) + 1, [n]))
            lens = np.diff(cuts).astype(float)
            lens[0] *= 3.2                     # short intros count: keep from 2.5 s
            if len(lens) <= 1 or lens.min() >= min_len:
                break
            k = int(lens.argmin())
            on[cuts[k]:cuts[k + 1]] = 1 - on[cuts[k]]
        self.drop = np.zeros(n)
        cuts = np.concatenate(([0], np.flatnonzero(np.diff(on)) + 1, [n]))
        for a, b in zip(cuts[:-1], cuts[1:]):
            if not on[a]:
                continue
            if a > 0 and self.kicks:           # start exactly on a hit
                near = [k for k in self.kicks if abs(k - a) < 2 * self.fps]
                strong = [k for k in near if low[k:k + 4].max() > 0.5] or near
                a = min(strong) if strong else a
            self.drop[a:b] = 1

        self.bar = 4 * 60 / max(self.bpm, 40) * self.fps

        m = 320
        env = np.abs(self.y[:int(self.duration * self.sr)])
        chunks = np.array_split(env, m)
        rms = np.array([np.sqrt((c ** 2).mean()) if len(c) else 0 for c in chunks])
        self.overview = np.clip(rms / (np.percentile(rms, 97) + 1e-9), 0, 1) ** 0.9
