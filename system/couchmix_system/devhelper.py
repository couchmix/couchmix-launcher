#!/usr/bin/python3 -I
"""couchmix-devmode: developer mode's root helper.

Every console runs the same image, which ships with no SSH and a console
user who can't sudo. Developer mode turns one into a dev console and back,
and it's on by default: a console turns it on at its first boot (boot,
below), and stays as its user leaves it after that. This is the
part of it that needs root, and nothing else does: couchmix-system (the
console's user) starts it through polkit, whose rule (devmode/install.sh
writes it) lets that user start couchmix-devmode@on.service and
couchmix-devmode@off.service and no other unit. It takes no input from the
user: the verb is in the unit's name, the user's name in a root-owned file.

  on      sshd for keys only and the console's user only (a drop-in
          checked with sshd -t), enabled and started; passwordless sudo
          for that user (/etc/sudoers.d/couchmix-dev, checked with visudo
          -cf before it's put in place); then the bench's extras, in the
          background (couchmix-devmode@extras.service), unless it's the
          default's (boot).
  extras  what the bench needs: the reboot fallback in dry run, as on the
          dev Pi (~/.config/couchmix/reboot-dry-run: the bench's checks
          kill services until it fires), the user in systemd-journal (the
          bench reads the journal, and the image's user isn't in adm),
          iperf3, evtest and python3-venv from apt (and what apt brings
          with them, no more), the uhid rule, and hid-tools in
          ~/couchmix/venv (made as the user). Only what wasn't there
          already, and each is written down before it's made, so off takes
          away what this put there, and only that, even when it was stopped
          part way.
  off     the user's authorized_keys (and authorized_keys2), the sudo
          rule, SSH (stopped, disabled, its sessions ended) and the extras,
          all gone; /dev/uhid root's alone again. (/dev/uinput is the
          input group's on every console: couchmix-input
          clones a game's pads with it.)
  boot    at boot, from couchmix-devmode-boot.service. When the card's
          boot partition has couchmix-dev.pub: its first public key goes
          into the user's authorized_keys, developer mode goes on, and the
          file is renamed couchmix-dev.pub.used (.bad when it had no key).
          For a console that can't reach its screen. Without one, on a
          console that has no state yet (developer mode never turned on or
          off: the image's first boot), developer mode goes on by default:
          SSH and sudo as for on, but not the extras, which are for working
          on Couchmix itself and want a network the first boot doesn't have
          (off and on again from the TV brings them). Off writes the state,
          so after it boot never turns developer mode on by itself again;
          an on that failed wrote none, and is tried again next boot.
  status  the state, as JSON.

A console set up from a computer by console/pi/setup.sh (the dev Pi) is
marked (/etc/couchmix/devmode-setup-sh), and so is one whose user is in
the sudo group (Raspberry Pi Imager's first user is): developer mode is on
there for good. on and boot change nothing on it but a key (no default,
no state), and off refuses. Nothing here may cost the dev Pi its SSH or
its sudo.

The state is /var/lib/couchmix-devmode/state.json, readable by everyone:
couchmix-system shows it. on, off and boot hold a lock while they work;
extras only while it writes the state, and off stops it first.

couchmix-system imports this file for the key checks (parse_key, add_key),
so it uses the standard library only. Installed as root's own copy
(/usr/local/libexec/couchmix-devmode), it imports nothing from the user's
directories (python3 -I).
"""

import base64
import contextlib
import grp
import hashlib
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import time

# Public keys: what sshd takes for a key line, less the hardware-backed and
# certificate kinds. RSA under 2048 bits is refused, as OpenSSH does.
KEY_TYPES = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa")
ECDSA_POINT = {"nistp256": 65, "nistp384": 97, "nistp521": 133}
RSA_BITS = (2048, 16384)
KEY_LINE_MAX = 16384
COMMENT_MAX = 100
BOOT_KEY_MAX = 65536  # the boot partition's key file, read at most this much
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

# What the bench needs (console/bench, console/tests), as console/pi/setup.sh
# installs it. The packages too: apt lists may be gone on an image.
EXTRA_PACKAGES = ("iperf3", "evtest", "python3-venv")
VENV_PACKAGES = ("hid-tools==0.12", "pyudev")
RULES = {
    "uhid": 'KERNEL=="uhid", GROUP="input", MODE="0660"\n',
}
# Developer tools read the journal. Raspberry Pi OS
# keeps it in memory, one file for everyone, which root, adm and this group
# may read; the image's user is in neither.
EXTRA_GROUPS = ("systemd-journal",)
MADE = "# Made by couchmix-devmode (developer mode)."

SSH_UNIT = "ssh.service"
EXTRAS_UNIT = "couchmix-devmode@extras.service"
APT_ENV = {"DEBIAN_FRONTEND": "noninteractive", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
APT_RETRY_S = (10, 20, 30)  # apt-get update tried again after these, for a network still coming up
# Waits for apt and dpkg's locks rather than failing at once: setup.sh may
# be installing too (console/pi/steps/packages.sh waits for the extras, and
# this for it).
APT_LOCK = ("-o", "DPkg::Lock::Timeout=600")


class Refused(Exception):
    """Something this won't do, said as it is (exit 3)."""


class Failed(Exception):
    """Something that didn't work (exit 1)."""


# ── public keys ──

class Key:
    def __init__(self, kind, blob, comment=""):
        self.kind, self.blob, self.comment = kind, blob, comment

    def line(self):
        """The line written: made from what was parsed, never the input."""
        b64 = base64.b64encode(self.blob).decode()
        return f"{self.kind} {b64}" + (f" {self.comment}" if self.comment else "")

    def fingerprint(self):
        return fingerprint(self.blob)


def fingerprint(blob):
    """As ssh-keygen -l says it: SHA256:<base64 of the blob's SHA-256>."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def _strings(blob):
    """The SSH wire format's length-prefixed strings in blob, or ValueError."""
    out, i = [], 0
    while i < len(blob):
        if i + 4 > len(blob):
            raise ValueError("the key is cut short")
        n = int.from_bytes(blob[i:i + 4], "big")
        if n > len(blob) - i - 4:
            raise ValueError("the key is cut short")
        out.append(blob[i + 4:i + 4 + n])
        i += 4 + n
    return out


def parse_key(line):
    """A public key line ("ssh-ed25519 AAAA... comment", as in a .pub file)
    as a Key, or ValueError saying why not. Only a key: no options before
    it, no certificates, no hardware keys, nothing after its comment."""
    if not isinstance(line, str):
        raise ValueError("not a key")
    line = line.strip()
    if not line:
        raise ValueError("no key")
    if len(line) > KEY_LINE_MAX:
        raise ValueError("too long for a key")
    if any(ord(ch) < 0x20 and ch != "\t" or ord(ch) == 0x7f for ch in line):
        raise ValueError("control characters")
    parts = line.split(None, 2)
    kind = parts[0]
    if kind not in KEY_TYPES:
        raise ValueError(f"not an ed25519, ECDSA or RSA public key ({kind[:40]!r})")
    if len(parts) < 2:
        raise ValueError("no key after its type")
    b64 = parts[1]
    if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", b64) or len(b64) % 4:
        raise ValueError("the key isn't base64")
    blob = base64.b64decode(b64, validate=True)
    fields = _strings(blob)
    if not fields or fields[0] != kind.encode():
        raise ValueError("the key's type doesn't match its line")
    if kind == "ssh-ed25519":
        if len(fields) != 2 or len(fields[1]) != 32:
            raise ValueError("not an ed25519 key")
    elif kind.startswith("ecdsa-sha2-"):
        curve = kind[len("ecdsa-sha2-"):]
        if len(fields) != 3 or fields[1] != curve.encode() or len(fields[2]) != ECDSA_POINT[curve] \
                or fields[2][:1] != b"\x04":
            raise ValueError("not an ECDSA key")
    else:
        if len(fields) != 3:
            raise ValueError("not an RSA key")
        e, n = int.from_bytes(fields[1], "big"), int.from_bytes(fields[2], "big")
        if e < 3 or e % 2 == 0 or fields[1][:1] >= b"\x80" or fields[2][:1] >= b"\x80":
            raise ValueError("not an RSA key")
        if not RSA_BITS[0] <= n.bit_length() <= RSA_BITS[1]:
            raise ValueError(f"an RSA key of {n.bit_length()} bits: 2048 at least")
    comment = parts[2] if len(parts) > 2 else ""
    comment = "".join(ch for ch in comment if 0x20 <= ord(ch) < 0x7f).strip()[:COMMENT_MAX].strip()
    return Key(kind, blob, comment)


def key_lines(text):
    """The lines of an authorized_keys file that are keys sshd would read,
    as Keys; lines with options and anything else are skipped."""
    out = []
    for raw in text.splitlines():
        if raw.strip() and not raw.lstrip().startswith("#"):
            try:
                out.append(parse_key(raw))
            except ValueError:
                pass
    return out


def count_keys(path):
    """How many lines in an authorized_keys file could be keys (any line
    that isn't blank or a comment, options and all), or 0."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return sum(1 for ln in f if ln.strip() and not ln.lstrip().startswith("#"))
    except OSError:
        return 0


def add_key(path, key):
    """key appended to the authorized_keys file at path, unless it's there
    already: True if it was added. Run as the file's owner. The file is
    written again beside it and renamed over it, what was in it kept byte
    for byte, so it's never seen half written; ~/.ssh is made 0700 if it
    isn't there, the file is 0600."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    try:
        with open(path, "rb") as f:
            old = f.read()
    except FileNotFoundError:
        old = b""
    for have in key_lines(old.decode("utf-8", "replace")):
        if have.blob == key.blob:
            return False
    sep = b"\n" if old and not old.endswith(b"\n") else b""
    data = old + sep + key.line().encode() + b"\n"
    tmp = os.path.join(d, f".authorized_keys.couchmix-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    return True


# ── the files it writes ──

def sudoers_text(user):
    return (f"{MADE}\n# The console's user may run anything as root, without a password, while\n"
            f"# developer mode is on. Turning it off takes this file away.\n"
            f"{user} ALL=(ALL:ALL) NOPASSWD: ALL\n")


def sshd_text(user):
    # Debian's sshd_config includes sshd_config.d/*.conf before its own
    # lines, and sshd takes a setting's first value: the name sorts first,
    # so nothing else (an Imager or cloud-init drop-in) turns passwords on.
    # One key file, the one enrolling writes, off removes and the TV counts:
    # OpenSSH's default also reads authorized_keys2.
    return (f"{MADE}\n# Keys only, and only the console's user. Turning developer mode off takes\n"
            f"# this file away and stops SSH.\n"
            "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\n"
            f"PubkeyAuthentication yes\nAuthenticationMethods publickey\nAllowUsers {user}\n"
            "AuthorizedKeysFile .ssh/authorized_keys\n")


class Paths:
    """Where everything is, under root (a test's temporary directory)."""

    def __init__(self, root="/"):
        j = lambda *p: os.path.join(root, *p)  # noqa: E731
        self.root = root
        self.conf = j("etc", "couchmix", "devmode.conf")
        self.marker = j("etc", "couchmix", "devmode-setup-sh")
        self.state = j("var", "lib", "couchmix-devmode", "state.json")
        self.lock = j("run", "couchmix-devmode.lock")
        self.sudoers = j("etc", "sudoers.d", "couchmix-dev")
        self.sshd_conf = j("etc", "ssh", "sshd_config.d", "00-couchmix-dev.conf")
        self.rules = {name: j("etc", "udev", "rules.d", f"60-couchmix-{name}.rules") for name in RULES}
        self.boot_key = j("boot", "firmware", "couchmix-dev.pub")
        self.boot_keys = (self.boot_key, j("boot", "couchmix-dev.pub"))
        self.dev = j("dev")  # /dev/uhid, which the rule gave the input group
        # sshd -t wants its privilege separation directory, which ssh.service
        # makes only as it starts: on a console where SSH never ran, it's not there.
        self.privsep = j("run", "sshd")


def write_root_file(path, text, mode):
    """Written beside path as a dot file (sudo leaves those in sudoers.d
    alone) and renamed over it."""
    d, name = os.path.split(path)
    os.makedirs(d, mode=0o755, exist_ok=True)
    tmp = os.path.join(d, f".{name}.tmp")
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    return tmp


def read_json(path):
    try:
        with open(path) as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def console_user(paths):
    """The console's user, from the root-owned devmode.conf (user=NAME)."""
    try:
        with open(paths.conf) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k.strip() == "user" and USER_RE.match(v.strip()):
                    return v.strip()
    except OSError:
        pass
    return None


def locked_why(user, paths, groups=None):
    """Why developer mode stays on here, or None: setup.sh marked the
    console, or its user can sudo anyway (in the sudo group)."""
    if os.path.lexists(paths.marker):
        return "setup.sh"
    try:
        members = groups if groups is not None else grp.getgrnam("sudo").gr_mem
    except KeyError:
        members = []
    if user and user in members:
        return "sudo group"
    return None


class Helper:
    """The verbs. run is subprocess.run's stand-in, as_user(fn) runs fn as
    the console's user (a forked child that has dropped root), and
    groups the sudo group's members (None: the system's): all three for
    tests."""

    def __init__(self, paths=None, run=subprocess.run, user=None, as_user=None, groups=None, out=print,
                 clock=time.time, sleep=time.sleep):
        self.paths = paths or Paths()
        self.run = run
        self.user = user or console_user(self.paths)
        self.as_user = as_user or self.drop_to_user
        self.groups = groups
        self.out = out
        self.clock = clock
        self.sleep = sleep

    # ── small things ──
    def say(self, msg):
        self.out(f"couchmix-devmode: {msg}")

    def sh(self, *args, check=True, timeout=120, env=None):
        r = self.run(list(args), capture_output=True, text=True, timeout=timeout,
                     env={**APT_ENV, **(env or {})} if env is not None else None)
        if check and r.returncode != 0:
            err = (r.stderr or r.stdout or "").strip().splitlines()
            raise Failed(f"{' '.join(args[:3])} failed: {err[-1] if err else r.returncode}")
        return r

    def home(self):
        return pwd.getpwnam(self.user).pw_dir

    def keys_path(self):
        return os.path.join(self.home(), ".ssh", "authorized_keys")

    def group_members(self, name):
        """A group's members, or None if there's no such group."""
        try:
            return list(grp.getgrnam(name).gr_mem)
        except KeyError:
            return None

    def drop_to_user(self, fn):
        """fn() in a child that is the console's user, never root: what's
        in the user's home is the user's to point anywhere, so it's
        written as them. Its exception comes back as Failed."""
        pw = pwd.getpwnam(self.user)
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:  # pragma: no cover (the child)
            os.close(r)
            code, msg = 0, b""
            try:
                os.initgroups(pw.pw_name, pw.pw_gid)
                os.setgid(pw.pw_gid)
                os.setuid(pw.pw_uid)
                os.environ.update(HOME=pw.pw_dir, USER=pw.pw_name, LOGNAME=pw.pw_name)
                os.chdir(pw.pw_dir)
                res = fn()
                msg = json.dumps({"ok": True, "result": res}).encode()
            except BaseException as e:  # noqa: BLE001
                code, msg = 1, json.dumps({"ok": False, "error": str(e)[:300]}).encode()
            os.write(w, msg)
            os._exit(code)
        os.close(w)
        with os.fdopen(r, "rb") as f:
            got = f.read()
        os.waitpid(pid, 0)
        try:
            res = json.loads(got)
        except ValueError:
            raise Failed("the step run as the console's user ended without a word")
        if not res.get("ok"):
            raise Failed(res.get("error") or "the step run as the console's user failed")
        return res.get("result")

    def state(self):
        s = read_json(self.paths.state)
        s.setdefault("on", False)
        s.setdefault("extras", {"state": "none"})
        return s

    def save(self, s):
        os.makedirs(os.path.dirname(self.paths.state), mode=0o755, exist_ok=True)
        tmp = write_root_file(self.paths.state, json.dumps(s, indent=1, sort_keys=True) + "\n", 0o644)
        os.replace(tmp, self.paths.state)

    @contextlib.contextmanager
    def locked(self):
        import fcntl
        os.makedirs(os.path.dirname(self.paths.lock), exist_ok=True)
        fd = os.open(self.paths.lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def check_user(self):
        if not self.user:
            raise Failed(f"no console user in {self.paths.conf}")
        try:
            pwd.getpwnam(self.user)
        except KeyError:
            raise Failed(f"no user {self.user!r}")

    def why_locked(self):
        return locked_why(self.user, self.paths, self.groups)

    # ── the verbs ──
    def status(self):
        s = self.state()
        why = self.why_locked()
        return {**s, "on": bool(s.get("on")) or bool(why), "locked": why, "user": self.user,
                "sudoers": os.path.exists(self.paths.sudoers), "sshd_conf": os.path.exists(self.paths.sshd_conf)}

    def on(self, how="ui", block=True):
        """how: "ui" (the TV), "boot" (the boot partition's key) or
        "default" (boot, on a console that has never had it on or off).
        The default goes on only while there's still no state, looked at
        under the lock (an off from the TV meanwhile wins), and without
        the extras."""
        self.check_user()
        with self.locked():
            why = self.why_locked()
            if why:
                # The dev Pi: SSH and sudo are setup.sh's, and stay as they are.
                self.say(f"developer mode is on here already ({why}): nothing to change")
                return "locked"
            if how == "default" and os.path.lexists(self.paths.state):
                return "set already"
            s = self.state()
            try:
                self.ssh_on(block)
                self.sudo_on()
            except BaseException:
                if not s.get("on"):
                    # Half on is worse than off: nothing shows it, and
                    # nothing would turn it off.
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(self.paths.sudoers)
                    self.ssh_off()
                raise
            if not s.get("on"):
                s.update(on=True, how=how, since=int(self.clock()))
            s["error"] = None
            s["extras"] = s.get("extras") or {"state": "none"}
            if how != "default" and s["extras"].get("state") not in ("installed", "installing"):
                s["extras"] = {**s["extras"], "state": "installing", "error": None}
            self.save(s)
        self.say(f"on ({how}): SSH for {self.user}'s keys, sudo without a password")
        if s["extras"]["state"] == "installing":
            self.sh("systemctl", "start", "--no-block", EXTRAS_UNIT, check=False)
        return "on"

    def sudo_on(self):
        """The rule, checked by visudo before it takes the place of anything."""
        tmp = write_root_file(self.paths.sudoers, sudoers_text(self.user), 0o440)
        try:
            self.sh("visudo", "-cf", tmp)
            os.replace(tmp, self.paths.sudoers)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(tmp)

    def ssh_on(self, block=True):
        """block=False at boot: a start waited for from a unit in the boot
        transaction could wait on the boot itself."""
        self.sh("ssh-keygen", "-A")  # host keys, if the image's first boot made none
        had = None
        with contextlib.suppress(OSError):
            with open(self.paths.sshd_conf) as f:
                had = f.read()
        tmp = write_root_file(self.paths.sshd_conf, sshd_text(self.user), 0o644)
        os.replace(tmp, self.paths.sshd_conf)
        os.makedirs(self.paths.privsep, mode=0o755, exist_ok=True)
        r = self.sh("sshd", "-t", check=False)
        if r.returncode != 0:
            # Back as it was: a config sshd won't take would stop SSH.
            if had is None:
                os.remove(self.paths.sshd_conf)
            else:
                os.replace(write_root_file(self.paths.sshd_conf, had, 0o644), self.paths.sshd_conf)
            err = (r.stderr or "").strip().splitlines()
            raise Failed(f"sshd won't take its configuration: {err[-1] if err else r.returncode}")
        self.sh("systemctl", "enable", SSH_UNIT)
        self.sh("systemctl", "reload-or-restart", *([] if block else ["--no-block"]), SSH_UNIT)

    def off(self):
        self.check_user()
        why = self.why_locked()
        if why:
            raise Refused(f"developer mode stays on here ({why}): this console is for development. "
                          f"Take {self.paths.marker} away by hand first to turn it off.")
        # The extras' install, if it's still going: stopped before anything.
        self.sh("systemctl", "stop", EXTRAS_UNIT, check=False)
        key_err = None
        with self.locked():
            if self.why_locked():  # marked meanwhile
                raise Refused("developer mode stays on here")
            s = self.state()
            s["turning_off"] = True
            self.save(s)
            with contextlib.suppress(FileNotFoundError):
                os.remove(self.paths.sudoers)
            self.ssh_off()
            try:
                self.as_user(self.remove_keys_fn())
            except (Failed, OSError) as e:
                key_err = self.remove_keys_fallback(e)
            self.extras_off(s)
            s.update(on=False, how=None, since=None, error=key_err, turning_off=False)
            self.save(s)
        self.say("off: no SSH, no keys, no sudo, no extras")
        return "off"

    def remove_keys_fn(self):
        path = self.keys_path()

        def remove():
            for p in (path, path + "2"):  # authorized_keys2 too, which sshd reads unless told not to
                with contextlib.suppress(FileNotFoundError):
                    os.remove(p)
        return remove

    def remove_keys_fallback(self, orig_err):
        """Root fallback when unprivileged key removal fails (e.g. broken ~/.ssh
        permissions): unlink via O_NOFOLLOW directory fds without following
        symlinks, returning None on success or a recorded error string."""
        home_fd = ssh_fd = None
        try:
            home_fd = os.open(self.home(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                ssh_fd = os.open(".ssh", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=home_fd)
            except FileNotFoundError:
                return None
            st = os.fstat(ssh_fd)
            if (st.st_mode & 0o700) != 0o700:
                with contextlib.suppress(OSError):
                    os.fchmod(ssh_fd, 0o700)
            for name in ("authorized_keys", "authorized_keys2"):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=ssh_fd)
            return None
        except OSError as e:
            return f"couldn't remove authorized_keys ({orig_err}; {e})"[:300]
        finally:
            for fd in (ssh_fd, home_fd):
                if fd is not None:
                    with contextlib.suppress(OSError):
                        os.close(fd)

    def ssh_off(self):
        self.sh("systemctl", "disable", "--now", SSH_UNIT, check=False)
        self.sh("systemctl", "disable", "--now", "ssh.socket", check=False)
        # Sessions that were open: the listener's gone, these go too.
        self.sh("pkill", "-x", "sshd-session", check=False)
        self.sh("pkill", "-x", "sshd", check=False)
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.paths.sshd_conf)

    def installed(self):
        """Every package dpkg has installed."""
        r = self.sh("dpkg-query", "-W", "-f", "${Package} ${db:Status-Abbrev}\n", check=False)
        return {ln.split()[0] for ln in (r.stdout or "").splitlines() if len(ln.split()) > 1
                and ln.split()[1].startswith("ii")}

    def note(self, **kw):
        """Written down in the extras' state before it's made: lists are
        added to (rules, groups), anything else is set. off takes away what
        it says, so an extras run stopped part way leaves nothing behind."""
        with self.locked():
            s = self.state()
            x = s["extras"]
            for k, v in kw.items():
                if isinstance(v, list) and k != "pending":
                    x[k] = sorted(set(x.get(k) or []) | set(v))
                else:
                    x[k] = v
            self.save(s)

    def extras(self):
        """Run by couchmix-devmode@extras.service. Each part on its own: a
        failure is written down and the rest still goes."""
        self.check_user()
        with self.locked():
            s = self.state()
            if not s.get("on") or self.why_locked():
                return "not on"
            x = s["extras"]
            x.update(state="installing", error=None)
            x.setdefault("packages", [])
            x.setdefault("rules", [])
            self.save(s)
        errors = []
        # The reboot fallback's dry run first: it's what lets the bench kill
        # services, and it takes no time.
        dry = self.dry_run_path()
        try:
            if not self.as_user(lambda: os.path.lexists(dry)):
                self.note(dry_run=True)
                self.as_user(self.dry_run_fn())
        except Failed as e:
            errors.append(f"reboot dry run: {e}")
        for g in EXTRA_GROUPS:
            members = self.group_members(g)
            if members is not None and self.user not in members:
                self.note(groups=[g])
                r = self.sh("gpasswd", "-a", self.user, g, check=False)
                if r.returncode:
                    errors.append(f"group {g}: {(r.stderr or '').strip()[-200:]}")
        before = self.installed()
        want = [p for p in EXTRA_PACKAGES if p not in before]
        if want:
            # What off takes away if this is stopped part way: the packages
            # asked for, until apt says what it would bring with them.
            self.note(pending=sorted(want))
            try:
                # At boot (the boot partition's key) the network may not be up
                # yet: asked again a few times before it counts as failed.
                for wait in APT_RETRY_S + (None,):
                    try:
                        self.sh("apt-get", "update", "-qq", *APT_LOCK, timeout=900, env={})
                        break
                    except Failed:
                        if wait is None:
                            raise
                        self.sleep(wait)
                # Only these and what they bring: not whatever else is
                # installed meanwhile (the console's user has sudo already).
                plan = self.sh("apt-get", "install", "-s", "--no-install-recommends", *want, check=False,
                               timeout=300, env={})
                planned = sorted({ln.split()[1] for ln in (plan.stdout or "").splitlines()
                                  if ln.startswith("Inst ") and len(ln.split()) > 1}) if plan.returncode == 0 else []
                self.note(pending=sorted(set(want) | set(planned)))
                self.sh("apt-get", "install", *APT_LOCK, "-y", "-qq", "--no-install-recommends", *want,
                        timeout=900, env={})
            except (Failed, subprocess.TimeoutExpired) as e:
                errors.append(f"packages: {e}")
        with self.locked():
            ours = set(self.state()["extras"].get("pending") or [])
        new = sorted((self.installed() - before) & ours)
        made_rules = []
        for name, text in RULES.items():
            path = self.paths.rules[name]
            if not os.path.exists(path):
                self.note(rules=[name])
                os.replace(write_root_file(path, f"{MADE}\n{text}", 0o644), path)
                made_rules.append(name)
        if made_rules:
            self.sh("udevadm", "control", "--reload", check=False)
            for name in made_rules:
                self.sh("udevadm", "trigger", os.path.join(self.paths.dev, name), check=False)
        venv = self.venv_path()
        try:
            if not self.as_user(lambda: os.path.exists(os.path.join(venv, "bin", "python"))):
                self.note(venv=True)
            self.as_user(self.venv_fn())
        except Failed as e:
            errors.append(f"hid-tools: {e}")
        with self.locked():
            s = self.state()
            x = s["extras"]
            x["packages"] = sorted(set(x.get("packages") or []) | set(new))
            x.setdefault("venv", False)
            x.setdefault("dry_run", False)
            x.pop("pending", None)
            x.update(state="failed" if errors else "installed", error="; ".join(errors)[:500] or None)
            self.save(s)
        self.say(f"extras {x['state']}: packages {x['packages']}, rules {x['rules']}, venv {bool(x.get('venv'))}, "
                 f"dry run {bool(x.get('dry_run'))}, groups {x.get('groups') or []}"
                 + (f" ({x['error']})" if x["error"] else ""))
        return x["state"]

    def venv_path(self):
        """~/couchmix/venv, where the bench looks for hid-tools."""
        return os.path.join(self.home(), "couchmix", "venv")

    def venv_fn(self):
        run, v = self.run, self.venv_path()

        def venv():
            made = not os.path.exists(os.path.join(v, "bin", "python"))
            if made:
                os.makedirs(os.path.dirname(v), exist_ok=True)
                r = run(["python3", "-m", "venv", "--system-site-packages", v], capture_output=True, text=True,
                        timeout=300)
                if r.returncode:
                    raise RuntimeError(f"venv: {(r.stderr or '').strip()[-200:]}")
            r = run([os.path.join(v, "bin", "pip"), "install", "-q", *VENV_PACKAGES], capture_output=True, text=True,
                    timeout=600)
            if r.returncode:
                raise RuntimeError(f"pip: {(r.stderr or '').strip()[-200:]}")
            return made
        return venv

    def dry_run_path(self):
        """While it's there, couchmix-reboot@ logs a reboot instead."""
        return os.path.join(self.home(), ".config", "couchmix", "reboot-dry-run")

    def dry_run_fn(self):
        path = self.dry_run_path()

        def dry_run():
            if os.path.lexists(path):
                return False
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "x"):
                pass
            return True
        return dry_run

    def extras_off(self, s):
        x = s.get("extras") or {}
        self.sh("dpkg", "--configure", "-a", check=False, timeout=600, env={})
        gone = sorted((set(x.get("packages") or []) | set(x.get("pending") or [])) & self.installed())
        if gone:
            self.sh("apt-get", "purge", *APT_LOCK, "-y", "-qq", *gone, check=False, timeout=900, env={})
        rules = [n for n in x.get("rules") or [] if n in self.paths.rules]
        for name in rules:
            with contextlib.suppress(FileNotFoundError):
                os.remove(self.paths.rules[name])
        if rules:
            self.sh("udevadm", "control", "--reload", check=False)
            # The nodes keep the group and mode the rule gave them until the
            # next boot: a reload doesn't touch them, nor does a change event
            # with no rule to say otherwise. Back to the kernel's, root's
            # alone, then a change event for any other rule there is.
            for name in rules:
                node = os.path.join(self.paths.dev, name)
                self.sh("chown", "root:root", node, check=False)
                self.sh("chmod", "0600", node, check=False)
                self.sh("udevadm", "trigger", node, check=False)
        for g in x.get("groups") or []:
            if g in EXTRA_GROUPS:
                self.sh("gpasswd", "-d", self.user, g, check=False)
        if x.get("venv"):
            v = self.venv_path()
            with contextlib.suppress(Failed, OSError):
                self.as_user(lambda: shutil.rmtree(v, ignore_errors=True))
        if x.get("dry_run"):
            dry = self.dry_run_path()

            def undo():
                with contextlib.suppress(FileNotFoundError):
                    os.remove(dry)
            with contextlib.suppress(Failed, OSError):
                self.as_user(undo)
        s["extras"] = {"state": "none"}

    def boot(self):
        """The boot partition's key: in, developer mode on, the file renamed.
        No key: developer mode on by default, if it never was on or off."""
        self.check_user()
        candidates = [self.paths.boot_key] + [p for p in getattr(self.paths, "boot_keys", ())
                                              if p != self.paths.boot_key]
        path = text = None
        for candidate in candidates:
            try:
                with open(candidate, "rb") as f:
                    text = f.read(BOOT_KEY_MAX).decode("utf-8", "replace")
                path = candidate
                break
            except FileNotFoundError:
                continue
        if path is None:
            return self.default_on()
        keys = key_lines(text)
        if not keys:
            os.replace(path, path + ".bad")
            raise Failed(f"no public key in {path}: renamed {os.path.basename(path)}.bad")
        key = keys[0]
        line = key.line()
        keys_path = self.keys_path()
        added = self.as_user(lambda: add_key(keys_path, parse_key(line)))
        self.say(f"{'added' if added else 'already had'} {key.fingerprint()} from {path}")
        try:
            result = self.on(how="boot", block=False)
        finally:
            os.replace(path, path + ".used")
        return result

    def default_on(self):
        """On, the console's default, where nothing has said otherwise: no
        state yet. A setup.sh console is on for good already, and nothing
        is written there."""
        if os.path.lexists(self.paths.state):
            return "left as it is"
        if self.why_locked():
            return "locked"
        return self.on(how="default", block=False)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in ("on", "off", "extras", "boot", "status"):
        print("usage: couchmix-devmode on|off|extras|boot|status", file=sys.stderr)
        return 2
    verb = argv[0]
    h = Helper()
    if verb == "status":
        print(json.dumps(h.status(), indent=1, sort_keys=True))
        return 0
    if os.geteuid() != 0:
        print("couchmix-devmode: only root runs this (couchmix-system starts it through systemd)", file=sys.stderr)
        return 2
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        getattr(h, verb)()
    except Refused as e:
        h.say(f"refused: {e}")
        return 3
    except (Failed, OSError, subprocess.TimeoutExpired) as e:
        h.say(f"{verb} failed: {e}")
        if verb == "on":
            with contextlib.suppress(Exception), h.locked():
                s = h.state()
                s["error"] = str(e)[:300]
                h.save(s)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
