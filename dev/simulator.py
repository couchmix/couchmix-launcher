"""Lifecycle and recovery of the local microsandbox console."""
from contextlib import contextmanager
from functools import partial
import hashlib
import importlib.resources
import ipaddress
import json
import os
import re
import subprocess
import sys
import time

from cli_common import Fail, acquire_file_lock, clean_text, say, state_dir, state_path, write_private


def checked_port(value, name):
    try:
        port = int(value)
        if not 1 <= port <= 65535:
            raise ValueError
        return port
    except (TypeError, ValueError):
        raise Fail(f"{name} must be a port between 1 and 65535") from None


def bind_address(value):
    try:
        addr = ipaddress.ip_address(value)
        if addr.is_multicast or "%" in str(addr):
            raise ValueError
        return str(addr)
    except ValueError:
        raise Fail("--lan-bind must be a local IP address such as 192.168.1.10 or 0.0.0.0") from None


def sim_resources():
    cpus = min(os.cpu_count() or 1, 4)
    memory = 4096
    if sys.platform.startswith("linux"):
        # Leave memory for the host compositor and build tools, including on
        # small arm64 boards. Respect a container memory limit if one is set.
        from pathlib import Path
        try:
            free_kib = re.search(r"^MemAvailable:\s*(\d+) kB$", Path("/proc/meminfo").read_text(), re.M)
            available = int(free_kib[1]) * 1024
            cgroup = Path("/sys/fs/cgroup")
            limit = (cgroup / "memory.max").read_text().strip() if (cgroup / "memory.max").is_file() else "max"
            if limit != "max":
                available = min(available, int(limit) - int((cgroup / "memory.current").read_text()))
            memory = max(640, min(memory, (available // (2 * 64 * 1024 ** 2)) * 64))
            cpus = min(cpus, max(1, memory // 640))
        except (OSError, ValueError, TypeError):
            pass
    return str(cpus), f"{memory}M"


class LocalSimulator:
    """The pinned console image under a local microsandbox with a persistent named volume."""
    name = "sim"
    owner = "io.couchmix.dev-console"
    mode_pattern = r"[1-9][0-9]{1,4}x[1-9][0-9]{1,4}"
    image_pattern = r"[a-z0-9][a-z0-9.:_-]*(?:/[a-z0-9][a-z0-9._-]*)+@sha256:[0-9a-f]{64}"

    def __init__(self, *, container, volume, port=None):
        self.container, self.volume = container, volume
        for value in (container, volume):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value):
                raise Fail("the simulator sandbox and volume names must be simple names")
        self.port = checked_port(os.environ.get("COUCHMIX_DEV_PORT", 5901) if port is None else port,
                                 "COUCHMIX_DEV_PORT")
        self.lan = None  # An observer accepts the running guest's network configuration.
        # Windows directory-backed shares report zero free bytes to statvfs.
        # ext4 supplies the POSIX modes, hardlinks and durable renames used
        # for validated installs inside the guest.
        self.disk_state = sys.platform == "win32"
        self.binary = None

    @property
    def recovery_path(self):
        catalog = os.path.realpath(os.environ.get("MSB_HOME") or os.path.expanduser("~/.microsandbox"))
        key = hashlib.sha256(os.fsencode(catalog) + b"\0" + self.container.encode()).hexdigest()[:24]
        return state_path(f"sim-{key}.previous.json")

    def __str__(self):
        return f"the sim ({self.container})"

    @contextmanager
    def lifecycle(self, *, wait=False):
        # An advisory lock serializes a stopped guest's remove/create with
        # another CLI's up/down. The OS releases it if the developer exits.
        directory = state_dir()
        os.makedirs(directory, exist_ok=True, mode=0o700)
        key = hashlib.sha256(self.container.encode()).hexdigest()[:24]
        with open(os.path.join(directory, "sim-" + key + ".lock"), "a+b") as lock:
            try:
                acquired = acquire_file_lock(lock, wait=wait)
            except OSError as error:
                raise Fail(f"could not lock {self}: {error}") from error
            if not acquired:
                raise Fail(f"another operation on {self} is in progress")
            yield

    def _ensure_binary(self, *, optional=False, progress=None):
        if self.binary is None:
            from msb_host import ensure_msb, find_msb
            try:
                options = {"progress": partial(progress.update, 1)} if progress else {}
                self.binary = find_msb() if optional else ensure_msb(**options)
            except RuntimeError as error:
                raise Fail(str(error)) from error
        return self.binary

    def command(self, *args):
        # Image pulls always target the local cache. msb accepts --local
        # only on operations that can address a remote sandbox context.
        context = [] if args[0] == "pull" else ["--local"]
        return [self._ensure_binary(), *context, *args]

    def python(self, script, *args):
        return self.command("exec", "--stream", "-q", "--user", "couch", "-e", "HOME=/home/couch",
                            "-e", "XDG_RUNTIME_DIR=/tmp/xdg", "-e", "WAYLAND_DISPLAY=wayland-0",
                            self.container, "--", "python3", "-u", "-c", script, *args)

    def run(self, *args, timeout=60, progress=None):
        env = dict(os.environ, MSB_BACKEND="local") if args[0] == "pull" else None
        try:
            if progress is not None or args[0] in ("create", "start", "pull"):
                from sdk.progress import run_image
                result = run_image(self.command(*args), timeout, progress, env=env)
            else:
                result = subprocess.run(self.command(*args), stdin=subprocess.DEVNULL, capture_output=True,
                                        encoding="utf-8", errors="replace", timeout=timeout,
                                        env=env)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Fail(f"msb {args[0]} failed for {self}: {error}") from error
        if result.returncode:
            if (sys.platform == "darwin" and args[0] in ("create", "start")
                    and "VmSetup(VmCreate)" in (result.stderr + result.stdout)):
                raise Fail("macOS Hypervisor.framework (HVF) could not create the local simulator VM. "
                           "Use an Apple Silicon host with hardware virtualization available to this process. "
                           "A hosted Mac VM may lack nested virtualization even when msb doctor succeeds. "
                           "Hardware deployment is available with --target console.")
            if progress:
                # msb can put the failure summary on stdout and its cause on
                # stderr. An unrecognized progress redraw can precede either.
                messages = [text for text in (result.stdout, result.stderr) if text.strip()]
                limit = 1600 // max(1, len(messages))
                detail = "\n".join(clean_text(line, limit) for text in messages
                                   for line in text[-limit:].splitlines() if line.strip())
            else:
                detail = clean_text(result.stderr or result.stdout, 1600)
            if (sys.platform == "win32" and args[0] in ("create", "start")
                    and re.search(r"\bos error 5\b", result.stderr + result.stdout, re.I)):
                detail += (" Windows may prevent detached startup inside a job. "
                           "In PowerShell, set $env:COUCHMIX_SIM_ATTACHED='1' and retry in this session.")
            raise Fail(f"msb {args[0]} failed for {self} (exit {result.returncode}): {detail}")
        return result.stdout

    def record(self):
        # A missing sandbox is normal on first use. Transport/catalog errors must
        # remain errors, and a coincidentally named foreign guest stays untouched.
        if self._ensure_binary(optional=True) is None:
            return None
        try:
            records = json.loads(self.run("list", "--format", "json"))
            if not any(record["name"] == self.container for record in records):
                return None
            record = json.loads(self.run("inspect", "--format", "json", self.container))
            labels = record["config"].get("labels", {})
            if labels.get(self.owner) != "1":
                raise Fail(f"microsandbox name {self.container} is already in use by another sandbox")
            return record["status"].lower(), labels
        except (ValueError, AttributeError, KeyError, TypeError) as error:
            raise Fail(f"could not read microsandbox state for {self}") from error

    def image(self):
        try:
            pin = json.loads(importlib.resources.files("sdk").joinpath("dev-console.json").read_bytes())
            reference = pin["reference"]
        except FileNotFoundError:
            reference = os.environ.get("COUCHMIX_DEV_IMAGE", "")
        except (KeyError, ValueError, TypeError) as error:
            raise Fail("invalid dev-console image pin in this CLI") from error
        if not isinstance(reference, str) or not re.fullmatch(self.image_pattern, reference):
            raise Fail("the local simulator needs a digest-pinned dev-console image. Install a full release "
                       "kit, or set COUCHMIX_DEV_IMAGE to the exact OCI digest for a development build.")
        return reference

    def configure_lan(self, labels, lan=None, bind=None):
        # Plain up, automatic starts and rollback inherit the saved configuration.
        # An explicit --lan or --lan-bind specifies a fresh set of LAN options.
        if bind is not None:
            lan = True
        self.lan = labels.get(self.owner + ".lan") == "1" if lan is None else lan
        if not self.lan:
            return
        if lan is None:
            self.lan_bind = bind_address(labels.get(self.owner + ".lan_bind", "0.0.0.0"))
            pair = labels.get(self.owner + ".pair_port", 7979)
            ssh = labels.get(self.owner + ".ssh_port", 7922)
        else:
            self.lan_bind = bind or "0.0.0.0"
            pair = os.environ.get("COUCHMIX_DEV_PAIR_PORT", 7979)
            ssh = os.environ.get("COUCHMIX_DEV_SSH_PORT", 7922)
        self.pair_port = checked_port(pair, "COUCHMIX_DEV_PAIR_PORT")
        self.ssh_port = checked_port(ssh, "COUCHMIX_DEV_SSH_PORT")
        if min(self.pair_port, self.ssh_port) < 1024:
            raise Fail("the simulator's unprivileged pairing and SSH services need ports 1024 or higher")
        if len({self.pair_port, self.ssh_port, 5901, 5902}) != 4:
            raise Fail("pairing and SSH need distinct ports, separate from the guest TV ports (5901 and 5902)")
        if self.lan_bind in ("0.0.0.0", "::", "127.0.0.1") and self.port in (self.pair_port, self.ssh_port):
            raise Fail("the host viewer port conflicts with the requested LAN ports")

    def lan_labels(self):
        if not self.lan:
            return {}
        return {self.owner + ".lan": "1", self.owner + ".lan_bind": self.lan_bind,
                self.owner + ".pair_port": str(self.pair_port), self.owner + ".ssh_port": str(self.ssh_port)}

    def compatible(self, labels, mode=None, image=None):
        if self.lan is not None and self.lan != (labels.get(self.owner + ".lan") == "1"):
            return False
        return (labels.get(self.owner + ".image") == (image or self.image())
                and labels.get(self.owner + ".volume") == self.volume
                and labels.get(self.owner + ".port") == str(self.port)
                and all(labels.get(k) == v for k, v in self.lan_labels().items())
                and (not self.disk_state or labels.get(self.owner + ".storage") == "ext4")
                and (mode is None or labels.get(self.owner + ".mode") == mode))

    def create(self, image, mode, attached, progress=None):
        labels = {self.owner: "1", self.owner + ".image": image, self.owner + ".volume": self.volume,
                  self.owner + ".port": str(self.port), self.owner + ".mode": mode, **self.lan_labels()}
        mount = self.volume + ":/home/couch/couchmix"
        if self.disk_state:
            labels[self.owner + ".storage"] = "ext4"
            mount += ":kind=disk,size=8G"
        if attached:
            labels[self.owner + ".attached"] = "1"
        flags = [flag for key, value in labels.items() for flag in ("--label", key + "=" + value)]
        if progress and not attached:
            progress.update(2, "Pulling image")
        elif not progress:
            say(f"Starting {self} from {image}. The first launch downloads the image.", sys.stderr)
        cpus, memory = sim_resources()
        settings = ["--name", self.container, "-c", cpus, "-m", memory, "--mount-named", mount,
                    "-p", f"127.0.0.1:{self.port}:5901", "--init", "/usr/local/bin/couchmix-init",
                    "--init-env", "COUCHMIX_DEV_MODE=" + mode, *flags]
        if self.lan:
            bind = f"[{self.lan_bind}]" if ":" in self.lan_bind else self.lan_bind
            settings += ["-p", f"{bind}:{self.pair_port}:{self.pair_port}",
                         "-p", f"{bind}:{self.ssh_port}:{self.ssh_port}",
                         "--init-env", "COUCHMIX_DEV_LAN=1",
                         "--init-env", f"COUCHMIX_DEV_PAIR_PORT={self.pair_port}",
                         "--init-env", f"COUCHMIX_DEV_SSH_PORT={self.ssh_port}"]
        if attached:
            if progress:
                progress.update(2, "Starting simulator")
            return self.attached_run(*settings, "--entrypoint", "/bin/sleep", image, "--", "infinity")
        self.run("create", image, *settings, timeout=1800, progress=progress)

    def boot(self, image, mode, attached, *, existing=False, progress=None):
        if not existing:
            owner = self.create(image, mode, attached, progress)
        elif attached:
            owner = self.attached_run("--name", self.container, "--", "infinity")
        else:
            owner = None
            self.run("start", self.container, timeout=120)
        try:
            if progress:
                progress.update(2, "Waiting for the TV")
            self.wait_ready(owner, mode, image)
        except BaseException:
            if owner is not None and owner.poll() is None:
                self.abort_attached(owner, mode, image)
            raise

    def preflight(self, mode):
        """Validate the requested console and host before either setup task downloads."""
        from msb_host import sim_host_issue
        if mode is not None and not re.fullmatch(self.mode_pattern, mode):
            raise Fail("--mode must be a display size such as 1920x1080")
        image = self.image()
        issue = sim_host_issue()
        if issue:
            raise Fail(issue)
        return image

    def up(self, mode=None, progress=None, *, image=None, require_viewer=True, lan=None, lan_bind=None):
        if lan_bind is not None:
            if lan is False:
                raise Fail("--no-lan and --lan-bind cannot be combined")
            lan_bind = bind_address(lan_bind)
        if image is None:
            image = self.preflight(mode)
        if progress:
            progress.start(1, "Checking runtime")
        self._ensure_binary(progress=progress)
        if progress:
            progress.done(1)
            progress.start(2, "Checking console")
        record = self.record()
        # Hosted Windows jobs prohibit msb's detached CREATE_BREAKAWAY_FROM_JOB.
        attached = self.disk_state and os.environ.get("COUCHMIX_SIM_ATTACHED") == "1"
        if record and record[0] not in ("running", "stopped"):
            raise Fail(f"{self} is {record[0]}; inspect it with msb --local inspect {self.container}")
        previous = self.previous_config()
        saved = record or previous
        self.configure_lan(saved[1] if saved else {}, lan, lan_bind)
        switch_owner = (self.disk_state and record and record[0] == "stopped"
                        and (record[1].get(self.owner + ".attached") == "1") != attached)
        replace = record and (not self.compatible(record[1], mode, image) or switch_owner)
        if replace and record[0] == "running":
            raise Fail(f"{self} is running with a different image or settings. "
                       f"Stop it with {self.command_name} down --target sim before changing its configuration.")
        if previous and previous == record:
            # Nothing was removed, or rollback finished before Ctrl-C.
            self.forget_recovery()
            previous = None
        # An attached owner keeps its log pipes after up exits. Pull first to
        # stream transfer progress, and always stage a new image before removal.
        if (replace and record[1].get(self.owner + ".image") != image
                or progress and attached and (not record or replace)):
            if progress:
                progress.update(2, "Pulling image")
                self.run("pull", image, timeout=1800, progress=progress)
            else:
                say(f"Preparing the replacement image for {self}.", sys.stderr)
                self.run("pull", "--quiet", image, timeout=1800)
        if replace:
            if previous is None:
                previous = record
                # A later invocation can complete or roll back the transaction
                # even if this process dies after removal or during startup.
                write_private(self.recovery_path, json.dumps(previous))
            self.run("remove", self.container)
            record = None
        elif record and record[0] == "running" and previous is None:
            if require_viewer:
                if progress:
                    progress.update(2, "Waiting for the TV")
                self.wait_ready(None, mode, image)
            elif not getattr(self, "active_dev_session", False):
                # Retain under the lock so a concurrent --ephemeral exit sees
                # our claim. Headless commands still work if the viewer is down.
                self.viewer_ready()
            return False
        if record:
            mode = mode or record[1].get(self.owner + ".mode")
        if previous and mode is None:
            saved_mode = previous[1].get(self.owner + ".mode")
            if isinstance(saved_mode, str) and re.fullmatch(self.mode_pattern, saved_mode):
                mode = saved_mode
        mode = mode or "1920x1080"
        started = record is None or record[0] == "stopped"
        try:
            if started:
                self.boot(image, mode, attached, existing=record is not None, progress=progress)
            else:
                # A previous creator was interrupted after registering this VM.
                # Only a ready candidate can commit a pending replacement.
                self.wait_ready(None, mode, image)
        except (Fail, OSError) as error:
            # Only roll back a boot attempted under this lifecycle lock. A
            # running candidate from an earlier invocation may have users.
            if previous and started:
                try:
                    self.restore_previous(previous, image, mode)
                except (Fail, OSError, TypeError, ValueError, KeyError) as recovery:
                    raise Fail(f"{error}. Could not restore the previous simulator: {recovery}. "
                               f"Its configuration is saved at {self.recovery_path}.") from error
            raise
        if previous:
            self.forget_recovery()
        return started

    def previous_config(self):
        try:
            with open(self.recovery_path, encoding="utf-8") as stream:
                state, labels = json.load(stream)
            if state not in ("running", "stopped") or not isinstance(labels, dict) or labels.get(self.owner) != "1":
                raise ValueError("invalid simulator configuration")
            return state, labels
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError) as error:
            raise Fail(f"could not read {self.recovery_path}: {error}") from error

    def restore_previous(self, previous, failed_image, failed_mode):
        state, labels = previous
        image = labels[self.owner + ".image"]
        mode = labels[self.owner + ".mode"]
        if not re.fullmatch(self.image_pattern, image) or not re.fullmatch(self.mode_pattern, mode):
            raise Fail("the former guest's image or display setting is invalid")
        old = type(self)(container=self.container, volume=labels[self.owner + ".volume"], port=labels[self.owner + ".port"])
        old.configure_lan(labels)
        old.disk_state = labels.get(self.owner + ".storage") == "ext4"
        old.binary = self.binary
        current = self.record()
        if current:
            if current[0] not in ("running", "stopped") or not self.compatible(current[1], failed_mode, failed_image):
                raise Fail("the sandbox changed during the replacement")
            if current[0] == "running":
                self.stop()
            self.run("remove", self.container)
        old.boot(image, mode, labels.get(self.owner + ".attached") == "1")
        if state == "stopped":
            old.stop()
        self.forget_recovery()
        say(f"Restored the previous simulator configuration ({mode}, {state}).", sys.stderr)

    def forget_recovery(self):
        try:
            os.unlink(self.recovery_path)
        except FileNotFoundError:
            pass

    def wait_ready(self, owner, mode, image=None):
        deadline = time.monotonic() + (1800 if owner else 60)
        while time.monotonic() < deadline:
            if owner and (status := owner.poll()) is not None:
                log = self.attached_log()
                try:
                    with open(log, "rb") as source:
                        source.seek(max(0, os.fstat(source.fileno()).st_size - 2048))
                        detail = clean_text(source.read().decode("utf-8", "replace"), 2048)
                except OSError:
                    detail = ""
                raise Fail(f"attached msb run exited {status} before the console was ready. "
                           f"Owner log: {log}" + (f"\n{detail}" if detail else ""))
            if self.viewer_ready():
                if owner:
                    # The attached launch returns a process handle before the VM
                    # exists. An unrelated listener cannot establish guest ownership.
                    current = self.record()
                    if not current or current[0] != "running":
                        time.sleep(.25)
                        continue
                    if current[1].get(self.owner + ".attached") != "1" or not self.compatible(current[1], mode, image):
                        raise Fail("the attached simulator configuration differs from the requested guest")
                return
            time.sleep(.25)
        raise Fail(f"the console did not become ready before the startup deadline. Inspect its boot log with "
                   f"msb --local logs --source system {self.container}")

    def abort_attached(self, owner, mode, image=None):
        try:
            current = self.record()
            if (current and current[0] == "running" and current[1].get(self.owner + ".attached") == "1"
                    and self.compatible(current[1], mode, image)):
                # Give the guest its normal save flush before reaping its owner.
                self.stop()
                owner.wait(timeout=10)
        except (Fail, OSError, subprocess.TimeoutExpired) as error:
            say(f"Could not finish attached simulator shutdown: {error}", sys.stderr)
        finally:
            if owner.poll() is None:
                owner.terminate()
                try:
                    owner.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    owner.kill()
                    owner.wait()

    def attached_log(self):
        return os.path.abspath(state_path("msb-" + self.container + ".log"))

    def attached_run(self, *args):
        # Redirect all handles: up returns on readiness while the owner continues
        # until a separate down stops PID 1. Inherited pipes would keep callers blocked.
        log = self.attached_log()
        say(f"Attached microsandbox owner log: {log}", sys.stderr)
        # Windows holds an open handle to every process's working directory.
        # The owner outlives up, so keep it in our state directory and preserve
        # the location of a catalog supplied relative to the caller's cwd.
        env = os.environ.copy()
        if env.get("MSB_HOME"):
            env["MSB_HOME"] = os.path.abspath(env["MSB_HOME"])
        with open(log, "wb") as stream:
            return subprocess.Popen(self.command("run", "--no-stdin", *args), stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, cwd=os.path.dirname(log), env=env)

    def stop(self):
        # PID 1 drains the supervisor and flushes the volume. Propagate a
        # deadline failure to the caller so a later stop can await completion.
        self.run("stop", "-t", "30", self.container, timeout=40)
