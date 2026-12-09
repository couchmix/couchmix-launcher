"""Root-owned A/B transaction journal and fixed systemd unit actions."""
import fcntl
import json
import os
from pathlib import Path
import pwd
import subprocess
import tempfile
import time
import uuid

import apply
import board_slot
from artifacts import semver_key

STATE = apply.CONTROL / "state.json"
RELEASE = Path("/etc/couchmix-release")
TRIAL_FLAG = Path("/run/couchmix-update-trial")
CONFIRMED = Path("/run/couchmix-update-confirmed")
REPAIRED = Path("/boot/couchmix-card/couchmix-repaired")
HEALTH = "/usr/local/lib/couchmix-updater/healthcheck.py"
IN_FLIGHT = ("installing", "pending_boot", "verifying")


def save(state, /, **changes):
    state.update(changes)
    data = (json.dumps(state, sort_keys=True) + "\n").encode()
    fd, tmp = tempfile.mkstemp(dir=STATE.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATE)
        directory = os.open(STATE.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def load():
    try:
        return json.loads(STATE.read_bytes())
    except FileNotFoundError:
        return {"state": "idle", "rollback_target": None}


def release():
    result = apply.release_fields(RELEASE)
    if (result.get("BOARD") not in ("pi5", "rock5c") or result.get("LAYOUT") != "ab" or
            semver_key(result.get("VERSION")) is None or result.get("SLOT") not in ("A", "B")):
        raise ValueError("console does not have the supported A/B layout")
    return result


def health(*args, timeout=90):
    # The user's sockets, DBus and readiness file are all read as that user.
    # No content from the session is executed or opened with root privileges.
    uid = pwd.getpwnam("couchmix").pw_uid
    rt = f"/run/user/{uid}"
    result = subprocess.run(
        ["runuser", "-u", "couchmix", "--", "env", "-i", "PATH=/usr/bin:/bin",
         f"XDG_RUNTIME_DIR={rt}", f"DBUS_SESSION_BUS_ADDRESS=unix:path={rt}/bus",
         "/usr/bin/python3", "-I", HEALTH, *args], check=False,
        capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise ValueError("console health check: " + result.stderr.strip()[:240])
    return result.stdout


def policy(state, info):
    if state["state"] in IN_FLIGHT or info["trial"]:
        raise ValueError("an update is already in progress")
    if (Path("/etc/couchmix/devmode-setup-sh").exists() or Path("/run/couchmix-dev-override").exists()
            or os.path.ismount("/opt/couchmix")):
        raise ValueError("dev_override")
    if not Path("/data").is_mount():
        raise ValueError("persistent DATA partition is not mounted")


def start_trial(state, current, other, version, revision, baseline, *, rollback):
    save(state, state="pending_boot", target_version=version, target_revision=revision, target_slot=other,
         previous_version=current["VERSION"], previous_revision=current["REVISION"], previous_slot=current["SLOT"],
         rollback_target=None, pre_boot_hw=baseline, manual_rollback=rollback, commit_intent=False,
         reason=None, progress=1.0)
    # Both board backends check active/committed slot agreement before arming
    # the other slot and requesting reboot (Pi passes the firmware tryboot arg).
    board_slot.run("trial")


def install(state, current, other):
    with apply.verified_bundle(current) as (manifest, bundle):
        baseline = json.loads(health("baseline", timeout=20))
        devices = apply.inactive_devices(current["BOARD"], other)
        save(state, state="installing", attempt=str(uuid.uuid4()), target_version=manifest["version"],
             target_slot=other, rollback_target=None, failed_version=None, reason=None, progress=0.0)
        def progress(frac):
            if frac - state["progress"] >= 0.05:
                save(state, progress=round(frac, 3))

        apply.write_devices(bundle, devices, other, progress)
        apply.check_written(devices, current["BOARD"], other, manifest)
    # A signed, slot-specific root and boot were flushed and unmounted. If
    # power fails before this point the bootloader still selects the old root.
    for name in ("bundle.tar.zst", "manifest.json", "manifest.json.sig"):
        (apply.STAGE / name).unlink(missing_ok=True)
    start_trial(state, current, other, manifest["version"], manifest["revision"], baseline, rollback=False)


def manual_rollback(state, current, other):
    target = state.get("rollback_target")
    if not target or target != state.get("previous_version") or state.get("previous_slot") != other:
        raise ValueError("no valid previous release")
    manifest = {"version": target, "revision": state["previous_revision"]}
    apply.check_written(apply.inactive_devices(current["BOARD"], other), current["BOARD"], other, manifest)
    baseline = json.loads(health("baseline", timeout=20))
    state["attempt"] = str(uuid.uuid4())
    start_trial(state, current, other, target, manifest["revision"], baseline, rollback=True)


def early_trial():
    # Does not use /data, shared FAT, mount units or the user manager.
    flag = Path("/proc/device-tree/chosen/bootloader/tryboot")
    try:
        return flag.read_bytes() == b"\0\0\0\1"
    except FileNotFoundError:
        return "couchmix.spike_trial=1" in Path("/proc/cmdline").read_text().split()


def keep_journal():
    # Fixed root-owned destination; /data/updater is root-owned, only staging
    # within it is writable by couchmix. The deadline must survive I/O failure.
    if Path("/data").is_mount():
        try:
            directory = Path("/data/updater")
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
                temp = Path(f.name)
                try:
                    subprocess.run(["journalctl", "-b", "-n", "3000", "-o", "short-monotonic", "--no-pager"],
                                   stdout=f, stderr=subprocess.DEVNULL, check=True, timeout=3)
                except BaseException:
                    temp.unlink(missing_ok=True)
                    raise
            os.replace(temp, directory / "failed-boot.journal")
        except (OSError, subprocess.SubprocessError):
            pass


def deadline():
    if early_trial() and not CONFIRMED.exists():
        TRIAL_FLAG.touch()
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        time.sleep(max(0, 180 - uptime))
        if TRIAL_FLAG.exists() and not CONFIRMED.exists():
            keep_journal()
            subprocess.run(["systemctl", "reboot", "--force"], check=True)


def finish(state):
    previous = state["previous_version"]
    rollback_target = previous if semver_key(previous) < semver_key(state["target_version"]) else None
    save(state, state="idle", rollback_target=rollback_target, failed_version=None, reason=None,
         progress=None, commit_intent=False)
    CONFIRMED.touch()
    TRIAL_FLAG.unlink(missing_ok=True)


def reconcile(state, current, info):
    if not info["trial"] and REPAIRED.exists():
        with REPAIRED.open("rb") as f:
            repaired = f.read(128)
        if repaired == (current["VERSION"] + "\n").encode("ascii"):
            state.clear()
            save(state, state="idle", rollback_target=None, installed_version=current["VERSION"])
            REPAIRED.unlink()
            directory = os.open(REPAIRED.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            return
    if state["state"] == "installing":
        save(state, state="error", reason="Install was interrupted", progress=None, rollback_target=None)
    elif state["state"] in ("pending_boot", "verifying"):
        if current["SLOT"] != state["target_slot"]:
            why = state.get("reason") or "Trial slot did not confirm before reboot"
            save(state, state="rolled_back", failed_version=state["target_version"], reason=why,
                 rollback_reason=why, rolled_back_to=current["VERSION"], seen=False,
                 rollback_target=None, progress=None)
        elif (current["VERSION"], current["REVISION"]) != (state["target_version"], state["target_revision"]):
            raise ValueError("running release differs from pending release")
        elif not info["trial"] and state.get("commit_intent"):
            # The board selector reached stable storage before our journal did.
            finish(state)
        elif not info["trial"]:
            raise ValueError("expected a bootloader trial")
        else:
            save(state, state="verifying")
            health("soak", current["VERSION"], current["REVISION"], json.dumps(state["pre_boot_hw"]), timeout=140)
            save(state, commit_intent=True)
            board_slot.run("confirm")
            finish(state)
    elif info["trial"]:
        raise ValueError("trial without a matching install request")
    elif not STATE.exists():
        save(state)


def dispatch(action):
    current = release()
    if not Path("/data").is_mount():
        raise ValueError("persistent DATA partition is not mounted")
    apply.CONTROL.mkdir(mode=0o755, exist_ok=True)
    with (apply.CONTROL / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = load()
        info = board_slot.boot_status()
        if current["SLOT"] != info["running"]:
            raise ValueError("mounted root does not match bootloader selection")
        other = "B" if current["SLOT"] == "A" else "A"
        if action == "boot":
            try:
                reconcile(state, current, info)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                if not info["trial"]:
                    raise
                # A crash after the FAT commit is recovered by reconcile.
                save(state, reason=str(error)[:400])
                keep_journal()
                subprocess.run(["systemctl", "reboot"], check=True)
            return
        policy(state, info)
        try:
            if action == "install":
                install(state, current, other)
            elif action == "rollback":
                manual_rollback(state, current, other)
        except Exception as error:
            save(state, state="error", reason=str(error)[:400], progress=None)
            raise


def main(action):
    if action == "deadline":
        deadline()
    elif action == "emergency":
        if early_trial():
            keep_journal()
            os.execv("/usr/bin/systemctl", ["systemctl", "reboot", "--force"])
        os.execv("/usr/lib/systemd/systemd-sulogin-shell", ["systemd-sulogin-shell", "emergency"])
    elif action == "status":
        print(json.dumps({**load(), **board_slot.boot_status()}))
    elif action in ("install", "rollback", "boot"):
        dispatch(action)
    else:
        raise ValueError("unknown update operation")
