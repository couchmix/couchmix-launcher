"""Send foreground dev session events to the browser TV."""
from collections import deque
from contextvars import copy_context
import secrets
import threading


class DevEvents:
    def __init__(self, port, post):
        self.transport, self.post = port, post
        self.session = secrets.token_hex(16)
        self.lock = threading.Lock()
        self.lines = deque(maxlen=256)
        self.line_count = 0
        self.sent_lines = 0
        self.state_lock = threading.Lock()
        self.snapshot = [{"state": "idle"}]
        self.dirty = False
        self.reload_requested = False
        self.stop = threading.Event()
        self.thread = threading.Thread(target=copy_context().run, args=(self.poll,), daemon=True)

    def __enter__(self):
        if self.transport is not None:
            self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join()
        self.publish({"state": "idle"})

    def publish(self, event):
        if self.transport is None:
            return
        with self.state_lock:
            state = event["state"]
            previous = self.snapshot[0]
            self.snapshot = [{"state": "idle"} if state == "reloaded" else event]
            if state == "building" and previous["state"] in ("crashed", "build_error"):
                self.snapshot.insert(0, previous)
            if self.post(self.transport, "/_dev/build", event, self.session) is None:
                self.dirty = True

    def append_log(self, line):
        if self.transport is not None:
            with self.lock:
                self.lines.append(line[:1024])
                self.line_count += 1

    def take_reload(self):
        with self.lock:
            requested = self.reload_requested
            self.reload_requested = False
            return requested

    def accept_reload(self, reply):
        if reply.get("reload") is True:
            with self.lock:
                self.reload_requested = True

    def exchange(self):
        reply = self.post(self.transport, "/_dev/reload", {"follow": True}, self.session)
        if not isinstance(reply, dict):
            return
        self.accept_reload(reply)
        if reply.get("sync") or self.dirty:
            # Serialize recovery with foreground build events so an old
            # diagnostic cannot overwrite a newer successful reload.
            with self.state_lock:
                restored = self.post(self.transport, "/_dev/reload",
                                     {"follow": True, "snapshot": self.snapshot}, self.session)
                if not isinstance(restored, dict):
                    return
                self.accept_reload(restored)
                self.dirty = False
                reply = restored
        cursor = reply.get("next_line", self.sent_lines)
        if type(cursor) is not int or cursor < 0:
            return
        with self.lock:
            if cursor >= self.line_count:
                return
            first = self.line_count - len(self.lines)
            cursor = max(cursor, first)
            lines = list(self.lines)[cursor - first:]
        for i in range(0, len(lines), 32):
            event = {"state": "log", "lines": lines[i:i + 32]}
            if "next_line" in reply:
                event["start"] = cursor + i
            if self.stop.is_set() or self.post(self.transport, "/_dev/build", event, self.session) is None:
                break
            self.sent_lines = cursor + i + len(event["lines"])

    def poll(self):
        while not self.stop.is_set():
            self.exchange()
            self.stop.wait(.5)
