"""Explicit, per-invocation network grants for the developer tools."""

from runner import network_policy


def endpoint(value):
    """Parse HOST:PORT/PROTO using the same rules as a cart's manifest."""
    try:
        address, proto = value.rsplit("/", 1)
        host, port = address.rsplit(":", 1)
        if not port.isascii() or not port.isdecimal():
            raise ValueError()
        declaration = {"host": host, "port": int(port), "proto": proto}
    except (AttributeError, TypeError, ValueError):
        raise network_policy.PolicyError("use HOST:PORT/PROTO, for example api.example.com:443/tcp") from None
    return canonical([declaration])[0]


def canonical(endpoints):
    return network_policy.canonical_endpoints({"net": {"endpoints": endpoints}})


def matches_manifest(grant, endpoints):
    """An omitted grant is offline; an explicit grant covers the exact policy."""
    granted = canonical(grant)
    if granted and granted != canonical(endpoints):
        raise network_policy.PolicyError("--allow-network must list exactly the cart's declared network endpoints")
    return bool(granted)
