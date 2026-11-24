"""Moonlight / Sunshine LAN discovery, PIN pairing, mTLS client, WoL, and host store.

Implements Milestone 023 (docs/MILESTONE_023.md) using Python standard library
plus system ``openssl`` CLI / ``ssl`` module only (zero third-party deps):
  - Household-shared paired host & client credential store under
    ``<accounts_root>/moonlight/`` (``hosts.json``, ``settings.json``,
    ``client.pem``, ``client.key``) with directory mode 0700 and file mode 0600,
    strictly outside ``saves/``.
  - Server TLS certificate pinning keyed by Sunshine ``uniqueid`` UUID; every
    mTLS call (``/applist``, ``/appasset``, ``/cancel``, ``pairchallenge``)
    verifies the peer certificate's SHA-256 fingerprint before sending requests.
  - Avahi mDNS discovery (``avahi-browse -rtpk _nvstream._tcp``) with graceful
    fallback + strict manual IPv4/hostname validation.
  - Parallel ``/serverinfo`` probing, full 5-step Sunshine 4-digit PIN pairing
    handshake (AES-128-ECB + SHA-256 + RSA-SHA256) with cancellation support.
  - ``/applist`` XML parsing with short TTL cache, ``/appasset`` cover fetching
    with PNG/JPEG magic-byte and ``COVER_MAX_BYTES`` enforcement, ``/cancel``.
  - Wake-on-LAN UDP port 9 magic packets and DHCP IP re-discovery with pinned
    certificate re-verification.
  - Adaptive ``Auto`` stream presets and per-game preset overrides.
  - Secret and private-host redaction for logs and exported diagnostics.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

DEFAULT_HTTP_PORT = 47989
DEFAULT_HTTPS_PORT = 47984
COVER_MAX_BYTES = 8 * 1024 * 1024
APPLIST_TTL_S = 60.0
PROBE_TIMEOUT_S = 2.5
PAIR_TIMEOUT_S = 120.0
WOL_TIMEOUT_S = 45.0
WOL_PORT = 9

SUNSHINE_SETUP_URL = "https://docs.lizardbyte.dev/projects/sunshine/latest/md_docs_2getting__started.html"

IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
)

STREAM_PRESETS = {
    "720p60": {"resolution": "1280x720", "width": 1280, "height": 720, "fps": 60, "bitrate_kbps": 10000},
    "1080p60": {"resolution": "1920x1080", "width": 1920, "height": 1080, "fps": 60, "bitrate_kbps": 20000},
    "1440p60": {"resolution": "2560x1440", "width": 2560, "height": 1440, "fps": 60, "bitrate_kbps": 35000},
    "4k60": {"resolution": "3840x2160", "width": 3840, "height": 2160, "fps": 60, "bitrate_kbps": 45000},
}

VALID_PRESETS = frozenset(("auto", "720p60", "1080p60", "1440p60", "4k60", "custom"))
VALID_RESOLUTIONS = frozenset(("auto", "1280x720", "1920x1080", "2560x1440", "3840x2160"))
VALID_CODECS = frozenset(("auto", "h264", "hevc", "av1"))
VALID_AUDIO_CONFIGS = frozenset(("stereo", "5.1", "7.1"))
VALID_FPS = frozenset((30, 60, 120))

DEFAULT_SETTINGS = {
    "preset": "auto",
    "resolution": "auto",
    "fps": 60,
    "bitrate_kbps": 20000,
    "codec": "auto",
    "audio_config": "stereo",
    "wol_enabled": True,
    "stats_overlay": False,
}

_SENSITIVE_KEYS = frozenset((
    "pin",
    "salt",
    "clientsecret",
    "client_secret",
    "serverchallenge",
    "server_challenge",
    "clientchallenge",
    "client_challenge",
    "serverchallengeresp",
    "clientpairingsecret",
    "pairingsecret",
    "challengeresponse",
    "clientsignature",
    "serversignature",
    "private_key",
    "client_key",
    "key_pem",
    "aes_key",
    "plaincert",
))

_HOST_PRIVATE_KEYS = frozenset(("address", "ip", "host_ip", "mac", "hostname", "lan_stream_host"))

_PEM_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_KV_SECRET_RE = re.compile(
    r"(?i)(\b(?:pin|salt|clientsecret|client_secret|serverchallenge|server_challenge|"
    r"clientchallenge|client_challenge|serverchallengeresp|clientpairingsecret|"
    r"pairingsecret|challengeresponse|clientsignature|serversignature|aes_key|plaincert)"
    r"\s*[=:]\s*[\"']?)([^&\s,\"'}\]]+)"
)
_PIN_PHRASE_RE = re.compile(r"(?i)(\bpin\s+)(\d{4}\b)")
_PRIVATE_IP_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3})\b"
)
_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
_LOCAL_HOST_RE = re.compile(r"\b[A-Za-z0-9][A-Za-z0-9-]*\.local\b")
_HOST_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_AVAHI_ESCAPE_RE = re.compile(r"\\(\d{3})")


class MoonlightError(Exception):
    def __init__(self, code, detail, status=None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status


# ─── redaction ────────────────────────────────────────────────────────────

def _redact_string(text, *, redact_hosts=False):
    out = _PEM_KEY_RE.sub("[REDACTED PRIVATE KEY]", text)
    out = _KV_SECRET_RE.sub(r"\1[REDACTED]", out)
    out = _PIN_PHRASE_RE.sub(r"\1[REDACTED]", out)
    if redact_hosts:
        out = _PRIVATE_IP_RE.sub("[REDACTED_IP]", out)
        out = _MAC_RE.sub("[REDACTED_MAC]", out)
        out = _LOCAL_HOST_RE.sub("[REDACTED_HOST]", out)
    return out


def redact(value, *, redact_hosts=False):
    """Deep-copy and scrub PINs, private keys, pairing secrets, and optionally
    private host details from strings or structured objects."""
    if isinstance(value, str):
        return _redact_string(value, redact_hosts=redact_hosts)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in _SENSITIVE_KEYS:
                out[k] = "[REDACTED]"
            elif redact_hosts and kl in _HOST_PRIVATE_KEYS and v:
                out[k] = "[REDACTED]"
            else:
                out[k] = redact(v, redact_hosts=redact_hosts)
        return out
    if isinstance(value, list):
        return [redact(x, redact_hosts=redact_hosts) for x in value]
    if isinstance(value, tuple):
        return tuple(redact(x, redact_hosts=redact_hosts) for x in value)
    return value


# ─── atomic file I/O ──────────────────────────────────────────────────────

def _fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write_bytes(path, data, mode=0o600):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    tmp = f"{path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        os.chmod(path, mode)
        _fsync_dir(parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ─── address & MAC validation ─────────────────────────────────────────────

_FORBIDDEN_IPV4_NETS = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("10.0.2.0/24"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
)
_LOOPBACK_IPV4_NET = ipaddress.IPv4Network("127.0.0.0/8")


def validate_host_address(raw, default_port=DEFAULT_HTTP_PORT, *, allow_loopback=False):
    """Validate manual IPv4/hostname with optional :port.

    Rejects empty strings, control chars, whitespace, URL schemes, paths,
    queries, fragments, userinfo, invalid ports/addresses, link-local
    (169.254.0.0/16), pasta TAP subnet (10.0.2.0/24), 0.0.0.0/8, multicast,
    broadcast/reserved (240.0.0.0/4), and loopback unless allow_loopback=True.
    Returns (host, port).
    """
    if not isinstance(raw, str):
        raise MoonlightError("bad_address", "Enter a PC IP address or hostname.")
    text = raw.strip()
    if not text or len(text) > 255:
        raise MoonlightError("bad_address", "Enter a valid PC IP address or hostname.")
    if any(ord(c) < 0x20 or ord(c) == 0x7F or c.isspace() for c in text):
        raise MoonlightError("bad_address", "Host address cannot contain spaces or control characters.")
    if "://" in text or any(ch in text for ch in "/?#@\\"):
        raise MoonlightError("bad_address", "Enter only an IP address or hostname (no http:// or path).")
    if text.count(":") > 1:
        raise MoonlightError("bad_address", "Enter an IPv4 address or hostname with at most one :port.")

    port = int(default_port)
    if ":" in text:
        host_part, port_part = text.split(":", 1)
        if not (port_part.isascii() and port_part.isdigit()):
            raise MoonlightError("bad_address", f"Invalid port number {port_part!r}.")
        port = int(port_part)
        if not (1 <= port <= 65535):
            raise MoonlightError("bad_address", f"Port {port} is out of range (1-65535).")
    else:
        host_part = text

    if not host_part or len(host_part) > 253:
        raise MoonlightError("bad_address", "Invalid PC address.")

    # Check IPv4 first.
    try:
        ip = ipaddress.IPv4Address(host_part)
    except ValueError:
        ip = None
    if ip is not None:
        if any(ip in net for net in _FORBIDDEN_IPV4_NETS):
            raise MoonlightError("bad_address", f"{ip} is not a valid PC address.")
        if ip in _LOOPBACK_IPV4_NET and not allow_loopback:
            raise MoonlightError("bad_address", f"{ip} is a loopback address and cannot be used for PC streaming.")
        return str(ip), port

    # Otherwise validate RFC hostname (allowing .local mDNS names).
    lower = host_part.lower()
    bare = lower[:-1] if lower.endswith(".") else lower
    if not bare:
        raise MoonlightError("bad_address", "Invalid hostname.")
    if not allow_loopback and bare in ("localhost", "localhost.localdomain"):
        raise MoonlightError("bad_address", f"{host_part!r} is a loopback address and cannot be used for PC streaming.")
    labels = bare.split(".")
    if not all(_HOST_LABEL_RE.fullmatch(lb) for lb in labels):
        raise MoonlightError("bad_address", f"{host_part!r} is not a valid IP address or hostname.")
    if re.fullmatch(r"(?:0x[0-9a-f]*|[0-9]+)", labels[-1]):
        raise MoonlightError("bad_address", f"{host_part!r} is not a valid IPv4 address or hostname.")
    return bare, port


def parse_mac(mac_str):
    """Parse MAC address string into 6 raw bytes."""
    if not isinstance(mac_str, str):
        raise MoonlightError("bad_mac", "MAC address is missing.")
    cleaned = mac_str.strip()
    if re.fullmatch(r"[0-9A-Fa-f]{12}", cleaned):
        raw = bytes.fromhex(cleaned)
    elif re.fullmatch(r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}", cleaned):
        raw = bytes.fromhex(re.sub(r"[:-]", "", cleaned))
    else:
        raise MoonlightError("bad_mac", f"Invalid MAC address: {mac_str!r}")
    if raw == b"\x00" * 6 or raw == b"\xff" * 6:
        raise MoonlightError("bad_mac", f"Invalid MAC address: {mac_str!r}")
    return raw


def normalize_mac(mac_str):
    """Return canonical uppercase AA:BB:CC:DD:EE:FF or '' if invalid/empty."""
    if not mac_str:
        return ""
    try:
        raw = parse_mac(mac_str)
    except MoonlightError:
        return ""
    return ":".join(f"{b:02X}" for b in raw)


def build_wol_packet(mac_str):
    """Build standard 102-byte Wake-on-LAN magic packet."""
    mac_bytes = parse_mac(mac_str)
    return b"\xff" * 6 + mac_bytes * 16


def send_wol(mac_str, *, address=None, broadcast="255.255.255.255", port=WOL_PORT, sock_factory=None):
    """Send UDP port 9 Wake-on-LAN magic packet on broadcast (and /24 subnet if address is IPv4)."""
    packet = build_wol_packet(mac_str)
    targets = [(broadcast, int(port))]
    if isinstance(address, str):
        try:
            ip = ipaddress.IPv4Address(address)
            subnet_bcast = str(ipaddress.IPv4Network(f"{ip}/24", strict=False).broadcast_address)
            if subnet_bcast not in (broadcast, str(ip)):
                targets.append((subnet_bcast, int(port)))
        except ValueError:
            pass
    factory = sock_factory or (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
    sent = 0
    last_err = None
    with factory() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for target in targets:
            try:
                s.sendto(packet, target)
                sent += 1
            except OSError as e:
                last_err = e
    if sent == 0 and last_err is not None:
        raise MoonlightError("wol_failed", f"Couldn't send Wake-on-LAN packet: {last_err}") from None
    return packet


# ─── mDNS discovery ───────────────────────────────────────────────────────

def _unescape_avahi(text):
    """Decode Avahi -p decimal escapes like \\032 -> space."""
    def repl(m):
        val = int(m.group(1))
        return chr(val) if 0 <= val <= 255 else m.group(0)
    return _AVAHI_ESCAPE_RE.sub(repl, text).replace("\\\\", "\\")


def parse_avahi_browse(output, *, allow_loopback=False):
    """Parse ``avahi-browse -rtpk _nvstream._tcp`` output into host dicts."""
    if not isinstance(output, str) or not output:
        return []
    hosts = []
    seen = set()
    for line in output.splitlines():
        if not line.startswith("=;"):
            continue
        parts = line.split(";")
        if len(parts) < 9:
            continue
        _, iface, proto, raw_name, svc_type, _domain, hostname, address, raw_port = parts[:9]
        if proto.upper() != "IPV4":
            continue
        if "_nvstream._tcp" not in svc_type:
            continue
        try:
            addr, port = validate_host_address(f"{address}:{raw_port}", allow_loopback=allow_loopback)
        except MoonlightError:
            continue
        key = (addr, port)
        if key in seen:
            continue
        seen.add(key)
        name = _unescape_avahi(raw_name).strip() or hostname.strip() or addr
        hosts.append({
            "name": name,
            "hostname": _unescape_avahi(hostname).strip(),
            "address": addr,
            "port": port,
            "http_port": port,
            "interface": iface,
        })
    return hosts


def discover_lan_hosts(*, timeout=PROBE_TIMEOUT_S, avahi_bin="avahi-browse", probe=True, client=None,
                       allow_loopback=False):
    """Discover Sunshine hosts via mDNS ``_nvstream._tcp`` with graceful fallback."""
    eff_loopback = bool(allow_loopback or (client is not None and getattr(client, "allow_loopback", False)))
    try:
        proc = subprocess.run(
            [avahi_bin, "-rtpk", "_nvstream._tcp"],
            capture_output=True,
            text=True,
            timeout=max(0.5, float(timeout)),
        )
        discovered = parse_avahi_browse(proc.stdout, allow_loopback=eff_loopback) if proc.returncode == 0 else []
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return []

    if not probe or not discovered or client is None:
        return [
            {
                "uuid": "",
                "name": h["name"],
                "address": h["address"],
                "port": DEFAULT_HTTPS_PORT,
                "http_port": h["http_port"],
                "mac": "",
                "online": False,
                "codecs": ["h264"],
            }
            for h in discovered
        ]

    results = []
    with ThreadPoolExecutor(max_workers=min(8, len(discovered))) as pool:
        futs = {
            pool.submit(client.probe_server_info, h["address"], h["http_port"], timeout=timeout): h
            for h in discovered
        }
        for fut in as_completed(futs):
            h = futs[fut]
            info = None
            try:
                info = fut.result()
            except Exception:  # noqa: BLE001
                info = None
            if info:
                results.append({
                    "uuid": info["uuid"],
                    "name": info["hostname"] or h["name"],
                    "address": h["address"],
                    "port": info["https_port"],
                    "http_port": info["http_port"],
                    "mac": info["mac"],
                    "online": True,
                    "current_game": info["current_game"],
                    "pair_status": info["pair_status"],
                    "codecs": info["codecs"],
                })
            else:
                results.append({
                    "uuid": "",
                    "name": h["name"],
                    "address": h["address"],
                    "port": DEFAULT_HTTPS_PORT,
                    "http_port": h["http_port"],
                    "mac": "",
                    "online": False,
                    "current_game": 0,
                    "pair_status": False,
                    "codecs": ["h264"],
                })
    results.sort(key=lambda x: (not x["online"], (x["name"] or "").lower(), x["address"]))
    return results


# ─── ASN.1 DER & OpenSSL crypto helpers ───────────────────────────────────

def _der_read_tlv(data, offset):
    if offset >= len(data):
        raise MoonlightError("crypto_error", "Truncated DER certificate")
    tag = data[offset]
    offset += 1
    if offset >= len(data):
        raise MoonlightError("crypto_error", "Truncated DER length")
    first = data[offset]
    offset += 1
    if first < 0x80:
        length = first
    else:
        num_bytes = first & 0x7F
        if num_bytes == 0 or offset + num_bytes > len(data):
            raise MoonlightError("crypto_error", "Invalid DER length")
        length = int.from_bytes(data[offset:offset + num_bytes], "big")
        offset += num_bytes
    end = offset + length
    if end > len(data):
        raise MoonlightError("crypto_error", "DER value extends past end")
    return tag, data[offset:end], end


def extract_cert_signature(pem_or_der):
    """Extract raw X.509 certificate signatureValue bytes from PEM or DER."""
    if isinstance(pem_or_der, str):
        der = ssl.PEM_cert_to_DER_cert(pem_or_der)
    else:
        der = pem_or_der
    tag, seq, _ = _der_read_tlv(der, 0)
    if tag != 0x30:
        raise MoonlightError("crypto_error", "Certificate is not a DER SEQUENCE")
    _, _, pos = _der_read_tlv(seq, 0)      # tbsCertificate
    _, _, pos = _der_read_tlv(seq, pos)    # signatureAlgorithm
    sig_tag, sig_val, _ = _der_read_tlv(seq, pos)  # signatureValue BIT STRING
    if sig_tag != 0x03 or len(sig_val) < 2:
        raise MoonlightError("crypto_error", "Certificate signature is not a valid BIT STRING")
    return sig_val[1:]  # skip unused-bits octet


def cert_sha256(pem_or_der):
    """Return lowercase 64-char SHA-256 hex fingerprint of an X.509 cert (PEM or DER)."""
    if isinstance(pem_or_der, str):
        der = ssl.PEM_cert_to_DER_cert(pem_or_der)
    else:
        der = pem_or_der
    return hashlib.sha256(der).hexdigest()


def _run_openssl(args, *, stdin_bytes=None, timeout=15.0):
    try:
        proc = subprocess.run(
            ["openssl", *args],
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        raise MoonlightError("openssl_missing", "OpenSSL CLI is required for Moonlight pairing.") from None
    except subprocess.TimeoutExpired:
        raise MoonlightError("crypto_error", "OpenSSL operation timed out.") from None
    if proc.returncode != 0:
        err = redact(proc.stderr.decode("utf-8", "replace").strip()[:200])
        raise MoonlightError("crypto_error", f"OpenSSL failed: {err}")
    return proc.stdout


def aes_128_ecb_encrypt(key_bytes, plaintext):
    """Encrypt block-aligned plaintext with AES-128-ECB (nopad) via OpenSSL."""
    if len(key_bytes) != 16:
        raise MoonlightError("crypto_error", "AES-128 key must be 16 bytes")
    if len(plaintext) == 0 or len(plaintext) % 16 != 0:
        raise MoonlightError("crypto_error", "AES-128-ECB plaintext must be a non-empty multiple of 16 bytes")
    return _run_openssl(
        ["enc", "-aes-128-ecb", "-nopad", "-e", "-K", key_bytes.hex()],
        stdin_bytes=plaintext,
    )


def aes_128_ecb_decrypt(key_bytes, ciphertext):
    """Decrypt block-aligned ciphertext with AES-128-ECB (nopad) via OpenSSL."""
    if len(key_bytes) != 16:
        raise MoonlightError("crypto_error", "AES-128 key must be 16 bytes")
    if len(ciphertext) == 0 or len(ciphertext) % 16 != 0:
        raise MoonlightError("crypto_error", "AES-128-ECB ciphertext must be a non-empty multiple of 16 bytes")
    return _run_openssl(
        ["enc", "-aes-128-ecb", "-nopad", "-d", "-K", key_bytes.hex()],
        stdin_bytes=ciphertext,
    )


def rsa_sign_sha256(key_path, data):
    """Sign data with RSA-SHA256 using PEM private key at key_path."""
    return _run_openssl(["dgst", "-sha256", "-sign", key_path], stdin_bytes=data)


def rsa_verify_sha256(cert_pem, data, signature):
    """Verify RSA-SHA256 signature against cert_pem's public key. Returns bool."""
    with tempfile.TemporaryDirectory(prefix="cm-ml-ver-") as td:
        cert_file = os.path.join(td, "cert.pem")
        pub_file = os.path.join(td, "pub.pem")
        sig_file = os.path.join(td, "sig.bin")
        with open(cert_file, "w", encoding="ascii") as f:
            f.write(cert_pem)
        with open(sig_file, "wb") as f:
            f.write(signature)
        pub_pem = _run_openssl(["x509", "-in", cert_file, "-pubkey", "-noout"])
        with open(pub_file, "wb") as f:
            f.write(pub_pem)
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", pub_file, "-signature", sig_file],
            input=data,
            capture_output=True,
            timeout=10.0,
        )
        return proc.returncode == 0


# ─── stream settings & adaptive Auto presets ──────────────────────────────

def detect_board():
    """Best-effort board detection ('pi5', 'rock5c', or 'generic')."""
    env_board = os.environ.get("COUCHMIX_BOARD", "").strip().lower()
    if env_board in ("pi5", "rock5c", "generic"):
        return env_board
    try:
        with open("/proc/device-tree/model", "rb") as f:
            model = f.read().decode("utf-8", "replace").lower()
        if "raspberry pi 5" in model:
            return "pi5"
        if "rock 5" in model or "rk3588" in model:
            return "rock5c"
    except OSError:
        pass
    return "generic"


def detect_hw_decode(board=None):
    """Detect whether board hardware video decode devices are present."""
    b = board or detect_board()
    if b == "rock5c":
        return os.path.exists("/dev/mpp_service") and os.path.exists("/dev/rga")
    if b == "pi5":
        return os.path.exists("/dev/video19") or any(
            os.path.exists(f"/dev/media{i}") for i in range(4)
        )
    return False


def normalize_settings(raw, *, partial=False):
    """Validate and normalize Moonlight settings (or partial game override)."""
    if raw is None:
        return {} if partial else dict(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        raise MoonlightError("bad_settings", "Stream settings must be a JSON object.")
    out = {} if partial else dict(DEFAULT_SETTINGS)
    if "preset" in raw and raw["preset"] is not None:
        p = str(raw["preset"]).strip().lower()
        if p not in VALID_PRESETS:
            raise MoonlightError("bad_settings", f"Unsupported preset: {p!r}")
        out["preset"] = p
        if p in STREAM_PRESETS:
            out["resolution"] = STREAM_PRESETS[p]["resolution"]
            out["fps"] = STREAM_PRESETS[p]["fps"]
            out["bitrate_kbps"] = STREAM_PRESETS[p]["bitrate_kbps"]
        elif p == "auto":
            out["resolution"] = "auto"
    if "resolution" in raw and raw["resolution"] is not None:
        res = str(raw["resolution"]).strip().lower()
        if res not in VALID_RESOLUTIONS:
            raise MoonlightError("bad_settings", f"Unsupported resolution: {res!r}")
        out["resolution"] = res
    if "fps" in raw and raw["fps"] is not None:
        if isinstance(raw["fps"], bool):
            raise MoonlightError("bad_settings", "fps must be a number")
        try:
            fps = int(raw["fps"])
        except (TypeError, ValueError):
            raise MoonlightError("bad_settings", "fps must be a number") from None
        if fps not in VALID_FPS:
            raise MoonlightError("bad_settings", f"Unsupported fps: {fps}")
        out["fps"] = fps
    if "bitrate_kbps" in raw and raw["bitrate_kbps"] is not None:
        if isinstance(raw["bitrate_kbps"], bool):
            raise MoonlightError("bad_settings", "bitrate_kbps must be a number")
        try:
            br = int(raw["bitrate_kbps"])
        except (TypeError, ValueError):
            raise MoonlightError("bad_settings", "bitrate_kbps must be a number") from None
        out["bitrate_kbps"] = max(1000, min(150000, br))
    if "codec" in raw and raw["codec"] is not None:
        c = str(raw["codec"]).strip().lower()
        if c not in VALID_CODECS:
            raise MoonlightError("bad_settings", f"Unsupported codec: {c!r}")
        out["codec"] = c
    if "audio_config" in raw and raw["audio_config"] is not None:
        ac = str(raw["audio_config"]).strip().lower()
        if ac not in VALID_AUDIO_CONFIGS:
            raise MoonlightError("bad_settings", f"Unsupported audio_config: {ac!r}")
        out["audio_config"] = ac
    if "wol_enabled" in raw and raw["wol_enabled"] is not None:
        out["wol_enabled"] = bool(raw["wol_enabled"])
    if "stats_overlay" in raw and raw["stats_overlay"] is not None:
        out["stats_overlay"] = bool(raw["stats_overlay"])
    return out


def resolve_stream_settings(
    settings,
    *,
    game_override=None,
    tv_mode="1080p",
    link_type="ethernet",
    board=None,
    hw_decode=None,
    host_codecs=None,
):
    """Resolve effective stream parameters from defaults, per-game overrides,
    TV mode, network link type, board, and hardware decode availability."""
    merged = normalize_settings(settings)
    if isinstance(game_override, dict) and game_override:
        ov = normalize_settings(game_override, partial=True)
        merged.update(ov)

    eff_board = (board or detect_board()).lower()
    eff_hw = detect_hw_decode(eff_board) if hw_decode is None else bool(hw_decode)
    if eff_hw and eff_board == "rock5c":
        decoder = "rkmpp"
    elif eff_hw and eff_board == "pi5":
        decoder = "v4l2"
    elif eff_hw:
        decoder = "hardware"
    else:
        decoder = "sw"

    preset = merged["preset"]
    requested_codec = merged["codec"]

    if preset == "auto" or merged["resolution"] == "auto":
        is_4k = str(tv_mode or "1080p").strip().lower() in ("4k", "2160p", "3840x2160")
        is_eth = str(link_type or "wifi").strip().lower() in ("ethernet", "eth", "wired")
        if is_4k and eff_hw and is_eth:
            width, height = 3840, 2160
            fps = 60
            bitrate_kbps = 45000
            codec = "hevc" if requested_codec == "auto" else requested_codec
            native_scale = True
        else:
            width, height = 1920, 1080
            fps = 60
            bitrate_kbps = 20000
            if requested_codec == "auto":
                codec = "hevc" if (eff_hw or eff_board == "pi5") else "h264"
            else:
                codec = requested_codec
            native_scale = False
    else:
        if preset in STREAM_PRESETS:
            p = STREAM_PRESETS[preset]
            width, height = p["width"], p["height"]
            fps = merged.get("fps") or p["fps"]
            bitrate_kbps = merged.get("bitrate_kbps") or p["bitrate_kbps"]
        else:
            w_s, h_s = merged["resolution"].split("x", 1)
            width, height = int(w_s), int(h_s)
            fps = int(merged["fps"])
            bitrate_kbps = int(merged["bitrate_kbps"])
        codec = ("hevc" if (eff_hw or eff_board == "pi5") else "h264") if requested_codec == "auto" else requested_codec
        native_scale = width > 1920 or height > 1080

    if host_codecs:
        allowed = {str(c).lower() for c in host_codecs}
        if codec not in allowed:
            codec = "hevc" if ("hevc" in allowed and (eff_hw or eff_board == "pi5")) else "h264"

    return {
        "preset": preset,
        "resolution": f"{width}x{height}",
        "width": width,
        "height": height,
        "fps": int(fps),
        "bitrate_kbps": int(bitrate_kbps),
        "codec": codec,
        "audio_config": merged["audio_config"],
        "decoder": decoder,
        "wol_enabled": bool(merged["wol_enabled"]),
        "stats_overlay": bool(merged["stats_overlay"]),
        "native_scale": bool(native_scale),
    }


# ─── Qt6 QSettings INI formatting & Moonlight.conf rendering ─────────────

_QSETTINGS_SIMPLE_ESCAPES = {
    0x00: r"\0",
    0x07: r"\a",
    0x08: r"\b",
    0x0C: r"\f",
    0x0A: r"\n",
    0x0D: r"\r",
    0x09: r"\t",
    0x0B: r"\v",
    0x5C: r"\\",
    0x22: r'\"',
}
_QSETTINGS_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def format_qsettings_ini_string(s):
    """Escape a string using exact Qt6 QSettings::IniFormat rules
    (matching QSettingsPrivate::iniEscapedString)."""
    if not isinstance(s, str):
        s = str(s)
    if not s:
        return ""
    needs_quotes = (
        s[0].isspace()
        or s[-1].isspace()
        or any(ch in ";,=" for ch in s)
    )
    out = ['"'] if needs_quotes else []
    escape_next_if_digit = False
    utf16 = s.encode("utf-16-be")
    for i in range(0, len(utf16), 2):
        u = (utf16[i] << 8) | utf16[i + 1]
        if u in _QSETTINGS_SIMPLE_ESCAPES:
            out.append(_QSETTINGS_SIMPLE_ESCAPES[u])
            escape_next_if_digit = False
        elif u < 0x20 or u >= 0x7F or (escape_next_if_digit and chr(u) in _QSETTINGS_HEX_DIGITS):
            if u <= 0xFF:
                out.append(f"\\x{u:02x}")
            else:
                out.append(f"\\x{u:04x}")
            escape_next_if_digit = True
        else:
            out.append(chr(u))
            escape_next_if_digit = False
    if needs_quotes:
        out.append('"')
    return "".join(out)


def format_qsettings_bytearray(data):
    """Format raw bytes as a Qt6 QSettings::IniFormat @ByteArray(...) value."""
    if isinstance(data, str):
        raw = data.encode("utf-8")
    else:
        raw = bytes(data)
    return format_qsettings_ini_string("@ByteArray(" + raw.decode("latin1") + ")")


def render_moonlight_conf(host_store, host, *, resolved_ip, http_port, app_id, app_name, is_hdr=False):
    """Render an upstream moonlight-qt v6.1.0 compatible QSettings INI
    (Moonlight.conf) containing the console's client identity and ONLY the
    single target paired host (with its pinned server certificate)."""
    if not isinstance(host, dict) or not host.get("uuid"):
        raise MoonlightError("bad_host", "Host record is required to render Moonlight.conf.")
    srv_pem = host.get("cert_pem") or ""
    if not srv_pem:
        raise MoonlightError("bad_host", "Paired host is missing its pinned server certificate PEM.")

    _, _, console_uniqueid = host_store.ensure_client_identity()
    client_cert_pem = host_store.client_cert_pem()
    client_key_pem = host_store.client_key_pem()

    host_uuid = str(host["uuid"]).strip().lower()
    host_name = str(host.get("name") or resolved_ip or host_uuid)
    ip_str = str(resolved_ip)
    port_int = int(http_port or host.get("http_port") or DEFAULT_HTTP_PORT)
    aid = int(app_id)
    aname = str(app_name or f"App {aid}")

    lines = [
        "[General]",
        f"certificate={format_qsettings_bytearray(client_cert_pem.encode('ascii'))}",
        f"key={format_qsettings_bytearray(client_key_pem.encode('ascii'))}",
        f"uniqueid={format_qsettings_ini_string(console_uniqueid)}",
        "",
        "[hosts]",
        "size=1",
        f"1\\uuid={format_qsettings_ini_string(host_uuid)}",
        f"1\\hostname={format_qsettings_ini_string(host_name)}",
        "1\\customname=false",
    ]
    mac_str = host.get("mac") or ""
    if mac_str:
        try:
            mac_bytes = parse_mac(mac_str)
            lines.append(f"1\\mac={format_qsettings_bytearray(mac_bytes)}")
        except MoonlightError:
            pass
    lines.extend([
        f"1\\localaddress={format_qsettings_ini_string(ip_str)}",
        f"1\\localport={port_int}",
        f"1\\manualaddress={format_qsettings_ini_string(ip_str)}",
        f"1\\manualport={port_int}",
        "1\\nvidiasw=false",
        f"1\\srvcert={format_qsettings_bytearray(srv_pem.encode('ascii'))}",
        "1\\apps\\size=1",
        f"1\\apps\\1\\id={aid}",
        f"1\\apps\\1\\name={format_qsettings_ini_string(aname)}",
        f"1\\apps\\1\\hdr={'true' if is_hdr else 'false'}",
        "1\\apps\\1\\appcollector=false",
        "1\\apps\\1\\hidden=false",
        "1\\apps\\1\\directlaunch=false",
        "",
    ])
    return "\n".join(lines)


# ─── Host & Credential Store ──────────────────────────────────────────────

class HostStore:
    """Household-shared Moonlight paired host, settings, and client TLS identity store.

    Lives under ``<accounts_root>/moonlight/`` (dir 0700, files 0600), strictly
    outside ``saves/`` so save exports never leak pairing keys.
    """

    SCHEMA_VERSION = 1

    def __init__(self, accounts_root):
        self.accounts_root = os.path.abspath(accounts_root)
        self.root = os.path.join(self.accounts_root, "moonlight")
        self.hosts_path = os.path.join(self.root, "hosts.json")
        self.settings_path = os.path.join(self.root, "settings.json")
        self.client_pem_path = os.path.join(self.root, "client.pem")
        self.client_key_path = os.path.join(self.root, "client.key")
        self.uniqueid_path = os.path.join(self.root, "uniqueid")
        self._lock = threading.RLock()

    def _ensure_dir(self):
        os.makedirs(self.accounts_root, mode=0o700, exist_ok=True)
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        os.chmod(self.root, 0o700)

    def _ensure_uniqueid_locked(self):
        cid = None
        try:
            with open(self.uniqueid_path, "r", encoding="ascii") as f:
                raw = f.read().strip().lower()
            if re.fullmatch(r"[0-9a-f]{16}", raw):
                cid = raw
                os.chmod(self.uniqueid_path, 0o600)
        except OSError:
            cid = None
        if cid is None:
            cid = secrets.token_hex(8)
            _atomic_write_bytes(self.uniqueid_path, (cid + "\n").encode("ascii"), mode=0o600)
        return cid

    def ensure_client_identity(self):
        """Return (client_pem_path, client_key_path, client_uniqueid), generating
        an RSA-2048 X.509 cert + key via openssl and a stable 16-hex uniqueid on first use."""
        with self._lock:
            self._ensure_dir()
            if not (os.path.isfile(self.client_pem_path) and os.path.isfile(self.client_key_path)):
                tmp_key = f"{self.client_key_path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
                tmp_pem = f"{self.client_pem_path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
                try:
                    _run_openssl([
                        "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", tmp_key,
                        "-out", tmp_pem,
                        "-days", "7300",
                        "-subj", "/CN=Couchmix-Moonlight",
                    ])
                    with open(tmp_key, "rb") as fk:
                        key_bytes = fk.read()
                    with open(tmp_pem, "rb") as fp:
                        pem_bytes = fp.read()
                finally:
                    for p in (tmp_key, tmp_pem):
                        try:
                            os.unlink(p)
                        except OSError:
                            pass
                _atomic_write_bytes(self.client_key_path, key_bytes, mode=0o600)
                _atomic_write_bytes(self.client_pem_path, pem_bytes, mode=0o600)
            else:
                os.chmod(self.client_key_path, 0o600)
                os.chmod(self.client_pem_path, 0o600)

            cid = self._ensure_uniqueid_locked()
            return self.client_pem_path, self.client_key_path, cid

    def client_cert_pem(self):
        pem_path, _, _ = self.ensure_client_identity()
        with open(pem_path, "r", encoding="ascii") as f:
            return f.read()

    def client_key_pem(self):
        _, key_path, _ = self.ensure_client_identity()
        with open(key_path, "r", encoding="ascii") as f:
            return f.read()

    def _load_raw(self):
        try:
            with open(self.hosts_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, OSError, ValueError):
            return {"version": self.SCHEMA_VERSION, "hosts": {}}
        if not isinstance(data, dict) or not isinstance(data.get("hosts"), dict):
            return {"version": self.SCHEMA_VERSION, "hosts": {}}
        return data

    def _save_raw(self, data):
        self._ensure_dir()
        payload = (json.dumps(data, indent=1, sort_keys=True) + "\n").encode("utf-8")
        _atomic_write_bytes(self.hosts_path, payload, mode=0o600)

    def list_hosts(self):
        with self._lock:
            hosts = self._load_raw()["hosts"]
            out = [dict(h) for h in hosts.values() if isinstance(h, dict) and h.get("uuid")]
            out.sort(key=lambda h: ((h.get("name") or "").lower(), h["uuid"]))
            return out

    def get_host(self, host_uuid):
        if not isinstance(host_uuid, str) or not host_uuid.strip():
            return None
        key = host_uuid.strip().lower()
        with self._lock:
            entry = self._load_raw()["hosts"].get(key)
            return dict(entry) if isinstance(entry, dict) else None

    def save_host(self, host):
        if not isinstance(host, dict) or not host.get("uuid"):
            raise MoonlightError("bad_host", "Host record must include uuid.")
        uid = str(host["uuid"]).strip().lower()
        cert_pem = str(host.get("cert_pem") or "")
        cert_fp = str(host.get("cert_sha256") or "").strip().lower()
        if cert_pem and not cert_fp:
            cert_fp = cert_sha256(cert_pem)
        if not cert_fp or len(cert_fp) != 64:
            raise MoonlightError("bad_host", "Host record must include a pinned server certificate.")
        record = {
            "uuid": uid,
            "name": str(host.get("name") or host.get("hostname") or host.get("address") or uid),
            "address": str(host.get("address") or ""),
            "port": int(host.get("port") or host.get("https_port") or DEFAULT_HTTPS_PORT),
            "http_port": int(host.get("http_port") or DEFAULT_HTTP_PORT),
            "mac": normalize_mac(host.get("mac") or ""),
            "cert_sha256": cert_fp,
            "cert_pem": cert_pem,
            "codecs": list(host.get("codecs") or ["h264"]),
            "paired_at": float(host.get("paired_at") or time.time()),
        }
        with self._lock:
            data = self._load_raw()
            data["version"] = self.SCHEMA_VERSION
            data["hosts"][uid] = record
            self._save_raw(data)
        return dict(record)

    def update_host_address(self, host_uuid, address=None, *, http_port=None, https_port=None, mac=None, name=None):
        key = str(host_uuid or "").strip().lower()
        with self._lock:
            data = self._load_raw()
            entry = data["hosts"].get(key)
            if not isinstance(entry, dict):
                return None
            if address is not None:
                entry["address"] = str(address)
            if http_port is not None:
                entry["http_port"] = int(http_port)
            if https_port is not None:
                entry["port"] = int(https_port)
            if mac:
                norm_mac = normalize_mac(mac)
                if norm_mac:
                    entry["mac"] = norm_mac
            if name:
                entry["name"] = str(name)
            self._save_raw(data)
            return dict(entry)

    def delete_host(self, host_uuid):
        key = str(host_uuid or "").strip().lower()
        with self._lock:
            data = self._load_raw()
            if key not in data["hosts"]:
                return False
            del data["hosts"][key]
            self._save_raw(data)
            return True

    @staticmethod
    def public_host(entry, *, online=None, status=None, current_game=0):
        out = {
            "uuid": entry["uuid"],
            "name": entry.get("name") or entry["uuid"],
            "address": entry.get("address") or "",
            "port": int(entry.get("port") or DEFAULT_HTTPS_PORT),
            "http_port": int(entry.get("http_port") or DEFAULT_HTTP_PORT),
            "mac": entry.get("mac") or "",
            "codecs": list(entry.get("codecs") or ["h264"]),
            "paired_at": entry.get("paired_at"),
            "cert_sha256": entry.get("cert_sha256") or "",
        }
        if online is not None:
            out["online"] = bool(online)
        if status is not None:
            out["status"] = status
        if current_game is not None:
            out["current_game"] = int(current_game)
        return out

    def load_settings(self):
        with self._lock:
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                return normalize_settings(raw)
            except (FileNotFoundError, OSError, ValueError, MoonlightError):
                return dict(DEFAULT_SETTINGS)

    def save_settings(self, updates):
        with self._lock:
            current = self.load_settings()
            if isinstance(updates, dict):
                base = dict(current)
                if "preset" in updates and updates["preset"] is not None:
                    # Changing preset resets resolution/fps/bitrate unless explicitly overridden.
                    for k in ("resolution", "fps", "bitrate_kbps"):
                        if k not in updates:
                            base.pop(k, None)
                merged = {**base, **updates}
            else:
                merged = current
            clean = normalize_settings(merged)
            self._ensure_dir()
            payload = (json.dumps(clean, indent=1, sort_keys=True) + "\n").encode("utf-8")
            _atomic_write_bytes(self.settings_path, payload, mode=0o600)
            return clean


# ─── Pinned mTLS HTTP connection ──────────────────────────────────────────

class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection enforcing client mTLS cert + exact pinned server cert SHA-256."""

    def __init__(self, host, port, *, context, pinned_sha256, pinned_der=None, timeout=5.0):
        super().__init__(host, port, timeout=timeout, context=context)
        self._pin_context = context
        self._pinned_sha256 = pinned_sha256.lower()
        self._pinned_der = pinned_der

    def connect(self):
        raw_sock = socket.create_connection((self.host, self.port), self.timeout)
        try:
            ssock = self._pin_context.wrap_socket(raw_sock, server_hostname=self.host)
        except BaseException:
            raw_sock.close()
            raise
        try:
            peer_der = ssock.getpeercert(binary_form=True)
            if not peer_der:
                raise MoonlightError("cert_mismatch", "Host did not present a TLS certificate.")
            actual_fp = hashlib.sha256(peer_der).hexdigest().lower()
            if not hmac.compare_digest(actual_fp, self._pinned_sha256):
                raise MoonlightError(
                    "cert_mismatch",
                    "Host TLS certificate does not match the paired PC's pinned certificate.",
                )
            if self._pinned_der is not None and not hmac.compare_digest(peer_der, self._pinned_der):
                raise MoonlightError(
                    "cert_mismatch",
                    "Host TLS certificate does not match the paired PC's pinned certificate.",
                )
        except BaseException:
            ssock.close()
            raise
        self.sock = ssock


# ─── Sunshine XML parsing ─────────────────────────────────────────────────

def _parse_xml_root(raw_bytes):
    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError as e:
        raise MoonlightError("protocol_error", f"Invalid Sunshine XML response: {e}") from None
    status_code = root.attrib.get("status_code")
    if status_code is not None and str(status_code) != "200":
        msg = root.attrib.get("status_message") or f"Sunshine returned status {status_code}"
        raise MoonlightError("api_error", str(msg), status=int(status_code) if str(status_code).isdigit() else None)
    return root


def _xml_text(root, tag, default=""):
    el = root.find(tag)
    return (el.text or "").strip() if el is not None and el.text is not None else default


def _parse_codecs(mask_str):
    codecs = ["h264"]
    try:
        bits = int(mask_str, 0)
    except (TypeError, ValueError):
        return codecs
    if bits & 0x0300:
        codecs.append("hevc")
    if bits & 0x30000:
        codecs.append("av1")
    return codecs


def parse_serverinfo_xml(raw_bytes, *, http_port=DEFAULT_HTTP_PORT):
    root = _parse_xml_root(raw_bytes)
    uid = _xml_text(root, "uniqueid").lower()
    if not uid:
        raise MoonlightError("protocol_error", "Sunshine /serverinfo did not include uniqueid.")
    hostname = _xml_text(root, "hostname")
    mac = normalize_mac(_xml_text(root, "mac"))
    try:
        https_port = int(_xml_text(root, "HttpsPort") or DEFAULT_HTTPS_PORT)
    except ValueError:
        https_port = DEFAULT_HTTPS_PORT
    try:
        current_game = int(_xml_text(root, "currentgame") or "0")
    except ValueError:
        current_game = 0
    pair_status = _xml_text(root, "PairStatus") == "1"
    appversion = _xml_text(root, "appversion") or "7.1.431.-1"
    codec_mask = _xml_text(root, "ServerCodecModeSupport")
    codecs = _parse_codecs(codec_mask)
    return {
        "uuid": uid,
        "hostname": hostname,
        "mac": mac,
        "https_port": https_port,
        "http_port": int(http_port),
        "pair_status": pair_status,
        "current_game": current_game,
        "appversion": appversion,
        "codecs": codecs,
    }


def parse_applist_xml(raw_bytes):
    root = _parse_xml_root(raw_bytes)
    apps = []
    for el in root.findall("App"):
        raw_id = _xml_text(el, "ID")
        title = _xml_text(el, "AppTitle")
        hdr = _xml_text(el, "IsHdrSupported").lower() in ("1", "true", "yes")
        if not raw_id or not raw_id.isdigit():
            continue
        aid = int(raw_id)
        if aid <= 0:
            continue
        apps.append({
            "app_id": aid,
            "name": title or f"App {aid}",
            "is_hdr_supported": hdr,
        })
    return apps


def find_steam_app(apps):
    """Return the Steam Big Picture entry from an applist, if present."""
    if not apps:
        return None
    for app in apps:
        name = (app.get("name") or "").lower()
        if "steam" in name and "big picture" in name:
            return {"app_id": app["app_id"], "name": app["name"]}
    for app in apps:
        name = (app.get("name") or "").lower()
        if name == "steam" or name.startswith("steam "):
            return {"app_id": app["app_id"], "name": app["name"]}
    return None


# ─── Sunshine API Client ──────────────────────────────────────────────────

class SunshineClient:
    """Pure-stdlib + OpenSSL Sunshine HTTP/mTLS API & pairing client."""

    def __init__(self, host_store, *, avahi_bin="avahi-browse", allow_loopback=False):
        self.store = host_store
        self.avahi_bin = avahi_bin
        self.allow_loopback = bool(allow_loopback)
        self._applist_lock = threading.Lock()
        self._applist_cache = {}  # host_uuid -> (timestamp, apps)

    def _client_id(self):
        _, _, cid = self.store.ensure_client_identity()
        return cid

    def _mtls_context(self):
        pem_path, key_path, _ = self.store.ensure_client_identity()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        # Exact server cert SHA-256/DER pinning is enforced in _PinnedHTTPSConnection.connect()
        # before any HTTP request bytes are transmitted.
        ctx.verify_mode = ssl.CERT_NONE
        ctx.load_cert_chain(certfile=pem_path, keyfile=key_path)
        return ctx

    def _http_get(self, address, port, path, params=None, *, timeout=PROBE_TIMEOUT_S, cancel_event=None,
                  active_conn_cb=None):
        query = urllib.parse.urlencode(params or {})
        full_path = f"{path}?{query}" if query else path
        conn = http.client.HTTPConnection(address, int(port), timeout=float(timeout))
        if active_conn_cb:
            active_conn_cb(conn)
        try:
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.")
            conn.connect()
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.")
            conn.request("GET", full_path, headers={"User-Agent": "Couchmix-Moonlight/1.0"})
            resp = conn.getresponse()
            body = resp.read(COVER_MAX_BYTES + 1)
            if resp.status != 200:
                raise MoonlightError("http_error", f"Sunshine returned HTTP {resp.status}", status=resp.status)
            return body
        except MoonlightError:
            raise
        except socket.timeout:
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.") from None
            raise MoonlightError("timeout", "Timed out waiting for PC.") from None
        except (OSError, http.client.HTTPException) as e:
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.") from None
            raise MoonlightError("unreachable", f"Couldn't reach PC ({e}).") from None
        finally:
            if active_conn_cb:
                active_conn_cb(None)
            try:
                conn.close()
            except OSError:
                pass

    def _https_pinned_get(self, address, https_port, path, params, *, pinned_sha256, pinned_pem=None,
                          timeout=5.0, max_bytes=COVER_MAX_BYTES + 1, cancel_event=None,
                          active_conn_cb=None):
        query = urllib.parse.urlencode(params or {})
        full_path = f"{path}?{query}" if query else path
        pinned_der = ssl.PEM_cert_to_DER_cert(pinned_pem) if pinned_pem else None
        conn = _PinnedHTTPSConnection(
            address,
            int(https_port),
            context=self._mtls_context(),
            pinned_sha256=pinned_sha256,
            pinned_der=pinned_der,
            timeout=float(timeout),
        )
        if active_conn_cb:
            active_conn_cb(conn)
        try:
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.")
            conn.connect()
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.")
            conn.request("GET", full_path, headers={"User-Agent": "Couchmix-Moonlight/1.0"})
            resp = conn.getresponse()
            body = resp.read(max_bytes)
            if resp.status != 200:
                raise MoonlightError("http_error", f"Sunshine returned HTTP {resp.status}", status=resp.status)
            return body
        except MoonlightError:
            raise
        except ssl.SSLError as e:
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.") from None
            raise MoonlightError("tls_error", f"TLS error talking to PC: {e}") from None
        except (socket.timeout, TimeoutError):
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.") from None
            raise MoonlightError("timeout", "Timed out waiting for PC.") from None
        except (OSError, http.client.HTTPException) as e:
            if cancel_event and cancel_event.is_set():
                raise MoonlightError("cancelled", "Cancelled.") from None
            raise MoonlightError("unreachable", f"Couldn't reach PC ({e}).") from None
        finally:
            if active_conn_cb:
                active_conn_cb(None)
            try:
                conn.close()
            except OSError:
                pass

    def server_info(self, address, http_port=DEFAULT_HTTP_PORT, *, timeout=PROBE_TIMEOUT_S):
        cid = self._client_id()
        body = self._http_get(
            address,
            http_port,
            "/serverinfo",
            {"uniqueid": cid, "uuid": secrets.token_hex(16)},
            timeout=timeout,
        )
        return parse_serverinfo_xml(body, http_port=http_port)

    def probe_server_info(self, address, http_port=DEFAULT_HTTP_PORT, *, timeout=PROBE_TIMEOUT_S,
                          expected_uuid=None):
        try:
            info = self.server_info(address, http_port=http_port, timeout=timeout)
        except MoonlightError:
            return None
        if expected_uuid is not None:
            if (info.get("uuid") or "").strip().lower() != str(expected_uuid).strip().lower():
                return None
        return info

    def probe_hosts(self, hosts, *, timeout=PROBE_TIMEOUT_S):
        """Probe multiple hosts' /serverinfo in parallel. Returns {uuid: info_or_None}.

        Rejects any /serverinfo reply whose uniqueid does not match the paired
        host's stored UUID so a different machine at a stale IP is never trusted.
        """
        if not hosts:
            return {}
        out = {}
        with ThreadPoolExecutor(max_workers=min(8, len(hosts))) as pool:
            futs = {
                pool.submit(
                    self.probe_server_info,
                    h["address"],
                    int(h.get("http_port") or DEFAULT_HTTP_PORT),
                    timeout=timeout,
                    expected_uuid=h["uuid"],
                ): h["uuid"]
                for h in hosts
                if h.get("uuid") and h.get("address")
            }
            for fut in as_completed(futs):
                uid = futs[fut]
                try:
                    info = fut.result()
                    if info is not None and (info.get("uuid") or "").strip().lower() != str(uid).strip().lower():
                        info = None
                    out[uid] = info
                except Exception:  # noqa: BLE001
                    out[uid] = None
        return out

    def verify_pinned_tls(self, address, https_port, pinned_sha256, *, pinned_pem=None, timeout=PROBE_TIMEOUT_S):
        """Verify that host at address:https_port presents the pinned TLS certificate."""
        pinned_der = ssl.PEM_cert_to_DER_cert(pinned_pem) if pinned_pem else None
        conn = _PinnedHTTPSConnection(
            address,
            int(https_port),
            context=self._mtls_context(),
            pinned_sha256=pinned_sha256,
            pinned_der=pinned_der,
            timeout=float(timeout),
        )
        try:
            conn.connect()
            return True
        except MoonlightError:
            raise
        except ssl.SSLError as e:
            raise MoonlightError("tls_error", f"TLS error verifying PC certificate: {e}") from None
        except (socket.timeout, TimeoutError):
            raise MoonlightError("timeout", "Timed out verifying PC TLS certificate.") from None
        except (OSError, http.client.HTTPException) as e:
            raise MoonlightError("unreachable", f"Couldn't reach PC ({e}).") from None
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def pair_host(
        self,
        address,
        pin,
        *,
        http_port=DEFAULT_HTTP_PORT,
        name=None,
        timeout=PAIR_TIMEOUT_S,
        cancel_event=None,
        on_step=None,
        active_conn_cb=None,
    ):
        """Execute full 5-step Sunshine GameStream PIN pairing handshake."""
        if not isinstance(pin, str) or not re.fullmatch(r"\d{4}", pin):
            raise MoonlightError("bad_pin", "PIN must be 4 digits.")
        cancel = cancel_event or threading.Event()
        pem_path, key_path, cid = self.store.ensure_client_identity()
        client_pem = self.store.client_cert_pem()
        client_cert_sig = extract_cert_signature(client_pem)

        if cancel.is_set():
            raise MoonlightError("cancelled", "Pairing cancelled.")
        info = self.server_info(address, http_port=http_port, timeout=min(5.0, timeout))
        https_port = info["https_port"]

        # Sunshine >= 7 uses SHA-256 (32-byte digest); legacy < 7 uses SHA-1 (20-byte).
        major = 7
        try:
            major = int((info.get("appversion") or "7").split(".", 1)[0])
        except ValueError:
            major = 7
        if major >= 7:
            hash_fn = lambda b: hashlib.sha256(b).digest()
            hash_len = 32
        else:
            hash_fn = lambda b: hashlib.sha1(b).digest()
            hash_len = 20

        salt = secrets.token_bytes(16)
        aes_key = hash_fn(salt + pin.encode("ascii"))[:16]

        def _unpair_best_effort():
            try:
                self._http_get(
                    address, http_port, "/unpair",
                    {"uniqueid": cid, "uuid": secrets.token_hex(16)},
                    timeout=2.0,
                )
            except MoonlightError:
                pass

        # Step 1: getservercert (blocks on Sunshine until user enters PIN)
        if cancel.is_set():
            raise MoonlightError("cancelled", "Pairing cancelled.")
        step1_body = self._http_get(
            address,
            http_port,
            "/pair",
            {
                "uniqueid": cid,
                "uuid": secrets.token_hex(16),
                "devicename": "roth",
                "updateState": "1",
                "phrase": "getservercert",
                "salt": salt.hex(),
                "clientcert": client_pem.encode("ascii").hex(),
            },
            timeout=timeout,
            cancel_event=cancel,
            active_conn_cb=active_conn_cb,
        )
        if cancel.is_set():
            _unpair_best_effort()
            raise MoonlightError("cancelled", "Pairing cancelled.")
        root1 = _parse_xml_root(step1_body)
        if _xml_text(root1, "paired") != "1":
            raise MoonlightError("pair_rejected", "Pairing was rejected or another pairing is in progress.")
        plaincert_hex = _xml_text(root1, "plaincert")
        if not plaincert_hex:
            raise MoonlightError("protocol_error", "Host did not send its TLS certificate.")
        try:
            server_pem = bytes.fromhex(plaincert_hex).decode("ascii")
            server_cert_sig = extract_cert_signature(server_pem)
            server_fp = cert_sha256(server_pem)
        except (ValueError, UnicodeDecodeError) as e:
            raise MoonlightError("protocol_error", f"Invalid server certificate from host: {e}") from None

        if on_step:
            on_step("pairing")

        try:
            # Step 2: clientchallenge
            if cancel.is_set():
                raise MoonlightError("cancelled", "Pairing cancelled.")
            client_challenge = secrets.token_bytes(16)
            enc_challenge = aes_128_ecb_encrypt(aes_key, client_challenge)
            step2_body = self._http_get(
                address,
                http_port,
                "/pair",
                {
                    "uniqueid": cid,
                    "uuid": secrets.token_hex(16),
                    "devicename": "roth",
                    "updateState": "1",
                    "clientchallenge": enc_challenge.hex(),
                },
                timeout=min(15.0, timeout),
                cancel_event=cancel,
                active_conn_cb=active_conn_cb,
            )
            root2 = _parse_xml_root(step2_body)
            if _xml_text(root2, "paired") != "1":
                raise MoonlightError("wrong_pin", "Incorrect PIN or pairing failed.")
            ch_resp_hex = _xml_text(root2, "challengeresponse")
            if not ch_resp_hex:
                raise MoonlightError("protocol_error", "Missing challengeresponse from host.")
            try:
                ch_resp_plain = aes_128_ecb_decrypt(aes_key, bytes.fromhex(ch_resp_hex))
            except (ValueError, MoonlightError):
                raise MoonlightError("wrong_pin", "Incorrect PIN or invalid challenge response.") from None
            if len(ch_resp_plain) < hash_len + 16:
                raise MoonlightError("protocol_error", "Short challengeresponse from host.")
            server_response_hash = ch_resp_plain[:hash_len]
            server_challenge = ch_resp_plain[hash_len:hash_len + 16]

            # Step 3: serverchallengeresp
            if cancel.is_set():
                raise MoonlightError("cancelled", "Pairing cancelled.")
            client_secret = secrets.token_bytes(16)
            client_hash = hash_fn(server_challenge + client_cert_sig + client_secret)
            # Pad to multiple of 16 bytes for AES-128-ECB (SHA-256 is already 32 bytes).
            if len(client_hash) % 16 != 0:
                client_hash = client_hash + b"\x00" * (16 - (len(client_hash) % 16))
            enc_client_resp = aes_128_ecb_encrypt(aes_key, client_hash)
            step3_body = self._http_get(
                address,
                http_port,
                "/pair",
                {
                    "uniqueid": cid,
                    "uuid": secrets.token_hex(16),
                    "devicename": "roth",
                    "updateState": "1",
                    "serverchallengeresp": enc_client_resp.hex(),
                },
                timeout=min(15.0, timeout),
                cancel_event=cancel,
                active_conn_cb=active_conn_cb,
            )
            root3 = _parse_xml_root(step3_body)
            if _xml_text(root3, "paired") != "1":
                raise MoonlightError("wrong_pin", "Incorrect PIN.")
            pairing_secret_hex = _xml_text(root3, "pairingsecret")
            if not pairing_secret_hex:
                raise MoonlightError("protocol_error", "Missing pairingsecret from host.")
            try:
                pairing_secret = bytes.fromhex(pairing_secret_hex)
            except ValueError:
                raise MoonlightError("protocol_error", "Invalid pairingsecret hex.") from None
            if len(pairing_secret) <= 16:
                raise MoonlightError("protocol_error", "Truncated pairingsecret from host.")
            server_secret = pairing_secret[:16]
            server_sig = pairing_secret[16:]

            # Verify server signature and PIN-derived challenge hash (MITM / wrong PIN check).
            if not rsa_verify_sha256(server_pem, server_secret, server_sig):
                raise MoonlightError("cert_mismatch", "Host signature verification failed during pairing.")
            expected_server_hash = hash_fn(client_challenge + server_cert_sig + server_secret)
            if not hmac.compare_digest(expected_server_hash, server_response_hash):
                raise MoonlightError("wrong_pin", "PIN did not match the code entered on the PC.")

            # Step 4: clientpairingsecret
            if cancel.is_set():
                raise MoonlightError("cancelled", "Pairing cancelled.")
            client_sig = rsa_sign_sha256(key_path, client_secret)
            client_pairing_secret = client_secret + client_sig
            step4_body = self._http_get(
                address,
                http_port,
                "/pair",
                {
                    "uniqueid": cid,
                    "uuid": secrets.token_hex(16),
                    "devicename": "roth",
                    "updateState": "1",
                    "clientpairingsecret": client_pairing_secret.hex(),
                },
                timeout=min(15.0, timeout),
                cancel_event=cancel,
                active_conn_cb=active_conn_cb,
            )
            root4 = _parse_xml_root(step4_body)
            if _xml_text(root4, "paired") != "1":
                raise MoonlightError("pair_rejected", "Host rejected client pairing secret.")

            # Step 5: pairchallenge over pinned mTLS HTTPS
            if cancel.is_set():
                raise MoonlightError("cancelled", "Pairing cancelled.")
            step5_body = self._https_pinned_get(
                address,
                https_port,
                "/pair",
                {
                    "uniqueid": cid,
                    "uuid": secrets.token_hex(16),
                    "devicename": "roth",
                    "updateState": "1",
                    "phrase": "pairchallenge",
                },
                pinned_sha256=server_fp,
                pinned_pem=server_pem,
                timeout=min(15.0, timeout),
                cancel_event=cancel,
                active_conn_cb=active_conn_cb,
            )
            root5 = _parse_xml_root(step5_body)
            if _xml_text(root5, "paired") != "1":
                raise MoonlightError("pair_rejected", "Host rejected mTLS pair challenge.")

            # Re-check cancellation AFTER step 5 and BEFORE persisting host.
            if cancel.is_set():
                raise MoonlightError("cancelled", "Pairing cancelled.")
        except BaseException:
            _unpair_best_effort()
            raise

        saved = self.store.save_host({
            "uuid": info["uuid"],
            "name": (name or "").strip() or info["hostname"] or address,
            "address": address,
            "port": https_port,
            "http_port": int(http_port),
            "mac": info["mac"],
            "cert_sha256": server_fp,
            "cert_pem": server_pem,
            "codecs": info["codecs"],
            "paired_at": time.time(),
        })
        self.invalidate_applist(saved["uuid"])
        return saved

    def invalidate_applist(self, host_uuid=None):
        with self._applist_lock:
            if host_uuid is None:
                self._applist_cache.clear()
            else:
                self._applist_cache.pop(str(host_uuid).strip().lower(), None)

    def app_list(self, host, *, force=False, ttl_s=APPLIST_TTL_S, timeout=5.0):
        """Fetch /applist over pinned mTLS (with short TTL cache)."""
        uid = host["uuid"]
        if not force:
            with self._applist_lock:
                cached = self._applist_cache.get(uid)
                if cached and (time.monotonic() - cached[0]) <= ttl_s:
                    return [dict(a) for a in cached[1]]
        cid = self._client_id()
        body = self._https_pinned_get(
            host["address"],
            int(host.get("port") or DEFAULT_HTTPS_PORT),
            "/applist",
            {"uniqueid": cid, "uuid": secrets.token_hex(16)},
            pinned_sha256=host["cert_sha256"],
            pinned_pem=host.get("cert_pem") or None,
            timeout=timeout,
        )
        apps = parse_applist_xml(body)
        with self._applist_lock:
            self._applist_cache[uid] = (time.monotonic(), [dict(a) for a in apps])
        return apps

    def app_asset(self, host, app_id, *, dest_stem=None, timeout=5.0):
        """Fetch /appasset?appid=<id> over pinned mTLS, validating PNG/JPEG magic bytes
        and COVER_MAX_BYTES. Returns (bytes, ext) or saved file path if dest_stem given."""
        cid = self._client_id()
        data = self._https_pinned_get(
            host["address"],
            int(host.get("port") or DEFAULT_HTTPS_PORT),
            "/appasset",
            {
                "uniqueid": cid,
                "uuid": secrets.token_hex(16),
                "appid": str(int(app_id)),
                "AssetType": "2",
                "AssetIdx": "0",
            },
            pinned_sha256=host["cert_sha256"],
            pinned_pem=host.get("cert_pem") or None,
            timeout=timeout,
            max_bytes=COVER_MAX_BYTES + 1,
        )
        if len(data) > COVER_MAX_BYTES:
            raise MoonlightError("cover_too_large", f"Cover image exceeds {COVER_MAX_BYTES} bytes.")
        ext = None
        for magic, suffix in IMAGE_MAGIC:
            if data.startswith(magic):
                ext = suffix
                break
        if ext is None:
            raise MoonlightError("bad_cover", "Host returned a cover image that isn't PNG or JPEG.")
        if dest_stem:
            dest_path = dest_stem + ext
            _atomic_write_bytes(dest_path, data, mode=0o644)
            return dest_path
        return data, ext

    def cancel_session(self, host, *, timeout=5.0):
        """Send authenticated /cancel over pinned mTLS to stop the remote PC game."""
        cid = self._client_id()
        body = self._https_pinned_get(
            host["address"],
            int(host.get("port") or DEFAULT_HTTPS_PORT),
            "/cancel",
            {"uniqueid": cid, "uuid": secrets.token_hex(16)},
            pinned_sha256=host["cert_sha256"],
            pinned_pem=host.get("cert_pem") or None,
            timeout=timeout,
        )
        root = _parse_xml_root(body)
        return _xml_text(root, "cancel") in ("1", "true", "")

    def rediscover_host_ip(self, host_uuid, *, timeout=PROBE_TIMEOUT_S):
        """If a paired host's IP changed (DHCP), find it via mDNS _nvstream._tcp,
        verify its pinned TLS certificate across all UUID-matching candidates,
        and transparently update HostStore."""
        host = self.store.get_host(host_uuid)
        if not host:
            return None
        discovered = discover_lan_hosts(
            timeout=timeout,
            avahi_bin=self.avahi_bin,
            probe=True,
            client=self,
        )
        target_uid = host["uuid"].lower()
        cert_mismatch_err = None
        for item in discovered:
            if (item.get("uuid") or "").lower() != target_uid:
                continue
            if not item.get("online") or not item.get("address"):
                continue
            try:
                validate_host_address(item["address"], allow_loopback=self.allow_loopback)
            except MoonlightError:
                continue
            # Must verify pinned server certificate before trusting the new IP!
            try:
                self.verify_pinned_tls(
                    item["address"],
                    int(item.get("port") or DEFAULT_HTTPS_PORT),
                    host["cert_sha256"],
                    pinned_pem=host.get("cert_pem") or None,
                    timeout=timeout,
                )
            except MoonlightError as e:
                if e.code == "cert_mismatch" and cert_mismatch_err is None:
                    cert_mismatch_err = e
                continue
            return self.store.update_host_address(
                target_uid,
                item["address"],
                http_port=int(item.get("http_port") or DEFAULT_HTTP_PORT),
                https_port=int(item.get("port") or DEFAULT_HTTPS_PORT),
                mac=item.get("mac") or None,
                name=item.get("name") or None,
            )
        if cert_mismatch_err is not None:
            raise cert_mismatch_err
        return None


# ─── Background PIN Pairing Manager ───────────────────────────────────────

class MoonlightPairManager:
    """Runs 4-digit PIN pairing on a background thread with cancellation support."""

    def __init__(self, client, host_store, *, on_event=None, allow_loopback=None):
        self.client = client
        self.store = host_store
        self.on_event = on_event or (lambda _ev: None)
        self.allow_loopback = allow_loopback
        self._lock = threading.Lock()
        self._active = None
        self._gen = 0

    def state(self):
        with self._lock:
            if not self._active:
                return {"state": "idle"}
            return dict(self._active["public"])

    def _close_conn_async(self, conn):
        if conn is None:
            return
        try:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            conn.close()
        except OSError:
            pass

    def start(self, address, *, port=None, http_port=None, name=None, timeout=PAIR_TIMEOUT_S):
        eff_port = http_port if http_port is not None else port
        default_port = DEFAULT_HTTP_PORT if eff_port is None else eff_port
        eff_loopback = (
            bool(self.allow_loopback)
            if self.allow_loopback is not None
            else bool(getattr(self.client, "allow_loopback", False))
        )
        host, resolved_http_port = validate_host_address(
            address if eff_port is None or ":" in str(address) else f"{address}:{eff_port}",
            default_port=default_port,
            allow_loopback=eff_loopback,
        )
        pin = f"{secrets.randbelow(10000):04d}"

        prev_conn = None
        prev_addr = None
        with self._lock:
            if self._active is not None:
                self._active["cancel"].set()
                prev_conn = self._active.get("conn")
                prev_addr = self._active["public"].get("address")
                self._active = None
            self._gen += 1
            my_gen = self._gen
            cancel_ev = threading.Event()
            pub = {
                "state": "pin",
                "pin": pin,
                "address": host,
                "port": resolved_http_port,
                "http_port": resolved_http_port,
                "setup_url": SUNSHINE_SETUP_URL,
                "host": None,
                "steam_app": None,
                "error": None,
                "reason": None,
            }
            entry = {
                "gen": my_gen,
                "cancel": cancel_ev,
                "conn": None,
                "public": pub,
            }
            self._active = entry

        if prev_conn is not None:
            self._close_conn_async(prev_conn)
        if prev_addr is not None:
            self.on_event({
                "event": "moonlight_pair",
                "state": "cancelled",
                "pin": None,
                "address": prev_addr,
                "host": None,
                "steam_app": None,
                "error": None,
                "reason": "replaced",
            })

        self.on_event({"event": "moonlight_pair", **pub})
        t = threading.Thread(
            target=self._run_pair,
            args=(entry, host, resolved_http_port, pin, name, timeout),
            daemon=True,
            name="moonlight-pair",
        )
        t.start()
        return {
            "pin": pin,
            "address": host,
            "port": resolved_http_port,
            "http_port": resolved_http_port,
            "setup_url": SUNSHINE_SETUP_URL,
        }

    def cancel(self):
        conn = None
        addr = None
        with self._lock:
            a = self._active
            if a is None:
                return {"ok": True, "cancelled": False}
            a["cancel"].set()
            conn = a.get("conn")
            addr = a["public"].get("address")
            self._active = None
        self._close_conn_async(conn)
        self.on_event({
            "event": "moonlight_pair",
            "state": "cancelled",
            "pin": None,
            "address": addr,
            "host": None,
            "steam_app": None,
            "error": None,
            "reason": "cancelled",
        })
        return {"ok": True, "cancelled": True}

    def _is_active(self, entry):
        with self._lock:
            return self._active is entry and not entry["cancel"].is_set()

    def _set_conn(self, entry, conn):
        with self._lock:
            if self._active is entry:
                entry["conn"] = conn

    def _run_pair(self, entry, address, http_port, pin, name, timeout):
        def on_step(step):
            if not self._is_active(entry):
                return
            with self._lock:
                if self._active is entry:
                    entry["public"]["state"] = step
            self.on_event({
                "event": "moonlight_pair",
                "state": step,
                "pin": pin,
                "address": address,
                "setup_url": SUNSHINE_SETUP_URL,
                "host": None,
                "steam_app": None,
                "error": None,
                "reason": None,
            })

        try:
            saved = self.client.pair_host(
                address,
                pin,
                http_port=http_port,
                name=name,
                timeout=timeout,
                cancel_event=entry["cancel"],
                on_step=on_step,
                active_conn_cb=lambda c: self._set_conn(entry, c),
            )
            if not self._is_active(entry):
                return
            steam_app = None
            try:
                apps = self.client.app_list(saved, force=True, timeout=5.0)
                steam_app = find_steam_app(apps)
            except MoonlightError:
                pass
            pub_host = self.store.public_host(saved, online=True, status="online", current_game=0)
            with self._lock:
                if self._active is not entry or entry["cancel"].is_set():
                    return
                self._active = None
            self.on_event({
                "event": "moonlight_pair",
                "state": "paired",
                "pin": None,
                "address": address,
                "setup_url": SUNSHINE_SETUP_URL,
                "host": pub_host,
                "steam_app": steam_app,
                "error": None,
                "reason": None,
            })
        except MoonlightError as e:
            with self._lock:
                if self._active is not entry:
                    return
                was_cancelled = entry["cancel"].is_set() or e.code == "cancelled"
                self._active = None
            if was_cancelled:
                self.on_event({
                    "event": "moonlight_pair",
                    "state": "cancelled",
                    "pin": None,
                    "address": address,
                    "host": None,
                    "steam_app": None,
                    "error": None,
                    "reason": "cancelled",
                })
            else:
                self.on_event({
                    "event": "moonlight_pair",
                    "state": "failed",
                    "pin": None,
                    "address": address,
                    "host": None,
                    "steam_app": None,
                    "error": e.detail,
                    "reason": e.code,
                })
        except Exception as e:  # noqa: BLE001
            with self._lock:
                if self._active is not entry:
                    return
                self._active = None
            self.on_event({
                "event": "moonlight_pair",
                "state": "failed",
                "pin": None,
                "address": address,
                "host": None,
                "steam_app": None,
                "error": redact(str(e)),
                "reason": "internal_error",
            })
