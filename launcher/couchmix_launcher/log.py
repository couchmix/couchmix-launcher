"""launcher.jsonl: one JSON object per line, timestamped with
CLOCK_MONOTONIC, the clock the supervisor, couchmix-input, the runner and
the bench all use. Written from the GUI and render threads.

Kept bounded like every service's log (the supervisor's JsonLog): past
max_bytes it becomes launcher.jsonl.1, replacing the last one, and a new
file starts."""

import json
import os
import threading
import time


LOG_MAX = 8 << 20


class Log:
    def __init__(self, results, max_bytes=LOG_MAX):
        os.makedirs(results, exist_ok=True)
        self.path, self.max_bytes = os.path.join(results, "launcher.jsonl"), max_bytes
        self.f = open(self.path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size
        self.lock = threading.Lock()

    def __call__(self, kind, t=None, **fields):
        # json.dumps writes ASCII, so the line's length is its size.
        line = json.dumps({"t": time.monotonic() if t is None else t, "kind": kind, **fields}) + "\n"
        with self.lock:
            if self.size and self.size + len(line) > self.max_bytes:
                self.f.close()
                try:
                    os.replace(self.path, self.path + ".1")
                except OSError:
                    pass
                self.f = open(self.path, "a", buffering=1)
                self.size = os.fstat(self.f.fileno()).st_size
            self.f.write(line)
            self.size += len(line)
