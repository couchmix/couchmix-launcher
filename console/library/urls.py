"""A game's identity is its URL, normalized, and its ID is a hash of that.

Two spellings of the same address have to land on the same game (and the
same save), so the URL is normalized before it's hashed:

  - http or https only;
  - scheme and host lowercased, the host IDNA-encoded;
  - no default port, no fragment, no userinfo (refused, not dropped:
    a password in a game's identity would end up in game.json and the logs);
  - an empty path becomes "/";
  - the path and query are kept as typed, except that characters a request
    line can't carry (spaces, non-ASCII) are percent-encoded. Existing %XX
    escapes are left alone, so "%7E" and "~" stay different games. Servers
    may treat them the same; the cost is a duplicate entry, never a wrong
    cart.

No URL shorthands: "github.com/x" without a scheme is refused, not guessed.
"""

import hashlib
import ipaddress
import re
from urllib.parse import unquote

DEFAULT_PORTS = {"http": 80, "https": 443}

# Characters left alone in the path and query: RFC 3986's unreserved and
# reserved sets, plus "%" for escapes already there. Everything else
# (space, controls are refused earlier, non-ASCII, "\"<>\\^`{|}") is encoded.
_SAFE = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]")
_HOST_LABEL = re.compile(r"^[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?$")


class BadURL(ValueError):
    """reason is a short code the launcher can turn into a sentence."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def _encode(part):
    out = []
    for ch in part:
        if _SAFE.match(ch):
            out.append(ch)
        else:
            out.extend(f"%{b:02X}" for b in ch.encode("utf-8"))
    return "".join(out)


def _host(raw):
    """Lowercase, IDNA-encode and sanity-check a host. Returns (host, is_ipv6)."""
    if raw.startswith("["):
        if not raw.endswith("]"):
            raise BadURL("bad_host", "unclosed [ in the host")
        try:
            ip = ipaddress.IPv6Address(raw[1:-1])
        except ValueError:
            raise BadURL("bad_host", f"{raw!r} is not an IPv6 address") from None
        if ip.scope_id is not None:
            raise BadURL("bad_host", "IPv6 zone IDs aren't supported")
        return f"[{ip.compressed}]", True
    host = raw.lower()
    if not host:
        raise BadURL("bad_host", "the address has no host")
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as e:
            raise BadURL("bad_host", f"{raw!r} is not a valid host name ({e})") from None
    labels = host[:-1].split(".") if host.endswith(".") else host.split(".")
    if len(host) > 253 or not all(len(lb) <= 63 and _HOST_LABEL.match(lb) for lb in labels):
        raise BadURL("bad_host", f"{raw!r} is not a valid host name")
    bare = host[:-1] if host.endswith(".") else host
    if bare == "localhost" or bare.endswith(".localhost"):
        raise BadURL("bad_host", f"{raw!r} is a local host name")
    if not host.endswith("."):
        try:
            ip = ipaddress.IPv4Address(host)
        except ValueError:
            pass
        else:
            return str(ip), False
    if re.match(r"^(?:0x[0-9a-f]*|[0-9]+)$", labels[-1]):
        raise BadURL("bad_host", f"{raw!r} is not a valid host name")
    return host, False


def normalize(raw):
    """Return the normalized URL, or raise BadURL."""
    if not isinstance(raw, str):
        raise BadURL("empty", "no address given")
    url = raw.strip()
    if not url:
        raise BadURL("empty", "no address given")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in url):
        raise BadURL("bad_chars", "the address contains control characters")
    try:
        url.encode("utf-8")  # a lone surrogate (JSON allows "\ud800") can't be
    except UnicodeEncodeError:
        raise BadURL("bad_chars", "the address contains characters that aren't text") from None

    # Split by hand rather than with urlsplit, which drops an empty "?" and
    # quietly accepts things like "http:/x".
    url = url.split("#", 1)[0]
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://(.*)$", url, re.S)
    if not m:
        if re.match(r"^https?:", url, re.I):
            raise BadURL("bad_scheme", "the address must start with http:// or https://")
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", url) and not re.match(r"^[^:/]+:\d", url):
            scheme = url.split(":", 1)[0].lower()
            raise BadURL("bad_scheme", f"{scheme}: addresses aren't supported; use http or https")
        raise BadURL("bad_scheme", "the address must start with http:// or https://")
    scheme, rest = m.group(1).lower(), m.group(2)
    if scheme not in DEFAULT_PORTS:
        raise BadURL("bad_scheme", f"{scheme}: addresses aren't supported; use http or https")

    # The authority ends at the first "/" or "?".
    cut = len(rest)
    for sep in "/?":
        i = rest.find(sep)
        if i != -1:
            cut = min(cut, i)
    authority, tail = rest[:cut], rest[cut:]
    if "@" in authority:
        raise BadURL("userinfo", "addresses with a user name or password aren't supported")
    if "\\" in authority:
        raise BadURL("bad_host", "backslash in the host")

    port = None
    if authority.startswith("["):
        end = authority.find("]")
        if end == -1:
            raise BadURL("bad_host", "unclosed [ in the host")
        hostpart, portpart = authority[:end + 1], authority[end + 1:]
        if portpart and not portpart.startswith(":"):
            raise BadURL("bad_host", f"unexpected {portpart!r} after the host")
        portpart = portpart[1:]
    else:
        hostpart, _, portpart = authority.partition(":")
    if portpart:
        # isascii too: "²".isdigit() is true, and int() can't read it.
        if not (portpart.isascii() and portpart.isdigit()) or not 0 < int(portpart) < 65536:
            raise BadURL("bad_port", f"{portpart!r} is not a port number")
        port = int(portpart)
    host, _ = _host(hostpart)
    netloc = host if port in (None, DEFAULT_PORTS[scheme]) else f"{host}:{port}"

    path, q, query = tail.partition("?")
    path = _encode(path) or "/"
    out = f"{scheme}://{netloc}{path}"
    if q:
        out += "?" + _encode(query)
    return out


def game_id(normalized):
    """First 16 hex digits of the normalized URL's SHA-256."""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def file_stem(normalized):
    """The last path segment without its extension: the name of last resort
    for a cart whose manifest has none. "" when the path is just "/"."""
    rest = normalized.split("://", 1)[-1].split("?", 1)[0]
    path = rest[rest.find("/"):] if "/" in rest else ""
    seg = path.rstrip("/").rsplit("/", 1)[-1]
    if "." in seg:
        seg = seg.rsplit(".", 1)[0]
    return display_text(unquote(seg))


def display_text(s, limit=100):
    """s as one line for the TV: no control characters (a %0A in a URL,
    a NUL in a manifest), runs of space collapsed, at most limit chars."""
    s = "".join(ch if ch.isprintable() else " " for ch in s)
    return " ".join(s.split())[:limit]


_ITCH_URI = re.compile(r"^itch://([1-9][0-9]*)$")
_ITCH_HOST = re.compile(r"^[a-z0-9][a-z0-9-]*\.itch\.io$")


def itch_uri(game_id):
    """Canonical stable identity URI for an itch.io game: itch://<game_id>."""
    if isinstance(game_id, bool):
        raise BadURL("bad_itch_id", "invalid itch.io game id")
    try:
        gid = int(game_id)
    except (TypeError, ValueError):
        raise BadURL("bad_itch_id", "invalid itch.io game id") from None
    if gid <= 0:
        raise BadURL("bad_itch_id", "itch.io game id must be positive")
    return f"itch://{gid}"


def is_itch_uri(value):
    return isinstance(value, str) and _ITCH_URI.fullmatch(value) is not None


def itch_game_id(value):
    m = _ITCH_URI.fullmatch(value) if isinstance(value, str) else None
    return int(m.group(1)) if m else None


_MOONLIGHT_UUID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_MOONLIGHT_URI = re.compile(r"^moonlight://([a-z0-9][a-z0-9._-]{0,127})/([1-9][0-9]*)$")


def moonlight_url(host_uuid, app_id):
    """Canonical stable identity URI for a Moonlight streamed app:
    moonlight://<host_uuid>/<app_id>."""
    if not isinstance(host_uuid, str):
        raise BadURL("bad_moonlight_id", "invalid Moonlight host UUID")
    uid = host_uuid.strip().lower()
    if not _MOONLIGHT_UUID.fullmatch(uid):
        raise BadURL("bad_moonlight_id", f"invalid Moonlight host UUID: {host_uuid!r}")
    if isinstance(app_id, bool):
        raise BadURL("bad_moonlight_id", "invalid Moonlight app id")
    try:
        aid = int(app_id)
    except (TypeError, ValueError):
        raise BadURL("bad_moonlight_id", "invalid Moonlight app id") from None
    if aid <= 0:
        raise BadURL("bad_moonlight_id", "Moonlight app id must be positive")
    return f"moonlight://{uid}/{aid}"


moonlight_uri = moonlight_url


def is_moonlight_url(value):
    return isinstance(value, str) and _MOONLIGHT_URI.fullmatch(value) is not None


is_moonlight_uri = is_moonlight_url


def parse_moonlight_url(value):
    """Return (host_uuid, app_id) if value is a canonical moonlight:// URI, else None."""
    m = _MOONLIGHT_URI.fullmatch(value) if isinstance(value, str) else None
    return (m.group(1), int(m.group(2))) if m else None


def parse_itch_page_url(raw):
    """If raw is an itch.io game page URL (https://<creator>.itch.io/<slug>),
    return (creator, slug, canonical_page_url); else None."""
    if not isinstance(raw, str):
        return None
    try:
        norm = normalize(raw)
    except BadURL:
        return None
    rest = norm.split("://", 1)[1]
    host, _, tail = rest.partition("/")
    host = host.split(":", 1)[0].lower()
    if not _ITCH_HOST.fullmatch(host):
        return None
    path = tail.split("?", 1)[0].strip("/")
    if not path:
        return None
    parts = [p for p in path.split("/") if p]
    if not parts:
        return None
    # Strip trailing /data.json if someone pasted that directly
    if len(parts) >= 2 and parts[-1] == "data.json":
        parts = parts[:-1]
    if len(parts) != 1:
        return None
    slug = parts[0]
    creator = host[: -len(".itch.io")]
    return creator, slug, f"https://{host}/{slug}"


def redact_url(url):
    """Remove query string and fragment from a URL so signed tokens never leak."""
    if not isinstance(url, str) or not url:
        return ""
    base = url.split("#", 1)[0]
    if "?" in base:
        return base.split("?", 1)[0] + "?<redacted>"
    return base
