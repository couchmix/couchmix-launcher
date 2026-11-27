"""Zero-dependency ISO/IEC 18004 QR Code encoder (versions 1-25, Byte mode, ECC L).

Version 25 (1273 bytes) holds a Google sign-in link (Settings > AI Accounts >
Google Antigravity), which runs to several hundred characters.

Produces a compact dict {"size": N, "modules": [0|1, ...]} that QML's
QrCode.qml renders crisply at any TV resolution without external packages.
"""

# GF(256) with primitive polynomial 0x11d (x^8 + x^4 + x^3 + x^2 + 1)
_EXP = [0] * 512
_LOG = [0] * 256
_v = 1
for _i in range(255):
    _EXP[_i] = _v
    _LOG[_v] = _i
    _v <<= 1
    if _v & 0x100:
        _v ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]

# Version table for ECC Level L:
# version -> (total_codewords, ec_per_block, group1_blocks, group1_data, group2_blocks, group2_data, align_coords)
_VERSIONS_L = {
    1:  (26,   7, 1,  19, 0,   0, ()),
    2:  (44,  10, 1,  34, 0,   0, (6, 18)),
    3:  (70,  15, 1,  55, 0,   0, (6, 22)),
    4:  (100, 20, 1,  80, 0,   0, (6, 26)),
    5:  (134, 26, 1, 108, 0,   0, (6, 30)),
    6:  (172, 18, 2,  68, 0,   0, (6, 34)),
    7:  (196, 20, 2,  78, 0,   0, (6, 22, 38)),
    8:  (242, 24, 2,  97, 0,   0, (6, 24, 42)),
    9:  (292, 30, 2, 116, 0,   0, (6, 26, 46)),
    10: (346, 18, 2,  68, 2,  69, (6, 28, 50)),
    11: (404, 20, 4,  81, 0,   0, (6, 30, 54)),
    12: (466, 24, 2,  92, 2,  93, (6, 32, 58)),
    13: (532, 26, 4, 107, 0,   0, (6, 34, 62)),
    14: (581, 30, 3, 115, 1, 116, (6, 26, 46, 66)),
    15: (655, 22, 5,  87, 1,  88, (6, 26, 48, 70)),
    16: (733, 24, 5,  98, 1,  99, (6, 26, 50, 74)),
    17: (815, 28, 1, 107, 5, 108, (6, 30, 54, 78)),
    18: (901, 30, 5, 120, 1, 121, (6, 30, 56, 82)),
    19: (991, 28, 3, 113, 4, 114, (6, 30, 58, 86)),
    20: (1085, 28, 3, 107, 5, 108, (6, 34, 62, 90)),
    21: (1156, 28, 4, 116, 4, 117, (6, 28, 50, 72, 94)),
    22: (1258, 28, 2, 111, 7, 112, (6, 26, 50, 74, 98)),
    23: (1364, 30, 4, 121, 5, 122, (6, 30, 54, 78, 102)),
    24: (1474, 30, 6, 117, 4, 118, (6, 28, 54, 80, 106)),
    25: (1588, 26, 8, 106, 4, 107, (6, 32, 58, 84, 110)),
}
MAX_VERSION = max(_VERSIONS_L)

# Precomputed 15-bit format strings for ECC level L (01) and mask 0..7 (with BCH + 0x5412 XOR)
_FORMAT_L = (
    0x77C4, 0x72F3, 0x7DAA, 0x789D, 0x662F, 0x6318, 0x6C41, 0x6976,
)


def _version_bch(ver):
    """ISO/IEC 18004 18-bit BCH(18, 6) version info (generator 0x1F25)."""
    v = ver << 12
    for i in range(5, -1, -1):
        if v & (1 << (i + 12)):
            v ^= 0x1F25 << i
    return (ver << 12) | v


# 18-bit version info for versions 7 and up
_VERSION_INFO = {ver: _version_bch(ver) for ver in range(7, MAX_VERSION + 1)}


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(degree):
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        factor = _EXP[i]
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, factor)
        poly = nxt
    return poly


def _rs_remainder(data, degree):
    gen = _rs_generator(degree)
    rem = [0] * degree
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for i in range(degree):
                rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _choose_version(byte_len):
    for ver, (_, _, g1b, g1d, g2b, g2d, _) in _VERSIONS_L.items():
        data_cw = g1b * g1d + g2b * g2d
        # 4-bit mode + (8 or 16)-bit length + payload bytes
        count_bits = 8 if ver < 10 else 16
        needed_bits = 4 + count_bits + byte_len * 8
        if needed_bits <= data_cw * 8:
            return ver
    raise ValueError(f"QR payload too long ({byte_len} bytes; max {MAX_BYTES} bytes)")


def _max_bytes():
    _, _, g1b, g1d, g2b, g2d, _ = _VERSIONS_L[MAX_VERSION]
    return ((g1b * g1d + g2b * g2d) * 8 - 4 - 16) // 8


MAX_BYTES = _max_bytes()


def _make_codewords(payload, ver):
    _, ec_len, g1b, g1d, g2b, g2d, _ = _VERSIONS_L[ver]
    data_cw = g1b * g1d + g2b * g2d
    bits = []

    def push(val, n):
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload), 8 if ver < 10 else 16)
    for b in payload:
        push(b, 8)
    # Terminator (up to 4 zero bits)
    for _ in range(min(4, data_cw * 8 - len(bits))):
        bits.append(0)
    while len(bits) % 8:
        bits.append(0)
    cw = []
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        cw.append(v)
    pad = (0xEC, 0x11)
    pi = 0
    while len(cw) < data_cw:
        cw.append(pad[pi])
        pi ^= 1

    # Split into blocks and compute Reed-Solomon EC codewords
    blocks = []
    ec_blocks = []
    idx = 0
    for count, size in ((g1b, g1d), (g2b, g2d)):
        for _ in range(count):
            blk = cw[idx:idx + size]
            idx += size
            blocks.append(blk)
            ec_blocks.append(_rs_remainder(blk, ec_len))

    out = []
    max_data = max(len(b) for b in blocks)
    for i in range(max_data):
        for b in blocks:
            if i < len(b):
                out.append(b[i])
    for i in range(ec_len):
        for e in ec_blocks:
            out.append(e[i])
    return out


def _place_finder(grid, reserved, r0, c0):
    size = len(grid)
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = r0 + dr, c0 + dc
            if 0 <= r < size and 0 <= c < size:
                reserved[r][c] = True
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dark = (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                    grid[r][c] = 1 if dark else 0
                else:
                    grid[r][c] = 0


def _place_alignment(grid, reserved, r0, c0):
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = r0 + dr, c0 + dc
            reserved[r][c] = True
            dark = (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0))
            grid[r][c] = 1 if dark else 0


def _write_format(grid, mask):
    size = len(grid)
    fmt = _FORMAT_L[mask]
    # Top-left around finder
    coords1 = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    # Bottom-left and top-right
    coords2 = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for i in range(15):
        bit = (fmt >> (14 - i)) & 1
        r1, c1 = coords1[i]
        r2, c2 = coords2[i]
        grid[r1][c1] = bit
        grid[r2][c2] = bit


def _write_version(grid, reserved, ver):
    if ver not in _VERSION_INFO:
        return
    size = len(grid)
    bits = _VERSION_INFO[ver]
    for i in range(18):
        bit = (bits >> i) & 1
        a, b = i // 3, size - 11 + (i % 3)
        grid[a][b] = bit
        reserved[a][b] = True
        grid[b][a] = bit
        reserved[b][a] = True


def _mask_fn(mask, r, c):
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _penalty(grid):
    size = len(grid)
    score = 0
    # Rule 1: adjacent runs >= 5
    for line in grid:
        run, prev = 1, line[0]
        for v in line[1:]:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
    for c in range(size):
        run, prev = 1, grid[0][c]
        for r in range(1, size):
            v = grid[r][c]
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    # Rule 4: dark ratio balance
    dark = sum(sum(row) for row in grid)
    total = size * size
    diff = abs(dark * 100 // total - 50)
    score += (diff // 5) * 10
    return score


def encode(text):
    """Encode text into a QR code matrix dict: {"size": N, "modules": [0|1, ...]}."""
    if not isinstance(text, str) or not text:
        return {"size": 0, "modules": []}
    payload = text.encode("utf-8")
    ver = _choose_version(len(payload))
    size = 17 + 4 * ver
    grid = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    _place_finder(grid, reserved, 0, 0)
    _place_finder(grid, reserved, 0, size - 7)
    _place_finder(grid, reserved, size - 7, 0)

    # Alignment patterns (placed before timing so (6, k) and (k, 6) centers in v7+
    # are not skipped; only the 3 finder corners are already reserved here).
    coords = _VERSIONS_L[ver][6]
    for r in coords:
        for c in coords:
            if not reserved[r][c]:
                _place_alignment(grid, reserved, r, c)

    # Timing patterns (agree with alignment patterns at row 6 / col 6)
    for i in range(8, size - 8):
        bit = 1 if i % 2 == 0 else 0
        grid[6][i] = bit
        reserved[6][i] = True
        grid[i][6] = bit
        reserved[i][6] = True

    # Dark module + reserve format info positions
    grid[size - 8][8] = 1
    reserved[size - 8][8] = True
    for i in range(9):
        reserved[8][i] = True
        reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    _write_version(grid, reserved, ver)

    # Place data bits in upward/downward two-column zigzag
    codewords = _make_codewords(payload, ver)
    bits = []
    for cw in codewords:
        for i in range(7, -1, -1):
            bits.append((cw >> i) & 1)
    bi = 0
    col = size - 1
    up = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not reserved[r][c]:
                    grid[r][c] = bits[bi] if bi < len(bits) else 0
                    bi += 1
        col -= 2
        up = not up

    # Choose lowest-penalty mask
    best_grid = None
    best_score = None
    for mask in range(8):
        cand = [row[:] for row in grid]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and _mask_fn(mask, r, c):
                    cand[r][c] ^= 1
        _write_format(cand, mask)
        sc = _penalty(cand)
        if best_score is None or sc < best_score:
            best_score = sc
            best_grid = cand

    flat = [bit for row in best_grid for bit in row]
    return {"size": size, "modules": flat}
