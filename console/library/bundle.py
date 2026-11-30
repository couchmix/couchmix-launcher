"""Bundle index (`game.json`) parsing, validation, and comparison.

A bundle index lives outside the .cmx archive at a stable URL so a game's
console ID (hash of the normalized URL) and player saves stay intact across
updates, while the .cmx cartridge itself can live at immutable versioned URLs.

Format 1:
  {
    "couchmix_bundle": 1,
    "release": 2,
    "name": "Blocks",
    "version": "1.2.0",
    "creator": "You",
    "description": "...",
    "cart": {
      "url": "blocks-1.2.0.cmx",
      "sha256": "<64 hex chars>",
      "size": 12345678
    }
  }

Unknown top-level keys (such as future "packs") are ignored for forward
compatibility. Standard library only.
"""

import hashlib
import json
import os
import re
import urllib.parse
import zipfile

from library import urls
from runner import manifest as mf

FORMAT = 1
BUNDLE_MAX = 64 * 1024
_MiB = 1 << 20
_GiB = 1 << 30
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class NotABundle(Exception):
    """Valid JSON that is not a Couchmix bundle index."""


def _mib(n):
    if n >= _GiB:
        return f"{n / _GiB:.1f}".removesuffix(".0") + " GiB"
    return f"{n / _MiB:.0f} MiB" if n >= _MiB else f"{n} bytes"


def _whole(v):
    return (isinstance(v, int) and not isinstance(v, bool)) or (
        isinstance(v, float) and v.is_integer()
    )


def _no_dup_keys(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise mf.Refused("bundle_damaged", f"bundle index has the key {k[:64]!r} twice")
        seen.add(k)
    return dict(pairs)


def _line(v, limit):
    return (urls.display_text(v, limit) or None) if isinstance(v, str) else None


def _paragraphs(v, limit):
    if not isinstance(v, str):
        return None
    lines = (urls.display_text(ln, limit) for ln in v.replace("\r\n", "\n").split("\n"))
    return "\n".join(ln for ln in lines if ln)[:limit] or None


def looks_like_json(head, content_type=""):
    """Heuristic sniff before reading up to BUNDLE_MAX bytes from a stream."""
    if head[:4] in (b"PK\x03\x04", b"\x7fELF"):
        return False
    stripped = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if stripped.startswith(b"<"):
        return False
    if stripped.startswith((b"{", b"[")):
        return True
    return "json" in (content_type or "").lower()


def resolve_base_url(chain, fallback=None):
    """Choose the base URL for resolving relative links in a bundle index.

    Returns the last URL in chain ([request_url, *redirect_hops]) that has no
    query string, so hosts that redirect assets to signed blob URLs (such as
    GitHub Releases) resolve relative links against the release/tag URL rather
    than the signed blob URL. Falls back to `fallback` (or the last non-empty
    URL in `chain`) when every URL in the chain has a query string.
    """
    urls_in_chain = [u for u in chain if isinstance(u, str) and u]
    for u in reversed(urls_in_chain):
        if "?" not in u.split("#", 1)[0]:
            return u
    if fallback is not None:
        return fallback
    return urls_in_chain[-1] if urls_in_chain else ""


def parse(raw, base_url, *, allow_http=False, max_cart_bytes=None):
    """Parse and validate a game.json bundle index.

    Raises NotABundle if raw is valid JSON without a "couchmix_bundle" field,
    or runner.manifest.Refused on malformed/invalid bundle data.
    """
    if len(raw) > BUNDLE_MAX:
        raise mf.Refused(
            "bundle_damaged",
            f"bundle index is over {BUNDLE_MAX >> 10} KiB",
        )
    try:
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_no_dup_keys)
    except (UnicodeDecodeError, ValueError):
        raise mf.Refused("bundle_damaged", "bundle index isn't valid JSON") from None
    except RecursionError:
        raise mf.Refused("bundle_damaged", "bundle index is nested too deeply") from None
    if not isinstance(obj, dict) or "couchmix_bundle" not in obj:
        raise NotABundle("not a Couchmix bundle index")

    fmt = obj.get("couchmix_bundle")
    if not _whole(fmt):
        raise mf.Refused(
            "bundle_damaged",
            'bundle index has no valid "couchmix_bundle" format number',
        )
    fmt = int(fmt)
    if fmt != FORMAT:
        raise mf.Refused(
            "format_unsupported",
            f"made for bundle format {fmt}; this console reads format {FORMAT}",
        )

    release = obj.get("release")
    if release is not None:
        if not _whole(release) or int(release) < 1:
            raise mf.Refused(
                "bundle_damaged",
                'bundle "release" must be a positive whole number',
            )
        release = int(release)

    cart = obj.get("cart")
    if not isinstance(cart, dict):
        raise mf.Refused("bundle_damaged", 'bundle index has no "cart" object')

    raw_url = cart.get("url")
    if (
        not isinstance(raw_url, str)
        or not raw_url.strip()
        or len(raw_url.encode("utf-8", errors="surrogatepass")) > 4096
        or any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw_url)
    ):
        raise mf.Refused(
            "bundle_damaged",
            'bundle "cart.url" must be a non-empty URL string',
        )
    try:
        resolved = urllib.parse.urljoin(base_url, raw_url.strip())
        cart_url = urls.normalize(resolved)
    except urls.BadURL as e:
        raise mf.Refused(
            "bundle_damaged",
            f'bundle "cart.url" is not valid: {e.detail}',
        ) from None
    except ValueError as e:
        raise mf.Refused(
            "bundle_damaged",
            f'bundle "cart.url" is not valid: {e}',
        ) from None
    if not allow_http and cart_url.startswith("http://"):
        raise mf.Refused(
            "bundle_damaged",
            "an https bundle cannot point to an http cartridge",
        )

    sha = cart.get("sha256")
    if not isinstance(sha, str) or _SHA256_RE.fullmatch(sha) is None:
        raise mf.Refused(
            "bundle_damaged",
            'bundle "cart.sha256" must be a 64-character hex SHA-256 digest',
        )
    sha = sha.lower()

    size = cart.get("size")
    if size is not None:
        if not _whole(size) or int(size) <= 0:
            raise mf.Refused(
                "bundle_damaged",
                'bundle "cart.size" must be a positive whole number of bytes',
            )
        size = int(size)
        if max_cart_bytes is not None and size > max_cart_bytes:
            raise mf.Refused(
                "too_large",
                f"the cartridge is {_mib(size)}; the limit is {_mib(max_cart_bytes)}",
            )

    return {
        "format": FORMAT,
        "base_url": base_url,
        "release": release,
        "name": _line(obj.get("name"), 100),
        "version": _line(obj.get("version"), 40),
        "creator": _line(obj.get("creator"), 100),
        "description": _paragraphs(obj.get("description"), 1000),
        "cart": {
            "url": cart_url,
            "sha256": sha,
            "size": size,
        },
    }


def compare_update(installed_sha256, installed_release, bundle_info):
    """Classify a parsed bundle relative to what is installed.

    Returns "rollback", "up_to_date", or "update_available".
    """
    remote_release = bundle_info.get("release")
    if (
        installed_release is not None
        and remote_release is not None
        and remote_release < installed_release
    ):
        return "rollback"
    cart_sha = bundle_info["cart"]["sha256"]
    if installed_sha256 and cart_sha == installed_sha256.lower():
        return "up_to_date"
    return "update_available"


def build_index(cmx_path, cart_url, *, release=None, manifest_obj=None):
    """Build a format-1 bundle index dict for a packed .cmx file."""
    h = hashlib.sha256()
    with open(cmx_path, "rb") as f:
        while chunk := f.read(_MiB):
            h.update(chunk)
    size = os.path.getsize(cmx_path)

    if manifest_obj is None:
        try:
            with zipfile.ZipFile(cmx_path) as z:
                raw = z.read("manifest.json")
            manifest_obj = mf.loads(raw)
        except (OSError, zipfile.BadZipFile, KeyError, mf.Refused):
            manifest_obj = {}

    out = {"couchmix_bundle": FORMAT}
    if release is not None:
        if not _whole(release) or int(release) < 1:
            raise ValueError("release must be a positive integer")
        out["release"] = int(release)
    if isinstance(manifest_obj, dict):
        for key, fn, limit in (
            ("name", _line, 100),
            ("version", _line, 40),
            ("creator", _line, 100),
            ("description", _paragraphs, 1000),
        ):
            cleaned = fn(manifest_obj.get(key), limit)
            if cleaned:
                out[key] = cleaned
    out["cart"] = {
        "url": cart_url,
        "sha256": h.hexdigest(),
        "size": size,
    }
    return out
