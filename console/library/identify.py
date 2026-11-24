"""Auto-identification and boxart URL lookup for LAN-dropped game files.

Implements Milestone 023 Wave 1.2 (`docs/MILESTONE_023.md`, Section 4):
  - Pure Python standard library only.
  - Streams files once to compute SHA-256, CRC32 (8-char uppercase hex), MD5,
    and byte size without loading large files into memory.
  - Bounded reads & zip-bomb safe central directory peeking.
  - Sniffs `.cmx`, GB/GBC, GBA, NES, SNES, Genesis/Mega Drive, Arcade (`.fba`
    and arcade `.zip`), TIC-80 (`.tic`), LÖVE (`.love`), Flash (`.swf`),
    Godot (`.pck` and desktop `.zip` containing `.pck`), HTML5 `.zip`, and
    compound ROM/cart `.zip` archives.
  - Rejects desktop installers/executables (`.exe`, `.dmg`, etc.), raw PICO-8
    (`.p8`), Markdown docs (`README.md`), and unrecognized archives cleanly.
"""

import hashlib
import io
import json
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
MAX_SNES_PEEK_BYTES = 0x10200 + 64
MAX_HEADER_PEEK_BYTES = 1024
MAX_NESTED_LOVE_BYTES = 64 * (1 << 20)
MAX_NESTED_CMX_BYTES = 64 * (1 << 20)

ZIP_MAGIC = b"PK\x03\x04"
INES_MAGIC = b"NES\x1a"
SWF_MAGICS = (b"FWS", b"CWS", b"ZWS")
GDPC_MAGIC = b"GDPC"
N64_MAGIC_Z64 = b"\x80\x37\x12\x40"
N64_MAGIC_V64 = b"\x37\x80\x40\x12"
N64_MAGIC_N64 = b"\x40\x12\x37\x80"
CHD_MAGIC = b"MComprHD"
PBP_MAGIC = b"\x00PBP"

_DREAMCAST_HINT_RE = re.compile(r"(^|[^a-z0-9])(dreamcast|dc|gdi)([^a-z0-9]|$)", re.I)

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
}

_DOC_OR_MEDIA_EXTS = frozenset((
    ".txt", ".pdf", ".epub", ".doc", ".docx", ".rtf", ".csv", ".json", ".xml",
    ".yaml", ".yml", ".ini", ".cfg", ".log", ".html", ".htm", ".css", ".js",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico",
    ".mp3", ".ogg", ".wav", ".flac", ".aac", ".m4a", ".mp4", ".mkv", ".avi",
    ".mov", ".webm", ".py", ".sh", ".c", ".h", ".cpp", ".rs", ".go", ".dll",
    ".so", ".dylib", ".class", ".jar",
))

_ARCADE_ROM_EXT_RE = re.compile(
    r"^\.(?:rom|bin|prg|chr|sfix|sp1|sm1|lo|v\d+|c\d+|p\d+|s\d+|m\d+|u\d+|ic\d+|ep\d+|\d{1,3}|[a-z]\d{1,2})$",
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
    Returns `("godot-4" | "godot-3", (ver_major, ver_minor, ver_patch))`
    or `(None, None)`.
    """
    if not isinstance(head_bytes, (bytes, bytearray, memoryview)) or len(head_bytes) < 20:
        return None, None
    if bytes(head_bytes[:4]) != GDPC_MAGIC:
        return None, None
    _fmt_ver, major, minor, patch = struct.unpack_from("<IIII", head_bytes, 4)
    if major == 4:
        return "godot-4", (major, minor, patch)
    if major == 3:
        return "godot-3", (major, minor, patch)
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
            "reason": f"Unsupported Godot version {ver[0]}.{ver[1]}.{ver[2]} (only Godot 3 and 4 are supported)",
            "godot_version": list(ver),
        }
    label = "Godot 4" if adapter == "godot-4" else "Godot 3"
    return {
        "supported": True,
        "runtime": "couchmix-godot",
        "adapter": adapter,
        "label": label,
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


def _parse_chd(head, name_hint, fallback_title, crc32):
    if len(head) < len(CHD_MAGIC) or head[:len(CHD_MAGIC)] != CHD_MAGIC:
        return {
            "supported": False,
            "reason": "Not a valid CHD disc image (missing MComprHD header)",
        }
    is_dc = bool(_DREAMCAST_HINT_RE.search(os.path.basename(name_hint or "")))
    adapter = "libretro-dreamcast" if is_dc else "libretro-ps1"
    label = "Dreamcast" if is_dc else "PS1"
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
    try:
        with z.open(info, "r") as f:
            return f.read(max_bytes)
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error) as e:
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

        # 2. Compound ROM / cart / SWF / LOVE / TIC zips
        for info in entries:
            if _is_symlink_info(info):
                continue
            ext = _split_ext(info.filename)
            inner_fallback = fallback_title if fallback_title != "Untitled game" else _stem_title(info.filename)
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
                if ext in (".gen", ".smd"):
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
                head = _bounded_zip_read(z, info, 64)
                hint = f"{fallback_title} {os.path.basename(info.filename)}"
                res = _parse_chd(head, hint, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext == ".pbp":
                head = _bounded_zip_read(z, info, 64)
                res = _parse_pbp(head, inner_fallback, crc32)
                res["wrapped_zip"] = True
                return res
            if ext in (".cue", ".m3u", ".iso"):
                return {
                    "supported": True,
                    "runtime": "couchmix-libretro",
                    "adapter": "libretro-ps1",
                    "label": "PS1",
                    "title": inner_fallback,
                    "cover_url": lookup_cover_url("libretro-ps1", inner_fallback, crc32),
                    "wrapped_zip": True,
                }
            if ext in (".cdi", ".gdi"):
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

        # 4. Reject known unsupported desktop / PICO-8 archives cleanly
        for info in entries:
            ext = _split_ext(info.filename)
            if ext in _UNSUPPORTED_REASONS:
                return {"supported": False, "reason": _UNSUPPORTED_REASONS[ext]}
            if any(part.lower().endswith(".app") for part in info.filename.split("/")):
                return {"supported": False, "reason": _UNSUPPORTED_REASONS[".app"]}

        # 5. Arcade ROMset .zip (FBNeo): flat ROM dump entries without desktop/doc files
        all_flat = all("/" not in i.filename for i in entries)
        if all_flat:
            exts = [_split_ext(i.filename) for i in entries]
            if not any(e in _DOC_OR_MEDIA_EXTS or e == ".md" for e in exts):
                if any(_ARCADE_ROM_EXT_RE.match(e) for e in exts if e):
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
        head = _read_head(path, 64)
        res.update(_parse_chd(head, name_hint, fallback_title, hashes["crc32"]))
        return res

    if ext == ".pbp":
        head = _read_head(path, 64)
        res.update(_parse_pbp(head, fallback_title, hashes["crc32"]))
        return res

    if ext in (".cue", ".m3u", ".iso"):
        res.update({
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-ps1",
            "label": "PS1",
            "title": fallback_title,
            "cover_url": lookup_cover_url("libretro-ps1", fallback_title, hashes["crc32"]),
        })
        return res

    if ext in (".cdi", ".gdi"):
        res.update({
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-dreamcast",
            "label": "Dreamcast",
            "title": fallback_title,
            "cover_url": lookup_cover_url("libretro-dreamcast", fallback_title, hashes["crc32"]),
        })
        return res

    if ext == ".scummvm":
        res.update({
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-scummvm",
            "label": "ScummVM",
            "title": fallback_title,
        })
        return res

    if ext == ".dosz":
        res.update(_parse_dosz(path, fallback_title))
        return res

    if ext == ".conf":
        res.update({
            "supported": True,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-dosbox",
            "label": "DOS",
            "title": fallback_title,
        })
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
        res.update(_parse_chd(head, name_hint, fallback_title, hashes["crc32"]))
        return res
    if len(head) >= len(PBP_MAGIC) and head[:len(PBP_MAGIC)] == PBP_MAGIC and ext not in _DOC_OR_MEDIA_EXTS:
        res.update(_parse_pbp(head, fallback_title, hashes["crc32"]))
        return res
    if len(head) >= 0x110 and b"SEGA" in head[0x100:0x110] and ext not in _DOC_OR_MEDIA_EXTS:
        res.update(_parse_genesis(head, ext, fallback_title, hashes["crc32"]))
        return res

    res["reason"] = f"Unsupported file format ({ext or 'unknown'})"
    return res
