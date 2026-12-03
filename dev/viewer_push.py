"""Send foreground dev session events and handle browser TV push requests."""
from collections import deque
from contextvars import copy_context
import http.client
import json
import os
import secrets
import shutil
import tempfile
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


class Attachment:
    def __init__(self, port, deploy, paired, digest, local_cover, log, *, host_key=None):
        self.host_key = host_key
        self.port = port
        self.deploy, self.digest, self.local_cover, self.log = deploy, digest, local_cover, log
        self.paired = paired
        self.source = self.directory = self.sha = None
        self.manage_missing_cover = False
        self.token = secrets.token_hex(32)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.offer = None
        self.pending = None
        self.result = None
        self.thread = threading.Thread(target=copy_context().run, args=(self.run,), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=3)
        if self.directory:
            shutil.rmtree(self.directory, ignore_errors=True)

    def remember(self, src, directory, sha):
        """Own the packer's private output until a newer successful build.
        A project can rewrite its own prepacked file, so copy and verify it."""
        if self.stop.is_set():
            return False
        owned = directory is not None
        if owned:
            # The private tree pack includes the current artwork, even when
            # the archive and manifest are byte-identical to the last build.
            self.manage_missing_cover = True
        elif self.sha == sha:
            self.refresh_cover(src, self.source)
            return False
        else:
            directory = tempfile.mkdtemp(prefix="couchmix-viewer-")
            try:
                snapshot = os.path.join(directory, os.path.basename(src))
                shutil.copyfile(src, snapshot)
                shutil.copyfile(src + ".json", snapshot + ".json")
                if self.digest(snapshot) != sha:
                    raise OSError("The built cart changed while copying it.")
                self.refresh_cover(src, snapshot)
                src = snapshot
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
        if self.directory:
            shutil.rmtree(self.directory, ignore_errors=True)
        self.source, self.directory, self.sha = src, directory, sha
        # The button pushes the most recent successful build when serviced.
        # A rebuild must preserve any click in flight across the host poll.
        with self.lock:
            if not self.offer:
                self.offer = secrets.token_hex(16)
        return owned

    def refresh_cover(self, src, snapshot):
        # Use the verified snapshot manifest to locate the live artwork. A
        # prepacked cart can arrive without a cover that lives only on the TV.
        cover = self.local_cover(src, snapshot + ".json")
        if not cover:
            previous = self.local_cover(snapshot, snapshot + ".json")
            if previous:
                os.unlink(previous[1])
            return
        root = os.path.realpath(os.path.dirname(src))
        dest = os.path.join(os.path.dirname(snapshot), os.path.relpath(cover[1], root))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with tempfile.TemporaryDirectory(dir=os.path.dirname(snapshot)) as stage:
            staged = os.path.join(stage, "cover")
            shutil.copyfile(cover[1], staged)
            os.replace(staged, dest)
        self.manage_missing_cover = True

    def service(self):
        with self.lock:
            request = self.pending
        if not request:
            return
        try:
            self.deploy(self.source, self.sha, self.manage_missing_cover)
        except (OSError, RuntimeError, ValueError) as error:
            self.log(str(error))
            ok = False
        else:
            ok = True
        self.log("Pushed the built cart to the paired TV." if ok else "Push to paired TV failed.")
        with self.lock:
            self.result = {"id": request, "ok": ok}
            self.pending = None
            self.offer = secrets.token_hex(16)

    def exchange(self, state):
        # Fixed numeric loopback, direct connection, no proxies or redirects.
        # The only data a viewer can send back is the host's own offer.
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
        try:
            headers = {"Content-Type": "application/json", "X-Couchmix-Dev": self.token}
            if self.host_key:
                headers["X-Couchmix-Host"] = self.host_key
            client.request("POST", "/_dev/tv", json.dumps(state), headers=headers)
            response = client.getresponse()
            payload = response.read(257)
            if response.status == 200 and len(payload) <= 256:
                return json.loads(payload)
        finally:
            client.close()

    def run(self):
        while not self.stop.is_set():
            if not self.paired():
                with self.lock:
                    self.offer = self.pending = None
                self.stop.set()
                self.log("The selected TV pairing changed. Push to paired TV is detached.")
                break
            with self.lock:
                state = {"offer": self.offer, "result": self.result}
            try:
                response = self.exchange(state)
                with self.lock:
                    if self.offer and self.offer == state["offer"] and response == {"push": self.offer}:
                        self.pending = self.offer
            except (OSError, http.client.HTTPException, ValueError):
                pass  # An SSH forward or viewer can come back during the session.
            self.stop.wait(.5)
        try:
            self.exchange({"close": True})
        except (OSError, http.client.HTTPException, ValueError):
            pass
