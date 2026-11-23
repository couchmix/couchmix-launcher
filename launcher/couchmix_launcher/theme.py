"""The launcher's colours: the mockups' theme() (docs/design/, milestone
014) ported line for line, for the graphite palette in light and dark.

Every colour comes from the ground. Panels are the ground's hue stepped in
oklch lightness (lighter on dark, darker on light); text, status colours
and the focus ring are walked away from the ground until they clear their
contrast floor (4.5:1 for text, 3:1 for the ring). The arithmetic is the
mockups' own, in the same order, so the colours come out the same hex for
hex (tests/test_theme.py holds the mockups' values).

Worked out once, when the module loads: THEMES["light"] and
THEMES["dark"], each {name: "#RRGGBB"} plus "light" (a bool). scrim dims the
scene behind menus using translucent charcoal in both palettes.
"""

import math

GRAPHITE = {"dark": "#121316", "light": "#F4F4F1", "accent": {"dark": "#FF6B2C", "light": "#FF6B2C"}}


def _to_lin(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _parse(h):
    s = h.strip().lstrip("#")
    return [int(s[i:i + 2], 16) for i in (0, 2, 4)]


def _cbrt(x):
    return math.copysign(abs(x) ** (1 / 3), x)


def oklch(rgb):
    r, g, b = (_to_lin(v / 255) for v in rgb)
    l_ = _cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m = _cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s = _cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    L = 0.2104542553 * l_ + 0.793617785 * m - 0.0040720468 * s
    A = 1.9779984951 * l_ - 2.428592205 * m + 0.4505937099 * s
    B = 0.0259040371 * l_ + 0.7827717662 * m - 0.808675766 * s
    return L, math.hypot(A, B), (math.atan2(B, A) * 180 / math.pi + 360) % 360


def _js_round(v):
    """Math.round: halves go up, not to even."""
    return math.floor(v + 0.5)


def hex_of(L, C, H):
    """An oklch colour as #RRGGBB, its chroma cut until it fits sRGB."""
    hr = H * math.pi / 180

    def lin(c):
        a, b = c * math.cos(hr), c * math.sin(hr)
        l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
        m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
        s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3
        return [4.0767416621 * l_ - 3.3077115913 * m + 0.2309699292 * s,
                -1.2684380046 * l_ + 2.6097574011 * m - 0.3413193965 * s,
                -0.0041960863 * l_ - 0.7034186147 * m + 1.707614701 * s]

    c = C
    rgb = lin(c)
    while c > 0 and any(v < -0.0001 or v > 1.0001 for v in rgb):
        c -= 0.004
        rgb = lin(max(0, c))
    out = "#"
    for v in rgb:
        v = min(1, max(0, v))
        v = 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055
        out += "%02X" % _js_round(v * 255)
    return out


def lum(h):
    r, g, b = (_to_lin(v / 255) for v in _parse(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(x, y):
    a, b = lum(x), lum(y)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def fit(L, C, H, bgs, least, step):
    """Walk a colour's lightness away from the ground until it clears
    least against every surface in bgs."""
    out = hex_of(L, C, H)
    while 0 < L < 1 and any(contrast(out, b) < least for b in bgs):
        L += step * 0.005
        out = hex_of(L, C, H)
    return out


def theme(mode, pal=GRAPHITE):
    light = mode == "light"
    step = -1 if light else 1
    ground = pal["light" if light else "dark"]
    L, C, H = oklch(_parse(ground))
    base = pal["accent"]["light" if light else "dark"]
    aL, aC, aH = oklch(_parse(base))
    pH, pC = H, C

    def panel(d, k):
        return hex_of(L + step * d, pC * k, pH)

    raised = panel(0.05, 1.4) if light else panel(0.055, 1.15)
    raised2 = panel(0.1, 1.6) if light else panel(0.11, 1.2)
    tint = min(C, 0.014)
    text = hex_of(0.21, tint * 1.6, H) if light else hex_of(0.97, tint * 0.6, H)
    muted = fit(0.5 if light else 0.74, min(max(C, pC) * (2.4 if light else 0.7), 0.03), pH,
                [ground, raised], 4.6, step)
    ring = fit(aL, aC, aH, [ground], 3.2, step)

    ink_dark = hex_of(0.2, min(aC * 0.25, 0.03), aH)
    ink_light = hex_of(0.985, 0.006, aH)
    fill, on_accent = base, ink_dark
    cd, cl = contrast(ink_dark, fill), contrast(ink_light, fill)
    if cd >= 4.6:
        on_accent = ink_dark
    elif cl >= 4.6:
        on_accent = ink_light
    elif cd >= cl:
        fill, on_accent = fit(aL, aC, aH, [ink_dark], 4.6, 1), ink_dark
    else:
        fill, on_accent = fit(aL, aC, aH, [ink_light], 4.6, -1), ink_light

    def near(h, t, w):
        return abs(((h - t + 540) % 360) - 180) < w

    err_h = 72 if near(aH, 27, 40) and aC > 0.05 else 27
    sky = fit(0.52 if light else 0.8, 0.15 if light else 0.1, 252, [ground], 4.6, step)
    if err_h == 72:
        err = (0.56 if light else 0.84, 0.12 if light else 0.14, err_h)
    else:
        err = (0.55 if light else 0.76, 0.18 if light else 0.14, err_h)
    coral = fit(*err, [ground], 4.6, step)

    # Not the mockups': muted on a panel's focused row (raised2), and coral
    # on a panel or its focused row. The mockups draw neither, and theme()
    # fits muted to the ground and raised only, coral to the ground only:
    # in light that's 3.97:1 and 3.38:1 (milestone 014's review). Fitted
    # the same way against those surfaces too; in dark they're unchanged.
    focus_tint = "#FFD2A8" if light else "#603121"
    panels = [ground, raised, raised2, focus_tint]
    muted_on_focus = fit(0.5 if light else 0.74, min(max(C, pC) * (2.4 if light else 0.7), 0.03), pH,
                         panels, 4.6, step)
    coral_on_panel = fit(*err, panels, 4.6, step)

    return {"light": light, "ground": ground, "accent": fill, "onAccent": on_accent, "mark": ring,
            "ring": ring, "raised": raised, "raised2": raised2, "text": text, "muted": muted, "sky": sky,
            "focusTint": focus_tint, "coral": coral, "mutedOnFocus": muted_on_focus, "coralOnPanel": coral_on_panel,
            "scrim": alpha(pal["dark"], 0.18 if light else 0.40)}


def alpha(h, a):
    """color-mix(in srgb, h a%, transparent), for QML: #AARRGGBB."""
    return "#%02X%s" % (_js_round(a * 255), h.lstrip("#").upper())


THEMES = {mode: theme(mode) for mode in ("light", "dark")}

BRIGHT_FOCUS_TINTS = {"midday": "#9FDEFF", "late-night": "#38F2DE"}


def room_theme(scene):
    palette = THEMES["dark" if scene in ("dusk", "late-night") else "light"]
    # The two bright fills take dark ink even when the surrounding room is dark.
    ink = THEMES["light"] if scene in BRIGHT_FOCUS_TINTS else palette
    return {**palette, "scene": scene, "focusTint": BRIGHT_FOCUS_TINTS.get(scene, palette["focusTint"]),
            "focusText": ink["text"], "focusDetail": ink["mutedOnFocus"], "focusWarning": ink["coralOnPanel"]}
