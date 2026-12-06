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
_LOCAL_ID = re.compile(r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+$")
_LOCAL_ID_MAX = 128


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


def _split_authority_tail(normalized):
    """Return (scheme_and_authority, path, sep, query) for a normalized URL."""
    scheme, _, rest = normalized.partition("://")
    cut = len(rest)
    for sep in "/?":
        i = rest.find(sep)
        if i != -1:
            cut = min(cut, i)
    authority, tail = rest[:cut], rest[cut:]
    path, q, query = tail.partition("?")
    return f"{scheme}://{authority}", path, q, query


def manifest_url(normalized):
    """Canonical spelling used to identify a game and its saves.

    Pasting .../game.cmx derives .../game.cmx.json (inserting .json on the path
    before any query string), so pasting either .cmx or .cmx.json maps to the
    same game ID. Fetches use the normalized URL the player entered.
    """
    prefix, path, q, query = _split_authority_tail(normalized)
    if path.lower().endswith(".cmx"):
        path = path + ".json"
    return f"{prefix}{path}{q}{query}"


def cart_url_from_manifest(normalized):
    """Derive a sibling .cmx URL from a .cmx.json URL, or None."""
    prefix, path, q, query = _split_authority_tail(normalized)
    if path.lower().endswith(".cmx.json"):
        return f"{prefix}{path[:-5]}{q}{query}"
    return None


def catalog_source(raw):
    """Recognize the catalog shortcuts accepted by Add a game.

    A URL without the conventional filename can be followed explicitly.
    Keep this separate from normalize(): a game publisher's relative URL
    never implies a GitHub repository.
    """
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    repo = re.fullmatch(r"([a-zA-Z0-9][a-zA-Z0-9-]*)/([a-zA-Z0-9_.-]+)", value)
    if (repo and repo[1].lower() != "localhost" and repo[2] not in (".", "..")
            and not repo[2].lower().endswith((".cmx", ".cmx.json"))):
        return f"https://github.com/{value}/releases/latest/download/catalog.json"
    try:
        url = normalize(raw)
    except BadURL:
        return None
    if _split_authority_tail(url)[1].lower().endswith("/catalog.json"):
        return url
    return None


def local_url(manifest_id):
    """Canonical source identifier for a locally uploaded cartridge."""
    if (not isinstance(manifest_id, str) or len(manifest_id) > _LOCAL_ID_MAX
            or _LOCAL_ID.fullmatch(manifest_id) is None):
        raise BadURL("bad_id", "local cartridge id isn't valid")
    return f"local:{manifest_id}"


def is_local_url(value):
    """Whether value is a valid local:<manifest_id> source identifier."""
    if not isinstance(value, str) or not value.startswith("local:"):
        return False
    ident = value[6:]
    return len(ident) <= _LOCAL_ID_MAX and _LOCAL_ID.fullmatch(ident) is not None


def record_id(normalized):
    """Library record ID for a normalized HTTP(S) URL or a local:<id> source."""
    return game_id(normalized) if is_local_url(normalized) else game_id(manifest_url(normalized))


def game_id(normalized):
    """First 16 hex digits of the normalized URL's SHA-256."""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def file_stem(normalized):
    """The last path segment without its extension: the name of last resort
    for a cart whose manifest has none. "" when the path is just "/"."""
    if is_local_url(normalized):
        return display_text(normalized[6:])
    rest = normalized.split("://", 1)[-1].split("?", 1)[0]
    path = rest[rest.find("/"):] if "/" in rest else ""
    seg = path.rstrip("/").rsplit("/", 1)[-1]
    low = seg.lower()
    if low.endswith(".cmx.json"):
        seg = seg[:-9]
    elif "." in seg:
        seg = seg.rsplit(".", 1)[0]
    return display_text(unquote(seg))


def display_text(s, limit=100):
    """s as one line for the TV: no control characters (a %0A in a URL,
    a NUL in a manifest), runs of space collapsed, at most limit chars."""
    s = "".join(ch if ch.isprintable() else " " for ch in s)
    return " ".join(s.split())[:limit]
