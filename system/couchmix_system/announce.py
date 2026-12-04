"""The console's own mDNS record, always out: a _couchmix._tcp service on
the pairing port (7979), on every interface, that couchmix-dev find looks
for. It's what lets an agent on a computer find a console nobody has told
it the address of.

  instance  "Couchmix 21a4" (the id's first four), or "Couchmix" with no id
  TXT       txtvers=1, id=<the console's id, info.console_id>,
            state=dev | setup | off (developer mode on and pairing
            listening, the first-time setup's too; else first-time setup;
            else developer mode off)

Nothing else goes in the TXT: anyone on the network can read it, and
anyone can answer with a record of their own, so what couchmix-dev trusts
(versions, the board, the user) it reads over SSH, after the host key
check.

It's put out at couchmix-system's start, whatever the network: avahi
announces it on each interface as an address comes up, so there's no
network hook. mdns.py does the work, through avahi's D-Bus API, with
--stdin: a TXT that changes (the state) goes to it as a line, applied with
UpdateServiceTxt, rather than the record withdrawn and probed for again;
its stdin's end withdraws it, so the record goes with this service however
that ends. It prints a line once avahi has the record out, with avahi's
host name (couchmix.local, or couchmix-2.local when another host had that),
which wire() passes on.

A publisher that ends (avahi restarted, or not there at all, or no
dbus-fast) is started again, 1 s after, then 2, 4 ... and every 60 s, and
a failure is logged once until it's a different one or the record is out
again, so a console without avahi keeps trying, slowly and quietly.

The publisher's output is read on the service's loop when it's given the
loop's selector (sel): registered as ("dev", fn), which the loop calls
with the event mask. Without one, a thread reads it, and what it read is
taken in on the loop at the next update() or wire(); changed(), if
given, is called (on that thread, then) when there's something to take
in, as the network's is.
"""

import json
import os
import queue
import selectors
import subprocess
import sys
import threading
import time

SERVICE_TYPE = "_couchmix._tcp"
PORT = 7979  # devmode.PORT, the pairing listener's
STATES = ("setup", "off", "dev")
PUBLISH = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "mdns.py")]
RETRY_S = (1.0, 60.0)  # a dead publisher started again after the first, doubling up to the second
STOP_S = 2.0  # a publisher given this long to withdraw, at each step of stopping it
ERROR_MAX = 200


def instance_name(console_id):
    return f"Couchmix {console_id[:4]}" if console_id else "Couchmix"


def record_txt(console_id, state):
    """The TXT strings, in order. No id before systemd has a machine-id."""
    return ["txtvers=1", *([f"id={console_id}"] if console_id else []),
            f"state={state if state in STATES else 'off'}"]


class Announcer:
    """The record and its publisher. Lives on the service's loop:
    after(s, fn) its timers, log(event, **kw) its log."""

    def __init__(self, log, after, publish=None, port=PORT, spawn=subprocess.Popen, clock=time.monotonic,
                 sel=None, changed=None):
        self.log, self.after, self.port, self.spawn, self.clock = log, after, port, spawn, clock
        self.publish = list(publish or PUBLISH)
        self.sel = sel
        self.changed = changed or (lambda: None)
        self.want = None  # (console_id, state), as last asked
        self.proc = None
        self.gen = 0  # one more per publisher started: what an old one's reader says is ignored
        self.started_name = None
        self.sent = None  # the TXT the publisher has
        self.buf = b""  # a line not yet ended (the selector's reading)
        self.lines = queue.Queue()  # (gen, line | None at the end), from the reader thread
        self.last_line = None  # the publisher's last line that wasn't "published": its error, if it ends
        self.advertised = False
        self.name = self.host = self.error = None
        self.logged_error = None
        self.retry = RETRY_S[0]
        self.due = False  # a start waiting on its timer
        self.closed = False

    # ── what the service calls ──
    def update(self, console_id, state):
        """The record as it should be now: the publisher started if it isn't
        (and isn't waiting to be), else the TXT sent if it's changed."""
        if self.closed:
            return
        self.want = (console_id, state)
        self.take_in()
        if self.proc is None:
            if not self.due:
                self.start()
            return
        if instance_name(console_id) != self.started_name:
            self.stop_proc()  # a new id (a machine-id made since): a new name, so a new record
            self.start()
            return
        txt = record_txt(console_id, state)
        if txt != self.sent:
            self.send(txt)

    def wire(self):
        self.take_in()
        return {"advertised": self.advertised, "name": self.name, "host": self.host, "error": self.error}

    def close(self):
        """The record withdrawn and the publisher gone. Idempotent."""
        self.closed = True
        self.stop_proc()

    # ── the publisher ──
    def start(self):
        console_id, state = self.want
        name, txt = instance_name(console_id), record_txt(console_id, state)
        argv = [*self.publish, "--stdin", "-s", name, SERVICE_TYPE, str(self.port), *txt]
        self.gen += 1
        self.last_line, self.buf = None, b""
        try:
            p = self.spawn(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError as e:
            return self.ended(str(e))
        self.proc, self.started_name, self.sent = p, name, txt
        if self.sel is not None:
            os.set_blocking(p.stdout.fileno(), False)
            self.sel.register(p.stdout, selectors.EVENT_READ, ("dev", self.io))
        else:
            threading.Thread(target=self.read, args=(p.stdout, self.gen), name="announce", daemon=True).start()

    def send(self, txt):
        try:
            self.proc.stdin.write((json.dumps({"txt": txt}) + "\n").encode())
            self.proc.stdin.flush()
        except (OSError, ValueError):
            return  # it's ending: its end is read, and the next one starts with the TXT wanted then
        self.sent = txt

    def io(self, mask):
        """The publisher's stdout, readable (the selector's)."""
        p = self.proc
        if p is None:
            return
        try:
            data = os.read(p.stdout.fileno(), 65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            return self.reap()
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            self.line(line.decode("utf-8", "replace"))
        self.buf = self.buf[-4096:]

    def read(self, stdout, gen):
        """The reader thread's: lines, then None at the end."""
        try:
            for raw in stdout:
                self.lines.put((gen, raw.decode("utf-8", "replace").rstrip("\n")))
                self.changed()
        except (OSError, ValueError):
            pass
        try:
            stdout.close()
        except OSError:
            pass
        self.lines.put((gen, None))
        self.changed()

    def take_in(self):
        """What the reader thread read, on the loop."""
        while True:
            try:
                gen, line = self.lines.get_nowait()
            except queue.Empty:
                return
            if gen != self.gen or self.proc is None:
                continue  # an old publisher's
            if line is None:
                self.reap()
            else:
                self.line(line)

    def line(self, line):
        line = line.rstrip("\r")
        if line.startswith("published\t"):
            parts = line.split("\t")
            name, host = (parts + ["", ""])[1:3]
            self.advertised, self.name, self.host, self.error = True, name or None, host or None, None
            self.retry = RETRY_S[0]
            self.logged_error = None
            self.log("announce", ok=True, name=self.name, host=self.host)
            self.changed()
        elif line.strip():
            self.last_line = line.strip()[:ERROR_MAX]

    def reap(self):
        """The publisher's output ended: it has, or is about to."""
        p = self.proc
        self.detach()
        try:
            rc = p.wait(STOP_S)
        except subprocess.TimeoutExpired:
            p.kill()
            rc = p.wait()
        self.ended(self.last_line or f"mdns.py exited {rc}")

    def ended(self, error):
        """No publisher: start one again after the next wait."""
        self.proc = None
        self.advertised, self.name, self.host, self.error = False, None, None, error
        if error != self.logged_error:
            self.log("announce", ok=False, error=error, retry_s=self.retry)
            self.logged_error = error
        self.due = True
        self.after(self.retry, self.due_now)
        self.retry = min(RETRY_S[1], self.retry * 2)
        self.changed()

    def due_now(self):
        self.due = False
        if not self.closed and self.proc is None and self.want is not None:
            self.start()

    def detach(self):
        p = self.proc
        if p is None:
            return
        if self.sel is not None:
            try:
                self.sel.unregister(p.stdout)
            except (KeyError, ValueError):
                pass
        # The reader thread closes stdout itself, at its end: closing it
        # under a read in another thread can hang.
        for f in (p.stdin, p.stdout) if self.sel is not None else (p.stdin,):
            try:
                f.close()
            except OSError:
                pass

    def stop_proc(self):
        """Withdrawn: stdin's end first (mdns.py frees the group), then
        SIGTERM, then SIGKILL."""
        p = self.proc
        if p is None:
            return
        self.gen += 1  # what its reader says from here is stale
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(STOP_S)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(STOP_S)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        self.detach()
        self.proc = None
        self.advertised, self.name, self.host = False, None, None
