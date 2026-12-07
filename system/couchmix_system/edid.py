"""A mode the kernel made up, told apart from the ones the TV lists.

A kernel command line can request a mode such as video=HDMI-A-1:1920x1080@60. When the
TV's EDID has no such mode, the kernel adds one anyway, from the GTF
formula (drm_helper_probe_add_cmdline_mode), and wlroots lists it with the
others. A TV without 1080p60 (an old 720p one, a PC monitor) would then
seem to offer it, the rules would pick it, and the TV could show nothing.

So the command line's mode is checked against the connector's EDID in
sysfs, and dropped from the list when the EDID plainly doesn't have it.
"Plainly": the base block and its CTA-861 extensions read in full, for a
size that only those can list. Anything else (a DisplayID extension, CVT
codes, a monitor whose range limits let the kernel infer more modes, no
EDID at all, a size outside the CTA ones up to 1080p) leaves the list as
it is. Interlaced modes don't count: wlroots leaves them out.
"""

from pathlib import Path
import re

from .info import first_line

HEADER = b"\x00\xff\xff\xff\xff\xff\xff\x00"

# CTA-861 VICs: the progressive ones up to 1920x1080, as (width, height,
# Hz). A VIC's 59.94 Hz version (and 23.98, 29.97...) rounds to its Hz, as
# the kernel compares them.
VICS = {
    1: (640, 480, 60), 2: (720, 480, 60), 3: (720, 480, 60), 4: (1280, 720, 60), 14: (1440, 480, 60),
    15: (1440, 480, 60), 16: (1920, 1080, 60), 17: (720, 576, 50), 18: (720, 576, 50), 19: (1280, 720, 50),
    29: (1440, 576, 50), 30: (1440, 576, 50), 31: (1920, 1080, 50), 32: (1920, 1080, 24),
    33: (1920, 1080, 25), 34: (1920, 1080, 30), 41: (1280, 720, 100), 42: (720, 576, 100),
    43: (720, 576, 100), 47: (1280, 720, 120), 48: (720, 480, 120), 49: (720, 480, 120),
    52: (720, 576, 200), 53: (720, 576, 200), 56: (720, 480, 240), 57: (720, 480, 240),
    60: (1280, 720, 24), 61: (1280, 720, 25), 62: (1280, 720, 30), 63: (1920, 1080, 120),
    64: (1920, 1080, 100), 108: (1280, 720, 48), 109: (1280, 720, 48), 110: (1680, 720, 48),
    111: (1920, 1080, 48), 112: (1920, 1080, 48),
    # 64:27 versions of 720p, 1080p and 1680x720, at 24, 25, 30, 50, 60, 100, 120 Hz.
    **{first + i: (w, h, hz) for first, w, h in ((65, 1280, 720), (72, 1920, 1080), (79, 1680, 720))
       for i, hz in enumerate((24, 25, 30, 50, 60, 100, 120))},
}
SIZES = {(w, h) for w, h, _ in VICS.values()}  # the only sizes judged

# Established timings I and II (bytes 35-37), by bit, high bit first, at
# their rates rounded (640x480 "at 72 Hz" is 72.8).
ESTABLISHED = [(720, 400, 70), (720, 400, 88), (640, 480, 60), (640, 480, 67), (640, 480, 73), (640, 480, 75),
               (800, 600, 56), (800, 600, 60), (800, 600, 72), (800, 600, 75), (832, 624, 75),
               None,  # 1024x768 interlaced
               (1024, 768, 60), (1024, 768, 70), (1024, 768, 75), (1280, 1024, 75), (1152, 870, 75)]

VIDEO = re.compile(r"(?:^|\s)video=([A-Za-z0-9-]+):(\d+)x(\d+)[MR]*(?:-\d+)?(?:@(\d+))?([imeDd]*)(?=[,\s]|$)")


def cmdline_modes(text):
    """{connector: (width, height, Hz or None)} from a kernel command line's
    video= options. An interlaced or disabled one is left out."""
    out = {}
    for m in VIDEO.finditer(text or ""):
        if "i" in m[5] or "d" in m[5]:
            out.pop(m[1], None)
            continue
        out[m[1]] = (int(m[2]), int(m[3]), int(m[4]) if m[4] else None)
    return out


def detailed(b):
    """(width, height, Hz) of an 18-byte detailed timing; None for a
    display descriptor or an interlaced timing."""
    clock = (b[0] | b[1] << 8) * 10_000
    if not clock:
        return None
    ha, hb = b[2] | (b[4] & 0xF0) << 4, b[3] | (b[4] & 0x0F) << 8
    va, vb = b[5] | (b[7] & 0xF0) << 4, b[6] | (b[7] & 0x0F) << 8
    if b[17] & 0x80 or not ha or not va:
        return None
    return ha, va, round(clock / ((ha + hb) * (va + vb)))


def standard(b1, b2, revision):
    """(width, height, Hz) of a two-byte standard timing, or None."""
    if (b1, b2) in ((0, 0), (1, 1), (0x20, 0x20)):
        return None
    w = (b1 + 31) * 8
    aspect = b2 >> 6
    if aspect == 0:
        h = w if revision < 3 else w * 10 // 16  # 1:1 before EDID 1.3, then 16:10
    else:
        num, den = ((3, 4), (4, 5), (9, 16))[aspect - 1]  # 4:3, 5:4, 16:9
        h = w * num // den
    return w, h, (b2 & 0x3F) + 60


def modes(edid):
    """Every progressive (width, height, Hz) an EDID lists, or None when it
    can't be read in full or the kernel could have found more in it."""
    if len(edid) < 128 or len(edid) % 128 or edid[:8] != HEADER:
        return None
    blocks = [edid[i:i + 128] for i in range(0, len(edid), 128)]
    if any(sum(b) % 256 for b in blocks):
        return None
    base = blocks[0]
    found = set()
    for byte, bits in ((35, range(8)), (36, range(8, 16)), (37, range(16, 17))):
        for n in bits:
            if base[byte] & (0x80 >> (n % 8)) and ESTABLISHED[n]:
                found.add(ESTABLISHED[n])
    for i in range(38, 54, 2):
        found.add(standard(base[i], base[i + 1], base[19]))
    ranges = False
    for i in range(54, 126, 18):
        d = base[i:i + 18]
        if d[0] or d[1]:
            found.add(detailed(d))
        elif d[3] == 0xFA:  # six more standard timings
            for j in range(5, 17, 2):
                found.add(standard(d[j], d[j + 1], base[19]))
        elif d[3] in (0xF7, 0xF8):  # established timings III, CVT codes: not read here
            return None
        elif d[3] == 0xFD:
            ranges = True
    if base[24] & 1 and ranges:
        return None  # continuous frequency: the kernel infers modes from the range limits
    for b in blocks[1:]:
        if b[0] == 0xF0:  # a block map
            continue
        if b[0] != 0x02:
            return None  # DisplayID and the rest: not read here
        dtds = b[2]
        i = 4
        while b[1] >= 3 and i < dtds:
            tag, n = b[i] >> 5, b[i] & 0x1F
            data = b[i + 1:i + 1 + n]
            if tag == 2:  # video: short video descriptors
                vics = data
            elif tag == 7 and n and data[0] == 14:  # YCbCr 4:2:0 only
                vics = data[1:]
            else:
                vics = b""
            for svd in vics:
                # VICs 1-64 can carry a "native" flag in the high bit.
                found.add(VICS.get(svd & 0x7F if 1 <= svd <= 64 or 129 <= svd <= 192 else svd))
            i += 1 + n
        for i in range(dtds, 110, 18) if dtds >= 4 else ():
            found.add(detailed(b[i:i + 18]))
    found.discard(None)
    return found


def lists(edid, width, height, hz=None):
    """True if the EDID lists a progressive width x height mode (at hz,
    rounded, when given), False if it plainly doesn't, None if this can't
    tell."""
    if (width, height) not in SIZES:
        return None
    found = modes(edid)
    if found is None:
        return None
    return any((w, h) == (width, height) and (hz is None or r == hz) for w, h, r in found)


def connector_dir(connector, root):
    """Resolve a compositor output name to the same DRM card for EDID and scanout."""
    if not isinstance(connector, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,63}", connector):
        raise ValueError("Invalid DRM output name")
    matches = list(Path(root).glob(f"card*-{connector}"))
    if len(matches) > 1:
        matches = [path for path in matches if first_line(path / "status") == "connected"]
    if len(matches) != 1:
        raise OSError("No unique DRM connector for " + connector)
    return matches[0]


def read_edid(connector, root="/sys/class/drm"):
    try:
        return (connector_dir(connector, root) / "edid").read_bytes()
    except (OSError, ValueError):
        return b""


def invented(connector, cmdline, root="/sys/class/drm"):
    """(width, height, Hz) of the mode the kernel command line gave this
    connector that its TV doesn't list, or None."""
    want = cmdline_modes(cmdline).get(connector)
    if not want:
        return None
    w, h, hz = want
    if lists(read_edid(connector, root), w, h, hz) is False:
        return w, h, hz or 60  # made up at 60 Hz when the command line has no rate
    return None


def read_cmdline(path="/proc/cmdline"):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""
