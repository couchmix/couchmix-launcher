"""RetroAchievements Connect API client, ROM hasher, trigger evaluator, and per-profile token store.

Implements Milestone 025 (`docs/MILESTONE_025.md`, Section 3):
  - Pure Python standard library only.
  - Per-profile `0600` credential storage at `<accounts_root>/<profile_id>/retroachievements.json`
    strictly outside `saves/`, with full secret redaction.
  - Standard RetroAchievements ROM MD5 hashing matching rcheevos:
      * NES: iNES 16-byte header strip.
      * SNES: 512-byte copier header strip (`size % 8192 == 512`).
      * N64: `.v64`/`.n64` -> `.z64` big-endian byte-swap normalization.
      * Arcade: lowercase ROM filename stem ASCII MD5 (`rc_hash_arcade`).
      * PS1: ISO9660 `SYSTEM.CNF` -> `BOOT = cdrom:\\<exe>;1` -> `<exe_name>` + executable bytes
        (`rc_hash_psx`, 64 MiB capped), with clean fallback for compressed `.chd`/`.pbp`.
      * Dreamcast: `IP.BIN` 256-byte `SEGA SEGAKATANA` header + boot binary (`0x60`, 64 MiB capped),
        with clean fallback for compressed `.chd`.
      * GB/GBC/GBA/Genesis: full streaming MD5.
  - Safe pure-Python `evaluate_mem_condition()` supporting rcheevos sizes (`H`, ` `, `W`, `X`,
    `M`..`T` Bit0..Bit7, `L` Lower4, `U` Upper4, `K` BitCount), Delta (`d`), `ResetIf` (`R:`),
    `PauseIf` (`P:`), `AddSource` (`A:`), `SubSource` (`B:`), hit-count targets (`.N.` / `(N)`),
    and Alt Groups (`S`).
  - Connect API client (`dorequest.php`) with TTL caching, offline fallback, per-session previous-RAM
    & hit-count tracking, and per-profile offline achievement unlock queue with reconnect flush.
"""

import hashlib
import http.client
import json
import os
import re
import secrets
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from library import fetch as fetch_mod
from library import urls

BASE_URL_DEFAULT = "https://retroachievements.org/dorequest.php"
BADGE_BASE_URL = "https://media.retroachievements.org/Badge"
USER_AGENT = "Couchmix-console/0.6 (+retroachievements)"

HASH_CHUNK = 1 << 20  # 1 MiB (multiple of 4 for N64 word swapping)
LARGE_DISC_HASH_CAP = 64 * (1 << 20)  # 64 MiB cap
MAX_ISO_DIR_BYTES = 1 << 20  # 1 MiB cap per ISO9660 directory extent
MAX_RESPONSE_BYTES = 16 * (1 << 20)

GAME_ID_TTL_S = 24 * 3600
PATCH_TTL_S = 15 * 60

_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

_SENSITIVE_EXACT_KEYS = frozenset((
    "token", "password", "pass", "api_key", "authorization", "secret", "p", "t",
))
_SENSITIVE_SUBSTRINGS = ("token", "password", "secret", "api_key", "authorization")
_QUERY_SECRET_RE = re.compile(
    r"([?&]|^)(p|t|token|password|api_key)=([^&#\s]*)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)

_INES_MAGIC = b"NES\x1a"
_N64_MAGIC_Z64 = b"\x80\x37\x12\x40"
_N64_MAGIC_V64 = b"\x37\x80\x40\x12"
_N64_MAGIC_N64 = b"\x40\x12\x37\x80"
_PSX_EXE_MAGIC = b"PS-X EXE"
_DC_IP_MAGIC = b"SEGA SEGAKATANA"

_FULL_MD5_ADAPTERS = frozenset((
    "libretro-gb",
    "libretro-gbc",
    "libretro-gba",
    "libretro-genesis",
))

_PS1_BOOT_RE = re.compile(r"(?im)^\s*BOOT\s*=\s*cdrom\s*:\s*\\?([^\s;]+)")
_CUE_FILE_RE = re.compile(r'(?im)^\s*FILE\s+(?:"([^"]+)"|(\S+))')

_SIZE_CHARS = "HhXxWwMmNnOoPpQqRrSsTtLlUuKk "
_BIT_SIZE_MAP = {
    "M": 0,
    "N": 1,
    "O": 2,
    "P": 3,
    "Q": 4,
    "R": 5,
    "S": 6,
    "T": 7,
}

# Alt-group splitter: splits on `S` not preceded by `0x`/`0X` and followed by a clause start
_ALT_GROUP_SPLIT_RE = re.compile(r"(?<!0x)(?<!0X)S(?=(?:[A-Za-z]:|[dpDP]?0[xX]))")

# Full rcheevos clause regex:
#   [Flag:] <lhs_operand> [<op> <rhs_operand>] [(.hits. | (hits))]
_OPERAND_CORE = r"(?:[dpDP]?0[xX][HhXxWwMmNnOoPpQqRrSsTtLlUuKk ]?[0-9a-fA-F]+|[hH][0-9a-fA-F]+|[0-9]+)"
_CLAUSE_RE = re.compile(
    r"^(?:(?P<flag>[A-Za-z]):)?"
    r"(?P<lhs>" + _OPERAND_CORE + r")"
    r"(?:\s*(?P<op>==|!=|<=|>=|=|<|>|\*|/|&)\s*(?P<rhs>" + _OPERAND_CORE + r"))?"
    r"(?:\.(?P<hits_dot>[0-9]+)\.|\((?P<hits_paren>[0-9]+)\))?$"
)
_MEM_OPERAND_RE = re.compile(
    r"^(?P<prefix>[dpDP]?)0[xX](?P<size>[HhXxWwMmNnOoPpQqRrSsTtLlUuKk ]?)(?P<addr>[0-9a-fA-F]+)$"
)


class RetroAchievementsError(Exception):
    """Structured RetroAchievements API / storage error."""

    def __init__(self, code, detail, status=None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status


# ─── redaction & helpers ──────────────────────────────────────────────────

def redact(value):
    """Return a deep copy of value with RA tokens, passwords, API keys, and query secrets scrubbed."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in _SENSITIVE_EXACT_KEYS or any(s in kl for s in _SENSITIVE_SUBSTRINGS):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, list):
        return [redact(x) for x in value]
    if isinstance(value, tuple):
        return tuple(redact(x) for x in value)
    if isinstance(value, str):
        cleaned = _BEARER_RE.sub("Bearer [REDACTED]", value)
        cleaned = _QUERY_SECRET_RE.sub(r"\1\2=[REDACTED]", cleaned)
        return cleaned
    return value


def default_accounts_dir():
    xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(xdg, "couchmix", "accounts")


def _validate_profile_id(profile_id):
    if not isinstance(profile_id, str) or not _PROFILE_ID_RE.fullmatch(profile_id):
        raise ValueError(f"invalid profile id: {profile_id!r}")
    return profile_id


def _is_loopback_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host in ("127.0.0.1", "::1")


def _atomic_write_json(path, data, *, mode=0o600, dir_mode=0o700):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=dir_mode, exist_ok=True)
    os.chmod(parent, dir_mode)
    tmp = f"{path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, mode)
        try:
            dfd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ─── per-profile credential store ─────────────────────────────────────────

class RetroAchievementsAccountStore:
    """Stores per-profile RA credentials at `<accounts_root>/<profile_id>/retroachievements.json` (0600)."""

    def __init__(self, accounts_root=None):
        self.root = os.path.abspath(accounts_root or default_accounts_dir())
        self._lock = threading.Lock()

    def _path(self, profile_id):
        pid = _validate_profile_id(profile_id)
        target = os.path.abspath(os.path.join(self.root, pid, "retroachievements.json"))
        if os.path.commonpath([self.root, target]) != self.root:
            raise ValueError(f"invalid profile id: {profile_id!r}")
        return target

    def load(self, profile_id):
        with self._lock:
            path = self._path(profile_id)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                return None
            if (
                not isinstance(data, dict)
                or not isinstance(data.get("username"), str)
                or not data["username"].strip()
                or not isinstance(data.get("token"), str)
                or not data["token"].strip()
            ):
                return None
            return {
                "username": data["username"].strip(),
                "token": data["token"].strip(),
                "linked_at": data.get("linked_at"),
            }

    def save(self, profile_id, data):
        if not isinstance(data, dict):
            raise ValueError("account data must be a dict")
        username = str(data.get("username") or "").strip()
        token = str(data.get("token") or "").strip()
        if not username or not token:
            raise ValueError("username and token are required")
        record = {
            "username": username,
            "token": token,
            "linked_at": data.get("linked_at") if data.get("linked_at") is not None else time.time(),
        }
        with self._lock:
            path = self._path(profile_id)
            os.makedirs(self.root, mode=0o700, exist_ok=True)
            os.chmod(self.root, 0o700)
            _atomic_write_json(path, record, mode=0o600, dir_mode=0o700)

    def delete(self, profile_id):
        with self._lock:
            path = self._path(profile_id)
            removed = False
            try:
                os.unlink(path)
                removed = True
            except FileNotFoundError:
                pass
            parent = os.path.dirname(path)
            try:
                if os.path.isdir(parent) and not os.listdir(parent):
                    os.rmdir(parent)
            except OSError:
                pass
            return removed

    def public_status(self, profile_id):
        """Return safe account status without ever exposing the token."""
        rec = self.load(profile_id)
        if not rec:
            return {
                "linked": False,
                "profile": profile_id,
                "username": None,
                "linked_at": None,
            }
        return {
            "linked": True,
            "profile": profile_id,
            "username": rec["username"],
            "linked_at": rec.get("linked_at"),
        }


# ─── ROM & disc image hashing (rcheevos-compatible) ───────────────────────

def _swap_v64_chunk(chunk):
    n = len(chunk) & ~1
    out = bytearray(chunk)
    out[0:n:2] = chunk[1:n:2]
    out[1:n:2] = chunk[0:n:2]
    return bytes(out)


def _swap_n64_chunk(chunk):
    n = len(chunk) & ~3
    out = bytearray(chunk)
    out[0:n:4] = chunk[3:n:4]
    out[1:n:4] = chunk[2:n:4]
    out[2:n:4] = chunk[1:n:4]
    out[3:n:4] = chunk[0:n:4]
    return bytes(out)


def _read_iso_sector(f, lba, sector_size, data_offset):
    if lba < 0:
        return b""
    f.seek(lba * sector_size + data_offset)
    return f.read(2048)


def _detect_iso9660_geometry(f):
    """Detect ISO9660 sector layout (2048-byte ISO, 2352 Mode 2/24, or 2352 Mode 1/16).

    Returns `(sector_size, data_offset, pvd_bytes)` or `None`.
    """
    f.seek(0, os.SEEK_END)
    file_size = f.tell()
    for sector_size, data_offset in ((2048, 0), (2352, 24), (2352, 16)):
        for lba in range(16, 32):
            pos = lba * sector_size + data_offset
            if pos + 2048 > file_size:
                break
            f.seek(pos)
            sec = f.read(2048)
            if len(sec) < 2048:
                break
            if sec[1:6] != b"CD001":
                break
            vd_type = sec[0]
            if vd_type == 1:
                return sector_size, data_offset, sec
            if vd_type == 255:
                break
    return None


def _read_iso_extent(f, lba, length, sector_size, data_offset, max_bytes=LARGE_DISC_HASH_CAP):
    want = min(max(0, int(length)), int(max_bytes))
    if want == 0:
        return b""
    chunks = []
    remaining = want
    cur_lba = int(lba)
    while remaining > 0:
        sec = _read_iso_sector(f, cur_lba, sector_size, data_offset)
        if not sec:
            break
        take = min(len(sec), remaining)
        chunks.append(sec[:take])
        remaining -= take
        cur_lba += 1
    return b"".join(chunks)


def _hash_iso_extent(h, f, lba, length, sector_size, data_offset, max_bytes=LARGE_DISC_HASH_CAP):
    want = min(max(0, int(length)), int(max_bytes))
    remaining = want
    cur_lba = int(lba)
    hashed = 0
    while remaining > 0:
        sec = _read_iso_sector(f, cur_lba, sector_size, data_offset)
        if not sec:
            break
        take = min(len(sec), remaining)
        h.update(sec[:take])
        remaining -= take
        hashed += take
        cur_lba += 1
    return hashed


def _find_iso_file(f, pvd, rel_path, sector_size, data_offset):
    """Locate a file inside an ISO9660 filesystem; returns `(extent_lba, data_len)` or `None`."""
    if len(pvd) < 190:
        return None
    root_rec = pvd[156:190]
    if root_rec[0] < 34:
        return None
    cur_lba = struct.unpack_from("<I", root_rec, 2)[0]
    cur_len = struct.unpack_from("<I", root_rec, 10)[0]

    cleaned = rel_path.replace("\\", "/").strip("/")
    if ";" in cleaned:
        cleaned = cleaned.split(";", 1)[0]
    parts = [p for p in cleaned.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return None

    for idx, want in enumerate(parts):
        want_upper = want.upper()
        is_last = idx == len(parts) - 1
        dir_data = _read_iso_extent(
            f, cur_lba, cur_len, sector_size, data_offset, max_bytes=MAX_ISO_DIR_BYTES
        )
        if not dir_data:
            return None
        pos = 0
        found = None
        while pos < len(dir_data):
            rec_len = dir_data[pos]
            if rec_len == 0:
                next_sec = ((pos // 2048) + 1) * 2048
                if next_sec <= pos:
                    break
                pos = next_sec
                continue
            if rec_len < 34 or pos + rec_len > len(dir_data):
                break
            rec = dir_data[pos:pos + rec_len]
            pos += rec_len
            name_len = rec[32]
            if 33 + name_len > len(rec):
                continue
            raw_name = rec[33:33 + name_len]
            if raw_name in (b"\x00", b"\x01"):
                continue
            name_str = raw_name.decode("ascii", "ignore").split(";", 1)[0].rstrip(".").upper()
            if name_str != want_upper and raw_name.decode("ascii", "ignore").split(";", 1)[0].upper() != want_upper:
                continue
            flags = rec[25]
            is_dir = bool(flags & 0x02)
            if is_last and is_dir:
                continue
            if not is_last and not is_dir:
                continue
            ext_lba = struct.unpack_from("<I", rec, 2)[0]
            ext_len = struct.unpack_from("<I", rec, 10)[0]
            found = (ext_lba, ext_len)
            break
        if found is None:
            return None
        cur_lba, cur_len = found

    return cur_lba, cur_len


def _resolve_cue_track_path(cue_path):
    """Return the first referenced binary track path next to a `.cue` sheet (no traversal/symlinks)."""
    try:
        with open(cue_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read(16384)
    except OSError:
        return None
    m = _CUE_FILE_RE.search(text)
    if not m:
        return None
    ref = (m.group(1) or m.group(2) or "").strip()
    if not ref or "/" in ref or "\\" in ref or ref in (".", ".."):
        return None
    base_dir = os.path.realpath(os.path.dirname(os.path.abspath(cue_path)))
    cand = os.path.join(base_dir, ref)
    if os.path.islink(cand) or not os.path.isfile(cand):
        return None
    if os.path.commonpath([base_dir, os.path.realpath(cand)]) != base_dir:
        return None
    return cand


def _resolve_gdi_data_track_path(gdi_path):
    """Return the first data track (type 4) file referenced by a Dreamcast `.gdi` sheet."""
    try:
        with open(gdi_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read(16384).splitlines()
    except OSError:
        return None
    base_dir = os.path.realpath(os.path.dirname(os.path.abspath(gdi_path)))
    candidates = []
    for line in lines[1:]:
        parts = line.strip().split()
        if len(parts) < 5:
            continue
        track_num = parts[0]
        track_type = parts[2]
        if track_type != "4":
            continue
        fname = parts[4].strip('"')
        if not fname or "/" in fname or "\\" in fname or fname in (".", ".."):
            continue
        cand = os.path.join(base_dir, fname)
        if os.path.islink(cand) or not os.path.isfile(cand):
            continue
        if os.path.commonpath([base_dir, os.path.realpath(cand)]) != base_dir:
            continue
        # Prefer track 3 (standard Dreamcast high-density data track), then first data track
        candidates.append((0 if track_num == "3" else 1, cand))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]


def _hash_ps1_iso(image_path):
    """Compute rcheevos `rc_hash_psx` from an ISO9660 `.iso`/`.bin` image, or None if not readable."""
    try:
        with open(image_path, "rb") as f:
            geom = _detect_iso9660_geometry(f)
            if geom is None:
                return None
            sector_size, data_offset, pvd = geom
            cnf_loc = _find_iso_file(f, pvd, "SYSTEM.CNF", sector_size, data_offset)
            if cnf_loc is None:
                return None
            cnf_bytes = _read_iso_extent(f, cnf_loc[0], cnf_loc[1], sector_size, data_offset, max_bytes=4096)
            cnf_text = cnf_bytes.decode("ascii", "ignore")
            m = _PS1_BOOT_RE.search(cnf_text)
            if not m:
                return None
            boot_rel = m.group(1).strip().lstrip("\\/")
            if not boot_rel:
                return None
            exe_loc = _find_iso_file(f, pvd, boot_rel, sector_size, data_offset)
            if exe_loc is None:
                return None
            exe_lba, exe_len = exe_loc
            if exe_len <= 0:
                return None

            # Executable name without `cdrom:\` or `;1`, matching rcheevos `rc_hash_psx`
            exe_name = boot_rel.replace("/", "\\").rsplit("\\", 1)[-1]
            exe_head = _read_iso_extent(f, exe_lba, min(exe_len, 2048), sector_size, data_offset, max_bytes=2048)
            hash_len = min(exe_len, LARGE_DISC_HASH_CAP)
            if len(exe_head) >= 0x20 and exe_head[:8] == _PSX_EXE_MAGIC:
                text_size = struct.unpack_from("<I", exe_head, 0x1C)[0]
                if text_size > 0:
                    hash_len = min(exe_len, text_size + 2048, LARGE_DISC_HASH_CAP)

            h = hashlib.md5()
            h.update(exe_name.encode("ascii", "ignore"))
            hashed = _hash_iso_extent(h, f, exe_lba, hash_len, sector_size, data_offset, max_bytes=LARGE_DISC_HASH_CAP)
            if hashed <= 0:
                return None
            return h.hexdigest()
    except OSError:
        return None


def _hash_dreamcast_image(image_path):
    """Compute rcheevos Dreamcast hash (`IP.BIN` 256-byte header + boot binary), or None if not readable."""
    try:
        with open(image_path, "rb") as f:
            head_buf = f.read(2352)
            if len(head_buf) < 256:
                return None
            ip_header = None
            for off in (0, 16, 24):
                if len(head_buf) >= off + 256 and head_buf[off:off + len(_DC_IP_MAGIC)] == _DC_IP_MAGIC:
                    ip_header = head_buf[off:off + 256]
                    break
            if ip_header is None:
                return None

            boot_raw = ip_header[0x60:0x70]
            boot_name = boot_raw.split(b"\x00", 1)[0].decode("ascii", "ignore").strip()
            h = hashlib.md5()
            h.update(ip_header)

            if boot_name:
                geom = _detect_iso9660_geometry(f)
                if geom is not None:
                    sector_size, data_offset, pvd = geom
                    boot_loc = _find_iso_file(f, pvd, boot_name, sector_size, data_offset)
                    if boot_loc is not None and boot_loc[1] > 0:
                        _hash_iso_extent(
                            h,
                            f,
                            boot_loc[0],
                            boot_loc[1],
                            sector_size,
                            data_offset,
                            max_bytes=LARGE_DISC_HASH_CAP,
                        )
            return h.hexdigest()
    except OSError:
        return None


def _hash_bounded_file(path, cap=LARGE_DISC_HASH_CAP):
    h = hashlib.md5()
    remaining = cap
    with open(path, "rb") as f:
        while remaining > 0:
            chunk = f.read(min(HASH_CHUNK, remaining))
            if not chunk:
                break
            h.update(chunk)
            remaining -= len(chunk)
    return h.hexdigest()


def hash_rom_for_ra(path, adapter):
    """Compute RetroAchievements MD5 hash for a ROM/disc file, or None if unsupported/unreadable."""
    if not path or not isinstance(adapter, str):
        return None
    ad = adapter.strip().lower()
    if not os.path.isfile(path):
        return None

    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size <= 0:
        return None

    try:
        if ad == "libretro-arcade":
            stem = os.path.splitext(os.path.basename(str(path)))[0].lower()
            if not stem:
                return None
            try:
                raw_stem = stem.encode("ascii")
            except UnicodeEncodeError:
                return None
            return hashlib.md5(raw_stem).hexdigest()

        if ad == "libretro-nes":
            h = hashlib.md5()
            with open(path, "rb") as f:
                head = f.read(16)
                if not (len(head) == 16 and head[:4] == _INES_MAGIC):
                    h.update(head)
                while True:
                    chunk = f.read(HASH_CHUNK)
                    if not chunk:
                        break
                    h.update(chunk)
            return h.hexdigest()

        if ad == "libretro-snes":
            h = hashlib.md5()
            with open(path, "rb") as f:
                if size >= 512 and (size % 8192) == 512:
                    f.seek(512)
                while True:
                    chunk = f.read(HASH_CHUNK)
                    if not chunk:
                        break
                    h.update(chunk)
            return h.hexdigest()

        if ad == "libretro-n64":
            h = hashlib.md5()
            ext = os.path.splitext(str(path))[1].lower()
            with open(path, "rb") as f:
                first = f.read(HASH_CHUNK)
                if not first:
                    return None
                magic = first[:4]
                if magic == _N64_MAGIC_Z64:
                    mode = "z64"
                elif magic == _N64_MAGIC_V64:
                    mode = "v64"
                elif magic == _N64_MAGIC_N64:
                    mode = "n64"
                elif ext == ".v64":
                    mode = "v64"
                elif ext == ".n64":
                    mode = "n64"
                else:
                    mode = "z64"

                chunk = first
                while chunk:
                    if mode == "v64":
                        h.update(_swap_v64_chunk(chunk))
                    elif mode == "n64":
                        h.update(_swap_n64_chunk(chunk))
                    else:
                        h.update(chunk)
                    chunk = f.read(HASH_CHUNK)
            return h.hexdigest()

        if ad in _FULL_MD5_ADAPTERS:
            h = hashlib.md5()
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(HASH_CHUNK)
                    if not chunk:
                        break
                    h.update(chunk)
            return h.hexdigest()

        if ad == "libretro-ps1":
            ext = os.path.splitext(str(path))[1].lower()
            target = _resolve_cue_track_path(path) if ext == ".cue" else path
            if target and os.path.splitext(str(target))[1].lower() in (".iso", ".bin", ".img"):
                iso_digest = _hash_ps1_iso(target)
                if iso_digest is not None:
                    return iso_digest
            return _hash_bounded_file(path, LARGE_DISC_HASH_CAP)

        if ad == "libretro-dreamcast":
            ext = os.path.splitext(str(path))[1].lower()
            target = _resolve_gdi_data_track_path(path) if ext == ".gdi" else path
            if target and os.path.splitext(str(target))[1].lower() in (".iso", ".bin", ".img", ".cdi"):
                dc_digest = _hash_dreamcast_image(target)
                if dc_digest is not None:
                    return dc_digest
            return _hash_bounded_file(path, LARGE_DISC_HASH_CAP)
    except OSError:
        return None

    return None


# ─── memory trigger evaluator (rcheevos-compatible) ───────────────────────

def _read_mem_value(mem_bytes, size_code, addr):
    if mem_bytes is None or addr < 0:
        return None
    sz = (size_code or "").upper()
    if sz == "H":
        if addr + 1 > len(mem_bytes):
            return None
        return mem_bytes[addr]
    if sz in ("", " "):
        if addr + 2 > len(mem_bytes):
            return None
        return struct.unpack_from("<H", mem_bytes, addr)[0]
    if sz == "W":
        if addr + 3 > len(mem_bytes):
            return None
        return mem_bytes[addr] | (mem_bytes[addr + 1] << 8) | (mem_bytes[addr + 2] << 16)
    if sz == "X":
        if addr + 4 > len(mem_bytes):
            return None
        return struct.unpack_from("<I", mem_bytes, addr)[0]
    if sz in _BIT_SIZE_MAP:
        if addr + 1 > len(mem_bytes):
            return None
        return (mem_bytes[addr] >> _BIT_SIZE_MAP[sz]) & 1
    if sz == "L":
        if addr + 1 > len(mem_bytes):
            return None
        return mem_bytes[addr] & 0x0F
    if sz == "U":
        if addr + 1 > len(mem_bytes):
            return None
        return (mem_bytes[addr] >> 4) & 0x0F
    if sz == "K":
        if addr + 1 > len(mem_bytes):
            return None
        return bin(mem_bytes[addr]).count("1")
    return None


def _eval_operand(raw_op, mem_bytes, prev_mem_bytes, *, is_lhs=False):
    if not raw_op:
        return None
    m = _MEM_OPERAND_RE.fullmatch(raw_op)
    if m:
        prefix = (m.group("prefix") or "").lower()
        size_code = m.group("size")
        addr = int(m.group("addr"), 16)
        # On RHS without `d`/`p` prefix and without a size code (e.g. `0x05`, `0x11223344`),
        # treat as a hex literal constant (matching rcheevos & existing tests).
        if not is_lhs and not prefix and size_code == "":
            return addr
        buf = prev_mem_bytes if prefix in ("d", "p") else mem_bytes
        return _read_mem_value(buf, size_code, addr)

    if raw_op[0] in ("h", "H"):
        try:
            return int(raw_op[1:], 16)
        except ValueError:
            return None
    try:
        return int(raw_op, 10)
    except ValueError:
        return None


def _compare_values(lhs, op, rhs):
    if op in ("=", "=="):
        return lhs == rhs
    if op == "!=":
        return lhs != rhs
    if op == "<":
        return lhs < rhs
    if op == "<=":
        return lhs <= rhs
    if op == ">":
        return lhs > rhs
    if op == ">=":
        return lhs >= rhs
    return False


def _operand_uses_prev(raw_op):
    return bool(raw_op) and raw_op[0] in ("d", "D", "p", "P")


def _operand_in_bounds(raw_op, mem_bytes):
    m = _MEM_OPERAND_RE.fullmatch(raw_op or "")
    if not m:
        return True
    return _read_mem_value(mem_bytes, m.group("size"), int(m.group("addr"), 16)) is not None


def _evaluate_group(group_expr, mem_bytes, prev_mem_bytes, hit_state, group_idx):
    """Evaluate one rcheevos condition group.

    Returns `(valid, paused, reset_triggered, group_met)`.
    """
    clauses = group_expr.split("_")
    accumulator = 0
    has_pending_combiner = False
    has_normal_clause = False
    all_normal_met = True
    reset_triggered = False

    # First pass: parse all clauses and check syntax & PauseIf
    parsed = []
    for c_idx, raw_clause in enumerate(clauses):
        clause = raw_clause.strip()
        if not clause:
            return False, False, False, False
        m = _CLAUSE_RE.fullmatch(clause)
        if not m:
            return False, False, False, False
        flag = (m.group("flag") or "").upper()
        if flag not in ("", "R", "A", "B", "P"):
            return False, False, False, False
        lhs_raw = m.group("lhs")
        op = m.group("op")
        rhs_raw = m.group("rhs")
        hits_str = m.group("hits_dot") if m.group("hits_dot") is not None else m.group("hits_paren")
        target_hits = int(hits_str) if hits_str is not None else 0
        if flag in ("", "R", "P") and (op is None or rhs_raw is None or op in ("*", "/", "&")):
            return False, False, False, False
        parsed.append((c_idx, flag, lhs_raw, op, rhs_raw, target_hits))

    # Check PauseIf clauses first
    for c_idx, flag, lhs_raw, op, rhs_raw, target_hits in parsed:
        if flag != "P":
            continue
        lhs = _eval_operand(lhs_raw, mem_bytes, prev_mem_bytes, is_lhs=True)
        rhs = _eval_operand(rhs_raw, mem_bytes, prev_mem_bytes, is_lhs=False)
        if lhs is None or rhs is None:
            continue
        if _compare_values(lhs, op, rhs):
            return True, True, False, False

    for c_idx, flag, lhs_raw, op, rhs_raw, target_hits in parsed:
        if flag == "P":
            continue
        lhs = _eval_operand(lhs_raw, mem_bytes, prev_mem_bytes, is_lhs=True)
        if lhs is None:
            # Delta/Prior on frame 0 (no prev_mem_bytes yet): clause is False, but do not abort
            # subsequent hit-count tracking in the same group as long as the address is in bounds.
            if (
                prev_mem_bytes is None
                and flag in ("", "R")
                and _operand_uses_prev(lhs_raw)
                and _operand_in_bounds(lhs_raw, mem_bytes)
            ):
                accumulator = 0
                has_pending_combiner = False
                if flag == "":
                    has_normal_clause = True
                    all_normal_met = False
                continue
            return False, False, False, False

        if flag in ("A", "B"):
            val = lhs
            if op in ("*", "/", "&") and rhs_raw is not None:
                rhs_scale = _eval_operand(rhs_raw, mem_bytes, prev_mem_bytes, is_lhs=False)
                if rhs_scale is None:
                    return False, False, False, False
                if op == "*":
                    val = lhs * rhs_scale
                elif op == "/":
                    val = (lhs // rhs_scale) if rhs_scale != 0 else 0
                elif op == "&":
                    val = lhs & rhs_scale
            if flag == "A":
                accumulator += val
            else:
                accumulator -= val
            has_pending_combiner = True
            continue

        rhs = _eval_operand(rhs_raw, mem_bytes, prev_mem_bytes, is_lhs=False)
        if rhs is None:
            if (
                prev_mem_bytes is None
                and flag in ("", "R")
                and _operand_uses_prev(rhs_raw)
                and _operand_in_bounds(rhs_raw, mem_bytes)
            ):
                accumulator = 0
                has_pending_combiner = False
                if flag == "":
                    has_normal_clause = True
                    all_normal_met = False
                continue
            return False, False, False, False

        eff_lhs = lhs + accumulator
        accumulator = 0
        has_pending_combiner = False
        clause_true = _compare_values(eff_lhs, op, rhs)

        hit_key = (group_idx, c_idx)
        if flag == "R":
            if target_hits > 0:
                cur_hits = int(hit_state.get(hit_key, 0))
                if clause_true and cur_hits < target_hits:
                    cur_hits += 1
                    hit_state[hit_key] = cur_hits
                if cur_hits >= target_hits:
                    reset_triggered = True
            else:
                if clause_true:
                    reset_triggered = True
            continue

        has_normal_clause = True
        if target_hits > 0:
            cur_hits = int(hit_state.get(hit_key, 0))
            if clause_true and cur_hits < target_hits:
                cur_hits += 1
                hit_state[hit_key] = cur_hits
            clause_met = cur_hits >= target_hits
        else:
            clause_met = clause_true

        if not clause_met:
            all_normal_met = False

    if has_pending_combiner:
        return False, False, False, False

    return True, False, reset_triggered, (has_normal_clause and all_normal_met)


def evaluate_mem_condition(mem_bytes, mem_addr, prev_mem_bytes=None, hit_state=None):
    """Safely evaluate a RetroAchievements memory trigger expression.

    Supports rcheevos sizes (`H` 8-bit, ` `/empty 16-bit LE, `W` 24-bit LE, `X` 32-bit LE,
    `M`..`T` Bit0..Bit7, `L` Lower4, `U` Upper4, `K` BitCount), Delta (`d`) operands reading
    from `prev_mem_bytes`, `ResetIf` (`R:`), `PauseIf` (`P:`), `AddSource` (`A:`), `SubSource`
    (`B:`), hit-count targets (`.N.` or `(N)`) tracked in `hit_state`, and Alt Groups (`S`).
    Any malformed expression or out-of-bounds read safely returns `False`.
    """
    if not isinstance(mem_bytes, (bytes, bytearray, memoryview)) or not isinstance(mem_addr, str):
        return False
    if prev_mem_bytes is not None and not isinstance(prev_mem_bytes, (bytes, bytearray, memoryview)):
        return False
    expr = mem_addr.strip()
    if not expr:
        return False

    state = hit_state if isinstance(hit_state, dict) else {}
    groups = _ALT_GROUP_SPLIT_RE.split(expr)
    if not groups or any(not g.strip() for g in groups):
        return False

    core_valid, core_paused, core_reset, core_met = _evaluate_group(
        groups[0].strip(), mem_bytes, prev_mem_bytes, state, 0
    )
    if not core_valid:
        return False

    any_reset = core_reset
    alts_met = True
    if len(groups) > 1:
        alts_met = False
        for g_idx, g_expr in enumerate(groups[1:], start=1):
            g_valid, g_paused, g_reset, g_met = _evaluate_group(
                g_expr.strip(), mem_bytes, prev_mem_bytes, state, g_idx
            )
            if not g_valid:
                return False
            if g_reset:
                any_reset = True
            if not g_paused and g_met:
                alts_met = True

    if any_reset:
        state.clear()
        return False

    if core_paused:
        return False

    return bool(core_met and alts_met)


# ─── Connect API client ───────────────────────────────────────────────────

class RetroAchievementsClient:
    """Pure-stdlib RetroAchievements Connect API client with caching and offline queue."""

    def __init__(
        self,
        base_url=BASE_URL_DEFAULT,
        cache_dir=None,
        account_store=None,
        *,
        allow_private=None,
        timeout=15.0,
    ):
        env_url = os.environ.get("COUCHMIX_RA_BASE_URL")
        resolved = (base_url if base_url is not None else (env_url or BASE_URL_DEFAULT)).strip()
        self.base_url = resolved or BASE_URL_DEFAULT
        self.cache_dir = os.path.abspath(cache_dir) if cache_dir else None
        self.account_store = account_store if account_store is not None else RetroAchievementsAccountStore()
        self.allow_private = _is_loopback_url(self.base_url) if allow_private is None else bool(allow_private)
        self.timeout = max(1.0, float(timeout))
        self._lock = threading.Lock()
        self._game_id_cache = {}  # rom_hash -> {"ra_game_id": int|None, "at": float}
        self._game_data_cache = {}  # (profile_id, ra_game_id) -> dict
        self._game_map = {}  # (profile_id, game_id) -> ra_game_id
        self._pending = {}  # profile_id -> list[dict]
        self._prev_ram = {}  # (profile_id, game_id, ra_game_id) -> bytes
        self._hit_states = {}  # (profile_id, game_id, ra_game_id, ach_id) -> dict

    def _opener(self):
        return fetch_mod.build_opener([], allow_private=self.allow_private)

    def _request(self, params, *, use_post=False):
        encoded = urllib.parse.urlencode(params)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if use_post:
            url = self.base_url
            data = encoded.encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            method = "POST"
        else:
            sep = "&" if "?" in self.base_url else "?"
            url = f"{self.base_url}{sep}{encoded}" if encoded else self.base_url
            data = None
            method = "GET"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener().open(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise RetroAchievementsError("response_too_large", "RetroAchievements response exceeded size limit")
                text = raw.decode("utf-8", "replace").strip()
                body = json.loads(text) if text else {}
        except RetroAchievementsError:
            raise
        except urllib.error.HTTPError as e:
            raw_err = ""
            try:
                raw_err = e.read(2048).decode("utf-8", "replace")
            except OSError:
                pass
            detail = redact(raw_err.strip() or f"HTTP {e.code}")
            if e.code in (401, 403):
                raise RetroAchievementsError("auth_failed", detail, status=e.code) from None
            raise RetroAchievementsError("api_error", detail, status=e.code) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException, fetch_mod.Fail) as e:
            raise RetroAchievementsError(
                "network_error",
                redact(f"couldn't reach RetroAchievements ({e})"),
            ) from None
        except ValueError as e:
            raise RetroAchievementsError(
                "bad_response",
                redact(f"invalid JSON from RetroAchievements ({e})"),
            ) from None

        if not isinstance(body, dict):
            raise RetroAchievementsError("bad_response", "unexpected response from RetroAchievements")

        if body.get("Success") is False:
            err_msg = redact(str(body.get("Error") or body.get("Code") or "RetroAchievements error"))
            low = err_msg.lower()
            if any(w in low for w in ("invalid", "credential", "token", "password", "unauth")):
                raise RetroAchievementsError("auth_failed", err_msg)
            raise RetroAchievementsError("api_error", err_msg)

        return body

    # ── account lifecycle ──

    def login(self, profile_id, username, password_or_token=None, *, token=None, is_token=False):
        """Authenticate against RA Connect API (`r=login2` or token `r=ping`) and store 0600 creds."""
        pid = _validate_profile_id(profile_id)
        user = str(username or "").strip()
        if not user:
            raise RetroAchievementsError("bad_credentials", "RetroAchievements username is required")

        direct_token = token if token is not None else (password_or_token if is_token else None)
        if direct_token is not None:
            tok = str(direct_token).strip()
            if not tok:
                raise RetroAchievementsError("bad_credentials", "RetroAchievements token is required")
            self._request({"r": "ping", "u": user, "t": tok, "g": "0"})
            resolved_user = user
            resolved_token = tok
        else:
            pw = str(password_or_token or "")
            if not pw:
                raise RetroAchievementsError("bad_credentials", "RetroAchievements password or token is required")
            body = self._request({"r": "login2", "u": user, "p": pw}, use_post=True)
            resolved_token = str(body.get("Token") or "").strip()
            resolved_user = str(body.get("User") or user).strip()
            if not resolved_token:
                raise RetroAchievementsError("auth_failed", "RetroAchievements did not return a session token")

        self.account_store.save(pid, {
            "username": resolved_user,
            "token": resolved_token,
            "linked_at": time.time(),
        })
        return self.account_store.public_status(pid)

    def sign_out(self, profile_id):
        pid = _validate_profile_id(profile_id)
        self.reset_session_state(profile_id=pid)
        self.account_store.delete(pid)
        return self.account_store.public_status(pid)

    def status(self, profile_id):
        pid = _validate_profile_id(profile_id)
        return self.account_store.public_status(pid)

    def reset_session_state(self, profile_id=None, game_id=None):
        """Clear tracked previous-frame RAM and hit-count state for a game session or profile."""
        with self._lock:
            for key in list(self._prev_ram):
                if (profile_id is None or key[0] == profile_id) and (game_id is None or key[1] == str(game_id)):
                    self._prev_ram.pop(key, None)
            for key in list(self._hit_states):
                if (profile_id is None or key[0] == profile_id) and (game_id is None or key[1] == str(game_id)):
                    self._hit_states.pop(key, None)

    # ── disk cache helpers ──

    def _game_id_cache_path(self):
        return os.path.join(self.cache_dir, "ra_game_ids.json") if self.cache_dir else None

    def _game_data_cache_path(self, profile_id, ra_game_id):
        if not self.cache_dir:
            return None
        pid = _validate_profile_id(profile_id)
        return os.path.join(self.cache_dir, "ra_games", pid, f"{int(ra_game_id)}.json")

    def _game_map_path(self, profile_id):
        if not self.cache_dir:
            return None
        pid = _validate_profile_id(profile_id)
        return os.path.join(self.cache_dir, "ra_maps", f"{pid}.json")

    def _pending_path(self, profile_id):
        if not self.cache_dir:
            return None
        pid = _validate_profile_id(profile_id)
        return os.path.join(self.cache_dir, "ra_pending", f"{pid}.json")

    def _load_json_file(self, path):
        if not path:
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _load_game_id_cache(self):
        path = self._game_id_cache_path()
        if path and not self._game_id_cache:
            raw = self._load_json_file(path)
            if isinstance(raw, dict):
                self._game_id_cache.update(raw)

    def _save_game_id_cache(self):
        path = self._game_id_cache_path()
        if path:
            try:
                _atomic_write_json(path, self._game_id_cache, mode=0o600, dir_mode=0o700)
            except OSError:
                pass

    def _load_cached_game_data(self, profile_id, ra_game_id):
        key = (profile_id, int(ra_game_id))
        with self._lock:
            mem = self._game_data_cache.get(key)
            if isinstance(mem, dict):
                return json.loads(json.dumps(mem))
        raw = self._load_json_file(self._game_data_cache_path(profile_id, ra_game_id))
        if isinstance(raw, dict):
            with self._lock:
                self._game_data_cache[key] = raw
            return json.loads(json.dumps(raw))
        return None

    def _save_cached_game_data(self, profile_id, ra_game_id, data):
        key = (profile_id, int(ra_game_id))
        snap = json.loads(json.dumps(data))
        with self._lock:
            self._game_data_cache[key] = snap
        path = self._game_data_cache_path(profile_id, ra_game_id)
        if path:
            try:
                _atomic_write_json(path, snap, mode=0o600, dir_mode=0o700)
            except OSError:
                pass

    def _load_pending(self, profile_id):
        pid = _validate_profile_id(profile_id)
        with self._lock:
            if pid in self._pending:
                return list(self._pending[pid])
        raw = self._load_json_file(self._pending_path(pid))
        items = [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
        with self._lock:
            self._pending[pid] = list(items)
        return items

    def _save_pending(self, profile_id, items):
        pid = _validate_profile_id(profile_id)
        snap = list(items)
        with self._lock:
            self._pending[pid] = snap
        path = self._pending_path(pid)
        if path:
            try:
                _atomic_write_json(path, snap, mode=0o600, dir_mode=0o700)
            except OSError:
                pass

    def bind_game(self, profile_id, game_id, ra_game_id):
        """Associate a local library game_id with a RetroAchievements game ID for a profile."""
        pid = _validate_profile_id(profile_id)
        gid = str(game_id)
        ragid = int(ra_game_id)
        with self._lock:
            self._game_map[(pid, gid)] = ragid
            by_prof = {g: r for (p, g), r in self._game_map.items() if p == pid}
        path = self._game_map_path(pid)
        if path:
            existing = self._load_json_file(path)
            merged = dict(existing) if isinstance(existing, dict) else {}
            merged.update(by_prof)
            try:
                _atomic_write_json(path, merged, mode=0o600, dir_mode=0o700)
            except OSError:
                pass

    def _lookup_bound_game(self, profile_id, game_id):
        pid = _validate_profile_id(profile_id)
        gid = str(game_id)
        with self._lock:
            if (pid, gid) in self._game_map:
                return self._game_map[(pid, gid)]
        raw = self._load_json_file(self._game_map_path(pid))
        if isinstance(raw, dict) and gid in raw:
            try:
                ragid = int(raw[gid])
                with self._lock:
                    self._game_map[(pid, gid)] = ragid
                return ragid
            except (TypeError, ValueError):
                return None
        return None

    # ── game identification, achievements, awards & evaluation ──

    def identify_game(self, rom_hash, *, force=False):
        """Resolve an RA ROM MD5 hash to a numeric RetroAchievements GameID (or None)."""
        if not isinstance(rom_hash, str):
            return None
        digest = rom_hash.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{32}", digest):
            return None

        stale = None
        with self._lock:
            self._load_game_id_cache()
            cached = self._game_id_cache.get(digest)
            if isinstance(cached, dict):
                stale = cached.get("ra_game_id")
                if not force and (time.time() - float(cached.get("at") or 0)) <= GAME_ID_TTL_S:
                    return int(stale) if isinstance(stale, int) and stale > 0 else None

        try:
            body = self._request({"r": "gameid", "m": digest})
        except RetroAchievementsError as e:
            if e.code == "network_error":
                return int(stale) if isinstance(stale, int) and stale > 0 else None
            raise

        raw_id = body.get("GameID")
        try:
            gid = int(raw_id) if raw_id is not None else 0
        except (TypeError, ValueError):
            gid = 0
        resolved = gid if gid > 0 else None

        with self._lock:
            self._game_id_cache[digest] = {"ra_game_id": resolved, "at": time.time()}
            self._save_game_id_cache()
        return resolved

    @staticmethod
    def _recompute_summary(data):
        achs = data.get("achievements") or []
        total_count = len(achs)
        unlocked_count = sum(1 for a in achs if a.get("unlocked"))
        total_points = sum(int(a.get("points") or 0) for a in achs)
        unlocked_points = sum(int(a.get("points") or 0) for a in achs if a.get("unlocked"))
        data["total_count"] = total_count
        data["unlocked_count"] = unlocked_count
        data["total_points"] = total_points
        data["unlocked_points"] = unlocked_points
        return data

    def fetch_game_data(self, profile_id, ra_game_id, force=False):
        """Fetch patch + unlock list for `ra_game_id`, cached per profile with offline fallback."""
        pid = _validate_profile_id(profile_id)
        try:
            gid = int(ra_game_id)
        except (TypeError, ValueError):
            raise RetroAchievementsError("bad_game_id", f"invalid RetroAchievements game id: {ra_game_id!r}") from None
        if gid <= 0:
            raise RetroAchievementsError("bad_game_id", f"invalid RetroAchievements game id: {ra_game_id!r}")

        acct = self.account_store.load(pid)
        if not acct:
            raise RetroAchievementsError("not_linked", "RetroAchievements account is not linked for this profile")

        cached = self._load_cached_game_data(pid, gid)
        if not force and cached and (time.time() - float(cached.get("fetched_at") or 0)) <= PATCH_TTL_S:
            return cached

        try:
            patch_body = self._request({
                "r": "patch",
                "u": acct["username"],
                "t": acct["token"],
                "g": str(gid),
            })
            unlocks_body = self._request({
                "r": "unlocks",
                "u": acct["username"],
                "t": acct["token"],
                "g": str(gid),
                "h": "0",
            })
        except RetroAchievementsError as e:
            if e.code == "network_error" and cached:
                cached["offline"] = True
                return cached
            raise

        patch = patch_body.get("PatchData")
        if not isinstance(patch, dict):
            raise RetroAchievementsError("bad_response", "missing PatchData in RetroAchievements response")

        unlocked_ids = set()
        for uid in (unlocks_body.get("UserUnlocks") or []):
            try:
                unlocked_ids.add(int(uid))
            except (TypeError, ValueError):
                pass

        # Preserve any locally unlocked pending offline achievements
        pending_hardcore = {}
        for item in self._load_pending(pid):
            aid = item.get("achievement_id")
            if isinstance(aid, int):
                unlocked_ids.add(aid)
                if item.get("hardcore"):
                    pending_hardcore[aid] = True

        achievements = []
        for raw_ach in (patch.get("Achievements") or []):
            if not isinstance(raw_ach, dict):
                continue
            try:
                aid = int(raw_ach.get("ID"))
            except (TypeError, ValueError):
                continue
            flags = raw_ach.get("Flags", 3)
            try:
                flags_int = int(flags)
            except (TypeError, ValueError):
                flags_int = 3
            if flags_int not in (3,):
                continue
            badge = str(raw_ach.get("BadgeName") or "").strip()
            achievements.append({
                "id": aid,
                "title": urls.display_text(str(raw_ach.get("Title") or f"Achievement {aid}"), 120),
                "description": urls.display_text(str(raw_ach.get("Description") or ""), 240),
                "points": max(0, int(raw_ach.get("Points") or 0)),
                "mem_addr": str(raw_ach.get("MemAddr") or ""),
                "badge_name": badge,
                "badge_url": f"{BADGE_BASE_URL}/{urllib.parse.quote(badge, safe='')}.png" if badge else None,
                "unlocked": aid in unlocked_ids,
                "hardcore": bool(pending_hardcore.get(aid, False)),
            })

        data = {
            "ra_game_id": gid,
            "title": urls.display_text(str(patch.get("Title") or f"Game {gid}"), 120),
            "image_icon": str(patch.get("ImageIcon") or ""),
            "fetched_at": time.time(),
            "offline": False,
            "achievements": achievements,
        }
        self._recompute_summary(data)
        self._save_cached_game_data(pid, gid, data)
        return data

    def _mark_local_unlocked(self, profile_id, achievement_id, hardcore=False, ra_game_id=None):
        pid = _validate_profile_id(profile_id)
        aid = int(achievement_id)
        candidates = []
        if ra_game_id is not None:
            candidates.append(int(ra_game_id))
        else:
            with self._lock:
                candidates.extend(gid for (p, gid) in self._game_data_cache if p == pid)
        for gid in candidates:
            data = self._load_cached_game_data(pid, gid)
            if not data:
                continue
            changed = False
            for ach in data.get("achievements") or []:
                if ach.get("id") == aid:
                    if not ach.get("unlocked") or (hardcore and not ach.get("hardcore")):
                        ach["unlocked"] = True
                        if hardcore:
                            ach["hardcore"] = True
                        changed = True
            if changed:
                self._recompute_summary(data)
                self._save_cached_game_data(pid, gid, data)

    def award_achievement(self, profile_id, achievement_id, hardcore=False, *, ra_game_id=None, game_id=None):
        """Award an achievement via Connect API; queues offline on network failure."""
        pid = _validate_profile_id(profile_id)
        try:
            aid = int(achievement_id)
        except (TypeError, ValueError):
            raise RetroAchievementsError("bad_achievement_id", f"invalid achievement id: {achievement_id!r}") from None
        if aid <= 0:
            raise RetroAchievementsError("bad_achievement_id", f"invalid achievement id: {achievement_id!r}")

        acct = self.account_store.load(pid)
        if not acct:
            raise RetroAchievementsError("not_linked", "RetroAchievements account is not linked for this profile")

        hc_int = 1 if hardcore else 0
        validation = hashlib.md5(f"{aid}{acct['username']}{hc_int}".encode("utf-8")).hexdigest()
        try:
            body = self._request({
                "r": "awardachievement",
                "u": acct["username"],
                "t": acct["token"],
                "a": str(aid),
                "h": str(hc_int),
                "v": validation,
            })
            self._mark_local_unlocked(pid, aid, hardcore=bool(hardcore), ra_game_id=ra_game_id)
            return {
                "ok": True,
                "queued": False,
                "achievement_id": aid,
                "hardcore": bool(hardcore),
                "score": body.get("Score"),
                "achievements_remaining": body.get("AchievementsRemaining"),
            }
        except RetroAchievementsError as e:
            if e.code != "network_error":
                raise
            queue = self._load_pending(pid)
            already = any(
                q.get("achievement_id") == aid and bool(q.get("hardcore")) == bool(hardcore)
                for q in queue
            )
            if not already:
                queue.append({
                    "achievement_id": aid,
                    "hardcore": bool(hardcore),
                    "ra_game_id": int(ra_game_id) if ra_game_id is not None else None,
                    "game_id": str(game_id) if game_id is not None else None,
                    "unlocked_at": time.time(),
                })
                self._save_pending(pid, queue)
            self._mark_local_unlocked(pid, aid, hardcore=bool(hardcore), ra_game_id=ra_game_id)
            return {
                "ok": True,
                "queued": True,
                "achievement_id": aid,
                "hardcore": bool(hardcore),
            }

    def pending_unlocks(self, profile_id):
        """Return a copy of the pending offline unlock queue for `profile_id`."""
        return self._load_pending(profile_id)

    def flush_pending(self, profile_id):
        """Replay queued offline achievement unlocks when connectivity is restored."""
        pid = _validate_profile_id(profile_id)
        queue = self._load_pending(pid)
        if not queue:
            return {"ok": True, "flushed": 0, "remaining": 0, "flushed_ids": []}

        acct = self.account_store.load(pid)
        if not acct:
            return {"ok": False, "flushed": 0, "remaining": len(queue), "flushed_ids": []}

        remaining = []
        flushed_ids = []
        for item in queue:
            aid = item.get("achievement_id")
            hc = bool(item.get("hardcore"))
            if not isinstance(aid, int) or aid <= 0:
                continue
            hc_int = 1 if hc else 0
            validation = hashlib.md5(f"{aid}{acct['username']}{hc_int}".encode("utf-8")).hexdigest()
            try:
                self._request({
                    "r": "awardachievement",
                    "u": acct["username"],
                    "t": acct["token"],
                    "a": str(aid),
                    "h": str(hc_int),
                    "v": validation,
                })
                flushed_ids.append(aid)
            except RetroAchievementsError as e:
                if e.code == "network_error":
                    remaining.append(item)
                else:
                    # Permanent server rejection (e.g., already unlocked); do not retry forever
                    flushed_ids.append(aid)

        self._save_pending(pid, remaining)
        return {
            "ok": True,
            "flushed": len(flushed_ids),
            "remaining": len(remaining),
            "flushed_ids": flushed_ids,
        }

    def evaluate_ram_snapshot(self, profile_id, game_id, ra_game_id, mem_bytes, *, hardcore=False):
        """Evaluate locked achievements against RAM bytes (tracking previous frame & hit counts),
        award/queue newly unlocked ones, and return events."""
        pid = _validate_profile_id(profile_id)
        gid = int(ra_game_id)
        local_gid = str(game_id)
        self.bind_game(pid, local_gid, gid)

        data = self._load_cached_game_data(pid, gid)
        if data is None:
            data = self.fetch_game_data(pid, gid)

        ram_key = (pid, local_gid, gid)
        with self._lock:
            prev_mem = self._prev_ram.get(ram_key)

        events = []
        changed = False
        for ach in data.get("achievements") or []:
            if ach.get("unlocked"):
                continue
            mem_addr = ach.get("mem_addr") or ""
            if not mem_addr:
                continue
            hit_key = (pid, local_gid, gid, ach["id"])
            with self._lock:
                hit_state = self._hit_states.setdefault(hit_key, {})
            if evaluate_mem_condition(mem_bytes, mem_addr, prev_mem_bytes=prev_mem, hit_state=hit_state):
                ach["unlocked"] = True
                ach["hardcore"] = bool(hardcore)
                changed = True
                with self._lock:
                    self._hit_states.pop(hit_key, None)
                award_res = self.award_achievement(
                    pid,
                    ach["id"],
                    hardcore=hardcore,
                    ra_game_id=gid,
                    game_id=local_gid,
                )
                events.append({
                    "event": "achievement_unlocked",
                    "profile": pid,
                    "game_id": local_gid,
                    "ra_game_id": gid,
                    "queued": bool(award_res.get("queued")),
                    "achievement": {
                        "id": ach["id"],
                        "title": ach["title"],
                        "description": ach["description"],
                        "points": ach["points"],
                        "badge_url": ach.get("badge_url"),
                        "hardcore": bool(hardcore),
                    },
                })

        with self._lock:
            if isinstance(mem_bytes, (bytes, bytearray, memoryview)):
                self._prev_ram[ram_key] = bytes(mem_bytes)

        if changed:
            self._recompute_summary(data)
            self._save_cached_game_data(pid, gid, data)

        return events

    def get_profile_progress(self, profile_id, game_id, *, ra_game_id=None):
        """Return `{ra_game_id, unlocked_count, total_count, unlocked_points, total_points, achievements}`."""
        pid = _validate_profile_id(profile_id)
        resolved_ra_id = int(ra_game_id) if ra_game_id is not None else self._lookup_bound_game(pid, game_id)
        if resolved_ra_id is None:
            return {
                "ra_game_id": None,
                "unlocked_count": 0,
                "total_count": 0,
                "unlocked_points": 0,
                "total_points": 0,
                "achievements": [],
            }

        data = self._load_cached_game_data(pid, resolved_ra_id)
        if data is None:
            try:
                data = self.fetch_game_data(pid, resolved_ra_id)
            except RetroAchievementsError:
                return {
                    "ra_game_id": resolved_ra_id,
                    "unlocked_count": 0,
                    "total_count": 0,
                    "unlocked_points": 0,
                    "total_points": 0,
                    "achievements": [],
                }

        self._recompute_summary(data)
        return {
            "ra_game_id": resolved_ra_id,
            "title": data.get("title") or "",
            "unlocked_count": int(data["unlocked_count"]),
            "total_count": int(data["total_count"]),
            "unlocked_points": int(data["unlocked_points"]),
            "total_points": int(data["total_points"]),
            "achievements": [dict(a) for a in (data.get("achievements") or [])],
        }
