"""launcher.jsonl: one JSON object per line, timestamped with
CLOCK_MONOTONIC, the clock the supervisor, couchmix-input, the runner and
the bench all use. Written from the GUI and render threads."""

import json
import os
import threading
import time


class Log:
    def __init__(self, results):
        os.makedirs(results, exist_ok=True)
        self.f = open(os.path.join(results, "launcher.jsonl"), "a", buffering=1)
        self.lock = threading.Lock()

    def __call__(self, kind, t=None, **fields):
        line = json.dumps({"t": time.monotonic() if t is None else t, "kind": kind, **fields}) + "\n"
        with self.lock:
            self.f.write(line)
