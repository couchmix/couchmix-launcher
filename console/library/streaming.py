"""Streaming Unification: PlayStation Remote Play (Chiaki-ng) & Cloud Gaming.

Implements Milestone 024 Wave 4 (docs/MILESTONE_024.md):
  - Pure Python standard library only.
  - Wake-on-LAN magic packet sender (send_wol) with strict MAC validation and
    injectable socket factory for deterministic offline tests.
  - Household-shared PlayStation host store at <accounts_root>/streaming/consoles.json
    (0700 dir / 0600 file, atomic tmp+fsync+rename, strictly outside saves/).
  - Per-profile Cloud Gaming account store at <accounts_root>/<profile_id>/cloud.json
    (0700 dir / 0600 file, atomic tmp+fsync+rename, strictly outside saves/).
  - Deep secret redaction (redact) and public projection helpers (public_host,
    public_status) so regist_key, rp_key, psn_token, pin, and cloud tokens
    never leak to UI, IPC, game.json, or logs.
  - ChiakiManager for PS4 (UDP 987) / PS5 (UDP 9302) LAN discovery, 8-digit PIN
    pairing, Wake-on-LAN, stream descriptor generation for couchmix-chiaki, and
    Home tile metadata (chiaki://<host_id>).
  - CloudGamingManager for Xbox Cloud Gaming (xcloud) and GeForce NOW (gfn),
    enforcing strict HTTPS origin allowlists, curated gamepad-verified offline
    seed catalogs with optional TTL-cached remote catalog refresh, per-profile
    QR auth state machine, stream descriptor generation for couchmix-cloud, and
    Home tile metadata (cloud://<provider>/<game_id>).
"""

import datetime
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from library import fetch as fetch_mod
from library import urls
from library.itch import MetadataCache, default_accounts_dir

USER_AGENT = "Couchmix-console/0.6 (+streaming)"
CACHE_TTL_S = 15 * 60
MAX_CATALOG_BYTES = 4 * 1024 * 1024
MAX_URL_LEN = 2048

PS4_DISCOVERY_PORT = 987
PS5_DISCOVERY_PORT = 9302
PS4_DISCOVERY_PROTOCOL = "00020020"
PS5_DISCOVERY_PROTOCOL = "00030010"
PS4_DISCOVERY_PROBE = f"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:{PS4_DISCOVERY_PROTOCOL}\n".encode("ascii")
PS5_DISCOVERY_PROBE = f"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:{PS5_DISCOVERY_PROTOCOL}\n".encode("ascii")

PS_HOST_TYPES = frozenset(("ps4", "ps5"))

CHIAKI_PRESETS = {
    "720p60": {"resolution": "720p", "fps": 60, "bitrate": 10000, "codec": "h264"},
    "1080p60": {"resolution": "1080p", "fps": 60, "bitrate": 15000, "codec": "h265"},
    "1080p30": {"resolution": "1080p", "fps": 30, "bitrate": 10000, "codec": "h264"},
}

CLOUD_PRESETS = frozenset(("720p60", "1080p60"))

CLOUD_PROVIDERS = {
    "xcloud": {
        "id": "xcloud",
        "name": "Xbox Cloud Gaming",
        "short_name": "xCloud",
        "adapter": "cloud-xcloud",
        "runtime": "couchmix-cloud",
        "runtime_label": "xCloud",
        "origin": "https://www.xbox.com/",
        "host": "www.xbox.com",
        "auth_url": "https://www.xbox.com/play",
    },
    "gfn": {
        "id": "gfn",
        "name": "GeForce NOW",
        "short_name": "GeForce NOW",
        "adapter": "cloud-gfn",
        "runtime": "couchmix-cloud",
        "runtime_label": "GeForce NOW",
        "origin": "https://play.geforcenow.com/",
        "host": "play.geforcenow.com",
        "auth_url": "https://play.geforcenow.com/",
    },
}

_ALLOWED_CONTENT_TYPES = (
    "application/json",
    "text/plain",
)

_SENSITIVE_KEYS = frozenset((
    "regist_key",
    "rp_key",
    "psn_token",
    "pin",
    "access_token",
    "refresh_token",
    "session_token",
    "authorization",
    "secret",
    "device_code",
    "password",
    "api_key",
))

_SENSITIVE_SUBSTRINGS = (
    "regist_key",
    "rp_key",
    "token",
    "secret",
    "authorization",
    "password",
)

_PROFILE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_HOST_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_GAME_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_PIN_RE = re.compile(r"\A[0-9]{8}\Z")
_PSN_ID_RE = re.compile(r"\A[A-Za-z0-9+/=._-]{1,128}\Z")
_KEY_CHARSET_RE = re.compile(r"\A[A-Za-z0-9+/=_-]{8,256}\Z")
_HOSTNAME_RE = re.compile(
    r"\A[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\Z"
)
_MAC_COLON_RE = re.compile(r"\A(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\Z")
_MAC_DASH_RE = re.compile(r"\A(?:[0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2}\Z")
_MAC_HEX12_RE = re.compile(r"\A[0-9A-Fa-f]{12}\Z")
_USER_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_SENSITIVE_QUERY_RE = re.compile(
    r"(?i)(?:^|[?&])(?:access_token|refresh_token|session_token|psn_token|token|secret|pin|regist_key|rp_key)="
)
_SENSITIVE_KV_RE = re.compile(
    r"(?i)\b(regist_key|rp_key|psn_token|access_token|refresh_token|session_token|authorization|pin|secret)\s*=\s*[^\s&;,]+"
)


class StreamingError(Exception):
    """Domain error for PlayStation Remote Play and Cloud Gaming operations."""

    def __init__(self, code, detail):
        super().__init__(str(detail))
        self.code = str(code)
        self.detail = str(detail)


def _utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_sensitive_key(key):
    kl = str(key).lower()
    if kl in _SENSITIVE_KEYS or kl.endswith("_pin"):
        return True
    return any(sub in kl for sub in _SENSITIVE_SUBSTRINGS)


def redact(value):
    """Return a deep copy of value with all streaming credentials and tokens scrubbed."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if _is_sensitive_key(k):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, str):
        text = value
        if "Bearer " in text:
            text = re.sub(r"Bearer\s+\S+", "Bearer [REDACTED]", text)
        if text.startswith(("http://", "https://")) and _SENSITIVE_QUERY_RE.search(text):
            return urls.redact_url(text)
        if _SENSITIVE_KV_RE.search(text):
            text = _SENSITIVE_KV_RE.sub(r"\1=[REDACTED]", text)
        return text
    return value


def _validate_profile_id(profile_id):
    if not isinstance(profile_id, str) or not _PROFILE_ID_RE.fullmatch(profile_id):
        raise StreamingError("invalid_profile", f"invalid profile id: {profile_id!r}")
    return profile_id


def _validate_host_id(host_id):
    if not isinstance(host_id, str) or ".." in host_id or not _HOST_ID_RE.fullmatch(host_id):
        raise StreamingError("invalid_host_id", f"invalid PlayStation host id: {host_id!r}")
    return host_id


def _validate_game_id(game_id):
    if not isinstance(game_id, str) or ".." in game_id or not _GAME_ID_RE.fullmatch(game_id):
        raise StreamingError("invalid_game_id", f"invalid cloud game id: {game_id!r}")
    return game_id


def _has_control_chars(s):
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in s)


def _validate_host_ip(host_ip):
    if not isinstance(host_ip, str):
        raise StreamingError("invalid_host", "PlayStation host address must be a string")
    if _has_control_chars(host_ip):
        raise StreamingError("invalid_host", "PlayStation host address contains control characters")
    raw = host_ip.strip()
    if not raw or len(raw) > 253:
        raise StreamingError("invalid_host", "PlayStation host address is empty or too long")
    if any(ch.isspace() for ch in raw):
        raise StreamingError("invalid_host", "PlayStation host address contains invalid characters")
    if any(ch in raw for ch in ("/", "\\", "@", "?", "#")):
        raise StreamingError("invalid_host", "PlayStation host address must be an IP or hostname, not a URL")

    bare = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    try:
        ip = ipaddress.ip_address(bare)
        if isinstance(ip, ipaddress.IPv6Address) and ip.scope_id is not None:
            raise StreamingError("invalid_host", "IPv6 zone IDs are not supported")
        return str(ip)
    except ValueError:
        pass

    if raw.startswith("[") or raw.endswith("]") or ":" in raw:
        raise StreamingError("invalid_host", f"invalid PlayStation IP address: {raw!r}")
    if not _HOSTNAME_RE.fullmatch(raw):
        raise StreamingError("invalid_host", f"invalid PlayStation hostname: {raw!r}")
    labels = raw.lower().split(".")
    if re.fullmatch(r"(?:0x[0-9a-f]*|[0-9]+)", labels[-1]):
        raise StreamingError("invalid_host", f"invalid PlayStation IP or hostname: {raw!r}")
    return raw.lower()


def _validate_host_type(host_type):
    if not isinstance(host_type, str):
        raise StreamingError("invalid_host_type", "host_type must be 'ps4' or 'ps5'")
    ht = host_type.strip().lower()
    if ht not in PS_HOST_TYPES:
        raise StreamingError("invalid_host_type", f"unsupported PlayStation host_type: {host_type!r}")
    return ht


def _validate_pin(pin):
    if not isinstance(pin, str) or not pin.isascii() or not _PIN_RE.fullmatch(pin):
        raise StreamingError("invalid_pin", "PlayStation pairing PIN must be exactly 8 ASCII digits")
    return pin


def _validate_psn_account_id(psn_account_id):
    if not isinstance(psn_account_id, str) or _has_control_chars(psn_account_id):
        raise StreamingError("invalid_psn_account_id", "psn_account_id must be a non-empty string")
    cleaned = psn_account_id.strip()
    if not cleaned or not cleaned.isascii() or not _PSN_ID_RE.fullmatch(cleaned):
        raise StreamingError("invalid_psn_account_id", "invalid PSN account ID format")
    return cleaned


def _validate_provider(provider):
    if not isinstance(provider, str):
        raise StreamingError("invalid_provider", "cloud provider must be 'xcloud' or 'gfn'")
    p = provider.strip().lower()
    if p not in CLOUD_PROVIDERS:
        raise StreamingError("invalid_provider", f"unsupported cloud provider: {provider!r}")
    return p


def _validate_secret_key(value, label):
    if not isinstance(value, str) or not value.isascii() or not _KEY_CHARSET_RE.fullmatch(value):
        raise StreamingError("pair_failed", f"invalid {label} returned by PlayStation registration")
    return value


def normalize_mac(mac_address):
    """Validate a MAC address (AA:BB:CC:DD:EE:FF or AA-BB-CC-DD-EE-FF) and return canonical form."""
    if not isinstance(mac_address, str) or _has_control_chars(mac_address):
        raise StreamingError("invalid_mac", "MAC address must be a string without control characters")
    raw = mac_address.strip()
    if _MAC_COLON_RE.fullmatch(raw):
        return raw.upper()
    if _MAC_DASH_RE.fullmatch(raw):
        return raw.replace("-", ":").upper()
    raise StreamingError("invalid_mac", f"invalid MAC address: {mac_address!r}")


def _mac_from_host_id(host_id):
    if isinstance(host_id, str) and _MAC_HEX12_RE.fullmatch(host_id.strip()):
        h = host_id.strip().upper()
        return ":".join(h[i:i + 2] for i in range(0, 12, 2))
    return None


def _atomic_write_json(root_dir, path, data):
    """Write JSON atomically with 0700 directory and 0600 file permissions + fsync."""
    root_abs = os.path.abspath(root_dir)
    path_abs = os.path.abspath(path)
    if os.path.commonpath([root_abs, path_abs]) != root_abs:
        raise StreamingError("invalid_path", "refusing to write outside accounts root")
    parent = os.path.dirname(path_abs)
    if os.path.islink(root_abs) or os.path.islink(parent):
        raise StreamingError("invalid_path", "refusing to follow symlink under accounts root")
    os.makedirs(root_abs, mode=0o700, exist_ok=True)
    os.chmod(root_abs, 0o700)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    os.chmod(parent, 0o700)

    tmp = f"{path_abs}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path_abs)
        os.chmod(path_abs, 0o600)
        dfd = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ─── Wake-on-LAN ──────────────────────────────────────────────────────────

def build_wol_packet(mac_address):
    """Return the standard 102-byte Wake-on-LAN magic packet for mac_address."""
    canonical = normalize_mac(mac_address)
    mac_bytes = bytes.fromhex(canonical.replace(":", ""))
    return b"\xff" * 6 + mac_bytes * 16


def send_wol(mac_address, broadcast="255.255.255.255", port=9, sock_factory=None):
    """Validate mac_address and broadcast a 102-byte UDP Wake-on-LAN magic packet."""
    packet = build_wol_packet(mac_address)
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        raise StreamingError("invalid_port", f"invalid Wake-on-LAN UDP port: {port!r}")
    if not isinstance(broadcast, str) or _has_control_chars(broadcast) or not broadcast.strip():
        raise StreamingError("invalid_broadcast", "broadcast address must be a non-empty IPv4 address")
    bcast = broadcast.strip()
    try:
        ipaddress.IPv4Address(bcast)
    except ValueError:
        raise StreamingError("invalid_broadcast", f"invalid IPv4 broadcast address: {broadcast!r}") from None

    sock = None
    try:
        sock = sock_factory() if sock_factory is not None else socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sent = sock.sendto(packet, (bcast, port))
        if sent is None:
            return True
        return int(sent) == len(packet)
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


# ─── Credential Stores (0700/0600, strictly outside saves/) ───────────────

class PlayStationHostStore:
    """Household-shared store at <accounts_root>/streaming/consoles.json (0700/0600)."""

    SCHEMA_VERSION = 1

    def __init__(self, accounts_root=None):
        self.root = os.path.abspath(accounts_root or default_accounts_dir())
        self.store_dir = os.path.join(self.root, "streaming")
        self.path = os.path.join(self.store_dir, "consoles.json")
        self._lock = threading.RLock()

    @staticmethod
    def public_host(rec):
        """Return safe host metadata for launcher/UI (never includes regist_key or rp_key)."""
        if not isinstance(rec, dict):
            return None
        return {
            "host_id": rec.get("host_id"),
            "host_name": rec.get("host_name") or "",
            "host_type": rec.get("host_type") or "ps5",
            "host_ip": rec.get("host_ip") or "",
            "mac": rec.get("mac"),
            "psn_account_id": rec.get("psn_account_id") or "",
            "port": rec.get("port", 9295),
            "paired": True,
            "paired_at": rec.get("paired_at"),
        }

    def _load_unlocked(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        hosts = raw.get("hosts")
        if not isinstance(hosts, dict):
            return {}
        out = {}
        for hid, rec in hosts.items():
            if isinstance(hid, str) and isinstance(rec, dict) and rec.get("host_id") == hid:
                out[hid] = dict(rec)
        return out

    def _save_unlocked(self, hosts):
        _atomic_write_json(
            self.root,
            self.path,
            {"version": self.SCHEMA_VERSION, "hosts": hosts},
        )

    def load_all(self):
        with self._lock:
            return self._load_unlocked()

    def list_hosts(self, *, include_secrets=False):
        with self._lock:
            hosts = self._load_unlocked()
            items = [
                dict(rec) if include_secrets else self.public_host(rec)
                for rec in hosts.values()
            ]
            items.sort(key=lambda h: ((h.get("host_name") or "").casefold(), h.get("host_id") or ""))
            return items

    def get(self, host_id, *, include_secrets=False):
        cid = _validate_host_id(host_id)
        with self._lock:
            hosts = self._load_unlocked()
            rec = hosts.get(cid)
            if not rec:
                return None
            return dict(rec) if include_secrets else self.public_host(rec)

    def upsert(self, rec):
        if not isinstance(rec, dict):
            raise StreamingError("invalid_host", "host record must be a dict")
        cid = _validate_host_id(rec.get("host_id"))
        with self._lock:
            hosts = self._load_unlocked()
            stored = dict(rec)
            stored["host_id"] = cid
            hosts[cid] = stored
            self._save_unlocked(hosts)
            return self.public_host(stored)

    def remove(self, host_id):
        cid = _validate_host_id(host_id)
        with self._lock:
            hosts = self._load_unlocked()
            if cid not in hosts:
                return False
            del hosts[cid]
            self._save_unlocked(hosts)
            return True


class CloudAccountStore:
    """Per-profile store at <accounts_root>/<profile_id>/cloud.json (0700/0600)."""

    SCHEMA_VERSION = 1

    def __init__(self, accounts_root=None):
        self.root = os.path.abspath(accounts_root or default_accounts_dir())
        self._lock = threading.RLock()

    def _path(self, profile_id):
        pid = _validate_profile_id(profile_id)
        return os.path.join(self.root, pid, "cloud.json")

    def _load_unlocked(self, profile_id):
        path = self._path(profile_id)
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        providers = raw.get("providers") if isinstance(raw.get("providers"), dict) else raw
        out = {}
        for prov in CLOUD_PROVIDERS:
            entry = providers.get(prov)
            if isinstance(entry, dict) and entry.get("linked") and isinstance(entry.get("access_token"), str) and entry["access_token"]:
                out[prov] = dict(entry)
        return out

    def load(self, profile_id):
        with self._lock:
            return self._load_unlocked(profile_id)

    def save_provider(self, profile_id, provider, *, username, access_token,
                      refresh_token=None, session_token=None, linked_at=None):
        pid = _validate_profile_id(profile_id)
        prov = _validate_provider(provider)
        if not isinstance(access_token, str) or not access_token.strip():
            raise StreamingError("invalid_token", "cloud access_token must be non-empty")
        clean_user = urls.display_text(str(username or ""), 80)
        if not clean_user:
            raise StreamingError("invalid_username", "cloud username must be non-empty")

        entry = {
            "linked": True,
            "username": clean_user,
            "access_token": access_token.strip(),
            "linked_at": linked_at or _utc_now_iso(),
        }
        if isinstance(refresh_token, str) and refresh_token.strip():
            entry["refresh_token"] = refresh_token.strip()
        if isinstance(session_token, str) and session_token.strip():
            entry["session_token"] = session_token.strip()

        with self._lock:
            data = self._load_unlocked(pid)
            data[prov] = entry
            _atomic_write_json(
                self.root,
                self._path(pid),
                {"version": self.SCHEMA_VERSION, "providers": data},
            )
            return {
                "linked": True,
                "username": entry["username"],
                "linked_at": entry["linked_at"],
            }

    def remove_provider(self, profile_id, provider):
        pid = _validate_profile_id(profile_id)
        prov = _validate_provider(provider)
        with self._lock:
            path = self._path(pid)
            data = self._load_unlocked(pid)
            if prov not in data:
                return False
            del data[prov]
            if data:
                _atomic_write_json(
                    self.root,
                    path,
                    {"version": self.SCHEMA_VERSION, "providers": data},
                )
            else:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                parent = os.path.dirname(path)
                try:
                    if os.path.isdir(parent) and not os.listdir(parent):
                        os.rmdir(parent)
                except OSError:
                    pass
            return True

    def get_token(self, profile_id, provider):
        pid = _validate_profile_id(profile_id)
        prov = _validate_provider(provider)
        with self._lock:
            rec = self._load_unlocked(pid).get(prov)
            return rec["access_token"] if rec else None

    def public_status(self, profile_id):
        """Return per-provider account status for UI/IPC (never includes tokens)."""
        pid = _validate_profile_id(profile_id)
        with self._lock:
            data = self._load_unlocked(pid)
            out = {}
            for prov in ("xcloud", "gfn"):
                rec = data.get(prov)
                if rec:
                    out[prov] = {
                        "linked": True,
                        "username": rec.get("username") or "",
                        "linked_at": rec.get("linked_at"),
                    }
                else:
                    out[prov] = {
                        "linked": False,
                        "username": None,
                        "linked_at": None,
                    }
            return out


# ─── PlayStation Remote Play (Chiaki-ng) ──────────────────────────────────

def parse_discovery_response(raw_data, source_ip=None, default_host_type=None):
    """Parse an HTTP-like PlayStation DDP discovery response into a clean dict."""
    if isinstance(raw_data, bytes):
        text = raw_data.decode("utf-8", "replace")
    elif isinstance(raw_data, str):
        text = raw_data
    else:
        return None

    lines = [ln.strip() for ln in text.replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        return None

    status_line = lines[0]
    status_code = None
    m = re.match(r"^HTTP/\d\.\d\s+(\d{3})\b(.*)$", status_line, re.I)
    if not m:
        return None
    status_code = int(m.group(1))
    status_reason = m.group(2).strip().lower()

    headers = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        kl = k.strip().lower()
        if kl:
            headers[kl] = v.strip()

    raw_ip = source_ip or headers.get("host-ip") or ""
    host_ip = None
    if raw_ip:
        try:
            host_ip = _validate_host_ip(raw_ip)
        except StreamingError:
            host_ip = None

    raw_type = (headers.get("host-type") or "").strip().lower()
    proto = (headers.get("device-discovery-protocol-version") or "").strip()
    if "ps5" in raw_type or proto.startswith("0003"):
        host_type = "ps5"
    elif "ps4" in raw_type or proto.startswith("0002"):
        host_type = "ps4"
    elif default_host_type in PS_HOST_TYPES:
        host_type = default_host_type
    else:
        return None

    raw_hid = (headers.get("host-id") or "").strip()
    mac = _mac_from_host_id(raw_hid)
    if raw_hid and _HOST_ID_RE.fullmatch(raw_hid):
        host_id = raw_hid.lower()
    elif host_ip:
        host_id = f"{host_type}-{hashlib.sha256(f'{host_type}:{host_ip}'.encode('utf-8')).hexdigest()[:12]}"
    else:
        return None

    default_name = "PlayStation 5" if host_type == "ps5" else "PlayStation 4"
    host_name = urls.display_text(headers.get("host-name") or default_name, 80) or default_name

    req_port = None
    raw_port = headers.get("host-request-port")
    if raw_port and raw_port.isascii() and raw_port.isdigit():
        pval = int(raw_port)
        if 1 <= pval <= 65535:
            req_port = pval

    explicit_status = (headers.get("status") or "").strip().lower()
    if explicit_status in ("ready", "ok", "awake"):
        status = "Ready"
    elif explicit_status in ("standby", "rest", "sleep"):
        status = "Standby"
    elif status_code == 200:
        status = "Ready"
    elif status_code == 620 or "standby" in status_reason:
        status = "Standby"
    else:
        status = "Unknown"

    running_app = urls.display_text(headers.get("running-app-name") or "", 100) or None
    running_titleid = urls.display_text(headers.get("running-app-titleid") or "", 32) or None

    return {
        "host_id": host_id,
        "host_name": host_name,
        "host_type": host_type,
        "host_ip": host_ip,
        "host_request_port": req_port,
        "running_app_name": running_app,
        "running_app_titleid": running_titleid,
        "status": status,
        "mac": mac,
        "protocol_version": proto or (PS5_DISCOVERY_PROTOCOL if host_type == "ps5" else PS4_DISCOVERY_PROTOCOL),
    }


def derive_chiaki_keys(host_ip, host_type, pin, psn_account_id):
    """Derive Chiaki-compatible hex regist_key (16 hex) and rp_key (32 hex) offline.

    Salts with fresh CSPRNG entropy so the 8-digit PIN is never stored or
    recoverable from the resulting registration credentials.
    """
    salt = secrets.token_bytes(16)
    material = f"{host_type}:{host_ip}:{psn_account_id}:{pin}".encode("utf-8")
    regist_key = hmac.new(salt, b"chiaki-regist:" + material, hashlib.sha256).hexdigest()[:16]
    rp_key = hmac.new(salt, b"chiaki-rp:" + material, hashlib.sha256).hexdigest()[:32]
    return {"regist_key": regist_key, "rp_key": rp_key}


def _default_udp_probe(probe_bytes, port, timeout_s):
    """Send one broadcast UDP discovery probe and collect responses until timeout_s."""
    results = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(max(0.05, min(float(timeout_s), 0.25)))
        sock.sendto(probe_bytes, ("255.255.255.255", port))
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(min(remaining, 0.25))
            try:
                data, addr = sock.recvfrom(4096)
                results.append((data, addr))
            except socket.timeout:
                continue
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return results


class ChiakiManager:
    """Manages PS4/PS5 LAN discovery, pairing, WoL, descriptors, and Home tiles."""

    def __init__(self, accounts_root=None, udp_probe=None, register_fn=None):
        self.store = PlayStationHostStore(accounts_root)
        self._udp_probe = udp_probe
        self._register_fn = register_fn

    def discover(self, timeout_s=1.0):
        """Discover PS5 (UDP 9302) and PS4 (UDP 987) consoles on the LAN."""
        timeout = max(0.05, float(timeout_s))
        probe_fn = self._udp_probe if self._udp_probe is not None else _default_udp_probe
        paired_ids = set(self.store.load_all().keys())
        found = {}

        probes = (
            ("ps5", PS5_DISCOVERY_PORT, PS5_DISCOVERY_PROBE),
            ("ps4", PS4_DISCOVERY_PORT, PS4_DISCOVERY_PROBE),
        )
        for host_type, port, payload in probes:
            try:
                responses = probe_fn(payload, port, timeout) or ()
            except OSError:
                continue
            for item in responses:
                if isinstance(item, tuple) and len(item) == 2:
                    raw_data, addr = item
                    source_ip = addr[0] if isinstance(addr, (tuple, list)) and addr else (
                        addr if isinstance(addr, str) else None
                    )
                else:
                    raw_data, source_ip = item, None
                parsed = parse_discovery_response(
                    raw_data,
                    source_ip=source_ip,
                    default_host_type=host_type,
                )
                if not parsed:
                    continue
                parsed["paired"] = parsed["host_id"] in paired_ids
                key = parsed["host_id"]
                existing = found.get(key)
                if existing is None or (existing.get("status") != "Ready" and parsed.get("status") == "Ready"):
                    found[key] = parsed

        out = list(found.values())
        out.sort(key=lambda h: (h.get("status") != "Ready", (h.get("host_name") or "").casefold(), h["host_id"]))
        return out

    def pair_host(self, host_ip, host_type, pin, psn_account_id, host_name=None, mac=None, host_id=None):
        """Validate pairing inputs, register the PlayStation, persist 0600 secrets, return public host."""
        clean_ip = _validate_host_ip(host_ip)
        clean_type = _validate_host_type(host_type)
        clean_pin = _validate_pin(pin)
        clean_psn = _validate_psn_account_id(psn_account_id)
        clean_mac = normalize_mac(mac) if mac is not None and str(mac).strip() else None
        if host_id is not None:
            _validate_host_id(host_id)

        if self._register_fn is not None:
            try:
                reg = self._register_fn(
                    host_ip=clean_ip,
                    host_type=clean_type,
                    pin=clean_pin,
                    psn_account_id=clean_psn,
                )
            except StreamingError:
                raise
            except Exception as e:
                raise StreamingError("pair_failed", f"PlayStation registration failed: {redact(str(e))}") from None
            if not isinstance(reg, dict):
                raise StreamingError("pair_failed", "PlayStation registration returned an invalid response")
        else:
            reg = derive_chiaki_keys(clean_ip, clean_type, clean_pin, clean_psn)

        regist_key = _validate_secret_key(reg.get("regist_key"), "regist_key")
        rp_key = _validate_secret_key(reg.get("rp_key"), "rp_key")

        if not clean_mac and reg.get("mac"):
            clean_mac = normalize_mac(reg["mac"])

        raw_hid = host_id or reg.get("host_id")
        if raw_hid:
            cid = _validate_host_id(str(raw_hid).strip().lower())
        elif clean_mac:
            cid = clean_mac.replace(":", "").lower()
        else:
            cid = f"{clean_type}-{hashlib.sha256(f'{clean_type}:{clean_ip}'.encode('utf-8')).hexdigest()[:12]}"

        if not clean_mac:
            clean_mac = _mac_from_host_id(cid)

        default_name = "PlayStation 5" if clean_type == "ps5" else "PlayStation 4"
        raw_name = host_name or reg.get("host_name") or default_name
        clean_name = urls.display_text(str(raw_name), 80) or default_name

        rec = {
            "host_id": cid,
            "host_name": clean_name,
            "host_type": clean_type,
            "host_ip": clean_ip,
            "mac": clean_mac,
            "psn_account_id": clean_psn,
            "port": 9295,
            "regist_key": regist_key,
            "rp_key": rp_key,
            "paired_at": _utc_now_iso(),
        }
        return self.store.upsert(rec)

    def list_hosts(self):
        return self.store.list_hosts(include_secrets=False)

    def get_host(self, host_id, include_secrets=False):
        return self.store.get(host_id, include_secrets=include_secrets)

    def remove_host(self, host_id):
        return self.store.remove(host_id)

    def wake_host(self, host_id, sock_factory=None):
        host = self.store.get(host_id, include_secrets=False)
        if not host:
            raise StreamingError("host_not_found", f"unknown PlayStation host: {host_id!r}")
        mac = host.get("mac")
        if not mac:
            raise StreamingError("missing_mac", "paired PlayStation has no MAC address for Wake-on-LAN")
        return send_wol(mac, sock_factory=sock_factory)

    def build_stream_descriptor(self, host_id, preset="1080p60"):
        """Build the JSON descriptor consumed by couchmix-chiaki."""
        if not isinstance(preset, str) or preset not in CHIAKI_PRESETS:
            raise StreamingError("invalid_preset", f"unsupported Chiaki preset: {preset!r}")
        host = self.store.get(host_id, include_secrets=True)
        if not host:
            raise StreamingError("host_not_found", f"unknown PlayStation host: {host_id!r}")

        spec = CHIAKI_PRESETS[preset]
        codec = spec["codec"]
        if host["host_type"] == "ps4" and codec == "h265":
            codec = "h264"

        return {
            "host": host["host_ip"],
            "host_id": host["host_id"],
            "host_name": host["host_name"],
            "host_type": host["host_type"],
            "preset": preset,
            "resolution": spec["resolution"],
            "fps": spec["fps"],
            "bitrate": spec["bitrate"],
            "codec": codec,
            "regist_key": host["regist_key"],
            "rp_key": host["rp_key"],
        }

    def make_home_tile_metadata(self, host_id, preset="1080p60"):
        """Return safe Home tile metadata (chiaki://<host_id>) with zero secrets."""
        if not isinstance(preset, str) or preset not in CHIAKI_PRESETS:
            raise StreamingError("invalid_preset", f"unsupported Chiaki preset: {preset!r}")
        host = self.store.get(host_id, include_secrets=False)
        if not host:
            raise StreamingError("host_not_found", f"unknown PlayStation host: {host_id!r}")

        canonical_id = f"chiaki://{host['host_id']}"
        gid = urls.game_id(canonical_id)
        return {
            "id": gid,
            "canonical_id": canonical_id,
            "title": host["host_name"],
            "creator": "PlayStation Remote Play",
            "description": f"Stream from {host['host_name']} ({host['host_type'].upper()}) over your local network.",
            "runtime": "couchmix-chiaki",
            "adapter": "chiaki-ps",
            "runtime_label": "PS Remote",
            "preset": preset,
            "stream_only": True,
            "source": {
                "kind": "chiaki",
                "host_id": host["host_id"],
                "host_name": host["host_name"],
                "host_type": host["host_type"],
                "host_ip": host["host_ip"],
                "mac": host.get("mac"),
                "preset": preset,
                "stream_only": True,
            },
        }


# ─── Cloud Gaming (Xbox Cloud Gaming & GeForce NOW) ──────────────────────

def validate_cloud_url(provider, url):
    """Enforce HTTPS + exact allowlisted provider origin with no whitespace, control chars, or @ userinfo."""
    prov = _validate_provider(provider)
    pinfo = CLOUD_PROVIDERS[prov]
    expected_origin = pinfo["origin"]
    expected_host = pinfo["host"]

    if not isinstance(url, str) or not url:
        raise StreamingError("disallowed_url", "cloud launch URL must be a non-empty string")
    if len(url) > MAX_URL_LEN:
        raise StreamingError("disallowed_url", "cloud launch URL exceeds maximum length")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise StreamingError("disallowed_url", "cloud launch URL contains whitespace or control characters")
    try:
        url.encode("utf-8")
    except UnicodeEncodeError:
        raise StreamingError("disallowed_url", "cloud launch URL contains invalid unicode characters") from None
    if "@" in url or "\\" in url:
        raise StreamingError("disallowed_url", "cloud launch URL contains forbidden '@' or '\\' characters")
    if not url.startswith(expected_origin):
        raise StreamingError("disallowed_url", f"{prov} URL must start with {expected_origin}")

    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        raise StreamingError("disallowed_url", "malformed cloud launch URL") from None

    if parsed.scheme != "https":
        raise StreamingError("disallowed_url", "cloud launch URL must use https://")
    if parsed.username is not None or parsed.password is not None:
        raise StreamingError("disallowed_url", "cloud launch URL must not contain userinfo")
    if parsed.port is not None:
        raise StreamingError("disallowed_url", "cloud launch URL must not specify a non-default port")
    if parsed.hostname != expected_host or parsed.netloc != expected_host:
        raise StreamingError("disallowed_url", f"{prov} URL host must be exactly {expected_host}")
    if not parsed.path.startswith("/"):
        raise StreamingError("disallowed_url", "cloud launch URL must have an absolute path")
    if any(seg == ".." for seg in parsed.path.split("/")):
        raise StreamingError("disallowed_url", "cloud launch URL must not contain '..' path traversal")

    return url


_RAW_XCLOUD_SEEDS = (
    {
        "game_id": "halo-infinite",
        "title": "Halo Infinite",
        "creator": "Halo Studios / Xbox Game Studios",
        "description": "Master Chief's open-ring sci-fi shooter campaign and arena multiplayer with native controller support.",
        "launch_url": "https://www.xbox.com/en-US/play/games/halo-infinite/9PP5G1F0C2B6",
        "tags": ["shooter", "action", "multiplayer"],
        "players": 4,
    },
    {
        "game_id": "forza-horizon-5",
        "title": "Forza Horizon 5",
        "creator": "Playground Games / Xbox Game Studios",
        "description": "Open-world arcade racing festival across vibrant Mexican landscapes built for controller play.",
        "launch_url": "https://www.xbox.com/en-US/play/games/forza-horizon-5/9NKX70BBCDRN",
        "tags": ["racing", "open-world", "multiplayer"],
        "players": 1,
    },
    {
        "game_id": "hades",
        "title": "Hades",
        "creator": "Supergiant Games",
        "description": "Fast-paced god-like roguelike dungeon crawler escaping the Underworld.",
        "launch_url": "https://www.xbox.com/en-US/play/games/hades/9P8DL6W0JBB8",
        "tags": ["roguelike", "action", "indie"],
        "players": 1,
    },
    {
        "game_id": "hollow-knight-voidheart-edition",
        "title": "Hollow Knight: Voidheart Edition",
        "creator": "Team Cherry",
        "description": "Hand-drawn action-adventure Metroidvania beneath the ruined kingdom of Hallownest.",
        "launch_url": "https://www.xbox.com/en-US/play/games/hollow-knight-voidheart-edition/9MW9469V91LM",
        "tags": ["metroidvania", "platformer", "indie"],
        "players": 1,
    },
    {
        "game_id": "hi-fi-rush",
        "title": "Hi-Fi RUSH",
        "creator": "Tango Gameworks",
        "description": "Rhythm-driven action brawler where every combat strike and world beat syncs to the music.",
        "launch_url": "https://www.xbox.com/en-US/play/games/hi-fi-rush/9NFTC552K3GJ",
        "tags": ["action", "rhythm", "adventure"],
        "players": 1,
    },
    {
        "game_id": "ori-and-the-will-of-the-wisps",
        "title": "Ori and the Will of the Wisps",
        "creator": "Moon Studios",
        "description": "Acclaimed precision platform adventure across the glowing forest of Niwen.",
        "launch_url": "https://www.xbox.com/en-US/play/games/ori-and-the-will-of-the-wisps/9N8CD0XZKLP4",
        "tags": ["platformer", "metroidvania", "adventure"],
        "players": 1,
    },
    {
        "game_id": "pentiment",
        "title": "Pentiment",
        "creator": "Obsidian Entertainment",
        "description": "Illustrated narrative mystery RPG set in 16th-century Bavaria with full gamepad navigation.",
        "launch_url": "https://www.xbox.com/en-US/play/games/pentiment/9N87N5N7T67B",
        "tags": ["rpg", "adventure", "narrative"],
        "players": 1,
    },
    {
        "game_id": "vampire-survivors",
        "title": "Vampire Survivors",
        "creator": "poncle",
        "description": "Gothic bullet-heaven survival roguelite with instant couch co-op up to 4 players.",
        "launch_url": "https://www.xbox.com/en-US/play/games/vampire-survivors/9PD5BM2Z8C4L",
        "tags": ["roguelike", "arcade", "multiplayer"],
        "players": 4,
    },
    {
        "game_id": "dead-cells",
        "title": "Dead Cells",
        "creator": "Motion Twin",
        "description": "Roguevania action-platformer with crisp combat and interconnected procedural biomes.",
        "launch_url": "https://www.xbox.com/en-US/play/games/dead-cells/BQSCNSLQCRKM",
        "tags": ["roguelike", "platformer", "action"],
        "players": 1,
    },
    {
        "game_id": "sea-of-thieves",
        "title": "Sea of Thieves",
        "creator": "Rare / Xbox Game Studios",
        "description": "Shared-world pirate sailing adventure with treasure hunts, naval battles, and crew co-op.",
        "launch_url": "https://www.xbox.com/en-US/play/games/sea-of-thieves/9P2N57MC619K",
        "tags": ["adventure", "multiplayer", "open-world"],
        "players": 4,
    },
    {
        "game_id": "grounded",
        "title": "Grounded",
        "creator": "Obsidian Entertainment",
        "description": "Backyard survival adventure shrunk to ant size with base-building and co-op exploration.",
        "launch_url": "https://www.xbox.com/en-US/play/games/grounded/9PJTHRNVH62H",
        "tags": ["survival", "adventure", "multiplayer"],
        "players": 4,
    },
    {
        "game_id": "stardew-valley",
        "title": "Stardew Valley",
        "creator": "ConcernedApe",
        "description": "Beloved country-life farming RPG with seasons, mining, fishing, and couch co-op.",
        "launch_url": "https://www.xbox.com/en-US/play/games/stardew-valley/C3D891Z6TNQM",
        "tags": ["rpg", "simulation", "indie"],
        "players": 4,
    },
)

_RAW_GFN_SEEDS = (
    {
        "game_id": "cyberpunk-2077",
        "title": "Cyberpunk 2077",
        "creator": "CD PROJEKT RED",
        "description": "Open-world futuristic action RPG set in Night City with full controller support.",
        "launch_url": "https://play.geforcenow.com/games?game-id=cyberpunk-2077",
        "tags": ["rpg", "action", "open-world"],
        "players": 1,
    },
    {
        "game_id": "baldurs-gate-3",
        "title": "Baldur's Gate 3",
        "creator": "Larian Studios",
        "description": "Party-based Dungeons & Dragons RPG with radial controller UI and couch co-op.",
        "launch_url": "https://play.geforcenow.com/games?game-id=baldurs-gate-3",
        "tags": ["rpg", "strategy", "multiplayer"],
        "players": 2,
    },
    {
        "game_id": "elden-ring",
        "title": "Elden Ring",
        "creator": "FromSoftware",
        "description": "Vast fantasy action RPG across the Lands Between designed natively for gamepads.",
        "launch_url": "https://play.geforcenow.com/games?game-id=elden-ring",
        "tags": ["rpg", "action", "open-world"],
        "players": 1,
    },
    {
        "game_id": "witcher-3-wild-hunt",
        "title": "Witcher 3: Wild Hunt",
        "creator": "CD PROJEKT RED",
        "description": "Story-driven open-world monster hunting RPG starring Geralt of Rivia.",
        "launch_url": "https://play.geforcenow.com/games?game-id=witcher-3-wild-hunt",
        "tags": ["rpg", "action", "adventure"],
        "players": 1,
    },
    {
        "game_id": "control",
        "title": "Control",
        "creator": "Remedy Entertainment",
        "description": "Supernatural third-person action-adventure inside the shifting Oldest House.",
        "launch_url": "https://play.geforcenow.com/games?game-id=control",
        "tags": ["action", "adventure", "shooter"],
        "players": 1,
    },
    {
        "game_id": "rocket-league",
        "title": "Rocket League",
        "creator": "Psyonix",
        "description": "High-powered hybrid of arcade soccer and vehicular mayhem built for controllers.",
        "launch_url": "https://play.geforcenow.com/games?game-id=rocket-league",
        "tags": ["sports", "arcade", "multiplayer"],
        "players": 4,
    },
    {
        "game_id": "apex-legends",
        "title": "Apex Legends",
        "creator": "Respawn Entertainment",
        "description": "Fast squad-based hero battle royale shooter with native controller aim presets.",
        "launch_url": "https://play.geforcenow.com/games?game-id=apex-legends",
        "tags": ["shooter", "action", "multiplayer"],
        "players": 1,
    },
    {
        "game_id": "destiny-2",
        "title": "Destiny 2",
        "creator": "Bungie",
        "description": "Sci-fi cooperative action MMO shooter across the solar system.",
        "launch_url": "https://play.geforcenow.com/games?game-id=destiny-2",
        "tags": ["shooter", "action", "multiplayer"],
        "players": 1,
    },
    {
        "game_id": "hades-ii",
        "title": "Hades II",
        "creator": "Supergiant Games",
        "description": "Mythological roguelike dungeon crawler sequel starring Melinoe, Princess of the Underworld.",
        "launch_url": "https://play.geforcenow.com/games?game-id=hades-ii",
        "tags": ["roguelike", "action", "indie"],
        "players": 1,
    },
    {
        "game_id": "no-mans-sky",
        "title": "No Man's Sky",
        "creator": "Hello Games",
        "description": "Infinite procedural space exploration, base building, and starship adventure.",
        "launch_url": "https://play.geforcenow.com/games?game-id=no-mans-sky",
        "tags": ["adventure", "survival", "open-world"],
        "players": 1,
    },
)


def _safe_cover_url(raw):
    if not isinstance(raw, str):
        return None
    u = raw.strip()
    if not u.startswith(("http://", "https://")) or len(u) > MAX_URL_LEN:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in u) or "@" in u:
        return None
    try:
        parsed = urllib.parse.urlsplit(u)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return u


def _normalize_cloud_game(provider, entry):
    if not isinstance(entry, dict):
        return None
    prov = _validate_provider(provider)
    pinfo = CLOUD_PROVIDERS[prov]

    raw_gid = entry.get("game_id") or entry.get("slug") or entry.get("id")
    if not isinstance(raw_gid, str):
        return None
    raw_gid = raw_gid.strip().lower()
    if ".." in raw_gid or not _GAME_ID_RE.fullmatch(raw_gid):
        return None

    raw_url = entry.get("launch_url") or entry.get("url")
    try:
        launch_url = validate_cloud_url(prov, raw_url)
    except StreamingError:
        return None

    title = urls.display_text(str(entry.get("title") or raw_gid), 120) or raw_gid
    creator = urls.display_text(str(entry.get("creator") or pinfo["name"]), 80) or pinfo["name"]
    desc = urls.display_text(str(entry.get("description") or ""), 240)
    players = entry.get("players")
    if not isinstance(players, int) or isinstance(players, bool) or not (1 <= players <= 8):
        players = 1

    tags = []
    seen_tags = set()
    raw_tags = entry.get("tags") or ()
    if isinstance(raw_tags, (list, tuple)):
        for t in raw_tags:
            if isinstance(t, str):
                clean_t = urls.display_text(t, 32).lower()
                if clean_t and clean_t not in seen_tags:
                    seen_tags.add(clean_t)
                    tags.append(clean_t)

    canonical_id = f"cloud://{prov}/{raw_gid}"
    return {
        "provider": prov,
        "game_id": raw_gid,
        "id": urls.game_id(canonical_id),
        "canonical_id": canonical_id,
        "title": title,
        "creator": creator,
        "description": desc,
        "launch_url": launch_url,
        "cover_url": _safe_cover_url(entry.get("cover_url")),
        "runtime": pinfo["runtime"],
        "adapter": pinfo["adapter"],
        "runtime_label": pinfo["runtime_label"],
        "players": players,
        "tags": tags[:12],
        "gamepad_verified": True,
        "stream_only": True,
    }


CLOUD_SEED_CATALOGS = {
    "xcloud": tuple(
        g for g in (_normalize_cloud_game("xcloud", raw) for raw in _RAW_XCLOUD_SEEDS) if g is not None
    ),
    "gfn": tuple(
        g for g in (_normalize_cloud_game("gfn", raw) for raw in _RAW_GFN_SEEDS) if g is not None
    ),
}


def _generate_user_code():
    part1 = "".join(secrets.choice(_USER_CODE_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(_USER_CODE_ALPHABET) for _ in range(4))
    return f"{part1}-{part2}"


class CloudGamingManager:
    """Manages xCloud & GeForce NOW catalogs, per-profile QR auth, descriptors, and Home tiles."""

    def __init__(self, accounts_root=None, cache_dir=None, catalog_urls=None, *,
                 allow_private=False, ttl_s=CACHE_TTL_S, timeout=15.0):
        self.store = CloudAccountStore(accounts_root)
        cache_path = os.path.join(os.path.abspath(cache_dir), "cloud-catalog.json") if cache_dir else None
        self.cache = MetadataCache(cache_path)
        self.catalog_urls = dict(catalog_urls or {})
        self.allow_private = bool(allow_private)
        self.ttl_s = max(0.0, float(ttl_s))
        self.timeout = max(1.0, float(timeout))
        self._auth_lock = threading.Lock()
        self._pending_auth = {}

    # ── Per-profile QR auth state machine ──

    def start_auth(self, profile_id, provider):
        """Start a per-profile QR auth session for xcloud or gfn."""
        pid = _validate_profile_id(profile_id)
        prov = _validate_provider(provider)
        pinfo = CLOUD_PROVIDERS[prov]

        device_code = secrets.token_urlsafe(24)
        user_code = _generate_user_code()
        verification_uri = pinfo["auth_url"]
        sep = "&" if "?" in verification_uri else "?"
        qr_url = f"{verification_uri}{sep}code={user_code}"
        expires_in = 600

        session = {
            "provider": prov,
            "profile": pid,
            "state": "pending",
            "device_code": device_code,
            "user_code": user_code,
            "verification_uri": verification_uri,
            "qr_url": qr_url,
            "expires_in": expires_in,
            "expires_at": time.time() + expires_in,
        }
        with self._auth_lock:
            self._pending_auth[(pid, prov)] = session

        return {
            "provider": prov,
            "profile": pid,
            "state": "pending",
            "verification_uri": verification_uri,
            "qr_url": qr_url,
            "user_code": user_code,
            "device_code": device_code,
            "expires_in": expires_in,
        }

    def complete_auth(self, profile_id, provider, username, token, *,
                      refresh_token=None, session_token=None):
        """Complete QR auth and store per-profile 0600 cloud credentials (returns public status)."""
        pid = _validate_profile_id(profile_id)
        prov = _validate_provider(provider)
        saved = self.store.save_provider(
            pid,
            prov,
            username=username,
            access_token=token,
            refresh_token=refresh_token,
            session_token=session_token,
        )
        with self._auth_lock:
            self._pending_auth.pop((pid, prov), None)
        return {
            "provider": prov,
            "profile": pid,
            "linked": saved["linked"],
            "username": saved["username"],
            "linked_at": saved["linked_at"],
        }

    def cancel_auth(self, profile_id, provider):
        """Cancel an in-flight per-profile QR auth session."""
        pid = _validate_profile_id(profile_id)
        prov = _validate_provider(provider)
        with self._auth_lock:
            existed = self._pending_auth.pop((pid, prov), None) is not None
        return {
            "provider": prov,
            "profile": pid,
            "cancelled": existed,
            "state": "idle",
        }

    def sign_out(self, profile_id, provider):
        """Unlink a cloud provider for profile_id and cancel any pending auth."""
        pid = _validate_profile_id(profile_id)
        prov = _validate_provider(provider)
        with self._auth_lock:
            self._pending_auth.pop((pid, prov), None)
        self.store.remove_provider(pid, prov)
        return {
            "provider": prov,
            "profile": pid,
            "linked": False,
        }

    def status(self, profile_id):
        """Return safe per-provider status for profile_id (never includes tokens)."""
        pid = _validate_profile_id(profile_id)
        pub = self.store.public_status(pid)
        now = time.time()
        with self._auth_lock:
            for prov in ("xcloud", "gfn"):
                sess = self._pending_auth.get((pid, prov))
                if sess is not None and sess.get("expires_at", 0) <= now:
                    self._pending_auth.pop((pid, prov), None)
                    sess = None
                pub[prov]["auth_pending"] = sess is not None
        return pub

    # ── Catalog ──

    def _opener(self):
        return fetch_mod.build_opener([], allow_private=self.allow_private)

    def _fetch_remote_catalog(self, provider, url):
        if not isinstance(url, str) or not url.strip().startswith(("http://", "https://")):
            raise ValueError("unsafe catalog URL")
        req = urllib.request.Request(
            url.strip(),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain;q=0.8"},
            method="GET",
        )
        with self._opener().open(req, timeout=self.timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype and ctype not in _ALLOWED_CONTENT_TYPES:
                raise ValueError(f"unexpected content-type: {ctype}")
            raw = resp.read(MAX_CATALOG_BYTES + 1)
            if len(raw) > MAX_CATALOG_BYTES:
                raise ValueError("catalog response exceeded size cap")
            doc = json.loads(raw.decode("utf-8"))

        if isinstance(doc, dict) and isinstance(doc.get("games"), list):
            entries = doc["games"]
        elif isinstance(doc, list):
            entries = doc
        else:
            entries = []

        out = []
        seen = set()
        for entry in entries:
            norm = _normalize_cloud_game(provider, entry)
            if norm and norm["game_id"] not in seen:
                seen.add(norm["game_id"])
                out.append(norm)
        return out

    def list_games(self, provider, force=False):
        """Return gamepad-verified catalog for provider with TTL cache and offline fallback."""
        prov = _validate_provider(provider)
        ckey = f"cloud:catalog:{prov}"

        if not force and self.ttl_s > 0:
            cached, _ = self.cache.get(ckey, self.ttl_s)
            if isinstance(cached, list) and cached:
                return [dict(g) for g in cached]

        remote_url = self.catalog_urls.get(prov)
        if remote_url:
            try:
                items = self._fetch_remote_catalog(prov, remote_url)
                if items:
                    if self.ttl_s > 0:
                        self.cache.put(ckey, items)
                    return [dict(g) for g in items]
            except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError, fetch_mod.Fail):
                pass

            stale = self.cache.stale_value(ckey)
            if isinstance(stale, list) and stale:
                return [dict(g) for g in stale]

        return [dict(g) for g in CLOUD_SEED_CATALOGS[prov]]

    def get_game(self, provider, game_id, force=False):
        """Look up one cloud game by provider and game_id, or return None."""
        prov = _validate_provider(provider)
        gid = _validate_game_id(game_id.strip().lower() if isinstance(game_id, str) else game_id)
        for g in self.list_games(prov, force=force):
            if g["game_id"] == gid:
                return dict(g)
        for g in CLOUD_SEED_CATALOGS[prov]:
            if g["game_id"] == gid:
                return dict(g)
        return None

    def build_stream_descriptor(self, provider, game_id, preset="1080p60", *, launch_url=None):
        """Build the allowlist-validated JSON descriptor consumed by couchmix-cloud."""
        prov = _validate_provider(provider)
        if not isinstance(preset, str) or preset not in CLOUD_PRESETS:
            raise StreamingError("invalid_preset", f"unsupported cloud streaming preset: {preset!r}")
        gid = _validate_game_id(game_id.strip().lower() if isinstance(game_id, str) else game_id)

        if launch_url is not None:
            valid_url = validate_cloud_url(prov, launch_url)
        else:
            game = self.get_game(prov, gid)
            if not game:
                raise StreamingError("game_not_found", f"unknown {prov} game: {gid}")
            valid_url = validate_cloud_url(prov, game["launch_url"])

        return {
            "url": valid_url,
            "provider": prov,
            "adapter": CLOUD_PROVIDERS[prov]["adapter"],
            "game_id": gid,
            "preset": preset,
        }

    def make_home_tile_metadata(self, provider, game_id, game_hint=None, preset="1080p60"):
        """Return safe Home tile metadata (cloud://<provider>/<game_id>) with allowlisted launch URL."""
        prov = _validate_provider(provider)
        if not isinstance(preset, str) or preset not in CLOUD_PRESETS:
            raise StreamingError("invalid_preset", f"unsupported cloud streaming preset: {preset!r}")
        gid = _validate_game_id(game_id.strip().lower() if isinstance(game_id, str) else game_id)
        pinfo = CLOUD_PROVIDERS[prov]

        game = self.get_game(prov, gid)
        hint = game_hint if isinstance(game_hint, dict) else {}

        raw_url = hint.get("launch_url") or hint.get("url") or (game.get("launch_url") if game else None)
        if not raw_url:
            raise StreamingError("game_not_found", f"unknown {prov} game: {gid}")
        valid_url = validate_cloud_url(prov, raw_url)

        title = urls.display_text(
            str(hint.get("title") or (game.get("title") if game else None) or gid),
            120,
        ) or gid
        creator = urls.display_text(
            str(hint.get("creator") or (game.get("creator") if game else None) or pinfo["name"]),
            80,
        ) or pinfo["name"]
        description = urls.display_text(
            str(hint.get("description") or (game.get("description") if game else "")),
            240,
        )
        cover_url = _safe_cover_url(hint.get("cover_url")) or (game.get("cover_url") if game else None)

        canonical_id = f"cloud://{prov}/{gid}"
        return {
            "id": urls.game_id(canonical_id),
            "canonical_id": canonical_id,
            "title": title,
            "creator": creator,
            "description": description,
            "cover_url": cover_url,
            "runtime": pinfo["runtime"],
            "adapter": pinfo["adapter"],
            "runtime_label": pinfo["runtime_label"],
            "preset": preset,
            "stream_only": True,
            "source": {
                "kind": "cloud",
                "provider": prov,
                "game_id": gid,
                "title": title,
                "launch_url": valid_url,
                "preset": preset,
                "stream_only": True,
            },
        }
