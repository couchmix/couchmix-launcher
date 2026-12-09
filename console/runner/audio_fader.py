"""Control the dedicated PipeWire game bus from outside the game scope."""
import os
from pathlib import Path
import select
import subprocess
import time


class GameAudioFader:
    def __init__(self, helper=None):
        paths = (Path(__file__).parent, Path("/opt/couchmix/lib"), Path.home() / "couchmix/lib", Path("/usr/local/lib/couchmix"))
        self.helper = helper or next((p / "couchmix-audio-fader" for p in paths
                                      if os.access(p / "couchmix-audio-fader", os.X_OK)), None)
        self.proc = None

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            self.proc.stdout.close()
            try:
                self.proc.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc = None

    def _command(self, operation, ms=0):
        if not self.helper:
            return False
        try:
            starting = not self.proc or self.proc.poll() is not None
            if starting:
                self.close()
                self.proc = subprocess.Popen([self.helper], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0)
            self.proc.stdin.write(f"{operation} {ms}\n".encode("ascii"))
            # A fresh helper must load PipeWire, connect and discover the game bus.
            if select.select([self.proc.stdout], [], [], 0.5 if starting else 0.15)[0]:
                result = self.proc.stdout.read(1)
                if result:
                    return result == b"1"
        except OSError:
            pass  # PipeWire is optional in a headless session.
        self.close()
        return False

    def reset_open(self):
        self._command("O")

    def fade_out(self, duration_ms=50):
        if self._command("D", duration_ms):
            time.sleep((duration_ms + 10) / 1000)  # let the graph process its final quantum
        self.silence()

    def fade_in(self, duration_ms=50):
        if self._command("U", duration_ms):
            time.sleep((duration_ms + 10) / 1000)  # let the graph process its final quantum
        self.reset_open()  # Pin the endpoint even on an idle/suspended PipeWire node.

    def silence(self):
        self._command("M")
