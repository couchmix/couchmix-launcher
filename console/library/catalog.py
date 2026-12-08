"""A Couchmix catalog lists game manifests in publisher order.

The original catalog URL is the base for game identities, even when a host
redirects the request to a versioned release or a temporary signed URL.
"""

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from library import Fail, dev_publisher, urls

CATALOG_MAX = 4 << 20
URL_MAX = 4096
# Resolving short relative paths can repeat a long base many thousands of times.
RESOLVED_URLS_MAX = 16 << 20


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate object key")
    return obj


def _invalid_constant(token):
    raise ValueError(f"{token} is not a JSON number")


def _text(value, limit):
    return urls.display_text(value, limit) if isinstance(value, str) else ""


def _manifest_url(reference, source):
    if not isinstance(reference, str) or not reference.strip():
        return None
    if len(reference.encode("utf-8", errors="surrogatepass")) > URL_MAX or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in reference
    ):
        return None
    reference = reference.strip()
    try:
        # urljoin silently repairs malformed absolute URLs and drops an
        # empty query. Preserve the same identity as a direct game link.
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", reference):
            address = reference
        else:
            address = urllib.parse.urljoin(source, reference)
            _, separator, query = reference.partition("#")[0].partition("?")
            if separator and not query:
                address = address.partition("#")[0].partition("?")[0] + "?"
        address = urls.normalize(address)
    except ValueError:
        return None
    if len(address) > URL_MAX or (source.startswith("https://") and address.startswith("http://")):
        return None
    if dev_publisher.scope(address) and not dev_publisher.for_request(source, address):
        return None
    return address


def _source_url(url):
    try:
        address = urls.normalize(url)
    except urls.BadURL as e:
        raise Fail("access_denied", e.detail) from None
    if len(address) > URL_MAX:
        raise Fail("access_denied", "catalog URL is longer than 4096 bytes")
    return address


def parse_catalog(raw, url):
    """Read UTF-8 catalog bytes. Skip unusable links and keep the first duplicate."""
    if len(raw) > CATALOG_MAX:
        raise Fail("too_large", "catalog is over 4 MiB")
    source = _source_url(url)
    try:
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise Fail("invalid_catalog", "catalog is not valid UTF-8 JSON") from None
    if not isinstance(obj, dict) or type(obj.get("couchmix_catalog")) is not int or obj["couchmix_catalog"] != 1:
        raise Fail("invalid_catalog", "expected a Couchmix catalog with couchmix_catalog set to 1")
    name = _text(obj.get("name"), 100)
    if not name or not isinstance(obj.get("games"), list):
        raise Fail("invalid_catalog", "a catalog needs a name and a games array")
    games = []
    seen = set()
    url_bytes = 0
    for entry in obj["games"]:
        if not isinstance(entry, dict):
            continue
        manifest = _manifest_url(entry.get("manifest"), source)
        if manifest is None:
            continue
        identity = urls.manifest_url(manifest)
        if identity in seen:
            continue
        url_bytes += len(manifest)  # normalized URLs are ASCII
        if url_bytes > RESOLVED_URLS_MAX:
            raise Fail("too_large", "resolved catalog links exceed 16 MiB")
        seen.add(identity)
        games.append({"manifest": manifest, "note": _text(entry.get("note"), 1000)})
    return {"couchmix_catalog": 1, "name": name, "description": _text(obj.get("description"), 1000), "games": games}


def fetch_catalog(url, *, allow_private=False, timeout=15):
    """Return the parsed catalog and bounded source bytes for the offline cache."""
    from library import fetch
    limit = CATALOG_MAX
    url = _source_url(url)
    headers = {"User-Agent": fetch.USER_AGENT, "Accept-Encoding": "identity"}
    req = urllib.request.Request(url, headers=headers)
    hops = []
    opener = fetch.build_opener(hops, allow_private=allow_private, grant=dev_publisher.scope(url))
    in_body = False
    try:
        with opener.open(req, timeout=timeout) as response:
            in_body = True
            if response.status != 200:
                raise fetch.Fail("publisher_unavailable", f"unexpected HTTP status {response.status}")
            expected = response.length
            if expected is not None and expected > limit:
                raise fetch.Fail("too_large", "catalog is over 4 MiB")
            raw = bytearray()
            deadline = time.monotonic() + timeout
            while len(raw) <= limit:
                if time.monotonic() >= deadline:
                    raise fetch.Fail("interrupted", "catalog download timed out")
                chunk = response.read1(min(fetch.CHUNK, limit + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > limit:
                raise fetch.Fail("too_large", "catalog is over 4 MiB")
            if expected is not None and len(raw) != expected:
                raise fetch.Fail("interrupted", f"connection closed after {len(raw)} of {expected} bytes")
    except urllib.error.HTTPError as e:
        e.close()
        raise fetch.classify_http(e.code, e.headers, urllib.parse.urlsplit(e.url).hostname, len(hops)) from None
    except (OSError, http.client.HTTPException) as e:
        host = urllib.parse.urlsplit(hops[-1] if hops else url).hostname
        if isinstance(e, urllib.error.URLError) and isinstance(e.reason, BaseException):
            e = e.reason
        raise fetch.classify_os(e, host, in_body) from None
    return parse_catalog(raw, url), bytes(raw)
