"""The public-internet endpoint contract shared by carts and their gate.

Names use Python's standard-library IDNA 2003 codec, followed by strict
ASCII hostname-label validation. Stored names are A-labels, never Unicode;
display code may show those same unambiguous names to the player.
"""

import hashlib
import ipaddress
import json
import re

POLICY_VERSION = 1
SCOPE = "public-internet"
MAX_ENDPOINTS = 16
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
_NUMERIC = re.compile(r"^(?:0x[0-9a-f]*|[0-9]+)$")


class PolicyError(ValueError):
    """A declaration or request cannot name an allowed endpoint."""


def canonical_host(host):
    if not isinstance(host, str) or not host.strip():
        raise PolicyError("not a host name")
    host = host.strip().lower()
    if "*" in host:
        raise PolicyError("wildcards aren't allowed")
    if "://" in host:
        raise PolicyError("a scheme isn't allowed")
    if "/" in host or "\\" in host:
        raise PolicyError("a path isn't allowed")
    try:
        ipaddress.ip_address(host.strip("[]").rstrip("."))
    except ValueError:
        pass
    else:
        raise PolicyError("IP addresses aren't allowed")
    if ":" in host:
        raise PolicyError("a port isn't allowed in the host")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise PolicyError("not a host name") from None
    if host.endswith("."):
        host = host[:-1]
    labels = host.split(".")
    if host == "localhost" or host.endswith(".localhost"):
        raise PolicyError("localhost isn't allowed")
    if _NUMERIC.fullmatch(labels[-1]):
        raise PolicyError("IP addresses aren't allowed")
    if len(host) > 253 or not all(len(s) <= 63 and _LABEL.fullmatch(s) for s in labels):
        raise PolicyError("not a host name")
    if len(labels) < 2 or host.endswith(".local"):
        raise PolicyError("local network names aren't allowed")
    # Validate existing A-labels as well as Unicode inputs. Otherwise a
    # malformed xn-- label could acquire different meanings in consumers.
    try:
        if host.encode("ascii").decode("idna").encode("idna").decode("ascii").lower() != host:
            raise UnicodeError()
    except UnicodeError:
        raise PolicyError("not a host name") from None
    return host


def canonical_endpoints(manifest_obj):
    """Read a manifest's net.endpoints; return a sorted, duplicate-free set."""
    net = manifest_obj.get("net")
    if net is None:
        return []
    if not isinstance(net, dict):
        raise PolicyError('"net" isn\'t an object')
    endpoints = net.get("endpoints", [])
    if not isinstance(endpoints, list):
        raise PolicyError('"net"."endpoints" isn\'t a list')
    if len(endpoints) > MAX_ENDPOINTS:
        raise PolicyError(f"the cart lists {len(endpoints)} network endpoints; at most {MAX_ENDPOINTS} are allowed")
    out = set()
    for n, endpoint in enumerate(endpoints, 1):
        if not isinstance(endpoint, dict):
            raise PolicyError(f"network endpoint {n} isn't an object")
        if set(endpoint) != {"host", "port", "proto"}:
            raise PolicyError(f"network endpoint {n} must contain only host, port and proto")
        try:
            host = canonical_host(endpoint["host"])
        except PolicyError as error:
            raise PolicyError(f"network endpoint {n}: {error}") from None
        port, proto = endpoint["port"], endpoint["proto"]
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise PolicyError(f"network endpoint {n}: the port isn't a number from 1 to 65535")
        if proto not in ("tcp", "udp"):
            raise PolicyError(f'network endpoint {n}: proto is "tcp" or "udp"')
        out.add((proto, host, port))
    return [{"host": host, "port": port, "proto": proto} for proto, host, port in sorted(out)]


def policy_hash(endpoints):
    """Identity includes the scope and version, so changes require consent."""
    endpoints = canonical_endpoints({"net": {"endpoints": endpoints}})
    raw = json.dumps({"policy_version": POLICY_VERSION, "scope": SCOPE, "endpoints": endpoints},
                     sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def grant_matches(record, expected_hash):
    """Only a committed, matching approval may enable a launch."""
    return (record.get("network") == "allow" and
            record.get("network_policy_hash") == expected_hash and
            record.get("network_grant_hash") == expected_hash)
