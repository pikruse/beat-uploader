# src/palette.py
"""One colour scheme → the light ("calm") and dark ("drop") colours used by both
the videos (src/visualizer.py) and the app's page (gui.py). Pure math, no deps."""
import colorsys
import math


def mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def ints(c):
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
        "bg":    (mix((255, 255, 255), ac, 0.05), _hsv(ac, 0.9, 0.055)),
        "blob1": (mix((255, 255, 255), hot, 0.42), mix((0, 0, 0), hot, 0.44)),
        "blob2": (mix((255, 255, 255), hot2, 0.36), mix((0, 0, 0), _cooler(hot), 0.36)),
        "line":  (ac, mix(hot, (255, 255, 255), 0.22)),
        "text":  (_hsv(ac, 0.75, 0.13), (255, 255, 255)),
        "core":  (mix(hot, (255, 255, 255), 0.25), mix(hot, (255, 255, 255), 0.72)),
        "halo":  (mix(hot, (255, 255, 255), 0.25), hot),
        # facet ramp: shadow → body → highlight
        "lo":    (mix(ac, (0, 0, 0), 0.32), mix((0, 0, 0), hot, 0.2)),
        "mid":   (mix(ac, (255, 255, 255), 0.08), mix((0, 0, 0), hot, 0.80)),
        "hi":    (mix(ac, (255, 255, 255), 0.86), mix(hot, (255, 255, 255), 0.62)),
        "rim":   (hot2, hot2),
    }
