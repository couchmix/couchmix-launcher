"""Trial safety net independent of DATA, the slot writer and user services."""
import os
from pathlib import Path
import subprocess
import tempfile
import time

TRIAL_FLAG = Path("/run/couchmix-update-trial")
CONFIRMED = Path("/run/couchmix-update-confirmed")


def early_trial(flag=Path("/proc/device-tree/chosen/bootloader/tryboot"), cmdline=Path("/proc/cmdline")):
    # Does not use /data, shared FAT, mount units or the user manager.
    try:
        if flag.read_bytes() == b"\0\0\0\1":
            return True
    except FileNotFoundError:
        pass
    return bool({"couchmix.trial=1", "couchmix.spike_trial=1"}.intersection(
        cmdline.read_text().split()))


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


def emergency():
    if early_trial():
        keep_journal()
        os.execv("/usr/bin/systemctl", ["systemctl", "reboot", "--force"])
    os.execv("/usr/lib/systemd/systemd-sulogin-shell", ["systemd-sulogin-shell", "emergency"])
