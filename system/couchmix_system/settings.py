"""~/couchmix/settings.json: what the player chose, kept across restarts.

  {"display": {"overrides": {"<EDID name>": "1280x720@60000"}},
   "sound": {"volume": 80, "muted": false}}

Written atomically: a temporary file next to it, fsynced, renamed over it,
and the directory fsynced. On a thread of its own, because an fsync can
wait tens of seconds behind a download's writeback on the SD card
(milestone 003), and the service's loop answers the launcher. Saves that
pile up while one is written collapse into the latest.
"""

import copy
import json
import os
import threading

DEFAULTS = {"display": {"overrides": {}}, "sound": {"volume": 80, "muted": False}}


def load(path, log=None):
    """The settings, with defaults for whatever the file lacks or has
    wrong. A missing or unreadable file is all defaults; one that's there
    but unreadable is logged, as the next save replaces it."""
    data = copy.deepcopy(DEFAULTS)
    try:
        with open(path) as f:
            saved = json.load(f)
    except FileNotFoundError:
        return data
    except (OSError, ValueError) as e:
        if log:
            log("settings_unreadable", error=str(e)[:300])
        return data
    if not isinstance(saved, dict):
        if log:
            log("settings_unreadable", error=f"not an object: {type(saved).__name__}")
        return data
    over = (saved.get("display") or {}).get("overrides") if isinstance(saved.get("display"), dict) else None
    if isinstance(over, dict):
        data["display"]["overrides"] = {str(k): v for k, v in over.items() if isinstance(v, str)}
    sound = saved.get("sound") if isinstance(saved.get("sound"), dict) else {}
    vol = sound.get("volume")
    if isinstance(vol, (int, float)) and not isinstance(vol, bool) and 0 <= vol <= 100:
        data["sound"]["volume"] = int(round(vol / 5)) * 5
    if isinstance(sound.get("muted"), bool):
        data["sound"]["muted"] = sound["muted"]
    return data


def write_atomically(path, text):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        # A full disk, say: the old file is as it was, and no half-written
        # copy is left taking up room.
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Settings:
    def __init__(self, path, log):
        self.path, self.log = path, log
        self.data = load(path, log)
        self.cv = threading.Condition()
        self.pending = None  # the text to write next
        self.busy = False
        threading.Thread(target=self.writer, daemon=True).start()

    def save(self):
        with self.cv:
            self.pending = json.dumps(self.data, indent=2, sort_keys=True) + "\n"
            self.cv.notify_all()

    def writer(self):
        while True:
            with self.cv:
                while self.pending is None:
                    self.cv.wait()
                text, self.pending, self.busy = self.pending, None, True
            try:
                write_atomically(self.path, text)
            except OSError as e:
                self.log("settings_error", error=str(e))
            with self.cv:
                self.busy = False
                self.cv.notify_all()

    def flush(self, timeout=10.0):
        """Wait until what was saved is on disk (before a restart)."""
        with self.cv:
            return self.cv.wait_for(lambda: self.pending is None and not self.busy, timeout)
