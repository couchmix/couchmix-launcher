"""Prepared cards: what couchmix prepare-card writes on a flashed card's
boot partition, the cards this computer remembers until their console
pairs, and the pairing that proves a console holds one.

On the card (its boot folder, found by its couchmix-boot.txt, whose first
line is "couchmix-boot 1": a Pi 5 card's FAT boot partition, or a ROCK 5C
card's small FAT partition labelled COUCHMIX; every computer mounts both):

  couchmix-dev.pub     this computer's Couchmix key: at boot the console's
                       developer-mode helper adds it to authorized_keys.
  couchmix-dev.secret  64 lowercase hex digits, 32 random bytes. The helper
                       keeps them as the console's user and wipes the card's
                       copy; the console forgets them after a pairing, when
                       developer mode goes off, or after CARD_DAYS.
  couchmix-wifi.json   optional, {"ssid", "psk" (null for an open network),
                       "hidden"}: the console joins it at boot, then wipes it.
  couchmix-system-dev  optional and empty: system access (passwordless sudo)
                       for working on Couchmix itself.

This computer keeps each card it prepared (its id, secret, when, and the
partition's label) in CARDS, readable by this user only, until a console
proves it holds the secret, or for CARD_DAYS. The proof, on the console's
pairing port (system/couchmix_system/devmode.py has the other end), one
JSON object per line:

  1. C->S {"card": 1, "card_id": the first 16 hex digits of sha256(secret),
     "nonce": Nc (64 hex), "name": this computer's name}
  2. S->C {"ok": false, "error": "no_card"} when it hasn't that card, else
     {"ok": true, "id", "host_key", "user", "nonce": Ns, "mac":
     HMAC-SHA256(secret, "couchmix-card-v1\\n" Nc "\\n" Ns "\\n" id "\\n"
     host_key "\\n" user)}.
  3. C->S {"card_ack": HMAC-SHA256(secret, "couchmix-card-ack-v1\\n" Ns)}, sent
     only once the mac checks out; S->C {"ok": true}, and the console forgets
     the secret.

Only something that read the card can make the mac, and it covers this
computer's fresh nonce, so a reply can't be replayed or made up: the host
key it vouches for is pinned as a pair's is. The card's id is only a hash:
anything listening learns nothing it could pair with.
"""

from contextlib import contextmanager
import getpass
import glob
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sys
import time

from cli_common import Fail, clean_text, say, state_path, write_private

MARKER = "couchmix-boot.txt"
MARKER_LINE = b"couchmix-boot 1"
PUB, SECRET, WIFI, SYSTEM = "couchmix-dev.pub", "couchmix-dev.secret", "couchmix-wifi.json", "couchmix-system-dev"
CARDS = "cards.json"
CARD_DAYS = 30
CARD_S = CARD_DAYS * 86400
CARDS_MAX = 8  # cards remembered at once: the newest
LINE_MAX = 16384
HEX64 = re.compile(r"[0-9a-f]{64}")
ID_RE = re.compile(r"[0-9a-f]{12}")  # a console's id, as couchmix-dev's
USER_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
FAT = ("vfat", "msdos", "exfat", "fuseblk", "fat")
NOT_CARDS = ("/", "/boot", "/boot/efi", "/boot/firmware", "/boot/couchmix-card", "/efi")


# ─── The proof ────────────────────────────────────────────────────────────


def card_id(secret):
    return hashlib.sha256(secret).hexdigest()[:16]


def card_mac(secret, nc, ns, cid, host_key, user):
    msg = "\n".join(("couchmix-card-v1", nc, ns, cid, host_key, user)).encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def ack_mac(secret, ns):
    return hmac.new(secret, ("couchmix-card-ack-v1\n" + ns).encode("utf-8"), hashlib.sha256).hexdigest()


class CardMiss(Exception):
    """The console hasn't this card (or developer mode is off there)."""


class CardRefused(Fail):
    """The console answered the card with an error other than no_card."""

    def __init__(self, error, msg):
        super().__init__(msg)
        self.error = error


class CardForged(Fail):
    """Something answered for the card without its secret."""


def _send(s, msg):
    s.sendall((json.dumps(msg) + "\n").encode())


def _reply(f, where):
    try:
        line = f.readline(LINE_MAX + 1)
    except socket.timeout:
        raise Fail(f"{where} didn't answer in time") from None
    if not line:
        raise Fail(f"{where} closed the connection without a word")
    if len(line) > LINE_MAX:
        raise Fail(f"{where} sent too much")
    try:
        r = json.loads(line)
    except ValueError:
        raise Fail(f"{where} doesn't speak Couchmix pairing") from None
    if not isinstance(r, dict):
        raise Fail(f"{where} doesn't speak Couchmix pairing")
    return r


def exchange(addr, port, card, name, accept=lambda r: None, timeout=10.0):
    """The card's three messages with the console at addr: its reply 2
    (r), once its mac checks out and accept(r) hasn't raised, and whether
    it took the ack: {"id", "host_key", "user", "reply", "acked"}. Raises
    CardMiss (it hasn't the card), CardForged (the mac is wrong: nothing
    is acked), CardRefused, Fail or OSError."""
    secret = bytes.fromhex(card["secret"])
    nc = secrets.token_hex(32)
    where = f"{addr} port {port}"
    with socket.create_connection((addr, port), timeout=timeout) as s:
        f = s.makefile("rb")
        msg = {"card": 1, "card_id": card_id(secret), "nonce": nc}
        if name:
            msg["name"] = name
        _send(s, msg)
        r = _reply(f, where)
        if r.get("ok") is not True:
            err = r.get("error")
            if err in ("no_card", "not_on"):
                raise CardMiss(where)
            raise CardRefused(err, f"{where} said {clean_text(err, 40)!r} to the card")
        cid, ns, host_key, user, mac = (r.get(k) for k in ("id", "nonce", "host_key", "user", "mac"))
        if not (isinstance(cid, str) and ID_RE.fullmatch(cid) and isinstance(ns, str) and HEX64.fullmatch(ns)
                and isinstance(user, str) and USER_RE.fullmatch(user) and isinstance(mac, str)
                and isinstance(host_key, str) and host_key.isascii() and len(host_key) < 4096):
            raise Fail(f"{where} answered the card with something that isn't a card's answer")
        if not hmac.compare_digest(card_mac(secret, nc, ns, cid, host_key, user).encode("ascii"),
                                   mac.encode("utf-8", "surrogatepass")):
            raise CardForged(f"something at {addr} answered for your card without knowing its secret: "
                             "it isn't your console, so nothing was paired with it")
        accept(r)
        try:
            _send(s, {"card_ack": ack_mac(secret, ns)})
            acked = _reply(f, where).get("ok") is True
        except (Fail, OSError):
            acked = False
    return {"id": cid, "host_key": host_key, "user": user, "reply": r, "acked": acked}


# ─── What's remembered ────────────────────────────────────────────────────


def _load(name, key, kind):
    path = state_path(name)
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        return kind()
    except (OSError, ValueError):
        return kind()  # a damaged file only costs a card's pairing: the TV's code still works
    got = data.get(key) if isinstance(data, dict) else None
    return got if isinstance(got, kind) else kind()


def _valid(c, now):
    if not isinstance(c, dict):
        return False
    secret, cid, created, key = c.get("secret"), c.get("card_id"), c.get("created"), c.get("key")
    if not (isinstance(secret, str) and HEX64.fullmatch(secret) and isinstance(cid, str)
            and isinstance(created, (int, float)) and not isinstance(created, bool) and isinstance(key, str)):
        return False
    return cid == card_id(bytes.fromhex(secret)) and now - CARD_S < created <= now + 86400


@contextmanager
def _cards_lock():
    """Serialize read/modify/write across concurrent flash, prepare-card, and dev."""
    path = state_path("cards.lock")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield  # closing the fd releases either OS lock


def pending(now=None):
    if not os.path.exists(state_path(CARDS)):
        return []
    with _cards_lock():
        return _pending(now)


def _pending(now=None):
    """The cards prepared here that no console has proved it holds yet,
    newest first; any older than CARD_DAYS are forgotten."""
    now = time.time() if now is None else now
    raw = _load(CARDS, "cards", list)
    cards = sorted((c for c in raw if _valid(c, now)), key=lambda c: -c["created"])[:CARDS_MAX]
    if len(cards) != len(raw):
        _save(cards)
    return cards


def _save(cards):
    path = state_path(CARDS)
    if cards:
        write_private(path, json.dumps({"cards": cards}, indent=2) + "\n")
    else:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def remember(card):
    with _cards_lock():
        _save([card] + [c for c in _pending() if c["card_id"] != card["card_id"]])


def forget(cid):
    with _cards_lock():
        cards = _pending()
        kept = [c for c in cards if c["card_id"] != cid]
        if len(kept) != len(cards):
            _save(kept)


def mark_waited(cid):
    with _cards_lock():
        cards = _pending()
        for c in cards:
            if c["card_id"] == cid:
                c["waited"] = True
        _save(cards)


# ─── Finding the card ─────────────────────────────────────────────────────


def is_boot(path):
    """Whether path is a Couchmix boot folder: its couchmix-boot.txt's
    first line says so."""
    try:
        with open(os.path.join(path, MARKER), "rb") as f:
            head = f.read(256)
    except OSError:
        return False
    return head.split(b"\n", 1)[0].rstrip(b"\r") == MARKER_LINE


def _unescape(field):
    # /proc/mounts writes a space, tab, newline and backslash as octal.
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def mount_points(platform=None, proc_mounts="/proc/mounts", user=None):
    """Where a card's partitions may be mounted on this computer."""
    platform = platform or sys.platform
    if platform == "darwin":
        return sorted(glob.glob("/Volumes/*"))
    if platform == "win32":
        import ctypes
        from ctypes import wintypes
        import string
        k32 = ctypes.windll.kernel32
        k32.GetLogicalDrives.argtypes = []
        k32.GetLogicalDrives.restype = wintypes.DWORD
        k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
        k32.GetDriveTypeW.restype = wintypes.UINT
        mask = k32.GetLogicalDrives()
        sys_drive = (os.environ.get("SystemDrive") or "C:").rstrip("\\").upper()
        drives = []
        for i, d in enumerate(string.ascii_uppercase):
            if not (mask >> i & 1) or d in "AB" or f"{d}:" == sys_drive:
                continue
            root = f"{d}:\\"
            # Skip DRIVE_REMOTE (4) / CDROM (5): probing offline network drives stalls for tens of seconds.
            if k32.GetDriveTypeW(root) in (2, 3):  # DRIVE_REMOVABLE, DRIVE_FIXED
                drives.append(root)
        return drives
    try:
        user = user or getpass.getuser()
    except (KeyError, OSError):
        user = ""
    out = []
    for pattern in (f"/media/{glob.escape(user)}/*", f"/run/media/{glob.escape(user)}/*", "/media/*") if user \
            else ("/media/*",):
        out += sorted(glob.glob(pattern))
    try:
        with open(proc_mounts) as f:
            for line in f:
                p = line.split()
                if len(p) < 3:
                    continue
                where, kind = _unescape(p[1]), p[2]
                if kind in FAT or (kind in ("drvfs", "9p") and re.fullmatch(r"/mnt/[a-z]", where)):
                    if where not in NOT_CARDS and not where.startswith("/boot/"):
                        out.append(where)
    except OSError:
        pass
    return list(dict.fromkeys(out))


def find_boot(points=None):
    """The mounted cards' Couchmix boot folders."""
    seen, found = set(), []
    for p in mount_points() if points is None else points:
        if is_boot(p) and os.path.realpath(p) not in seen:
            seen.add(os.path.realpath(p))
            found.append(p)
    return found


def label(path):
    """What the partition is called: its folder's name, or a drive letter."""
    path = os.path.normpath(path)
    return os.path.basename(path) or os.path.splitdrive(path)[0] or path


# ─── Writing the card ─────────────────────────────────────────────────────


def wifi_entry(ssid, psk, hidden=False):
    """couchmix-wifi.json's object, or Fail: the console checks it as
    strictly."""
    try:
        size = len(ssid.encode("utf-8"))
    except UnicodeEncodeError:
        size = 0
    if not 1 <= size <= 32:
        raise Fail("a Wi-Fi network's name (SSID) is 1 to 32 bytes")
    if any(ord(c) < 0x20 or 0x7f <= ord(c) < 0xa0 for c in ssid):
        raise Fail("a Wi-Fi network's name (SSID) can't have control characters")
    if not psk:
        psk = None
    elif re.fullmatch(r"[0-9a-fA-F]{64}", psk):
        psk = psk.lower()
    elif not (8 <= len(psk) <= 63 and all(" " <= c <= "~" for c in psk)):
        raise Fail("a Wi-Fi password is 8 to 63 printable ASCII characters, or 64 hex digits")
    return {"ssid": ssid, "psk": psk, "hidden": bool(hidden)}


def write_file(directory, name, data):
    """data as directory/name, on the card for good: written beside it,
    flushed to the card, then put in its place."""
    path = os.path.join(directory, name)
    tmp = path + ".tmp"
    try:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise Fail(f"can't write {path}: {e.strerror or e}") from None


def sync_dir(directory):
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def card_secret(directory):
    """The secret already on the card (from an earlier prepare-card), if any."""
    try:
        with open(os.path.join(directory, SECRET), "rb") as f:
            text = f.read(256).decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return bytes.fromhex(text) if HEX64.fullmatch(text) else None


@contextmanager
def provision(label_name, key_line, key_path, wifi=None, system=False, now=None):
    """Remember a new pairing before exposing its files and roll it back on failure."""
    secret = secrets.token_bytes(32)
    entry = {"card_id": card_id(secret), "secret": secret.hex(), "created": int(time.time() if now is None else now),
             "label": clean_text(label_name, 64), "key": key_path}
    files = {PUB: (key_line.strip() + "\n").encode("ascii")}
    if wifi is not None:
        files[WIFI] = (json.dumps(wifi) + "\n").encode("ascii")
    if system:
        files[SYSTEM] = b""
    files[SECRET] = (secret.hex() + "\n").encode("ascii")
    remember(entry)
    try:
        yield entry, files
    except BaseException:
        forget(entry["card_id"])
        raise


def write_card(directory, key_line, key_path, wifi=None, system=False, now=None):
    """Keep the old pairing usable until its replacement reaches the card."""
    old = card_secret(directory)
    with provision(label(directory), key_line, key_path, wifi, system, now) as (entry, files):
        for name, data in files.items():
            write_file(directory, name, data)
        sync_dir(directory)
    if old and card_id(old) != entry["card_id"]:
        forget(card_id(old))
    return entry


# ─── couchmix prepare-card ────────────────────────────────────────────────


def choose_boot(arg, command):
    if arg:
        if not os.path.isdir(arg):
            raise Fail(f"{arg} isn't a folder: give the card's boot partition, as this computer mounted it")
        return arg, is_boot(arg)
    found = find_boot()
    if not found:
        raise Fail("No Couchmix boot partition is mounted on this computer. Flash a Couchmix image to the card "
                   "(with Raspberry Pi Imager, balenaEtcher or dd), take it out and put it back in so its boot "
                   f"partition shows up, then run {command} prepare-card again (or give its folder: "
                   f"{command} prepare-card BOOT_DIR). A ROCK 5C card's is the small partition labelled "
                   "COUCHMIX.")
    if len(found) > 1:
        raise Fail("More than one Couchmix boot partition is mounted: say which, "
                   f"{command} prepare-card BOOT_DIR\n" + "\n".join(f"  {p}" for p in found))
    return found[0], True


def ask_wifi_psk(args):
    if args.wifi_psk_stdin:
        line = sys.stdin.readline()
        if not line:
            raise Fail("no Wi-Fi password given")
        return line.rstrip("\r\n")
    if not sys.stdin.isatty():
        raise Fail("give the Wi-Fi password on standard input with --wifi-psk-stdin (it never goes on the "
                   "command line)")
    try:
        return getpass.getpass(f"Password for {clean_text(args.wifi)} (empty for an open network): ")
    except EOFError:
        raise Fail("no Wi-Fi password given") from None


def requested_wifi(args):
    wifi = None
    if args.wifi is not None:
        wifi_entry(args.wifi, None, args.wifi_hidden)  # the name, before asking for its password
        wifi = wifi_entry(args.wifi, ask_wifi_psk(args), args.wifi_hidden)
    elif args.wifi_psk_stdin or args.wifi_hidden:
        raise Fail("--wifi-psk-stdin and --wifi-hidden go with --wifi SSID")
    return wifi


def prepare_card(args, command, pair_key):
    """couchmix prepare-card: pair_key() is this computer's dedicated key,
    (public key line, private key path), made if it isn't there yet."""
    boot, marked = choose_boot(args.boot_dir, command)
    if not args.yes and not sys.stdin.isatty():
        raise Fail(f"pass --yes to write {boot} without being asked")
    if not marked and args.yes:
        raise Fail(f"{boot} has no {MARKER}, so it may not be a Couchmix boot partition: nothing written. Give the "
                   f"card's boot partition, or leave out --yes to be asked")
    wifi = requested_wifi(args)
    key_line, key_path = pair_key()
    if not args.yes:
        lines = [f"{boot} ({label(boot)}) gets:",
                 f"  {PUB:20} this computer's Couchmix key, for SSH in developer mode",
                 f"  {SECRET:20} a one-time secret: {command} dev pairs with the console by it"]
        if wifi:
            lines.append(f"  {WIFI:20} joins the Wi-Fi network {clean_text(wifi['ssid'])!r}"
                         + (" (open)" if wifi["psk"] is None else ""))
        if args.system:
            lines.append(f"  {SYSTEM:20} system access: passwordless sudo, for working on Couchmix itself")
        if not marked:
            lines.append(f"It has no {MARKER}: it may not be a Couchmix boot partition.")
        say("\n".join(lines))
        try:
            answer = input("Write them? [Y/n] ")
        except EOFError:
            answer = "n"
        if answer.strip().lower() not in ("", "y", "yes"):
            say("Nothing written.")
            return 0
    write_card(boot, key_line, key_path, wifi, args.system)
    if not args.system and os.path.exists(os.path.join(boot, SYSTEM)):
        say(f"(The card already has {SYSTEM}: the console turns on system access too. Delete it if that "
            "isn't wanted.)")
    joins = f", joins {clean_text(wifi['ssid'])!r}" if wifi else ""
    say(f"The card is ready. Next:\n"
        f"  1. Eject it, and put it in the console.\n"
        f"  2. Turn the console on (it pairs with this computer by itself{joins}).\n"
        f"  3. In your game's folder, run:\n\n"
        f"     {command} dev\n")
    if not wifi:
        say("The console needs a network: plug in Ethernet, or choose Wi-Fi in its first-time setup.")
    return 0
