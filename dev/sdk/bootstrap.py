"""Prepare the managed SDK outside the CLI process so slow I/O can be cancelled."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from . import toolchain
from .host import diagnostic


def _worker(staging):
    def emit(key, value):
        print(json.dumps({key: value}), flush=True)

    try:
        env = toolchain.build_environment(progress=lambda *event: emit("progress", event), staging=staging)
    except Exception as error:
        emit("error", str(error))
        return 1
    emit("environment", {key: value for key, value in env.items() if value != os.environ.get(key)})
    return 0


class Preparation:
    def __init__(self, command, progress):
        # curl, zstd and compiler helpers must be reaped along with the worker.
        group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                 else {"start_new_session": True})
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, **group)
        self.progress = progress
        self.environment = None
        self.error = ""
        self.cancelled = False
        self.finished = threading.Event()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            with self.process.stdout as stream:
                for raw in stream:
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        # Keep diagnostics from early interpreter/import failures.
                        self.error = (self.error + raw.decode("utf-8", "replace"))[-8192:]
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if "progress" in msg:
                        if self.progress is not None:
                            self.progress.update(3, *msg["progress"])
                    elif "environment" in msg:
                        self.environment = dict(os.environ, **msg["environment"])
                    elif "error" in msg:
                        self.error = msg["error"]
            self.process.wait()
        except (OSError, ValueError, TypeError) as error:
            self.error = f"reading SDK preparation output: {error}"
            self.environment = None
        finally:
            try:
                if not self.cancelled and self.progress is not None:
                    if self.process.returncode == 0 and self.environment is not None:
                        self.progress.done(3)
                    else:
                        self.progress.fail(3, "SDK setup failed")
            except OSError as error:
                self.error = f"reporting SDK preparation: {error}"
                self.environment = None
            finally:
                self.finished.set()

    def result(self, tick=None):
        # A timed wait stays interruptible on Windows as well as POSIX.
        while not self.finished.wait(.1):
            if tick is not None:
                tick()
        if self.process.returncode or self.environment is None:
            self.cancel()
            detail = diagnostic(self.error.encode("utf-8", "replace")) or f"worker exited {self.process.returncode}"
            raise RuntimeError(f"could not prepare the Arm64 toolchain: {detail}")
        return self.environment

    def cancel(self):
        if self.process.poll() is None:
            self.cancelled = True
            if os.name == "nt":
                # Terminate the tree while its worker PID still owns helpers.
                # Signalling the worker first can orphan a decoder on Windows.
                taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
                subprocess.run([taskkill, "/PID", str(self.process.pid), "/T", "/F"],
                               stdin=subprocess.DEVNULL, capture_output=True)
                if self.process.poll() is None:
                    self.process.kill()
            else:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.process.wait()
        self.reader.join()


@contextmanager
def prepare(progress=None):
    if progress is not None:
        progress.start(3, "Preparing SDK")
    cache = toolchain._cache()
    cache.mkdir(parents=True, exist_ok=True)
    staging = tempfile.mkdtemp(dir=cache)
    try:
        # __file__ resolves beneath dev/ in a checkout and beneath the CLI
        # archive in a release. This also works with isolated embedded Python.
        code = ("import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
                "runpy.run_module('sdk.bootstrap', run_name='__main__')")
        command = [sys.executable, "-I", "-u", "-c", code, str(Path(__file__).parent.parent), staging]
        setup = Preparation(command, progress)
        try:
            yield setup
        finally:
            setup.cancel()
    finally:
        original = sys.exc_info()[1]
        deadline = time.monotonic() + 5
        while True:
            try:
                shutil.rmtree(staging)
                break
            except PermissionError as error:
                # TerminateProcess returns before Windows releases image handles.
                if os.name == "nt" and time.monotonic() < deadline:
                    time.sleep(.1)
                    continue
                if original is None:
                    raise
                print(f"Could not remove SDK staging directory {staging}: {error}", file=sys.stderr)
                break


if __name__ == "__main__":
    sys.exit(_worker(sys.argv[1]))
