"""Auto-identification and boxart URL lookup for LAN-dropped game files.

Implements Milestone 024 Wave 1.2 (`docs/MILESTONE_024.md`, Section 4):
  - Pure Python standard library only.
  - Streams files once to compute SHA-256, CRC32 (8-char uppercase hex), MD5,
    and byte size without loading large files into memory.
  - Bounded reads & zip-bomb safe central directory peeking.
  - Sniffs `.cmx`, GB/GBC, GBA, NES, SNES, Genesis/Mega Drive (refusing 32X),
    Arcade (`.fba` and real multi-file MAME/FBNeo `.zip`), TIC-80 (`.tic`),
    LÖVE (`.love`), Flash (`.swf`), Godot (`.pck` and desktop `.zip` containing
    `.pck`), HTML5 `.zip`, N64 (`.z64`/`.v64`/`.n64`), PS1/Dreamcast `.chd`
    (via CHD v4/v5 metadata tags) & `.iso` (via ISO9660 PVD & disc magic),
    multi-file disc `.zip`, ScummVM `.zip`, DOSBox `.dosz`/DOS MZ `.zip`, and
    compound ROM/cart `.zip` archives.
  - Refuses bare loose multi-file sheets (`.cue`, `.gdi`, `.m3u`, `.scummvm`,
    `.conf`), Windows PE executables (`.exe`), macOS/desktop installers, raw
    PICO-8 (`.p8`), Sega 32X, unsupported disc systems (PS2, PSP, GameCube,
    Wii, Saturn, Sega CD), Markdown docs (`README.md`), and unrecognized
    archives cleanly.
"""

import hashlib
import io
import json
import lzma
import os
import re
import stat
import struct
import urllib.parse
import zipfile
import zlib

from library import urls

HASH_CHUNK = 1 << 20  # 1 MiB streaming hash chunks
MAX_ZIP_ENTRIES = 10_000
MAX_ZIP_DIR_BYTES = 16 * (1 << 20)  # 16 MiB central directory cap
MAX_MANIFEST_BYTES = 64 * 1024
MAX_CONF_LUA_BYTES = 64 * 1024
MAX_SHEET_PEEK_BYTES = 64 * 1024
MAX_SNES_PEEK_BYTES = 0x10200 + 64
MAX_ISO_PEEK_BYTES = 64 * 1024
MAX_EXE_PEEK_BYTES = 4096
MAX_HEADER_PEEK_BYTES = 1024
MAX_ZIP_CHD_PEEK_BYTES = 512 * 1024
MAX_CHD_META_ENTRIES = 64
MAX_CHD_META_PAYLOAD_BYTES = 1024
MAX_NESTED_LOVE_BYTES = 64 * (1 << 20)
MAX_NESTED_CMX_BYTES = 64 * (1 << 20)
MAX_ARCADE_ROM_FILE_BYTES = 64 * (1 << 20)
MAX_PS1_CD_BYTES = 850 * (1 << 20)

ZIP_MAGIC = b"PK\x03\x04"
INES_MAGIC = b"NES\x1a"
SWF_MAGICS = (b"FWS", b"CWS", b"ZWS")
GDPC_MAGIC = b"GDPC"
N64_MAGIC_Z64 = b"\x80\x37\x12\x40"
N64_MAGIC_V64 = b"\x37\x80\x40\x12"
N64_MAGIC_N64 = b"\x40\x12\x37\x80"
CHD_MAGIC = b"MComprHD"
PBP_MAGIC = b"\x00PBP"
GAMECUBE_MAGIC = b"\xc2\x33\x9f\x3d"
WII_MAGIC = b"\x5d\x1c\x9e\xa3"

_MULTI_FILE_ONLY_EXTS = frozenset((".cue", ".gdi", ".m3u", ".scummvm", ".conf"))
_MULTI_FILE_REASON = "Multi-file game — drop all files together as a single .zip archive."

_DISC_SHEET_EXTS = frozenset((".cue", ".gdi", ".m3u"))
_DISC_TRACK_EXTS = frozenset((".bin", ".img", ".iso", ".raw", ".chd", ".cdi", ".pbp"))

_DREAMCAST_HINT_RE = re.compile(r"(^|[^a-z0-9])(dreamcast|dc|gdi)([^a-z0-9]|$)", re.I)
_UNSUPPORTED_DISC_NAME_HINTS = (
    (re.compile(r"(^|[^a-z0-9])(sega[\s_-]?saturn|segasaturn|saturn)([^a-z0-9]|$)", re.I),
     "Sega Saturn disc images are not supported on Couchmix."),
    (re.compile(r"(^|[^a-z0-9])(sega[\s_-]?cd|segacd|mega[\s_-]?cd|megacd)([^a-z0-9]|$)", re.I),
     "Sega CD disc images are not supported on Couchmix."),
    (re.compile(r"(^|[^a-z0-9])(ps2|playstation[\s_-]?2)([^a-z0-9]|$)", re.I),
     "PlayStation 2 disc images are not supported on Couchmix."),
    (re.compile(r"(^|[^a-z0-9])(psp|playstation[\s_-]?portable)([^a-z0-9]|$)", re.I),
     "PlayStation Portable (PSP) disc images are not supported on Couchmix."),
    (re.compile(r"(^|[^a-z0-9])(gamecube|ngc)([^a-z0-9]|$)", re.I),
     "GameCube disc images are not supported on Couchmix."),
    (re.compile(r"(^|[^a-z0-9])(wii)([^a-z0-9]|$)", re.I),
     "Wii disc images are not supported on Couchmix."),
)
_CUE_FILE_RE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', re.I | re.M)

LIBRETRO_THUMBNAIL_SYSTEMS = {
    "libretro-gb": "Nintendo - Game Boy",
    "libretro-gbc": "Nintendo - Game Boy Color",
    "libretro-gba": "Nintendo - Game Boy Advance",
    "libretro-nes": "Nintendo - Nintendo Entertainment System",
    "libretro-snes": "Nintendo - Super Nintendo Entertainment System",
    "libretro-genesis": "Sega - Mega Drive - Genesis",
    "libretro-arcade": "FBNeo - Arcade Games",
    "libretro-ps1": "Sony - PlayStation",
    "libretro-n64": "Nintendo - Nintendo 64",
    "libretro-dreamcast": "Sega - Dreamcast",
}

_THUMBNAIL_BAD_CHARS = re.compile(r'[&*/:`<>?\\|"]')

_UNSUPPORTED_REASONS = {
    ".exe": "Windows executables (.exe) are not supported on Couchmix",
    ".msi": "Windows installers (.msi) are not supported on Couchmix",
    ".bat": "Windows batch scripts (.bat) are not supported on Couchmix",
    ".cmd": "Windows scripts (.cmd) are not supported on Couchmix",
    ".dmg": "macOS disk images (.dmg) are not supported on Couchmix",
    ".pkg": "macOS installers (.pkg) are not supported on Couchmix",
    ".app": "macOS applications (.app) are not supported on Couchmix",
    ".apk": "Android packages (.apk) are not supported on Couchmix",
    ".ipa": "iOS packages (.ipa) are not supported on Couchmix",
    ".deb": "Linux .deb packages are not supported as game drops",
    ".rpm": "Linux .rpm packages are not supported as game drops",
    ".appimage": "Desktop AppImages are not supported on Couchmix",
    ".flatpak": "Desktop Flatpak bundles are not supported on Couchmix",
    ".snap": "Desktop Snap packages are not supported on Couchmix",
    ".p8": "Raw PICO-8 cartridges (.p8) are not supported (export as HTML5 .zip instead)",
    ".p8.png": "Raw PICO-8 cartridges (.p8.png) are not supported (export as HTML5 .zip instead)",
    ".32x": "Sega 32X is not supported on Couchmix.",
}

_DOC_OR_MEDIA_EXTS = frozenset((
    ".txt", ".pdf", ".epub", ".doc", ".docx", ".rtf", ".csv", ".json", ".xml",
    ".yaml", ".yml", ".ini", ".cfg", ".log", ".html", ".htm", ".css", ".js",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico",
    ".mp3", ".ogg", ".wav", ".flac", ".aac", ".m4a", ".mp4", ".mkv", ".avi",
    ".mov", ".webm", ".py", ".sh", ".c", ".h", ".cpp", ".rs", ".go", ".dll",
    ".so", ".dylib", ".class", ".jar",
))

_ARCADE_BAD_EXTS = frozenset((
    ".exe", ".com", ".bat", ".cmd", ".html", ".htm", ".pck", ".lua",
    ".scummvm", ".a26", ".a52", ".a78", ".d64", ".c64", ".t64", ".g64",
    ".000", ".001", ".la0", ".la1", ".la2", ".lfl", ".dnr", ".dsk",
    ".sou", ".bun", ".lab", ".32x", ".iso", ".cue", ".gdi", ".cdi",
    ".chd", ".m3u", ".pbp", ".dosz", ".conf", ".wad",
))

# Real MAME/FBNeo arcade ROM dump extensions:
#   - Named chip dumps: .rom, .bin, .prg, .chr, .epr, .mpr, .sfix, .sp1, .sm1, .lo, .pal, .jed, .key
#   - Indexed chips: .u1-.u999, .ic1-.ic999, .ep1-.ep999, .p1, .s1, .c1, .v1, .m1
#   - PCB grid positions (Pac-Man, Galaga, SF2, etc.): .6e, .3p, .11e, .4a, .5n
#   - Two-digit numbered ROM dumps: .01-.99 (excluding 3-digit ScummVM .000/.001)
_ARCADE_ROM_EXT_RE = re.compile(
    r"^\.(?:"
    r"rom|bin|prg|chr|epr|mpr|sfix|sp1|sm1|lo|pal|jed|key"
    r"|(?:v|c|p|s|m|u|ic|ep)\d{1,3}"
    r"|\d{1,2}[a-z]{1,2}"
    r"|(?:0[1-9]|[1-9]\d)"
    r")$",
    re.I,
)

_COMPOUND_EXTS = (
    ".p8.png",
    ".cmx.zip", ".gba.zip", ".gbc.zip", ".gb.zip", ".nes.zip",
    ".sfc.zip", ".smc.zip", ".md.zip", ".gen.zip", ".smd.zip",
    ".fba.zip", ".tic.zip", ".love.zip", ".swf.zip", ".pck.zip",
    ".z64.zip", ".n64.zip", ".v64.zip",
    ".chd.zip", ".pbp.zip", ".cue.zip", ".m3u.zip", ".iso.zip",
    ".cdi.zip", ".gdi.zip", ".scummvm.zip", ".dosz.zip", ".conf.zip",
    ".32x.zip",
)

_LOVE_TITLE_PATTERNS = (
    re.compile(r'\bt\.window\.title\s*=\s*"([^"\r\n]{1,120})"'),
    re.compile(r"\bt\.window\.title\s*=\s*'([^'\r\n]{1,120})'"),
    re.compile(r'\bt\.title\s*=\s*"([^"\r\n]{1,120})"'),
    re.compile(r"\bt\.title\s*=\s*'([^'\r\n]{1,120})'"),
)


def _clean_title(raw, fallback="Untitled game"):
    if isinstance(raw, bytes):
        raw = raw.split(b"\x00", 1)[0]
        cleaned = bytes(b if 0x20 <= b <= 0x7E else 0x20 for b in raw).decode("ascii", "ignore")
    elif isinstance(raw, str):
        cleaned = raw
    else:
        cleaned = ""
    text = urls.display_text(cleaned, 100)
    return text or fallback


def _stem_title(filename):
    base = os.path.basename(filename or "")
    low = base.lower()
    for cext in _COMPOUND_EXTS:
        if low.endswith(cext):
            base = base[: -len(cext)]
            break
    else:
        if "." in base:
            base = base.rsplit(".", 1)[0]
    base = base.replace("_", " ")
    return _clean_title(base, fallback="Untitled game")


def _split_ext(filename):
    base = os.path.basename(filename or "").lower()
    if base.endswith(".p8.png"):
        return ".p8.png"
    _, ext = os.path.splitext(base)
    return ext


def _is_printable_ascii(data):
    if not data:
        return False
    printable = sum(1 for b in data if 0x20 <= b <= 0x7E)
    alnum = sum(1 for b in data if (0x30 <= b <= 0x39) or (0x41 <= b <= 0x5A) or (0x61 <= b <= 0x7A))
    return printable >= len(data) * 0.85 and alnum >= 2


def detect_godot_pck_version(head_bytes):
    """Parse Godot GDPC binary pack header.

    Format: 4-byte magic `GDPC`, followed by little-endian uint32:
      (format_version, ver_major, ver_minor, ver_patch).
    Returns `("godot-4", (4, ver_minor, ver_patch))` for Godot 4,
    `(None, (ver_major, ver_minor, ver_patch))` for unsupported versions
    (including Godot 3 — Couchmix's jail is Wayland-only), or `(None, None)`.
    """
    if not isinstance(head_bytes, (bytes, bytearray, memoryview)) or len(head_bytes) < 20:
        return None, None
    if bytes(head_bytes[:4]) != GDPC_MAGIC:
        return None, None
    _fmt_ver, major, minor, patch = struct.unpack_from("<IIII", head_bytes, 4)
    if major == 4:
        return "godot-4", (major, minor, patch)
    return None, (major, minor, patch)


def lookup_cover_url(adapter, title, crc32=None):
    """Build a Libretro Thumbnails boxart URL for a retro adapter, or None.

    Pure offline URL builder (no network requests). `crc32` is accepted for
    interface compatibility with future hash-based lookups.
    """
    del crc32  # reserved for future DAT/CRC lookup
    system = LIBRETRO_THUMBNAIL_SYSTEMS.get(adapter)
    if not system or not isinstance(title, str):
        return None
    cleaned = urls.display_text(title, 120)
    if not cleaned or cleaned.lower() == "untitled game":
        return None
    sanitized = _THUMBNAIL_BAD_CHARS.sub("_", cleaned).strip()
    if not sanitized:
        return None
    sys_q = urllib.parse.quote(system, safe="")
    name_q = urllib.parse.quote(f"{sanitized}.png", safe="")
    return f"https://thumbnails.libretro.com/{sys_q}/Named_Boxarts/{name_q}"


def _hash_file(path):
    h_sha256 = hashlib.sha256()
    h_md5 = hashlib.md5()
    crc = 0
    total = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(HASH_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            h_sha256.update(chunk)
            h_md5.update(chunk)
            crc = zlib.crc32(chunk, crc)
    return {
        "sha256": h_sha256.hexdigest(),
        "crc32": f"{crc & 0xFFFFFFFF:08X}",
        "md5": h_md5.hexdigest(),
        "size": total,
    }


def _read_head(path, limit):
    with open(path, "rb") as f:
        return f.read(limit)


def _base_result(hashes, fallback_title):
    return {
        "supported": False,
        "reason": None,
        "runtime": None,
        "adapter": None,
        "label": None,
        "title": fallback_title,
        "creator": None,
        "players": 1,
        "sha256": hashes["sha256"],
        "crc32": hashes["crc32"],
        "md5": hashes["md5"],
        "size": hashes["size"],
        "wrapped_zip": False,
        "cover_url": None,
        "keymap": None,
        "godot_version": None,
        "cover": None,
    }


# ─── binary ROM / format parsers ──────────────────────────────────────────

def _parse_gb(head, ext, fallback_title, crc32):
    cgb_flag = head[0x0143] if len(head) > 0x0143 else 0
    is_gbc = (ext == ".gbc") or (cgb_flag in (0x80, 0xC0))
    title = fallback_title
    if len(head) >= 0x0144:
        raw_title = head[0x0134:0x0143] if is_gbc else head[0x0134:0x0144]
        raw_title = raw_title.split(b"\x00", 1)[0].rstrip(b" \x00")
        if _is_printable_ascii(raw_title):
            title = _clean_title(raw_title, fallback=fallback_title)
    adapter = "libretro-gbc" if is_gbc else "libretro-gb"
    label = "GBC" if is_gbc else "GB"
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": adapter,
        "label": label,
        "title": title,
        "cover_url": lookup_cover_url(adapter, title, crc32),
    }


def _parse_gba(head, fallback_title, crc32):
    title = fallback_title
    game_code = None
    if len(head) >= 0x00B0:
        raw_title = head[0x00A0:0x00AC].split(b"\x00", 1)[0].rstrip(b" \x00")
        if _is_printable_ascii(raw_title):
            title = _clean_title(raw_title, fallback=fallback_title)
        raw_code = head[0x00AC:0x00B0]
        if len(raw_code) == 4 and all(
            (0x30 <= b <= 0x39) or (0x41 <= b <= 0x5A) or (0x61 <= b <= 0x7A) for b in raw_code
        ):
            game_code = raw_code.decode("ascii")
    out = {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-gba",
        "label": "GBA",
        "title": title,
        "cover_url": lookup_cover_url("libretro-gba", title, crc32),
    }
    if game_code is not None:
        out["game_code"] = game_code
    return out


def _parse_nes(head, fallback_title, crc32):
    if len(head) < 4 or head[:4] != INES_MAGIC:
        return {
            "supported": False,
            "reason": "Not a valid iNES ROM (missing NES\\x1a header)",
        }
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-nes",
        "label": "NES",
        "title": fallback_title,
        "cover_url": lookup_cover_url("libretro-nes", fallback_title, crc32),
    }


def _score_snes_header(head, offset, is_hirom):
    if len(head) < offset + 32:
        return -1, None
    blk = head[offset: offset + 32]
    raw_title = blk[0:21]
    raw_stripped = raw_title.split(b"\x00", 1)[0].rstrip(b" \x00")
    if not raw_stripped or not _is_printable_ascii(raw_stripped):
        return -1, None
    score = len(raw_stripped)
    map_mode = blk[21]
    if (map_mode & 0x01) == (1 if is_hirom else 0):
        score += 3
    complement, checksum = struct.unpack_from("<HH", blk, 28)
    if (complement ^ checksum) == 0xFFFF and (complement != 0 or checksum != 0):
        score += 20
    return score, _clean_title(raw_stripped)


def _parse_snes(head, total_size, fallback_title, crc32):
    copier = 512 if (total_size >= 512 and total_size % 1024 == 512) else 0
    best_score = -1
    best_title = None
    for base in (copier, 0) if copier else (0,):
        for offset, is_hirom in ((base + 0x7FC0, False), (base + 0xFFC0, True)):
            score, cand = _score_snes_header(head, offset, is_hirom)
            if score > best_score and cand:
                best_score = score
                best_title = cand
    title = best_title or fallback_title
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-snes",
        "label": "SNES",
        "title": title,
        "cover_url": lookup_cover_url("libretro-snes", title, crc32),
    }


def _parse_genesis(head, ext, fallback_title, crc32):
    # Detect Sega 32X ROMs explicitly before accepting SEGA header as Genesis
    if ext == ".32x" or (len(head) >= 0x110 and b"SEGA 32X" in head[0x100:0x110]):
        return {
            "supported": False,
            "reason": "Sega 32X is not supported on Couchmix.",
        }
    has_sega = len(head) >= 0x110 and b"SEGA" in head[0x100:0x110]
    has_smd_header = ext == ".smd" and len(head) >= 10 and head[8:10] == b"\xaa\xbb"
    if not has_sega and not has_smd_header:
        if ext == ".md":
            return {
                "supported": False,
                "reason": "Markdown/text file (.md), not a Sega Genesis/Mega Drive ROM",
            }
        return {
            "supported": False,
            "reason": "Not a valid Sega Genesis/Mega Drive ROM (missing SEGA header at 0x100)",
        }
    title = fallback_title
    if has_sega and len(head) >= 0x180:
        overseas = head[0x150:0x180].split(b"\x00", 1)[0].strip()
        domestic = head[0x120:0x150].split(b"\x00", 1)[0].strip()
        if _is_printable_ascii(overseas):
            title = _clean_title(overseas, fallback=fallback_title)
        elif _is_printable_ascii(domestic):
            title = _clean_title(domestic, fallback=fallback_title)
    elif has_sega and len(head) >= 0x150:
        domestic = head[0x120:0x150].split(b"\x00", 1)[0].strip()
        if _is_printable_ascii(domestic):
            title = _clean_title(domestic, fallback=fallback_title)
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-genesis",
        "label": "Genesis",
        "title": title,
        "cover_url": lookup_cover_url("libretro-genesis", title, crc32),
    }


def _parse_swf(head, fallback_title):
    if len(head) < 8 or head[:3] not in SWF_MAGICS:
        return {
            "supported": False,
            "reason": "Not a valid Flash SWF file (expected FWS, CWS, or ZWS header)",
        }
    return {
        "supported": True,
        "runtime": "couchmix-ruffle",
        "adapter": "ruffle-swf",
        "label": "Flash",
        "title": fallback_title,
        "keymap": "arrows-space",
    }


def _parse_pck(head, fallback_title):
    adapter, ver = detect_godot_pck_version(head)
    if ver is None:
        return {
            "supported": False,
            "reason": "Not a valid Godot .pck file (missing GDPC header)",
        }
    if adapter is None:
        return {
            "supported": False,
            "reason": f"Unsupported Godot version {ver[0]}.{ver[1]}.{ver[2]} (only Godot 4 is supported on Couchmix's Wayland runtime)",
            "godot_version": list(ver),
        }
    return {
        "supported": True,
        "runtime": "couchmix-godot",
        "adapter": "godot-4",
        "label": "Godot 4",
        "title": fallback_title,
        "godot_version": list(ver),
    }


def _normalize_n64_header(head):
    """Detect N64 ROM byte order and normalize header bytes to big-endian `.z64` order."""
    if len(head) < 4:
        return None, None
    magic = head[:4]
    if magic == N64_MAGIC_Z64:
        return "z64", bytes(head)
    if magic == N64_MAGIC_V64:
        n = len(head) & ~1
        out = bytearray(head)
        out[0:n:2] = head[1:n:2]
        out[1:n:2] = head[0:n:2]
        return "v64", bytes(out)
    if magic == N64_MAGIC_N64:
        n = len(head) & ~3
        out = bytearray(head)
        out[0:n:4] = head[3:n:4]
        out[1:n:4] = head[2:n:4]
        out[2:n:4] = head[1:n:4]
        out[3:n:4] = head[0:n:4]
        return "n64", bytes(out)
    return None, None


def _parse_n64(head, fallback_title, crc32):
    fmt, norm = _normalize_n64_header(head)
    if fmt is None:
        return {
            "supported": False,
            "reason": "Not a valid Nintendo 64 ROM (missing N64 magic header)",
        }
    title = fallback_title
    if len(norm) >= 0x34:
        raw_title = norm[0x20:0x34].split(b"\x00", 1)[0].rstrip(b" \x00")
        if _is_printable_ascii(raw_title):
            title = _clean_title(raw_title, fallback=fallback_title)
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-n64",
        "label": "N64",
        "title": title,
        "cover_url": lookup_cover_url("libretro-n64", title, crc32),
    }


# ─── disc image (ISO / CHD / CUE / GDI) system detection ──────────────────

def _unsupported_disc_reason_from_name(name_hint):
    base = os.path.basename(name_hint or "")
    for pat, reason in _UNSUPPORTED_DISC_NAME_HINTS:
        if pat.search(base):
            return reason
    return None


def _detect_disc_header_system(buf, total_size=0):
    """Inspect disc image header/PVD bytes and classify system.

    Returns one of:
      - `("libretro-ps1", None)`
      - `("libretro-dreamcast", None)`
      - `(None, refusal_reason)` when an unsupported system is recognized
      - `(None, None)` when no recognizable disc header was found in `buf`
    """
    if not buf:
        return None, None

    # 1. GameCube / Wii disc magic at offsets 0x1C / 0x18
    if len(buf) >= 0x20 and buf[0x1C:0x20] == GAMECUBE_MAGIC:
        return None, "GameCube disc images are not supported on Couchmix."
    if len(buf) >= 0x1C and buf[0x18:0x1C] == WII_MAGIC:
        return None, "Wii disc images are not supported on Couchmix."

    # 2. Sector 0 boot / IP.BIN magic (both 2048-byte ISO and 2352-byte raw tracks)
    sec0 = buf[:512]
    if b"SEGA SEGAKATANA" in sec0:
        return "libretro-dreamcast", None
    if b"SEGA SEGASATURN" in sec0:
        return None, "Sega Saturn disc images are not supported on Couchmix."
    if b"SEGADISCSYSTEM" in sec0 or b"SEGA DISCSYSTEM" in sec0:
        return None, "Sega CD disc images are not supported on Couchmix."

    # 3. ISO9660 Primary Volume Descriptor at sector 16:
    #    - 0x8000 (2048-byte cooked ISO)
    #    - 0x9318 (2352-byte raw Mode 2 Form 1, standard PS1)
    #    - 0x9310 (2352-byte raw Mode 1)
    for pvd_off, sector_stride in ((0x8000, 2048), (0x9318, 2352), (0x9310, 2352)):
        if len(buf) < pvd_off + 0x50:
            continue
        if buf[pvd_off: pvd_off + 6] != b"\x01CD001":
            continue
        pvd = buf[pvd_off: min(len(buf), pvd_off + 2048)]
        sys_id = pvd[0x08:0x28].upper()
        pvd_up = pvd.upper()

        # Check subsequent descriptor sector for UDF (DVD / PS2)
        next_off = pvd_off + sector_stride
        next_sec = buf[next_off: min(len(buf), next_off + 64)] if len(buf) > next_off else b""
        has_udf = (b"BEA01" in next_sec) or (b"NSR02" in next_sec) or (b"NSR03" in next_sec)

        if b"PLAYSTATION 2" in sys_id or b"PLAYSTATION 2" in pvd_up or b"BOOT2" in pvd_up:
            return None, "PlayStation 2 disc images are not supported on Couchmix."
        if b"PSP GAME" in sys_id or b"PSP GAME" in pvd_up or b"UMD_DATA" in pvd_up:
            return None, "PlayStation Portable (PSP) disc images are not supported on Couchmix."
        if b"SEGA SEGAKATANA" in pvd_up:
            return "libretro-dreamcast", None
        if b"SEGA SEGASATURN" in pvd_up:
            return None, "Sega Saturn disc images are not supported on Couchmix."
        if b"SEGADISCSYSTEM" in pvd_up or b"SEGA DISCSYSTEM" in pvd_up:
            return None, "Sega CD disc images are not supported on Couchmix."
        if b"PLAYSTATION" in sys_id:
            if has_udf or (total_size and total_size > MAX_PS1_CD_BYTES):
                return None, "PlayStation 2 disc images are not supported on Couchmix."
            return "libretro-ps1", None
        # Recognized ISO9660 PVD, but for a non-PS1 / non-Dreamcast system
        if has_udf:
            return None, "DVD / UDF disc images are not supported on Couchmix."
        return None, "Unsupported ISO9660 disc image (only PlayStation 1 and Dreamcast discs are supported)."

    # 4. Raw PS1 license sector fallback (sector 4)
    if b"Sony Computer Entertainment" in buf:
        return "libretro-ps1", None

    return None, None


def _parse_iso(head, total_size, fallback_title, crc32):
    adapter, refusal = _detect_disc_header_system(head, total_size=total_size)
    if refusal:
        return {"supported": False, "reason": refusal}
    if adapter == "libretro-dreamcast":
        return {
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-dreamcast",
            "label": "Dreamcast",
            "title": fallback_title,
            "cover_url": lookup_cover_url("libretro-dreamcast", fallback_title, crc32),
        }
    if adapter == "libretro-ps1":
        return {
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-ps1",
            "label": "PS1",
            "title": fallback_title,
            "cover_url": lookup_cover_url("libretro-ps1", fallback_title, crc32),
        }
    return {
        "supported": False,
        "reason": "Unrecognized .iso disc image (missing PlayStation 1 or Dreamcast disc header).",
    }


def _read_at(src, offset, length):
    if offset < 0 or length <= 0:
        return b""
    if isinstance(src, (bytes, bytearray, memoryview)):
        if offset >= len(src):
            return b""
        return bytes(src[offset: offset + length])
    try:
        src.seek(offset)
        return src.read(length)
    except OSError:
        return b""


def _inspect_chd_metadata(src):
    """Read CHD v3/v4/v5 header and walk metadata linked list safely.

    Returns `(version, tags_and_payloads, uncompressed_data_offset)` where
    `tags_and_payloads` is a list of `(tag_bytes, payload_bytes)`.
    """
    hdr = _read_at(src, 0, 128)
    if len(hdr) < 16 or hdr[:len(CHD_MAGIC)] != CHD_MAGIC:
        return None, [], None
    header_len, version = struct.unpack_from(">II", hdr, 8)
    metaoffset = 0
    uncompressed_off = None

    if version == 5 and len(hdr) >= 0x40:
        compressors = hdr[0x10:0x20]
        metaoffset = struct.unpack_from(">Q", hdr, 0x30)[0]
        if compressors == b"\x00" * 16:
            uncompressed_off = header_len if header_len >= 124 else 124
    elif version in (3, 4) and len(hdr) >= 0x2C:
        compression = struct.unpack_from(">I", hdr, 0x14)[0]
        metaoffset = struct.unpack_from(">Q", hdr, 0x24)[0]
        if compression == 0:
            uncompressed_off = header_len if header_len >= 108 else 108

    entries = []
    seen_offsets = set()
    off = metaoffset
    while off and len(entries) < MAX_CHD_META_ENTRIES:
        if off in seen_offsets:
            break
        seen_offsets.add(off)
        mhdr = _read_at(src, off, 16)
        if len(mhdr) < 16:
            break
        tag = mhdr[0:4]
        length = (mhdr[5] << 16) | (mhdr[6] << 8) | mhdr[7]
        next_off = struct.unpack_from(">Q", mhdr, 8)[0]
        payload = _read_at(src, off + 16, min(length, MAX_CHD_META_PAYLOAD_BYTES)) if length > 0 else b""
        entries.append((tag, payload))
        off = next_off

    return version, entries, uncompressed_off


def _parse_chd(src, name_hint, fallback_title, crc32):
    head = _read_at(src, 0, 16)
    if len(head) < len(CHD_MAGIC) or head[:len(CHD_MAGIC)] != CHD_MAGIC:
        return {
            "supported": False,
            "reason": "Not a valid CHD disc image (missing MComprHD header)",
        }

    _version, meta_entries, uncompressed_off = _inspect_chd_metadata(src)

    is_gdrom = False
    has_cd_tag = False
    for tag, payload in meta_entries:
        tag_up = tag.upper()
        pay_up = payload.upper()
        if tag_up in (b"DVD ", b"CHDV"):
            return {
                "supported": False,
                "reason": "DVD CHD disc images (e.g. PlayStation 2) are not supported on Couchmix.",
            }
        if tag_up == b"GDDD":
            return {
                "supported": False,
                "reason": "Hard disk CHD images are not supported on Couchmix.",
            }
        if b"SEGA SEGASATURN" in pay_up:
            return {"supported": False, "reason": "Sega Saturn disc images are not supported on Couchmix."}
        if b"SEGADISCSYSTEM" in pay_up or b"SEGA DISCSYSTEM" in pay_up:
            return {"supported": False, "reason": "Sega CD disc images are not supported on Couchmix."}
        if b"PLAYSTATION 2" in pay_up:
            return {"supported": False, "reason": "PlayStation 2 disc images are not supported on Couchmix."}
        if b"PSP GAME" in pay_up:
            return {"supported": False, "reason": "PlayStation Portable (PSP) disc images are not supported on Couchmix."}

        if tag_up in (b"CHGD", b"CHGT", b"GDTR", b"GDI ") or b"GDROM" in pay_up or b"GD-ROM" in pay_up or b"SEGA SEGAKATANA" in pay_up:
            is_gdrom = True
        elif tag_up in (b"CHTR", b"CHT2", b"CDTR", b"CDXA"):
            has_cd_tag = True

    if is_gdrom:
        return {
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-dreamcast",
            "label": "Dreamcast",
            "title": fallback_title,
            "cover_url": lookup_cover_url("libretro-dreamcast", fallback_title, crc32),
        }

    # For uncompressed CHDs, peek disc header bytes to detect Dreamcast/PS1/Saturn/Sega CD/PS2/PSP
    if uncompressed_off is not None:
        raw_disc = _read_at(src, uncompressed_off, MAX_ISO_PEEK_BYTES)
        hdr_adapter, hdr_refusal = _detect_disc_header_system(raw_disc)
        if hdr_refusal:
            return {"supported": False, "reason": hdr_refusal}
        if hdr_adapter == "libretro-dreamcast":
            return {
                "supported": True,
                "runtime": "couchmix-libretro",
                "adapter": "libretro-dreamcast",
                "label": "Dreamcast",
                "title": fallback_title,
                "cover_url": lookup_cover_url("libretro-dreamcast", fallback_title, crc32),
            }
        if hdr_adapter == "libretro-ps1":
            return {
                "supported": True,
                "runtime": "couchmix-libretro",
                "adapter": "libretro-ps1",
                "label": "PS1",
                "title": fallback_title,
                "cover_url": lookup_cover_url("libretro-ps1", fallback_title, crc32),
            }
        # Fallback signature scan when uncompressed hunk map shifts sector 0
        raw_up = raw_disc.upper()
        if b"SEGA SEGASATURN" in raw_up:
            return {"supported": False, "reason": "Sega Saturn disc images are not supported on Couchmix."}
        if b"SEGADISCSYSTEM" in raw_up or b"SEGA DISCSYSTEM" in raw_up:
            return {"supported": False, "reason": "Sega CD disc images are not supported on Couchmix."}
        if b"PLAYSTATION 2" in raw_up:
            return {"supported": False, "reason": "PlayStation 2 disc images are not supported on Couchmix."}
        if b"PSP GAME" in raw_up:
            return {"supported": False, "reason": "PlayStation Portable (PSP) disc images are not supported on Couchmix."}
        if b"SEGA SEGAKATANA" in raw_up:
            return {
                "supported": True,
                "runtime": "couchmix-libretro",
                "adapter": "libretro-dreamcast",
                "label": "Dreamcast",
                "title": fallback_title,
                "cover_url": lookup_cover_url("libretro-dreamcast", fallback_title, crc32),
            }

    # Check filename hints for unsupported disc systems (Saturn, Sega CD, PS2, PSP, GameCube, Wii)
    name_refusal = _unsupported_disc_reason_from_name(name_hint)
    if name_refusal:
        return {"supported": False, "reason": name_refusal}

    is_dc = bool(_DREAMCAST_HINT_RE.search(os.path.basename(name_hint or "")))
    adapter = "libretro-dreamcast" if is_dc else "libretro-ps1"
    label = "Dreamcast" if is_dc else "PS1"
    del has_cd_tag
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": adapter,
        "label": label,
        "title": fallback_title,
        "cover_url": lookup_cover_url(adapter, fallback_title, crc32),
    }


def _parse_pbp(head, fallback_title, crc32):
    if len(head) < len(PBP_MAGIC) or head[:len(PBP_MAGIC)] != PBP_MAGIC:
        return {
            "supported": False,
            "reason": "Not a valid PS1 PBP image (missing \\x00PBP header)",
        }
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-ps1",
        "label": "PS1",
        "title": fallback_title,
        "cover_url": lookup_cover_url("libretro-ps1", fallback_title, crc32),
    }


def _parse_dosz(path, fallback_title):
    try:
        z, _infos = _safe_open_zip(path)
    except ValueError as e:
        return {
            "supported": False,
            "reason": f"Not a valid DOSBox .dosz archive: {e}",
        }
    z.close()
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-dosbox",
        "label": "DOS",
        "title": fallback_title,
    }


def _is_dos_mz_exe(head):
    """Return True if `head` is a DOS MZ executable WITHOUT a Windows PE/NE header.

    Requires at least a 28-byte DOS MZ header (`IMAGE_DOS_HEADER`) so tiny
    non-DOS stubs or Windows PE executables are rejected cleanly.
    """
    if not isinstance(head, (bytes, bytearray, memoryview)) or len(head) < 28:
        return False
    if head[:2] not in (b"MZ", b"ZM"):
        return False
    if len(head) >= 0x40:
        e_lfanew = struct.unpack_from("<I", head, 0x3C)[0]
        if 0x40 <= e_lfanew <= len(head) - 4:
            if head[e_lfanew: e_lfanew + 4] == b"PE\x00\x00":
                return False
        if 0x40 <= e_lfanew <= len(head) - 2:
            if head[e_lfanew: e_lfanew + 2] == b"NE":
                return False
    return True


# ─── zip-bomb safe ZIP inspection ─────────────────────────────────────────

def _safe_open_zip(file_obj_or_path):
    """Safely validate zip central directory caps before constructing ZipFile.

    Returns `(ZipFile, list[ZipInfo])` or raises `ValueError(reason)`.
    """
    close_after = False
    if isinstance(file_obj_or_path, (str, os.PathLike)):
        f = open(file_obj_or_path, "rb")
        close_after = True
    else:
        f = file_obj_or_path
        f.seek(0)
    try:
        head = f.read(4)
        if head != ZIP_MAGIC and head != b"PK\x05\x06":
            raise ValueError("Archive is not a valid ZIP file")
        try:
            end = zipfile._EndRecData(f)
        except OSError:
            end = None
        if not end:
            raise ValueError("ZIP archive is damaged (missing central directory)")
        size_cd = end[zipfile._ECD_SIZE]
        if size_cd > MAX_ZIP_DIR_BYTES:
            raise ValueError("ZIP central directory exceeds safety limit")
        if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
            start = end[zipfile._ECD_OFFSET]
        else:
            start = end[zipfile._ECD_LOCATION] - size_cd
        if start < 0:
            raise ValueError("ZIP central directory offset is invalid")
        f.seek(start)
        count = 0
        pos = 0
        while pos < size_cd:
            hdr = f.read(46)
            if len(hdr) < 46 or hdr[:4] != b"PK\x01\x02":
                raise ValueError("ZIP central directory header is damaged")
            name_len, extra_len, comment_len = struct.unpack_from("<HHH", hdr, 28)
            f.seek(name_len + extra_len + comment_len, os.SEEK_CUR)
            pos += 46 + name_len + extra_len + comment_len
            count += 1
            if count > MAX_ZIP_ENTRIES:
                raise ValueError(f"ZIP archive has more than {MAX_ZIP_ENTRIES} entries")
    finally:
        if close_after:
            f.close()

    try:
        if not close_after:
            file_obj_or_path.seek(0)
        z = zipfile.ZipFile(file_obj_or_path, "r")
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as e:
        raise ValueError(f"ZIP archive is damaged ({e})") from None

    infos = z.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        z.close()
        raise ValueError(f"ZIP archive has more than {MAX_ZIP_ENTRIES} entries")
    return z, infos


def _is_symlink_info(info):
    return stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK


def _bounded_zip_read(z, info, max_bytes):
    if info.flag_bits & 0x1:
        raise ValueError(f"ZIP entry {info.filename!r} is encrypted")
    if _is_symlink_info(info):
        raise ValueError(f"ZIP entry {info.filename!r} is a symlink")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ValueError(f"ZIP entry {info.filename!r} uses unsupported compression ({info.compress_type})")
    try:
        with z.open(info, "r") as f:
            return f.read(max_bytes)
    except (
        zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error,
        NotImplementedError, RuntimeError, lzma.LZMAError,
    ) as e:
        raise ValueError(f"ZIP entry {info.filename!r} cannot be read ({e})") from None


def _parse_cmx_zip(file_obj_or_path, fallback_title):
    try:
        z, infos = _safe_open_zip(file_obj_or_path)
    except ValueError as e:
        return {"supported": False, "reason": f"Invalid .cmx cartridge: {e}"}
    try:
        files = {i.filename: i for i in infos if not i.filename.endswith("/")}
        man_info = files.get("manifest.json")
        if man_info is None:
            return {"supported": False, "reason": "Invalid .cmx cartridge: missing manifest.json"}
        if man_info.file_size > MAX_MANIFEST_BYTES:
            return {"supported": False, "reason": "Invalid .cmx cartridge: manifest.json exceeds 64 KiB"}
        raw = _bounded_zip_read(z, man_info, MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            return {"supported": False, "reason": "Invalid .cmx cartridge: manifest.json exceeds 64 KiB"}
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {"supported": False, "reason": "Invalid .cmx cartridge: manifest.json is not valid JSON"}
        if not isinstance(obj, dict):
            return {"supported": False, "reason": "Invalid .cmx cartridge: manifest.json is not an object"}
        name = _clean_title(obj.get("name"), fallback=fallback_title)
        creator_raw = obj.get("creator")
        creator = urls.display_text(creator_raw, 100) or None if isinstance(creator_raw, str) else None
        players_raw = obj.get("players", 1)
        if (isinstance(players_raw, int) and not isinstance(players_raw, bool) and 1 <= players_raw <= 8):
            players = players_raw
        elif isinstance(players_raw, float) and players_raw.is_integer() and 1 <= players_raw <= 8:
            players = int(players_raw)
        else:
            players = 1
        cover_raw = obj.get("cover")
        cover = None
        if isinstance(cover_raw, str) and cover_raw in files and ".." not in cover_raw.split("/"):
            cover = cover_raw
        return {
            "supported": True,
            "runtime": "couchmix-1",
            "adapter": None,
            "label": "Cartridge",
            "title": name,
            "creator": creator,
            "players": players,
            "cover": cover,
        }
    except ValueError as e:
        return {"supported": False, "reason": f"Invalid .cmx cartridge: {e}"}
    finally:
        z.close()


def _extract_love_title(conf_bytes):
    text = conf_bytes.decode("utf-8", "replace")
    for pat in _LOVE_TITLE_PATTERNS:
        m = pat.search(text)
        if m:
            title = urls.display_text(m.group(1), 100)
            if title:
                return title
    return None


def _parse_love_zip(file_obj_or_path, fallback_title):
    try:
        z, infos = _safe_open_zip(file_obj_or_path)
    except ValueError as e:
        return {"supported": False, "reason": f"Invalid .love archive: {e}"}
    try:
        entries = [i for i in infos if not i.filename.endswith("/") and not i.filename.startswith("__MACOSX/")]
        main_info = None
        conf_info = None
        for info in entries:
            parts = info.filename.split("/")
            if len(parts) == 1 and parts[0].lower() == "main.lua":
                main_info = info
            elif len(parts) == 1 and parts[0].lower() == "conf.lua":
                conf_info = info
        if main_info is None:
            top_dirs = {i.filename.split("/")[0] for i in entries if "/" in i.filename}
            if len(top_dirs) == 1 and all("/" in i.filename for i in entries):
                for info in entries:
                    parts = info.filename.split("/")
                    if len(parts) == 2 and parts[1].lower() == "main.lua":
                        main_info = info
                    elif len(parts) == 2 and parts[1].lower() == "conf.lua":
                        conf_info = info
        if main_info is None:
            return {"supported": False, "reason": "Invalid .love archive: missing main.lua"}
        title = fallback_title
        if conf_info is not None and not _is_symlink_info(conf_info) and not (conf_info.flag_bits & 0x1):
            try:
                conf_data = _bounded_zip_read(z, conf_info, MAX_CONF_LUA_BYTES)
                parsed_title = _extract_love_title(conf_data)
                if parsed_title:
                    title = parsed_title
            except ValueError:
                pass
        return {
            "supported": True,
            "runtime": "couchmix-love",
            "adapter": "love",
            "label": "LÖVE",
            "title": title,
        }
    finally:
        z.close()


def _extract_sheet_refs(ext, text):
    """Extract referenced track/disc filenames from a .cue, .gdi, or .m3u sheet."""
    refs = []
    if ext == ".cue":
        for m in _CUE_FILE_RE.finditer(text):
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                refs.append(os.path.basename(ref.replace("\\", "/")))
    elif ext == ".gdi":
        for ln in text.splitlines()[1:]:
            ln = ln.strip()
            if not ln:
                continue
            m_q = re.search(r'"([^"]+)"', ln)
            if m_q:
                refs.append(os.path.basename(m_q.group(1).replace("\\", "/")))
            else:
                parts = ln.split()
                if len(parts) >= 5:
                    refs.append(os.path.basename(parts[4].replace("\\", "/")))
    elif ext == ".m3u":
        for ln in text.splitlines():
            s = ln.strip()
            if s and not s.startswith("#"):
                refs.append(os.path.basename(s.replace("\\", "/")))
    return refs


def _inspect_zip_disc_set(z, entries, sheet_entries, fallback_title, crc32):
    """Validate and classify a zipped disc set (.cue/.gdi/.m3u + track/disc files)."""
    track_entries = [
        i for i in entries
        if _split_ext(i.filename) in _DISC_TRACK_EXTS and not _is_symlink_info(i)
    ]
    if not track_entries:
        return {
            "supported": False,
            "reason": "Multi-file disc archive is missing track/disc files (.bin/.img/.iso/.raw/.chd).",
            "wrapped_zip": True,
        }

    entry_basenames_cf = {os.path.basename(i.filename).casefold() for i in entries}
    sheet_has_gdi = any(_split_ext(i.filename) == ".gdi" for i in sheet_entries)
    cue_has_dc_marker = False
    found_any_ref = False
    checked_any_refs = False

    for sh in sheet_entries:
        sh_ext = _split_ext(sh.filename)
        try:
            raw = _bounded_zip_read(z, sh, MAX_SHEET_PEEK_BYTES)
        except ValueError:
            continue
        text = raw.decode("utf-8", "replace")
        if sh_ext == ".cue":
            up = text.upper()
            if "HIGH-DENSITY AREA" in up or "SINGLE-DENSITY AREA" in up or "GD-ROM" in up:
                cue_has_dc_marker = True
        refs = _extract_sheet_refs(sh_ext, text)
        if refs:
            checked_any_refs = True
            if any(r.casefold() in entry_basenames_cf for r in refs):
                found_any_ref = True

    if checked_any_refs and not found_any_ref:
        return {
            "supported": False,
            "reason": "Disc sheet references track/disc files that are missing from the .zip archive.",
            "wrapped_zip": True,
        }

    inner_title = fallback_title if fallback_title != "Untitled game" else _stem_title(sheet_entries[0].filename)

    # 1. Explicit Dreamcast .gdi or Dreamcast Redump .cue
    if sheet_has_gdi or cue_has_dc_marker:
        return {
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-dreamcast",
            "label": "Dreamcast",
            "title": inner_title,
            "cover_url": lookup_cover_url("libretro-dreamcast", inner_title, crc32),
            "wrapped_zip": True,
        }

    # 2. Multi-disc .m3u referencing .chd entries -> inspect CHD metadata
    chd_tracks = [i for i in track_entries if _split_ext(i.filename) == ".chd"]
    if chd_tracks:
        chd_info = chd_tracks[0]
        peek_len = min(chd_info.file_size, MAX_ZIP_CHD_PEEK_BYTES) if chd_info.file_size > 0 else MAX_ZIP_CHD_PEEK_BYTES
        chd_bytes = _bounded_zip_read(z, chd_info, peek_len)
        hint = f"{fallback_title} {os.path.basename(chd_info.filename)}"
        res = _parse_chd(chd_bytes, hint, inner_title, crc32)
        res["wrapped_zip"] = True
        return res

    # 3. Sniff data tracks (.bin/.img/.iso/.raw) for Dreamcast/PS1/Saturn/Sega CD/PS2/PSP/GC/Wii
    for trk in track_entries[:4]:
        trk_ext = _split_ext(trk.filename)
        if trk_ext not in (".bin", ".img", ".iso", ".raw"):
            continue
        try:
            trk_head = _bounded_zip_read(z, trk, MAX_ISO_PEEK_BYTES)
        except ValueError:
            continue
        trk_adapter, trk_refusal = _detect_disc_header_system(trk_head, total_size=trk.file_size)
        if trk_refusal:
            return {"supported": False, "reason": trk_refusal, "wrapped_zip": True}
        if trk_adapter == "libretro-dreamcast":
            return {
                "supported": True,
                "runtime": "couchmix-libretro",
                "adapter": "libretro-dreamcast",
                "label": "Dreamcast",
                "title": inner_title,
                "cover_url": lookup_cover_url("libretro-dreamcast", inner_title, crc32),
                "wrapped_zip": True,
            }
        if trk_adapter == "libretro-ps1":
            return {
                "supported": True,
                "runtime": "couchmix-libretro",
                "adapter": "libretro-ps1",
                "label": "PS1",
                "title": inner_title,
                "cover_url": lookup_cover_url("libretro-ps1", inner_title, crc32),
                "wrapped_zip": True,
            }

    # 4. Fallback filename hint check (refuse unsupported systems, honor Dreamcast hints, else PS1)
    name_refusal = _unsupported_disc_reason_from_name(f"{fallback_title} {sheet_entries[0].filename}")
    if name_refusal:
        return {"supported": False, "reason": name_refusal, "wrapped_zip": True}
    is_dc = bool(_DREAMCAST_HINT_RE.search(f"{fallback_title} {os.path.basename(sheet_entries[0].filename)}"))
    adapter = "libretro-dreamcast" if is_dc else "libretro-ps1"
    label = "Dreamcast" if is_dc else "PS1"
    return {
        "supported": True,
        "runtime": "couchmix-libretro",
        "adapter": adapter,
        "label": label,
        "title": inner_title,
        "cover_url": lookup_cover_url(adapter, inner_title, crc32),
        "wrapped_zip": True,
    }


def _parse_generic_zip(path, fallback_title, crc32):
    try:
        z, infos = _safe_open_zip(path)
    except ValueError as e:
        return {"supported": False, "reason": f"Invalid ZIP archive: {e}"}
    try:
        entries = [
            i for i in infos
            if not i.filename.endswith("/")
            and not i.filename.startswith("__MACOSX/")
            and os.path.basename(i.filename) != ".DS_Store"
        ]
        if not entries:
            return {"supported": False, "reason": "ZIP archive is empty"}
        for i in entries:
            if i.flag_bits & 0x1:
                return {"supported": False, "reason": "Encrypted ZIP archives are not supported"}

        # 1. Godot desktop zip containing a .pck file (checked BEFORE .exe rejection,
        #    because Windows/Linux Godot desktop zips bundle an .exe/.x86_64 next to .pck).
        pck_entries = [i for i in entries if i.filename.lower().endswith(".pck") and not _is_symlink_info(i)]
        if pck_entries:
            pck_info = max(pck_entries, key=lambda x: x.file_size)
            head = _bounded_zip_read(z, pck_info, 32)
            pck_title = _stem_title(pck_info.filename) if fallback_title == "Untitled game" else fallback_title
            res = _parse_pck(head, pck_title)
            res["wrapped_zip"] = True
            return res

        # 1b. Multi-file disc sheet zip (.cue / .gdi / .m3u) — validate tracks & detect system
        #     BEFORE single-file .bin sniffing so disc tracks aren't misread as Genesis .bin.
        sheet_entries = [
            i for i in entries
            if _split_ext(i.filename) in _DISC_SHEET_EXTS and not _is_symlink_info(i)
        ]
        if sheet_entries:
            return _inspect_zip_disc_set(z, entries, sheet_entries, fallback_title, crc32)

        # 2. Compound ROM / cart / SWF / LOVE / TIC / N64 / ScummVM / DOSZ / CONF / CHD / PBP / ISO / CDI zips
        for info in entries:
            if _is_symlink_info(info):
                continue
            ext = _split_ext(info.filename)
            inner_fallback = fallback_title if fallback_title != "Untitled game" else _stem_title(info.filename)
            if ext == ".32x":
                return {
                    "supported": False,
                    "reason": "Sega 32X is not supported on Couchmix.",
                    "wrapped_zip": True,
                }
            if ext == ".cmx":
                if info.file_size <= MAX_NESTED_CMX_BYTES:
                    cmx_bytes = _bounded_zip_read(z, info, MAX_NESTED_CMX_BYTES + 1)
                    if len(cmx_bytes) <= MAX_NESTED_CMX_BYTES:
                        res = _parse_cmx_zip(io.BytesIO(cmx_bytes), inner_fallback)
                        res["wrapped_zip"] = True
                        return res
                return {
                    "supported": True,
                    "runtime": "couchmix-1",
                    "adapter": None,
                    "label": "Cartridge",
                    "title": inner_fallback,
                    "wrapped_zip": True,
                }
            if ext in (".gb", ".gbc"):
                head = _bounded_zip_read(z, info, MAX_HEADER_PEEK_BYTES)
                res = _parse_gb(head, ext, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext == ".gba":
                head = _bounded_zip_read(z, info, MAX_HEADER_PEEK_BYTES)
                res = _parse_gba(head, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext == ".nes":
                head = _bounded_zip_read(z, info, MAX_HEADER_PEEK_BYTES)
                res = _parse_nes(head, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext in (".sfc", ".smc"):
                head = _bounded_zip_read(z, info, MAX_SNES_PEEK_BYTES)
                res = _parse_snes(head, info.file_size, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext in (".md", ".gen", ".smd"):
                head = _bounded_zip_read(z, info, MAX_HEADER_PEEK_BYTES)
                res = _parse_genesis(head, ext, inner_fallback, crc32)
                if res.get("supported"):
                    res["wrapped_zip"] = True
                    return res
                if "32X" in str(res.get("reason") or "") or ext in (".gen", ".smd"):
                    res["wrapped_zip"] = True
                    return res
            if ext == ".bin" and sum(1 for e in entries if _split_ext(e.filename) == ".bin") == 1:
                # Sniff zipped Genesis / 32X .bin ROMs before falling through to arcade heuristics
                head = _bounded_zip_read(z, info, MAX_HEADER_PEEK_BYTES)
                if len(head) >= 0x110 and b"SEGA" in head[0x100:0x110]:
                    res = _parse_genesis(head, ".bin", inner_fallback, crc32)
                    res["wrapped_zip"] = True
                    return res
            if ext == ".tic":
                return {
                    "supported": True,
                    "runtime": "couchmix-tic80",
                    "adapter": "tic80",
                    "label": "TIC-80",
                    "title": inner_fallback,
                    "wrapped_zip": True,
                }
            if ext == ".swf":
                head = _bounded_zip_read(z, info, 64)
                res = _parse_swf(head, inner_fallback)
                res["wrapped_zip"] = True
                return res
            if ext == ".love":
                if info.file_size <= MAX_NESTED_LOVE_BYTES:
                    love_bytes = _bounded_zip_read(z, info, MAX_NESTED_LOVE_BYTES + 1)
                    if len(love_bytes) <= MAX_NESTED_LOVE_BYTES:
                        res = _parse_love_zip(io.BytesIO(love_bytes), inner_fallback)
                        res["wrapped_zip"] = True
                        return res
                return {
                    "supported": True,
                    "runtime": "couchmix-love",
                    "adapter": "love",
                    "label": "LÖVE",
                    "title": inner_fallback,
                    "wrapped_zip": True,
                }
            if ext == ".fba":
                return {
                    "supported": True,
                    "runtime": "couchmix-libretro",
                    "adapter": "libretro-arcade",
                    "label": "Arcade",
                    "title": inner_fallback,
                    "cover_url": lookup_cover_url("libretro-arcade", inner_fallback, crc32),
                    "wrapped_zip": True,
                }
            if ext in (".z64", ".n64", ".v64"):
                head = _bounded_zip_read(z, info, MAX_HEADER_PEEK_BYTES)
                res = _parse_n64(head, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext == ".scummvm":
                return {
                    "supported": True,
                    "runtime": "couchmix-libretro",
                    "adapter": "libretro-scummvm",
                    "label": "ScummVM",
                    "title": inner_fallback,
                    "wrapped_zip": True,
                }
            if ext == ".dosz":
                head = _bounded_zip_read(z, info, 4)
                if head not in (ZIP_MAGIC, b"PK\x05\x06"):
                    return {
                        "supported": False,
                        "reason": "Not a valid DOSBox .dosz archive: Archive is not a valid ZIP file",
                        "wrapped_zip": True,
                    }
                return {
                    "supported": True,
                    "runtime": "couchmix-libretro",
                    "adapter": "libretro-dosbox",
                    "label": "DOS",
                    "title": inner_fallback,
                    "wrapped_zip": True,
                }
            if ext == ".conf":
                return {
                    "supported": True,
                    "runtime": "couchmix-libretro",
                    "adapter": "libretro-dosbox",
                    "label": "DOS",
                    "title": inner_fallback,
                    "wrapped_zip": True,
                }
            if ext == ".chd":
                peek_len = min(info.file_size, MAX_ZIP_CHD_PEEK_BYTES) if info.file_size > 0 else MAX_ZIP_CHD_PEEK_BYTES
                chd_bytes = _bounded_zip_read(z, info, peek_len)
                hint = f"{fallback_title} {os.path.basename(info.filename)}"
                res = _parse_chd(chd_bytes, hint, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext == ".pbp":
                head = _bounded_zip_read(z, info, 64)
                res = _parse_pbp(head, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext == ".iso":
                head = _bounded_zip_read(z, info, MAX_ISO_PEEK_BYTES)
                res = _parse_iso(head, info.file_size, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext == ".cdi":
                return {
                    "supported": True,
                    "runtime": "couchmix-libretro",
                    "adapter": "libretro-dreamcast",
                    "label": "Dreamcast",
                    "title": inner_fallback,
                    "cover_url": lookup_cover_url("libretro-dreamcast", inner_fallback, crc32),
                    "wrapped_zip": True,
                }

        # 3. HTML5 web zip containing index.html (at root or inside a single top-level dir)
        for info in entries:
            parts = info.filename.split("/")
            if len(parts) <= 2 and parts[-1].lower() == "index.html":
                return {
                    "supported": True,
                    "runtime": "couchmix-web",
                    "adapter": "web-html5",
                    "label": "HTML5",
                    "title": fallback_title,
                    "wrapped_zip": True,
                }

        # 4. DOS game .zip detection BEFORE rejecting .exe/.bat as Windows executables:
        #    Peek .exe entries for a pure DOS MZ header (NO Windows PE\x00\x00 / NE header),
        #    or recognize .com / .bat DOS packages without Windows PE binaries.
        non_dos_desktop = any(
            (_split_ext(i.filename) in _UNSUPPORTED_REASONS and _split_ext(i.filename) not in (".exe", ".bat"))
            or _split_ext(i.filename) in (".dll", ".so", ".dylib")
            or any(part.lower().endswith(".app") for part in i.filename.split("/"))
            for i in entries
        )
        if not non_dos_desktop:
            exe_entries = [i for i in entries if _split_ext(i.filename) == ".exe" and not _is_symlink_info(i)]
            dos_aux_entries = [i for i in entries if _split_ext(i.filename) in (".com", ".bat") and not _is_symlink_info(i)]
            if exe_entries:
                all_dos_mz = True
                for exe_info in exe_entries[:8]:
                    head = _bounded_zip_read(z, exe_info, MAX_EXE_PEEK_BYTES)
                    if not _is_dos_mz_exe(head):
                        all_dos_mz = False
                        break
                if all_dos_mz:
                    return {
                        "supported": True,
                        "runtime": "couchmix-libretro",
                        "adapter": "libretro-dosbox",
                        "label": "DOS",
                        "title": fallback_title,
                        "wrapped_zip": True,
                    }
            elif dos_aux_entries:
                return {
                    "supported": True,
                    "runtime": "couchmix-libretro",
                    "adapter": "libretro-dosbox",
                    "label": "DOS",
                    "title": fallback_title,
                    "wrapped_zip": True,
                }

        # 5. Reject known unsupported desktop / PICO-8 archives cleanly
        for info in entries:
            ext = _split_ext(info.filename)
            if ext in _UNSUPPORTED_REASONS:
                return {"supported": False, "reason": _UNSUPPORTED_REASONS[ext]}
            if any(part.lower().endswith(".app") for part in info.filename.split("/")):
                return {"supported": False, "reason": _UNSUPPORTED_REASONS[".app"]}

        # 6. Arcade ROMset .zip (FBNeo / MAME): multiple flat binary ROM dumps
        #    (e.g. pacman.6e, gg1_1b.3p, sf2e_30g.11e, 201-p1.p1, .u1, .ic1, .epr, .01-.99)
        #    without desktop/doc/console/ScummVM files.
        all_flat = all("/" not in i.filename for i in entries)
        if all_flat and len(entries) >= 2:
            exts = [_split_ext(i.filename) for i in entries]
            has_disallowed = any(
                e in _DOC_OR_MEDIA_EXTS or e in _ARCADE_BAD_EXTS or e == ".md"
                for e in exts
            )
            within_chip_size = all(i.file_size <= MAX_ARCADE_ROM_FILE_BYTES for i in entries)
            if not has_disallowed and within_chip_size:
                if (
                    all(e == "" or _ARCADE_ROM_EXT_RE.match(e) for e in exts)
                    and any(_ARCADE_ROM_EXT_RE.match(e) for e in exts if e)
                ):
                    return {
                        "supported": True,
                        "runtime": "couchmix-libretro",
                        "adapter": "libretro-arcade",
                        "label": "Arcade",
                        "title": fallback_title,
                        "cover_url": lookup_cover_url("libretro-arcade", fallback_title, crc32),
                        "wrapped_zip": False,
                    }

        return {
            "supported": False,
            "reason": "Unsupported ZIP archive (no recognized ROM, cartridge, Godot .pck, or HTML5 index.html found)",
        }
    except ValueError as e:
        return {"supported": False, "reason": f"Invalid ZIP archive: {e}"}
    finally:
        z.close()


# ─── public entry point ───────────────────────────────────────────────────

def identify_file(path, original_name=None):
    """Identify a local file and extract metadata safely.

    Returns a normalized dict with hashes (`sha256`, `crc32`, `md5`), `size`,
    `supported`, `reason`, `runtime`, `adapter`, `label`, `title`, `creator`,
    `players`, `wrapped_zip`, `cover_url`, `keymap`, `godot_version`, `cover`.
    """
    name_hint = original_name or os.path.basename(str(path))
    fallback_title = _stem_title(name_hint)
    try:
        hashes = _hash_file(path)
    except OSError as e:
        res = _base_result({"sha256": "", "crc32": "00000000", "md5": "", "size": 0}, fallback_title)
        res["reason"] = f"Cannot read file ({e.strerror or e})"
        return res

    res = _base_result(hashes, fallback_title)
    if hashes["size"] == 0:
        res["reason"] = "File is empty"
        return res

    ext = _split_ext(name_hint)

    if ext in _UNSUPPORTED_REASONS:
        res["reason"] = _UNSUPPORTED_REASONS[ext]
        return res

    if ext in _MULTI_FILE_ONLY_EXTS:
        res["reason"] = _MULTI_FILE_REASON
        return res

    if ext == ".cmx":
        res.update(_parse_cmx_zip(path, fallback_title))
        return res

    if ext == ".love":
        res.update(_parse_love_zip(path, fallback_title))
        return res

    if ext == ".zip":
        res.update(_parse_generic_zip(path, fallback_title, hashes["crc32"]))
        return res

    if ext in (".gb", ".gbc"):
        head = _read_head(path, MAX_HEADER_PEEK_BYTES)
        res.update(_parse_gb(head, ext, fallback_title, hashes["crc32"]))
        return res

    if ext == ".gba":
        head = _read_head(path, MAX_HEADER_PEEK_BYTES)
        res.update(_parse_gba(head, fallback_title, hashes["crc32"]))
        return res

    if ext == ".nes":
        head = _read_head(path, MAX_HEADER_PEEK_BYTES)
        res.update(_parse_nes(head, fallback_title, hashes["crc32"]))
        return res

    if ext in (".sfc", ".smc"):
        head = _read_head(path, MAX_SNES_PEEK_BYTES)
        res.update(_parse_snes(head, hashes["size"], fallback_title, hashes["crc32"]))
        return res

    if ext in (".md", ".gen", ".smd"):
        head = _read_head(path, MAX_HEADER_PEEK_BYTES)
        res.update(_parse_genesis(head, ext, fallback_title, hashes["crc32"]))
        return res

    if ext == ".fba":
        res.update({
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-arcade",
            "label": "Arcade",
            "title": fallback_title,
            "cover_url": lookup_cover_url("libretro-arcade", fallback_title, hashes["crc32"]),
        })
        return res

    if ext == ".tic":
        res.update({
            "supported": True,
            "runtime": "couchmix-tic80",
            "adapter": "tic80",
            "label": "TIC-80",
            "title": fallback_title,
        })
        return res

    if ext == ".swf":
        head = _read_head(path, 64)
        res.update(_parse_swf(head, fallback_title))
        return res

    if ext == ".pck":
        head = _read_head(path, 64)
        res.update(_parse_pck(head, fallback_title))
        return res

    if ext in (".z64", ".n64", ".v64"):
        head = _read_head(path, MAX_HEADER_PEEK_BYTES)
        res.update(_parse_n64(head, fallback_title, hashes["crc32"]))
        return res

    if ext == ".chd":
        with open(path, "rb") as f:
            res.update(_parse_chd(f, name_hint, fallback_title, hashes["crc32"]))
        return res

    if ext == ".pbp":
        head = _read_head(path, 64)
        res.update(_parse_pbp(head, fallback_title, hashes["crc32"]))
        return res

    if ext == ".iso":
        head = _read_head(path, MAX_ISO_PEEK_BYTES)
        res.update(_parse_iso(head, hashes["size"], fallback_title, hashes["crc32"]))
        return res

    if ext == ".cdi":
        res.update({
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-dreamcast",
            "label": "Dreamcast",
            "title": fallback_title,
            "cover_url": lookup_cover_url("libretro-dreamcast", fallback_title, hashes["crc32"]),
        })
        return res

    if ext == ".dosz":
        res.update(_parse_dosz(path, fallback_title))
        return res

    # Fallback magic sniffing for extensionless or non-standard filenames
    head = _read_head(path, MAX_HEADER_PEEK_BYTES)
    if head[:4] == GDPC_MAGIC:
        res.update(_parse_pck(head, fallback_title))
        return res
    if len(head) >= 8 and head[:3] in SWF_MAGICS:
        res.update(_parse_swf(head, fallback_title))
        return res
    if head[:4] == INES_MAGIC:
        res.update(_parse_nes(head, fallback_title, hashes["crc32"]))
        return res
    if head[:4] in (N64_MAGIC_Z64, N64_MAGIC_V64, N64_MAGIC_N64) and ext not in _DOC_OR_MEDIA_EXTS:
        res.update(_parse_n64(head, fallback_title, hashes["crc32"]))
        return res
    if len(head) >= len(CHD_MAGIC) and head[:len(CHD_MAGIC)] == CHD_MAGIC and ext not in _DOC_OR_MEDIA_EXTS:
        with open(path, "rb") as f:
            res.update(_parse_chd(f, name_hint, fallback_title, hashes["crc32"]))
        return res
    if len(head) >= len(PBP_MAGIC) and head[:len(PBP_MAGIC)] == PBP_MAGIC and ext not in _DOC_OR_MEDIA_EXTS:
        res.update(_parse_pbp(head, fallback_title, hashes["crc32"]))
        return res
    if len(head) >= 0x110 and b"SEGA" in head[0x100:0x110] and ext not in _DOC_OR_MEDIA_EXTS:
        res.update(_parse_genesis(head, ext, fallback_title, hashes["crc32"]))
        return res

    res["reason"] = f"Unsupported file format ({ext or 'unknown'})"
    return res
