"""Silent per-console Ed25519 device identity for catalog anti-spam signing.

Uses pure Python standard library + the system `openssl` CLI (OpenSSL 3.x),
so consoles require zero third-party Python packages and zero user accounts.
"""

import base64
import hashlib
import os
import subprocess
import tempfile
import time


def _run_openssl(args, *, stdin_bytes=None):
    return subprocess.run(
        ["openssl", *args],
        input=stdin_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=10.0,
    )


def canonical_payload(method, path, timestamp, body_bytes):
    digest = hashlib.sha256(body_bytes or b"").hexdigest()
    return f"{method.upper()}\n{path}\n{int(timestamp)}\n{digest}".encode("utf-8")


def device_id_for_pubkey(pub_pem_bytes):
    return hashlib.sha256(pub_pem_bytes.strip()).hexdigest()[:32]


class DeviceKey:
    """Persistent Ed25519 keypair stored at `<state_dir>/device_key.pem`."""

    def __init__(self, state_dir):
        self.state_dir = os.path.abspath(state_dir)
        self.priv_path = os.path.join(self.state_dir, "device_key.pem")
        self.pub_path = os.path.join(self.state_dir, "device_pub.pem")
        self._pub_pem = None
        self._device_id = None
        self._ensure_keypair()

    def _ensure_keypair(self):
        os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
        if not (os.path.isfile(self.priv_path) and os.path.isfile(self.pub_path)):
            priv_tmp = self.priv_path + ".tmp"
            pub_tmp = self.pub_path + ".tmp"
            r1 = _run_openssl(["genpkey", "-algorithm", "ED25519", "-out", priv_tmp])
            if r1.returncode != 0:
                raise RuntimeError(f"openssl genpkey failed: {r1.stderr.decode('utf-8', 'replace')}")
            os.chmod(priv_tmp, 0o600)
            r2 = _run_openssl(["pkey", "-in", priv_tmp, "-pubout", "-out", pub_tmp])
            if r2.returncode != 0:
                try:
                    os.unlink(priv_tmp)
                except OSError:
                    pass
                raise RuntimeError(f"openssl pubout failed: {r2.stderr.decode('utf-8', 'replace')}")
            os.chmod(pub_tmp, 0o644)
            os.replace(priv_tmp, self.priv_path)
            os.replace(pub_tmp, self.pub_path)
        with open(self.pub_path, "rb") as f:
            self._pub_pem = f.read().strip() + b"\n"
        self._device_id = device_id_for_pubkey(self._pub_pem)

    @property
    def device_id(self):
        return self._device_id

    @property
    def public_key_pem(self):
        return self._pub_pem

    def sign_bytes(self, message_bytes):
        with tempfile.TemporaryDirectory(prefix="cmx-sign-") as d:
            msg_path = os.path.join(d, "msg")
            sig_path = os.path.join(d, "sig")
            with open(msg_path, "wb") as f:
                f.write(message_bytes)
            r = _run_openssl([
                "pkeyutl", "-sign", "-inkey", self.priv_path,
                "-rawin", "-in", msg_path, "-out", sig_path,
            ])
            if r.returncode != 0:
                raise RuntimeError(f"openssl sign failed: {r.stderr.decode('utf-8', 'replace')}")
            with open(sig_path, "rb") as f:
                return f.read()

    def sign_request(self, method, path, body_bytes=b"", timestamp=None):
        ts = int(time.time() if timestamp is None else timestamp)
        msg = canonical_payload(method, path, ts, body_bytes)
        sig = self.sign_bytes(msg)
        return {
            "X-Couchmix-Device-Id": self.device_id,
            "X-Couchmix-Device-Key": base64.b64encode(self.public_key_pem).decode("ascii"),
            "X-Couchmix-Timestamp": str(ts),
            "X-Couchmix-Signature": base64.b64encode(sig).decode("ascii"),
        }


def verify_request_headers(headers, method, path, body_bytes=b"", *, now=None, max_skew_s=300):
    """Verify Ed25519 request headers.

    Returns (ok: bool, device_id: str, pub_pem_str: str, error: str).
    """
    lower = {k.lower(): v for k, v in (headers.items() if hasattr(headers, "items") else headers)}
    dev_id = (lower.get("x-couchmix-device-id") or "").strip()
    key_b64 = (lower.get("x-couchmix-device-key") or "").strip()
    ts_raw = (lower.get("x-couchmix-timestamp") or "").strip()
    sig_b64 = (lower.get("x-couchmix-signature") or "").strip()
    if not (dev_id and key_b64 and ts_raw and sig_b64):
        return False, "", "", "missing_device_signature"

    try:
        ts = int(ts_raw)
    except ValueError:
        return False, "", "", "bad_timestamp"
    cur = time.time() if now is None else float(now)
    if abs(cur - ts) > max_skew_s:
        return False, "", "", "stale_timestamp"

    try:
        pub_pem = base64.b64decode(key_b64, validate=True)
        sig = base64.b64decode(sig_b64, validate=True)
    except Exception:  # noqa: BLE001
        return False, "", "", "bad_base64"

    if len(pub_pem) > 4096 or len(sig) != 64:
        return False, "", "", "bad_key_or_signature"
    if b"BEGIN PUBLIC KEY" not in pub_pem:
        return False, "", "", "bad_public_key"
    if device_id_for_pubkey(pub_pem) != dev_id:
        return False, "", "", "device_id_mismatch"

    msg = canonical_payload(method, path, ts, body_bytes)
    with tempfile.TemporaryDirectory(prefix="cmx-vfy-") as d:
        pub_path = os.path.join(d, "pub.pem")
        msg_path = os.path.join(d, "msg")
        sig_path = os.path.join(d, "sig")
        with open(pub_path, "wb") as f:
            f.write(pub_pem)
        with open(msg_path, "wb") as f:
            f.write(msg)
        with open(sig_path, "wb") as f:
            f.write(sig)
        r = _run_openssl([
            "pkeyutl", "-verify", "-pubin", "-inkey", pub_path,
            "-rawin", "-in", msg_path, "-sigfile", sig_path,
        ])
        if r.returncode != 0:
            return False, "", "", "invalid_signature"

    return True, dev_id, pub_pem.decode("ascii", errors="strict").strip() + "\n", ""
