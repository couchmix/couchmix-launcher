"""Host side of a foreground dev session's optional Push to paired TV button."""
import http.client
import json
import os
import secrets
import shutil
import tempfile
import threading


class Attachment:
    def __init__(self, port, deploy, paired, digest, local_cover, log):
        self.port = port
        self.deploy, self.digest, self.local_cover, self.log = deploy, digest, local_cover, log
        self.paired = paired
        self.source = self.directory = self.sha = None
        self.token = secrets.token_hex(32)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.offer = None
        self.pending = None
        self.result = None
        self.thread = threading.Thread(target=self.run, daemon=True)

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
        if self.stop.is_set() or self.sha == sha:
            return False
        owned = directory is not None
        if not owned:
            directory = tempfile.mkdtemp(prefix="couchmix-viewer-")
            try:
                snapshot = os.path.join(directory, os.path.basename(src))
                shutil.copyfile(src, snapshot)
                shutil.copyfile(src + ".json", snapshot + ".json")
                cover = self.local_cover(src, src + ".json")
                if cover:
                    root = os.path.realpath(os.path.dirname(src))
                    dest = os.path.join(directory, os.path.relpath(cover[1], root))
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    shutil.copyfile(cover[1], dest)
                if self.digest(snapshot) != sha:
                    raise OSError("The built cart changed while copying it.")
                src = snapshot
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                self.sha = None
                with self.lock:
                    self.offer = self.pending = None
                raise
        if self.directory:
            shutil.rmtree(self.directory, ignore_errors=True)
        self.source, self.directory, self.sha = src, directory, sha
        # Previous requests refer to a particular successful build. Changing
        # the offer makes any delayed response about an earlier one harmless.
        with self.lock:
            self.offer = secrets.token_hex(16)
            self.pending = None
        return owned

    def service(self):
        with self.lock:
            request = self.pending
        if not request:
            return
        try:
            self.deploy(self.source, self.sha)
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
            client.request("POST", "/_dev/tv", json.dumps(state), headers={
                "Content-Type": "application/json", "X-Couchmix-Dev": self.token})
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
