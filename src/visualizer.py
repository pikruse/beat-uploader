# src/visualizer.py
"""The beat video: a faceted sphere throwing sound rings across the frame.

Two looks, driven by the song (see AudioAnalyzer._analyze_structure):
  calm   light, airy, closed sphere, slow rings
  drop   dark, saturated, the shell cracks open around a glowing core
The switch lands on the hit, with a short wind-up before it, and the camera
moves every few bars so a two-minute loop never sits on one picture.

The renderer is split in two so frames can be drawn in parallel (src/render.py):
  step_state(t)         advances all motion; call once per frame, in order
  draw_frame(t, state)  pure function of (t, state); safe in any process
"""

import colorsys
import math

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from src.config import FONT_DIR, FPS, HEIGHT, MARGIN, WIDTH

SS = 2                      # line art and sphere are drawn at 2x, then reduced
SPHERE_R = 250              # px at zoom 1
RING_GAP = 58               # px between sound rings
RING_REACH = 1500           # px from the centre where a ring is dropped
INTRO_HOLD, INTRO_MOVE = 1.8, 1.1     # s: big title, then it settles
WIND_UP = 1.4               # s of build-up before a drop

# Camera set-ups: (zoom, centre x, centre y, tilt)
CALM_SHOTS = [(0.92, 1210, 440, 0.25), (1.18, 1290, 470, -0.35), (0.78, 1130, 420, 0.6)]
DROP_SHOTS = [(1.12, 1200, 430, 0.3), (1.42, 1330, 345, -0.5), (0.86, 1090, 410, 0.75),
              (1.26, 1260, 390, 0.0)]


# ── Colour ───────────────────────────────────────────────────

def _mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def _ints(c):
    return tuple(int(min(max(v, 0), 255) + 0.5) for v in c)


def _hsv(c, s_mul=1.0, v=None):
    h, s, val = colorsys.rgb_to_hsv(*(x / 255 for x in c))
    return tuple(x * 255 for x in colorsys.hsv_to_rgb(h, min(s * s_mul, 1), val if v is None else v))


def _cooler(c, amount=0.09):
    """Shift a hue toward blue-violet: dark warm hues go muddy brown otherwise."""
    h, s, v = colorsys.rgb_to_hsv(*(x / 255 for x in c))
    gap = (0.72 - h + 0.5) % 1 - 0.5
    h += math.copysign(min(abs(gap), amount), gap)
    return tuple(x * 255 for x in colorsys.hsv_to_rgb(h % 1, s, v))


def build_palette(scheme):
    """Light ("calm") and dark ("drop") colours derived from one scheme."""
    ac, sec = scheme["accent"], scheme["secondary"]
    hot, hot2 = _hsv(ac, 1.0, 1.0), _hsv(sec, 1.0, 0.98)
    return {
        "bg":    (_mix((255, 255, 255), ac, 0.05), _hsv(ac, 0.9, 0.055)),
        "blob1": (_mix((255, 255, 255), hot, 0.42), _mix((0, 0, 0), hot, 0.44)),
        "blob2": (_mix((255, 255, 255), hot2, 0.36), _mix((0, 0, 0), _cooler(hot), 0.36)),
        "line":  (ac, _mix(hot, (255, 255, 255), 0.22)),
        "text":  (_hsv(ac, 0.75, 0.13), (255, 255, 255)),
        "core":  (_mix(hot, (255, 255, 255), 0.25), _mix(hot, (255, 255, 255), 0.72)),
        "halo":  (_mix(hot, (255, 255, 255), 0.25), hot),
        # facet ramp: shadow → body → highlight
        "lo":    (_mix(ac, (0, 0, 0), 0.32), _mix((0, 0, 0), hot, 0.2)),
        "mid":   (_mix(ac, (255, 255, 255), 0.08), _mix((0, 0, 0), hot, 0.80)),
        "hi":    (_mix(ac, (255, 255, 255), 0.86), _mix(hot, (255, 255, 255), 0.62)),
        "rim":   (hot2, hot2),
    }


# ── Geometry ─────────────────────────────────────────────────

def create_icosphere(radius=1.0, subdivisions=2):
    """(verts, faces) of a subdivided icosahedron."""
    g = (1 + math.sqrt(5)) / 2
    verts = [np.array(v, float) / math.sqrt(1 + g * g) for v in (
        (-1, g, 0), (1, g, 0), (-1, -g, 0), (1, -g, 0), (0, -1, g), (0, 1, g),
        (0, -1, -g), (0, 1, -g), (g, 0, -1), (g, 0, 1), (-g, 0, -1), (-g, 0, 1))]
    faces = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4),
             (11, 10, 2), (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8),
             (3, 8, 9), (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    cache = {}

    def mid(i, j):
        k = (min(i, j), max(i, j))
        if k not in cache:
            v = verts[i] + verts[j]
            verts.append(v / np.linalg.norm(v))
            cache[k] = len(verts) - 1
        return cache[k]

    for _ in range(subdivisions):
        nxt = []
        for a, b, c in faces:
            ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
            nxt += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        faces = nxt
    return np.array(verts) * radius, np.array(faces)


def _rotation(ry, rx):
    cy, sy, cx, sx = math.cos(ry), math.sin(ry), math.cos(rx), math.sin(rx)
    return np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]) @ \
        np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])


def _ease(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * x * (x * (6 * x - 15) + 10)


# ── Renderer ─────────────────────────────────────────────────

class VisualizerRenderer:
    """audio is only read by step_state and for its .overview array.

    meta: title, producer, bpm, key, and optionally prompts = [(start s, end s, text)]
    """

    def __init__(self, audio, meta, verts, faces, scheme, total_duration=None):
        self.audio, self.meta = audio, meta
        self.total_dur = total_duration or 1.0
        self.pal = build_palette(scheme)
        self.prompts = meta.get("prompts") or []

        tri = verts[faces]                                    # (F, 3, 3)
        self.face_center = tri.mean(axis=1)
        self.face_normal = self.face_center / np.linalg.norm(self.face_center, axis=1, keepdims=True)
        self.face_local = tri - self.face_center[:, None]
        rng = np.random.RandomState(7)
        self.face_rand = rng.rand(len(faces))
        n_bands = 48
        # each facet listens to one band: lows at the bottom, highs at the top
        lat = np.argsort(np.argsort(self.face_normal[:, 1] + rng.rand(len(faces)) * 0.5))
        self.face_band = (lat * n_bands // len(faces)).astype(int)

        # Ring outline = smooth curve through the bands, mirrored left/right
        self.ring_theta = np.linspace(0, 2 * math.pi, 361)
        # Bass at the bottom, treble at the top, mirrored. Eased flat at both ends so the
        # two halves join in one smooth lobe instead of a notch.
        u = np.abs((self.ring_theta / math.pi + 1) % 2 - 1)
        pos = 5 + (n_bands - 6) * (1 - np.cos(math.pi * u)) / 2
        k = np.exp(-0.5 * ((pos[:, None] - np.arange(n_bands)[None]) / 0.85) ** 2)
        self.ring_mix = k / k.sum(axis=1, keepdims=True)
        self.ring_dir = np.stack((np.sin(self.ring_theta), np.cos(self.ring_theta)), axis=1)

        # Dust: points in a box in front of the camera
        self.dust0 = rng.rand(150, 3)
        self.dust_size = 0.8 + rng.rand(150) * 1.7

        self._init_motion(rng)
        self._build_static()

    # ── Motion (sequential) ──────────────────────────────────

    def _init_motion(self, rng):
        self.frame = 0
        self.pulse = self.punch = 0.0
        self.heat = None
        self.spin, self.tilt_drift = 0.6, 0.0
        self.bands = np.zeros(48)
        self.rings = []                 # [radius, strength, bold, bands]
        self.since_ring = RING_GAP
        self.dust_z = 0.0
        self.cam = None
        self.shot = [0, 0]              # next calm / drop shot
        self.shot_until = -1
        self.target = None
        self.kick_set = set(getattr(self.audio, "kicks", ()))

    def step_state(self, t):
        a, i = self.audio, self.frame
        i = min(i, len(a.drop) - 1)
        drop = float(a.drop[i])
        ahead = a.drop[i:i + int(WIND_UP * FPS) + 1]
        rises = np.flatnonzero(ahead > 0) if drop == 0 else []
        wind = 1 - rises[0] / (WIND_UP * FPS) if len(rises) else 0.0   # 0 → 1 into the drop
        landed = i > 0 and drop == 1 and a.drop[i - 1] == 0
        changed = i > 0 and drop != a.drop[i - 1]

        if self.heat is None:
            self.heat = drop
        # fast into the drop, slow back out — one change per section, never a strobe
        self.heat += (drop - self.heat) * (0.42 if drop else 0.06)

        hit = i in self.kick_set
        self.pulse = max(self.pulse * 0.84, 1.0 if hit else 0.0)
        self.punch += (self.pulse - self.punch) * 0.5
        self.bands += (a.bands[i] - self.bands) * np.where(a.bands[i] > self.bands, 0.65, 0.22)

        # Rings leave the sphere at an even spacing; hits send a bold one
        speed = (3.0 + 5.5 * self.heat + 6 * self.punch * self.heat) * (1 - 0.85 * wind)
        for r in self.rings:
            r[0] += speed * (1 + 0.9 * r[2])
        self.rings = [r for r in self.rings if r[0] < RING_REACH]
        self.since_ring += speed
        if self.since_ring >= RING_GAP:
            self.since_ring = 0.0
            self.rings.append([SPHERE_R * 1.22, 1.0, 0, self.bands.astype(np.float32).copy()])
        if landed or (hit and self.heat > 0.5 and sum(r[2] for r in self.rings) < 4):
            self.rings.append([SPHERE_R * 1.1, 1.0, 1, self.bands.astype(np.float32).copy()])

        self.spin += 0.006 + 0.007 * self.heat + 0.03 * self.punch * self.heat + 0.02 * wind
        self.tilt_drift += 0.004
        self.dust_z += (0.0012 + 0.006 * self.heat + 0.01 * self.punch * self.heat) * (1 - wind)

        # New camera set-up on every section change, else every 8 bars
        if self.target is None or changed or i >= self.shot_until:
            shots = DROP_SHOTS if drop else CALM_SHOTS
            self.target = np.array(shots[self.shot[int(drop)] % len(shots)], float)
            self.shot[int(drop)] += 1
            self.shot_until = i + 8 * a.bar
            if self.cam is None:
                self.cam = self.target.copy()
        self.cam += (self.target - self.cam) * (0.16 if landed or self.heat > 0.5 else 0.05)

        self.frame += 1
        return {
            "heat": self.heat, "punch": self.punch, "wind": wind, "spin": self.spin,
            "tilt": self.cam[3] + 0.18 * math.sin(self.tilt_drift), "cam": tuple(self.cam[:3]),
            "bands": self.bands.astype(np.float32).copy(), "dust_z": self.dust_z,
            "rings": [(r[0], r[2], r[3]) for r in self.rings],
        }

    # ── Things drawn once ────────────────────────────────────

    @staticmethod
    def _font(weight, size):
        return ImageFont.truetype(f"{FONT_DIR}/Oxanium-{weight}.ttf", size)

    def _text_mask(self, text, weight, size):
        f = self._font(weight, size)
        x0, y0, x1, y1 = f.getbbox(text, anchor="ls")
        m = Image.new("L", (x1 - x0 + 4, y1 - y0 + 4), 0)
        ImageDraw.Draw(m).text((2 - x0, 2 - y0), text, font=f, fill=255, anchor="ls")
        return m, -2, y0 - 2                  # offsets: ink starts at x = 0, baseline at y = 0

    def _fit(self, text, weight, size, max_w, floor):
        while size > floor and self._font(weight, size).getlength(text) > max_w:
            size -= 4
        return size

    def _build_static(self):
        # Title: as big as fits, on up to two lines, drawn once at intro size
        title = self.meta["title"].strip() or "untitled"
        self.lines, size = [title], self._fit(title, "Bold", 176, 1000, 96)
        words = title.split()
        if len(words) > 1 and self._font("Bold", size).getlength(title) > 1000:
            splits = [(" ".join(words[:k]), " ".join(words[k:])) for k in range(1, len(words))]
            best = min(splits, key=lambda p: max(self._font("Bold", 100).getlength(x) for x in p))
            size = self._fit(max(best, key=self._font("Bold", 100).getlength), "Bold", 128, 1060, 40)
            self.lines = list(best)
        size = min(size, self._fit(max(self.lines, key=self._font("Bold", 100).getlength),
                                   "Bold", size, 1300, 36))
        widest = max(self._font("Bold", size).getlength(x) for x in self.lines)
        self.title_size = size
        self.intro_scale = min(1.65 if len(self.lines) == 1 else 1.06, (WIDTH - 2 * MARGIN) / widest)
        # sit just above the credit line, clear of descenders (g, y, p)
        descent = self._font("Bold", size).getbbox(self.lines[-1], anchor="ls")[3]
        self.title_base = min(848, 860 - descent)
        self.title_masks = [self._text_mask(x, "Bold", int(size * self.intro_scale)) for x in self.lines]

        self.credit = self._text_mask(f"prod. {self.meta['producer']}", "Medium",
                                      self._fit(f"prod. {self.meta['producer']}", "Medium", 46, 1000, 26))
        facts = "   ".join(x for x in (self.meta.get("bpm"), self.meta.get("key")) if x)
        self.facts = self._text_mask(facts, "SemiBold", 46) if facts else None
        # Prompts are "headline\ndetail"
        self.prompt_masks = [[self._text_mask(x, *style) for x, style in
                              zip(p[2].split("\n"), (("Bold", 54), ("Medium", 42)))] for p in self.prompts]

        # The whole beat as a bar chart along the bottom: viewers see the drop coming
        n, x0, x1 = len(self.audio.overview), MARGIN, WIDTH - MARGIN
        h, step = 76, (x1 - x0) / n
        m = Image.new("L", ((x1 - x0) * SS, h * SS), 0)
        d = ImageDraw.Draw(m)
        for k, v in enumerate(self.audio.overview):
            bh = max(3.0, float(v) * h) * SS
            cx = (k + 0.5) * step * SS
            d.rectangle([cx - step * 0.31 * SS, h * SS - bh, cx + step * 0.31 * SS, h * SS], fill=255)
        self.overview = m.reduce(SS)
        self.overview_box = (x0, HEIGHT - 58 - h)

        # Radial bloom, and a mask that keeps rings/dust off the title block
        yy, xx = np.mgrid[0:256, 0:256]
        r = np.hypot(xx - 127.5, yy - 127.5) / 127.5
        self.bloom = Image.fromarray((np.clip(1 - r, 0, 1) ** 2.1 * 255).astype(np.uint8))
        yy, xx = np.mgrid[0:HEIGHT, 0:WIDTH].astype(np.float32)
        quiet = np.exp(-(np.clip(xx - 620, 0, None) / 300) ** 2 - ((yy - 850) / 210) ** 2)
        base = np.clip((yy - 860) / 120, 0, 1)
        self.keep_clear = Image.fromarray(((1 - 0.86 * np.maximum(quiet, base)) * 255).astype(np.uint8))
        self.bg_y, self.bg_x = np.mgrid[0:27, 0:48].astype(np.float32) / 27
        noise = np.random.RandomState(3).normal(0, 1.7, (HEIGHT, WIDTH, 1)).repeat(3, axis=2)
        self.grain = Image.fromarray(np.clip(noise + 128, 0, 255).astype(np.uint8))

    # ── Drawing (pure function of t + state) ─────────────────

    def _color(self, name, heat):
        return _mix(*self.pal[name], heat)

    def _background(self, t, st, cx, cy):
        heat, x, y = st["heat"], self.bg_x, self.bg_y
        out = np.empty(x.shape + (3,), np.float32)
        out[:] = self._color("bg", heat)
        px, py = cx / HEIGHT, cy / HEIGHT
        blobs = (
            ("blob1", px + 0.10 * math.sin(t * 0.21), py + 0.08 * math.cos(t * 0.17), 0.62, 0.95),
            ("blob2", 0.25 + 0.2 * math.sin(t * 0.13 + 1), 0.15 + 0.1 * math.cos(t * 0.19), 0.55, 0.8),
            ("blob2", 1.65 + 0.1 * math.cos(t * 0.11), 0.95 + 0.1 * math.sin(t * 0.15), 0.5, 0.75),
        )
        lift = 0.80 + 0.20 * st["punch"] * heat - 0.35 * st["wind"]
        for name, bx, by, size, amount in blobs:
            w = np.exp(-((x - bx) ** 2 + (y - by) ** 2) / (2 * (size * 0.62) ** 2)) * amount * lift
            out += (np.array(self._color(name, heat), np.float32) - out) * w[..., None]
        img = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).resize((WIDTH, HEIGHT), Image.BICUBIC)
        # a touch of grain so the gradients don't band after compression
        return ImageChops.add(img, self.grain, scale=1.0, offset=-128)

    def _line_layer(self, st, cx, cy, zoom):
        """Rings and dust as one 8-bit mask, antialiased by 2x supersampling."""
        layer = Image.new("L", (WIDTH * SS, HEIGHT * SS), 0)
        d = ImageDraw.Draw(layer)
        heat = st["heat"]
        zoomp = zoom * (1 + 0.05 * st["punch"] * heat)

        # Dust flies past the camera
        z = (self.dust0[:, 2] - st["dust_z"]) % 1.0
        depth = 0.12 + z
        dx = (self.dust0[:, 0] - 0.5) * 1500 / depth
        dy = (self.dust0[:, 1] - 0.5) * 900 / depth
        vis = np.minimum(1, (1 - z) * 2.2) * np.minimum(1, z * 9)
        for x, y, v, s, dp in zip(cx + dx, cy + dy, vis, self.dust_size, depth):
            if -9 < x < WIDTH + 9 and -9 < y < HEIGHT + 9:
                r = s * SS * (0.55 + 0.42 / dp) * 0.8
                d.ellipse([x * SS - r, y * SS - r, x * SS + r, y * SS + r],
                          fill=int((70 + 90 * heat) * v))

        amp = 95 + 75 * heat
        for radius, bold, bands in sorted(st["rings"], key=lambda r: -r[0]):
            age = (radius - SPHERE_R) / (RING_REACH - SPHERE_R)
            fade = (1 - age) ** (1.5 if bold else 1.9)
            if fade < 0.02:
                continue
            shape = self.ring_mix @ bands
            r = (radius + shape * amp * (1 + age * 1.2)) * zoomp
            pts = (self.ring_dir * r[:, None] + (cx, cy)) * SS
            d.line(pts.ravel().tolist(), fill=int(fade * (255 if bold else 150 + 70 * heat)),
                   width=int(round((5.5 if bold else 2.7) * SS * (0.7 + 0.5 * zoom))), joint="curve")
        return layer.reduce(SS)

    def _sphere(self, t, st, zoom):
        """(RGBA image, half-size) of the faceted shell, centred."""
        heat, punch, bands = st["heat"], st["punch"], st["bands"]
        level = np.clip(bands[self.face_band], 0, 1)
        crack = heat * (0.05 + 0.20 * punch * self.face_rand + 0.30 * level * self.face_rand ** 2) \
            + 0.012 * level * (1 - heat)
        shrink = (0.985 - 0.09 * heat) * (1 - 0.02 * st["wind"])
        size = 1 + 0.07 * punch - 0.13 * st["wind"]
        rot = _rotation(st["spin"], st["tilt"])
        n = self.face_normal @ rot
        tri = (self.face_local @ rot) * shrink + ((self.face_center + self.face_normal * crack[:, None]) @ rot)[:, None]
        persp = 4.2 / (4.2 - tri[..., 2:3])
        R = SPHERE_R * zoom * size
        half = int(R * 1.72)
        xy = (tri[..., :2] * persp * R + half) * SS

        light = np.array([-0.50, -0.62, 0.60])
        lam = np.clip(n @ light, 0, 1)
        rim = np.clip(1 - np.abs(n[:, 2]), 0, 1) ** 2.4
        shade = np.clip(0.10 + (0.60 - 0.16 * heat) * lam + (0.38 - 0.06 * heat) * level * (0.35 + 0.65 * lam)
                        + (0.18 + 0.12 * heat) * lam ** 7, 0, 1)
        lo, mid, hi, rc = (np.array(self._color(c, heat)) for c in ("lo", "mid", "hi", "rim"))
        s = shade[:, None]
        col = np.where(s < 0.5, lo + (mid - lo) * s * 2, mid + (hi - mid) * (s * 2 - 1))
        col += (rc - col) * (rim * (0.12 + 0.38 * heat))[:, None]
        # facing away from the camera (true perspective test, not just the normal)
        back = ((tri.mean(axis=1) - (0, 0, 4.2)) * n).sum(axis=1) > 0
        core = np.array(self._color("core", heat))
        col[back] = col[back] * 0.35 + core * (0.10 + (0.30 + 0.25 * punch) * heat)   # lit by the core

        layer = Image.new("RGBA", (half * 2 * SS, half * 2 * SS), _ints(mid) + (0,))
        d = ImageDraw.Draw(layer)
        order = np.argsort(tri[..., 2].mean(axis=1))
        colors = np.clip(col, 0, 255).astype(int)
        core_drawn = heat < 0.05
        for f in order:
            if not core_drawn and not back[f]:
                core_drawn = True
                self._draw_core(layer, half, R * (0.98 + 0.14 * punch), core, heat)
                d = ImageDraw.Draw(layer)
            if back[f] and heat < 0.05:
                continue
            c = tuple(colors[f])
            d.polygon(xy[f].ravel().tolist(), fill=c + (255,), outline=c + (255,))
        return layer.reduce(SS), half

    def _draw_core(self, layer, half, r, color, heat):
        r = int(r * SS)
        m = self.bloom.resize((r * 2, r * 2), Image.BILINEAR).point(lambda v: min(255, int(v * 3.2 * heat)))
        layer.paste(Image.new("RGBA", m.size, _ints(color) + (255,)), (half * SS - r, half * SS - r), m)

    def _glow(self, img, color, cx, cy, r, strength):
        r = int(r)
        m = self.bloom.resize((r * 2, r * 2), Image.BILINEAR).point(lambda v: int(v * strength))
        img.paste(_ints(color), (int(cx) - r, int(cy) - r), m)

    @staticmethod
    def _stamp(img, mask, x, y, color, alpha=1.0):
        if alpha < 0.999:
            mask = mask.point(lambda v: int(v * alpha))
        img.paste(_ints(color), (int(round(x)), int(round(y))), mask)

    def _texts(self, img, t, heat):
        color = self._color("text", heat)
        settle = _ease((t - INTRO_HOLD) / INTRO_MOVE)
        k = 1 + (1 / self.intro_scale - 1) * settle        # scale of the prerendered title
        size = self.title_size * self.intro_scale * k
        base = self.title_base - 24 * (1 - settle)
        lead = size * 0.98
        for j, (mask, ox, oy) in enumerate(self.title_masks):
            m = mask if k > 0.999 else mask.resize(
                (max(1, round(mask.width * k)), max(1, round(mask.height * k))), Image.LANCZOS)
            self._stamp(img, m, MARGIN + ox * k, base - lead * (len(self.lines) - 1 - j) + oy * k, color)

        m, ox, oy = self.credit
        self._stamp(img, m, MARGIN + ox, 912 + oy, color, 0.82)
        if self.facts:
            m, ox, oy = self.facts
            self._stamp(img, m, WIDTH - MARGIN - m.width, 912 + oy, color, 0.82)

        for (t0, t1, _), lines in zip(self.prompts, self.prompt_masks):
            if t0 <= t < t1:
                for j, (m, ox, oy) in enumerate(lines):      # second line follows the first in
                    vis = _ease((t - t0 - 0.15 * j) / 0.6) * _ease((t1 - t) / 0.6)
                    self._stamp(img, m, MARGIN + ox - 26 * (1 - vis), 120 + 58 * j + oy, color,
                                vis * (1 - 0.15 * j))

        x, y = self.overview_box
        ink = self._color("text", heat)
        self._stamp(img, self.overview, x, y, ink, 0.24)
        w = int(self.overview.width * min(t / self.total_dur, 1.0))
        if w > 0:
            self._stamp(img, self.overview.crop((0, 0, w, self.overview.height)), x, y, self._color("line", heat))

    def draw_frame(self, t, st):
        img = self._scene(t, st)
        self._texts(img, t, st["heat"])
        return np.asarray(img)

    def draw_thumbnail(self, t, st):
        """1280x720 still: the scene plus the beat name as large as it goes
        (thumbnails are mostly seen at phone size)."""
        zoom = 1.18
        st = dict(st, cam=(zoom, 1400, 420))
        img = self._scene(t, st)
        color, words = self._color("text", st["heat"]), self.meta["title"].split()
        ref = self._font("Bold", 100)
        options = [[self.meta["title"].strip() or "untitled"]] + [
            [" ".join(words[:k]), " ".join(words[k:])] for k in range(1, len(words))]
        max_w = WIDTH - 2 * MARGIN
        # biggest type wins; two lines may each be at most ~270 px tall
        size, lines = max(((min(400 if len(o) == 1 else 270,
                                 int(100 * max_w / max(ref.getlength(x) for x in o))), o)
                           for o in options), key=lambda c: c[0])
        descent = self._font("Bold", size).getbbox(lines[-1], anchor="ls")[3]
        base = HEIGHT - 92 - max(descent, 0)
        masks = [self._text_mask(x, "Bold", size) for x in lines]
        # soft shade behind the type so it reads over the sphere
        shade = Image.new("L", (WIDTH, HEIGHT), 0)
        for j, (m, ox, oy) in enumerate(masks):
            shade.paste(m, (MARGIN + ox, int(base - size * 0.95 * (len(lines) - 1 - j) + oy)))
        shade = shade.reduce(4).filter(ImageFilter.GaussianBlur(9)).resize((WIDTH, HEIGHT), Image.BILINEAR)
        img.paste(_ints(self._color("bg", st["heat"])), (0, 0), shade.point(lambda v: min(200, int(v * 1.1))))
        for j, (m, ox, oy) in enumerate(masks):
            self._stamp(img, m, MARGIN + ox, base - size * 0.95 * (len(lines) - 1 - j) + oy, color)
        return img.resize((1280, 720), Image.LANCZOS)

    def _scene(self, t, st):
        heat, punch = st["heat"], st["punch"]
        zoom, cx, cy = st["cam"]
        img = self._background(t, st, cx, cy)

        lines = self._line_layer(st, cx, cy, zoom)
        lines = ImageChops.multiply(lines, self.keep_clear)
        line_color = _ints(self._color("line", heat))
        if heat > 0.05:                       # neon: a blurred copy under the lines
            soft = lines.reduce(6).filter(ImageFilter.GaussianBlur(3)).resize((WIDTH, HEIGHT), Image.BILINEAR)
            img.paste(line_color, (0, 0), soft.point(lambda v: min(255, int(v * 1.5 * heat))))
        R = SPHERE_R * zoom
        self._glow(img, self._color("halo", heat), cx, cy, R * (2.1 + 0.4 * punch),
                   0.35 + 0.30 * heat + 0.25 * punch * heat)
        img.paste(line_color, (0, 0), lines)

        ball, half = self._sphere(t, st, zoom)
        img.paste(ball, (int(cx) - half, int(cy) - half), ball)
        return img

    def render_frame(self, t):
        return self.draw_frame(t, self.step_state(t))
