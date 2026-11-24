"""Phase 2 Ed25519-signed curation metadata overlay (docs/MILESTONE_022.md).

Zero third-party dependencies (includes a compact RFC 8032 Ed25519 verifier
using Python's arbitrary-precision ints and hashlib.sha512).

Contains metadata ONLY — zero game binaries, zero download URLs, and zero
re-hosted artwork. Maps itch_game_id -> verified adapter, upload matching hint,
Phase 2 HTML5 controller-to-key preset, local player count, and tested boards.
"""

import base64
import fnmatch
import hashlib
import json
import os
import tempfile
import threading
import time

from library import fetch

from runner import manifest as mf

INDEX_MAX_BYTES = 2 * 1024 * 1024
INDEX_VERSION = 1
VALID_BOARDS = frozenset(("pi5", "rock5c"))


BUNDLED_INDEX = os.path.join(os.path.dirname(__file__), "itch-curation-v1.json")
PUBLISHED_INDEX = "https://gist.githubusercontent.com/criccomini/9579a90c77a4da0af97e6184f4d859ee/raw/itch-curation-v1.json"
PUBLIC_KEY = "mx4I00Q/0U33DDLTfh7B4z9xUFXiu3uBwuQbY434aD8="

class CurationError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


# ─── Pure-Python RFC 8032 Ed25519 verification ────────────────────────────

_Q = (1 << 255) - 19
_L = (1 << 252) + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if (x * x - xx) % _Q != 0:
        raise ValueError("not a point on curve")
    if x % 2 != 0:
        x = _Q - x
    return x


_BY = (4 * pow(5, _Q - 2, _Q)) % _Q
_BX = _xrecover(_BY)
_B = (_BX % _Q, _BY % _Q, 1, (_BX * _BY) % _Q)


def _ed_add(P, Q):
    x1, y1, z1, t1 = P
    x2, y2, z2, t2 = Q
    A = ((y1 - x1) * (y2 - x2)) % _Q
    B = ((y1 + x1) * (y2 + x2)) % _Q
    C = (2 * _D * t1 * t2) % _Q
    D = (2 * z1 * z2) % _Q
    E = (B - A) % _Q
    F = (D - C) % _Q
    G = (D + C) % _Q
    H = (B + A) % _Q
    return ((E * F) % _Q, (G * H) % _Q, (F * G) % _Q, (E * H) % _Q)


def _ed_mul(P, e):
    R = (0, 1, 1, 0)
    Q = P
    while e > 0:
        if e & 1:
            R = _ed_add(R, Q)
        Q = _ed_add(Q, Q)
        e >>= 1
    return R


def _encode_point(P):
    x, y, z, _ = P
    zi = pow(z, _Q - 2, _Q)
    x = (x * zi) % _Q
    y = (y * zi) % _Q
    bits = y | ((x & 1) << 255)
    return bits.to_bytes(32, "little")


def _decode_point(b):
    if len(b) != 32:
        raise ValueError("bad point length")
    y = int.from_bytes(b, "little")
    sign = (y >> 255) & 1
    y &= (1 << 255) - 1
    if y >= _Q:
        raise ValueError("y >= q")
    x = _xrecover(y)
    if (x & 1) != sign:
        if x == 0:
            raise ValueError("invalid sign bit for x=0")
        x = _Q - x
    return (x, y, 1, (x * y) % _Q)


def ed25519_public_from_seed(seed):
    """Derive 32-byte Ed25519 public key from 32-byte private seed (for tests/signing)."""
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return _encode_point(_ed_mul(_B, a))


def ed25519_sign(seed, message):
    """Sign message with 32-byte Ed25519 seed (for tests/publishing tools)."""
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    prefix = h[32:]
    pub = _encode_point(_ed_mul(_B, a))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    R = _encode_point(_ed_mul(_B, r))
    k = int.from_bytes(hashlib.sha512(R + pub + message).digest(), "little") % _L
    s = (r + k * a) % _L
    return R + s.to_bytes(32, "little")


def ed25519_verify(public_key, message, signature):
    """Return True if signature is a valid RFC 8032 Ed25519 signature over message."""
    if not (isinstance(public_key, (bytes, bytearray)) and len(public_key) == 32):
        return False
    if not (isinstance(signature, (bytes, bytearray)) and len(signature) == 64):
        return False
    try:
        A = _decode_point(public_key)
        R = _decode_point(signature[:32])
    except ValueError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(bytes(signature[:32]) + bytes(public_key) + message).digest(), "little") % _L
    left = _ed_mul(_B, s)
    right = _ed_add(R, _ed_mul(A, k))
    return _encode_point(left) == _encode_point(right)


# ─── Curation index signing & verification ────────────────────────────────

def canonical_payload_bytes(payload):
    """Deterministic UTF-8 JSON representation signed by Ed25519."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def sign_index(payload, seed):
    """Wrap a curation payload dict in an Ed25519-signed envelope."""
    sig = ed25519_sign(seed, canonical_payload_bytes(payload))
    return {
        "version": INDEX_VERSION,
        "alg": "ed25519",
        "signature": base64.b64encode(sig).decode("ascii"),
        "payload": payload,
    }


def verify_and_parse_index(raw_bytes, trusted_public_keys, *, max_bytes=INDEX_MAX_BYTES):
    """Verify size, JSON structure, Ed25519 signature, and schema of a curation index.

    Returns dict mapping int itch_game_id -> sanitized entry dict.
    Raises CurationError on any violation (oversized, bad signature, forbidden fields).
    """
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise CurationError("bad_index", "curation index must be bytes")
    if len(raw_bytes) > max_bytes:
        raise CurationError("too_large", f"curation index exceeds {max_bytes} bytes")
    try:
        doc = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise CurationError("bad_json", f"invalid curation JSON: {e}") from None
    if not isinstance(doc, dict) or type(doc.get("version")) is not int or doc.get("version") != INDEX_VERSION or doc.get("alg") != "ed25519":
        raise CurationError("bad_format", "unsupported curation index format")
    sig_b64 = doc.get("signature")
    payload = doc.get("payload")
    if not isinstance(sig_b64, str) or not isinstance(payload, dict):
        raise CurationError("bad_format", "missing signature or payload")
    try:
        sig = base64.b64decode(sig_b64, validate=True)
    except ValueError:
        raise CurationError("bad_signature", "signature isn't valid base64") from None

    msg = canonical_payload_bytes(payload)
    if not any(ed25519_verify(pk, msg, sig) for pk in trusted_public_keys):
        raise CurationError("bad_signature", "curation index signature failed verification")

    raw_games = payload.get("games")
    if not isinstance(raw_games, dict):
        raise CurationError("bad_format", "payload.games must be an object")

    entries = {}
    for k, v in raw_games.items():
        if not isinstance(v, dict):
            continue
        try:
            igid = int(k)
        except ValueError:
            continue
        if igid <= 0:
            continue
        # ToS guardrail: curation metadata may NEVER carry download URLs or mirror URLs
        for forbidden in ("download_url", "mirror_url", "cover_url", "archive_url", "url"):
            if forbidden in v:
                raise CurationError("forbidden_field", f"curation entry {igid} may not contain {forbidden!r}")
        keymap = v.get("keymap")
        if keymap is not None and (not isinstance(keymap, str) or keymap not in mf.WEB_KEYMAP_PRESETS):
            raise CurationError("bad_keymap", f"invalid keymap preset {keymap!r}")
        boards = [b for b in (v.get("boards") or []) if isinstance(b, str) and b in VALID_BOARDS]
        players = v.get("players")
        if not isinstance(players, int) or isinstance(players, bool) or not 1 <= players <= 8:
            players = None
        entries[igid] = {
            "itch_id": igid,
            "adapter": v.get("adapter") if isinstance(v.get("adapter"), str) else None,
            "upload_match": v.get("upload_match") if isinstance(v.get("upload_match"), str) else None,
            "keymap": keymap,
            "players": players,
            "boards": boards,
            "verified": bool(v.get("verified", True)),
        }
    return entries


def entry_matches_upload(entry, *, adapter=None, filename=None):
    """True if a signed curation entry applies to the selected adapter/upload."""
    if not isinstance(entry, dict):
        return False
    want_ad = entry.get("adapter")
    if want_ad and adapter and want_ad != adapter:
        return False
    want_match = entry.get("upload_match")
    if want_match and filename:
        fn = str(filename).lower()
        pat = str(want_match).lower()
        if not fnmatch.fnmatchcase(fn, pat):
            return False
    return True


def apply_curation(summary, entry, *, upload_filename=None):
    """Enrich an itch.io game summary with verified curation metadata (metadata only).
    Only applies verification/keymap/warning-suppression when the selected adapter
    and upload filename match the signed curation entry."""
    if not isinstance(summary, dict) or not isinstance(entry, dict):
        return summary
    fname = upload_filename or summary.get("upload_filename")
    if not entry_matches_upload(entry, adapter=summary.get("adapter"), filename=fname):
        return summary
    out = dict(summary)
    if entry.get("verified"):
        out["verified"] = True
        out["needs_gamepad_warning"] = False
    if entry.get("keymap"):
        out["keymap"] = entry["keymap"]
    if entry.get("players"):
        out["players"] = entry["players"]
    if entry.get("boards"):
        out["boards"] = list(entry["boards"])
    return out

class PublishedIndex:
    """Use the last verified local copy offline. Refresh only when browsing picks."""

    def __init__(self, cache_dir, public_key):
        self.path = os.path.join(cache_dir, "itch-curation-v1.json")
        self.keys = [base64.b64decode(public_key, validate=True)]
        self.next_check = 0
        self.lock = threading.Lock()

    def cached(self):
        try:
            with open(self.path, "rb") as src:
                return verify_and_parse_index(src.read(INDEX_MAX_BYTES + 1), self.keys)
        except (OSError, ValueError):
            return None

    def refresh(self):
        with self.lock:
            if time.monotonic() < self.next_check:
                return None
            self.next_check = time.monotonic() + 900
            with fetch.build_opener([]).open(PUBLISHED_INDEX, timeout=4) as src:
                raw = src.read(INDEX_MAX_BYTES + 1)
            entries = verify_and_parse_index(raw, self.keys)
            directory = os.path.dirname(self.path)
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory)
            try:
                with os.fdopen(fd, "wb") as dest:
                    dest.write(raw)
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            return entries
