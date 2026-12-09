#!/usr/bin/python3 -I
"""Build and exercise the ROCK 5C vendor U-Boot selector on a disposable spike image."""

import argparse
import json
import os
import re
import signal
import subprocess
import tempfile
from pathlib import Path
from uuid import UUID


CARD = Path("/boot/couchmix-card")
RECORDS = {"A": b"CMXA", "B": b"CMXB", "clear": b"CMX-"}


def init_card(card, root_a, root_b):
    uuids = [str(UUID(value)) for value in (root_a, root_b)]
    if uuids[0] == uuids[1]:
        raise ValueError("ROOT_A and ROOT_B must have unique partition identifiers")
    for name in ("boot.scr", "boot.scr.uimg", "default.env", "backup.env", "try.env"):
        if (card / name).exists():
            raise ValueError(f"refusing to replace {card / name}")
    source = Path(__file__).with_name("boot.cmd").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        rendered = Path(tmp) / "boot.cmd"
        rendered.write_text(source.replace("@ROOT_A@", uuids[0]).replace("@ROOT_B@", uuids[1]))
        subprocess.run(["mkimage", "-A", "arm", "-T", "script", "-C", "none", "-n",
                        "Couchmix ROCK 5C A/B spike", "-d", rendered, card / "boot.scr"], check=True)
    for name, value in (("default.env", "A"), ("backup.env", "A"), ("try.env", "clear")):
        (card / name).write_bytes(RECORDS[value])


def configure_boot(boot, slot):
    path = boot / "armbianEnv.txt"
    contents = path.read_text()
    if re.search(r"^extraboardargs=", contents, re.MULTILINE):
        raise ValueError("armbianEnv.txt overrides the selector's extraboardargs")
    updated, count = re.subn(r"^rootdev=.*$", f"rootdev=PARTLABEL=ROOT_{slot}", contents,
                            flags=re.MULTILINE)
    if count != 1:
        raise ValueError("expected exactly one rootdev entry in armbianEnv.txt")

    def panic_args(match):
        words = [w for w in match[1].split() if not w.startswith(("panic=", "oops=", "systemd.crash_action=", "systemd.crash_reboot="))]
        return "extraargs=" + " ".join([*words, "panic=10", "oops=panic", "systemd.crash_action=reboot"])

    updated, count = re.subn(r"^extraargs=(.*)$", panic_args, updated, flags=re.MULTILINE)
    if count > 1:
        raise ValueError("duplicate extraargs in armbianEnv.txt")
    if count == 0:
        updated = updated.rstrip() + "\nextraargs=panic=10 oops=panic systemd.crash_action=reboot\n"
    # The pinned vendor kernel has CONFIG_DW_WATCHDOG=y, but the board DTB
    # disables the hardware block. Armbian loads these overlays from /boot.
    overlay = "couchmix-spike-watchdog"
    matches = re.findall(r"^user_overlays=(.*)$", updated, re.MULTILINE)
    if len(matches) > 1:
        raise ValueError("duplicate user_overlays in armbianEnv.txt")
    if matches:
        overlays = matches[0].split()
        if overlay not in overlays:
            updated = updated.replace("user_overlays=" + matches[0],
                                      "user_overlays=" + " ".join([*overlays, overlay]), 1)
    else:
        updated = updated.rstrip() + f"\nuser_overlays={overlay}\n"
    directory = boot / "overlay-user"
    directory.mkdir(exist_ok=True)
    subprocess.run(["dtc", "-@", "-I", "dts", "-O", "dtb", "-o", directory / f"{overlay}.dtbo",
                    Path(__file__).with_name("watchdog.dts")], check=True)
    path.write_text(updated)


def read_record(card, name):
    try:
        with (card / name).open("rb") as record:
            value = record.read(5)
    except FileNotFoundError:
        return None
    return next((slot for slot, data in RECORDS.items() if data == value), None)


def write_record(card, name, slot):
    fd, name_tmp = tempfile.mkstemp(dir=card)
    path = Path(name_tmp)
    try:
        with os.fdopen(fd, "wb") as record:
            record.write(RECORDS[slot])
            record.flush()
            os.fsync(record.fileno())
        os.replace(path, card / name)
        directory = os.open(card, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        path.unlink(missing_ok=True)


def mounted_partition(path):
    dev = path.stat().st_dev
    sysfs = (Path("/sys/dev/block") / f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)
    properties = dict(line.split("=", 1) for line in (sysfs / "uevent").read_text().splitlines())
    return sysfs.parent, properties.get("PARTNAME")


def boot_status():
    disk, label = mounted_partition(Path("/"))
    card_disk, card_label = mounted_partition(CARD)
    if label not in ("ROOT_A", "ROOT_B") or card_label != "COUCHMIX" or card_disk != disk:
        raise ValueError("running root and COUCHMIX must be GPT partitions on the same disk")
    running = label[-1]
    args = Path("/proc/cmdline").read_text().split()
    if f"couchmix.spike_slot={running}" not in args:
        raise ValueError("the kernel did not boot from the selected slot")
    default = read_record(CARD, "default.env")
    if default not in ("A", "B"):
        default = read_record(CARD, "backup.env")
    if default not in ("A", "B"):
        raise ValueError("cannot read either committed slot record")
    trial = running != default
    if trial and "couchmix.spike_trial=1" not in args:
        raise ValueError("a non-default root booted without consuming a trial")
    return {"running": running, "default": default, "trial": trial,
            "pending": read_record(CARD, "try.env")}


def heal_default(card, previous):
    stored = read_record(card, "default.env")
    if stored == previous:
        return
    if stored in ("A", "B") or read_record(card, "backup.env") != previous:
        raise ValueError("no consistent committed slot record")
    # Keep the only valid backup intact until a second durable copy exists.
    write_record(card, "default.env", previous)


def run(action):
    state = boot_status()
    if action == "status":
        print(json.dumps(state))
    elif action == "trial":
        if state["trial"] or state["pending"] in ("A", "B"):
            raise ValueError("a trial is already armed or running")
        # Recover a torn/missing pending record by publishing a new request
        # only when the operator actually asks for another trial.
        heal_default(CARD, state["default"])
        write_record(CARD, "try.env", "B" if state["default"] == "A" else "A")
        try:
            subprocess.run(["/usr/bin/systemctl", "--no-block", "reboot"], check=True)
        except subprocess.CalledProcessError as error:
            # Shutdown can signal this helper after systemd already accepted
            # the job. Leave the durable, accepted request for U-Boot.
            if error.returncode == -signal.SIGTERM:
                return
            write_record(CARD, "try.env", "clear")
            raise
        except OSError:
            write_record(CARD, "try.env", "clear")
            raise
    elif action == "confirm":
        if not state["trial"] or state["pending"] != "clear":
            raise ValueError("only a consumed, running trial can be confirmed")
        heal_default(CARD, state["default"])
        if read_record(CARD, "backup.env") != state["default"]:
            write_record(CARD, "backup.env", state["default"])
        write_record(CARD, "default.env", state["running"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init-card", help="assemble selector files in an extracted card directory")
    init.add_argument("card", type=Path)
    init.add_argument("root_a", help="GPT unique partition identifier of ROOT_A")
    init.add_argument("root_b", help="GPT unique partition identifier of ROOT_B")
    boot = commands.add_parser("configure-boot", help="configure the extracted /boot of one root")
    boot.add_argument("boot", type=Path)
    boot.add_argument("slot", choices=("A", "B"))
    commands.add_parser("status")
    commands.add_parser("trial", help="reboot into the other slot once")
    commands.add_parser("confirm", help="make the running trial slot the default")
    args = parser.parse_args()
    try:
        if args.action == "init-card":
            init_card(args.card, args.root_a, args.root_b)
        elif args.action == "configure-boot":
            configure_boot(args.boot, args.slot)
        else:
            run(args.action)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
