#!/usr/bin/env python3
"""The console's mDNS record: announce.py's Announcer, with a pretend
publisher (a Python process that writes down its arguments and every line
it's sent, and prints the published line mdns.py would), read through a
real selector and through its thread; its death and the backoff, the TXT
sent only when it changes, close. And mdns.py's own handling of avahi's
states (Record, serve, its stdin), against a pretend avahi: no D-Bus.

Standard library only:

  python3 -m unittest tests.test_announce      (from system/)
"""

import asyncio
import contextlib
import io
import json
import os
import selectors
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_system import announce, mdns  # noqa: E402
from couchmix_system.announce import Announcer, instance_name, record_txt  # noqa: E402

ID = "21a43c32dcb2"
# Writes its arguments, then each line it's sent, to argv[1], as mdns.py
# --stdin would take them in; says published as mdns.py does.
PUBLISHER = r"""
import json, sys
log = open(sys.argv[1], "a")
log.write(json.dumps({"argv": sys.argv[2:]}) + "\n"); log.flush()
name = sys.argv[sys.argv.index("-s") + 1]
print("published\t" + name + "\tcouchmix-2.local", flush=True)
for line in sys.stdin:
    log.write(line); log.flush()
log.write(json.dumps({"eof": True}) + "\n")
"""
# mdns.py on a console without avahi.
NO_AVAHI = ("import sys; print('mdns.py: org.freedesktop.DBus.Error.ServiceUnknown: "
            "The name org.freedesktop.Avahi was not provided', file=sys.stderr); sys.exit(1)")


def wait_for(pred, timeout=5.0, what="it"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError(f"waited {timeout} s for {what}")


class Base(unittest.TestCase):
    threaded = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="announce-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "publisher")
        self.timers = []
        self.logged = []
        self.news = threading.Event()
        self.sel = None if self.threaded else selectors.DefaultSelector()

    def make(self, script=PUBLISHER, **kw):
        a = Announcer(lambda kind, **f: self.logged.append({"kind": kind, **f}),
                      lambda s, fn: self.timers.append((s, fn)),
                      publish=[sys.executable, "-c", script, self.path], sel=self.sel, changed=self.news.set, **kw)
        self.addCleanup(a.close)
        return a

    def pump(self, a, pred, what="it"):
        """The loop's turns until pred(): the selector's, or the thread's
        news taken in by wire()."""
        deadline = time.monotonic() + 5
        while not pred():
            if time.monotonic() > deadline:
                raise AssertionError(f"waited for {what}; wire {a.wire()}")
            if self.sel is not None:
                for key, mask in self.sel.select(0.05):
                    kind, fn = key.data
                    self.assertEqual(kind, "dev")
                    fn(mask)
            else:
                self.news.wait(0.05)
                self.news.clear()
                a.wire()

    def got(self):
        """What the publishers were started with and sent, in order."""
        try:
            with open(self.path) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def fire(self):
        s, fn = self.timers.pop(0)
        fn()
        return s


class Record(Base):
    def test_names_and_txt(self):
        self.assertEqual(instance_name(ID), "Couchmix 21a4")
        self.assertEqual(instance_name(None), "Couchmix")
        self.assertEqual(record_txt(ID, "dev"), ["txtvers=1", f"id={ID}", "state=dev"])
        self.assertEqual(record_txt(None, "setup"), ["txtvers=1", "state=setup"], "no id before a machine-id")
        self.assertEqual(record_txt(ID, "nonsense"), ["txtvers=1", f"id={ID}", "state=off"])

    def test_published(self):
        a = self.make()
        self.assertEqual(a.wire(), {"advertised": False, "name": None, "host": None, "error": None})
        a.update(ID, "dev")
        self.pump(a, lambda: a.wire()["advertised"], "published")
        self.assertEqual(a.wire(), {"advertised": True, "name": "Couchmix 21a4", "host": "couchmix-2.local",
                                    "error": None})
        self.assertTrue(self.news.is_set() or self.threaded, "changed() told")
        self.assertEqual(self.got()[0]["argv"], ["--stdin", "-s", "Couchmix 21a4", "_couchmix._tcp", "7979",
                                                 "txtvers=1", f"id={ID}", "state=dev"])
        self.assertEqual([e for e in self.logged if e["kind"] == "announce"],
                         [{"kind": "announce", "ok": True, "name": "Couchmix 21a4", "host": "couchmix-2.local"}])

    def test_txt_only_when_it_changes(self):
        a = self.make()
        for _ in range(5):
            a.update(ID, "dev")
        self.pump(a, lambda: a.wire()["advertised"])
        for _ in range(5):
            a.update(ID, "dev")
        a.update(ID, "off")
        a.update(ID, "off")
        a.update(ID, "dev")
        wait_for(lambda: len(self.got()) == 3, what="two TXT lines")
        time.sleep(0.1)
        self.assertEqual(self.got()[1:], [{"txt": ["txtvers=1", f"id={ID}", "state=off"]},
                                          {"txt": ["txtvers=1", f"id={ID}", "state=dev"]}])
        self.assertEqual(sum("argv" in g for g in self.got()), 1, "one publisher, never started over")

    def test_close_withdraws_and_is_idempotent(self):
        a = self.make()
        a.update(ID, "dev")
        self.pump(a, lambda: a.wire()["advertised"])
        p = a.proc
        a.close()
        self.assertIsNotNone(p.poll(), "the publisher's gone")
        self.assertEqual(self.got()[-1], {"eof": True}, "by stdin's end: mdns.py frees the group")
        self.assertFalse(a.wire()["advertised"])
        a.close()
        a.update(ID, "off")
        self.assertIsNone(a.proc, "nothing started after close")
        self.assertEqual(self.timers, [])

    def test_a_dead_publisher_is_started_again(self):
        a = self.make()
        a.update(ID, "dev")
        self.pump(a, lambda: a.wire()["advertised"])
        a.proc.kill()
        self.pump(a, lambda: not a.wire()["advertised"], "the death seen")
        self.assertEqual(a.wire()["error"], "mdns.py exited -9")
        self.assertEqual([s for s, _ in self.timers], [1.0])
        a.update(ID, "off")  # while it waits: nothing started yet
        self.assertIsNone(a.proc)
        self.assertEqual(self.fire(), 1.0)
        self.pump(a, lambda: a.wire()["advertised"], "published again")
        self.assertEqual(self.got()[-1]["argv"][-1], "state=off", "with the TXT wanted now")
        self.assertIsNone(a.wire()["error"])
        a.proc.kill()
        self.pump(a, lambda: not a.wire()["advertised"])
        self.assertEqual([s for s, _ in self.timers], [1.0], "the backoff started over once it was out")

    def test_no_avahi_backs_off_quietly(self):
        a = self.make(script=NO_AVAHI)
        a.update(ID, "dev")
        waits = []
        for _ in range(9):
            self.pump(a, lambda: self.timers, "the end seen")
            self.assertIn("ServiceUnknown", a.wire()["error"])
            self.assertFalse(a.wire()["advertised"])
            waits.append(self.fire())
        self.assertEqual(waits, [1, 2, 4, 8, 16, 32, 60, 60, 60])
        fails = [e for e in self.logged if e["kind"] == "announce"]
        self.assertEqual(len(fails), 1, "one line, not one a try")
        self.assertEqual((fails[0]["ok"], fails[0]["retry_s"]), (False, 1.0))

    def test_a_new_id_is_a_new_record(self):
        a = self.make()
        a.update(None, "setup")
        self.pump(a, lambda: a.wire()["advertised"])
        self.assertEqual(a.wire()["name"], "Couchmix")
        a.update(ID, "setup")
        self.pump(a, lambda: a.wire()["name"] == "Couchmix 21a4", "the new name")
        argvs = [g["argv"] for g in self.got() if "argv" in g]
        self.assertEqual([v[2] for v in argvs], ["Couchmix", "Couchmix 21a4"])
        self.assertNotIn(f"id={ID}", argvs[0])

    def test_spawn_failing(self):
        def spawn(*a, **kw):
            raise FileNotFoundError(2, "No such file or directory: 'python3'")
        a = self.make(spawn=spawn)
        a.update(ID, "dev")
        self.assertIn("No such file", a.wire()["error"])
        waits = [self.fire() for _ in range(8)]
        self.assertEqual(waits, [1, 2, 4, 8, 16, 32, 60, 60])
        self.assertEqual(len(self.logged), 1)


class Threaded(Record):
    """The same, read by a thread rather than the service's selector."""
    threaded = True


class FakeAvahi:
    """avahi's D-Bus API, as Record calls it."""

    def __init__(self, state=mdns.S_RUNNING, host="couchmix.local", taken=(), fail=()):
        self.state, self.host, self.taken, self.fail = state, host, set(taken), set(fail)
        self.calls = []

    async def __call__(self, path, iface, member, sig="", body=()):
        self.calls.append((member, list(body)))
        if member in self.fail:
            raise RuntimeError(f"org.freedesktop.Avahi.BadStateError: {member}")
        if member == "EntryGroupNew":
            return ["/Client1/EntryGroup1"]
        if member == "GetState":
            return [self.state]
        if member == "GetHostNameFqdn":
            return [self.host]
        if member == "GetAlternativeServiceName":
            name, _, n = body[0].partition(" #")
            return [f"{name} #{int(n or 1) + 1}"]
        if member == "AddService" and body[3] in self.taken:
            raise RuntimeError("org.freedesktop.Avahi.CollisionError: Local name collision")
        return []

    def members(self):
        return [m for m, _ in self.calls]

    def added(self):
        return [(b[3], [t.decode() for t in b[8]]) for m, b in self.calls if m == "AddService"]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Mdns(unittest.TestCase):
    TXT = ["txtvers=1", f"id={ID}", "state=dev"]

    def run_events(self, avahi, events, clock=None, between=None):
        """serve() over events (each a (kind, value), or a callable run
        there, on the loop); the lines it printed, and how it ended
        (None for a stop, else the error)."""
        out = []
        rec = mdns.Record(avahi, "Couchmix 21a4", "_couchmix._tcp", 7979, self.TXT, out.append,
                          clock=clock or Clock())

        async def go():
            q = asyncio.Queue()
            task = asyncio.ensure_future(mdns.serve(rec, q))
            for ev in events:
                await asyncio.sleep(0)
                if callable(ev):
                    ev()
                else:
                    q.put_nowait(ev)
                for _ in range(5):
                    await asyncio.sleep(0)
            q.put_nowait(("stop", None))
            try:
                await task
            except RuntimeError as e:
                return str(e)
            return None
        with contextlib.redirect_stderr(io.StringIO()):  # its collision lines
            return out, asyncio.run(go()), rec

    def test_published_once_established(self):
        av = FakeAvahi()
        out, end, _ = self.run_events(av, [("group", mdns.REGISTERING)])
        self.assertEqual((out, end), ([], None), "not at Commit, nor while probing")
        self.assertEqual(av.added(), [("Couchmix 21a4", self.TXT)])
        self.assertEqual(av.members()[:4], ["EntryGroupNew", "GetState", "AddService", "Commit"])
        out, end, _ = self.run_events(FakeAvahi(), [("group", mdns.REGISTERING), ("group", mdns.ESTABLISHED)])
        self.assertEqual(out, ["published\tCouchmix 21a4\tcouchmix.local"])

    def test_waits_for_avahi_to_run(self):
        av = FakeAvahi(state=mdns.S_REGISTERING)
        out, _, _ = self.run_events(av, [("server", mdns.S_RUNNING), ("group", mdns.ESTABLISHED)])
        self.assertEqual(av.added(), [("Couchmix 21a4", self.TXT)])
        self.assertEqual(out, ["published\tCouchmix 21a4\tcouchmix.local"])

    def test_txt_updated_in_place(self):
        av = FakeAvahi()
        off = ["txtvers=1", f"id={ID}", "state=off"]
        out, _, _ = self.run_events(av, [("group", mdns.ESTABLISHED), ("txt", list(self.TXT)), ("txt", off)])
        updates = [b for m, b in av.calls if m == "UpdateServiceTxt"]
        self.assertEqual(len(updates), 1, "the same TXT isn't sent again")
        self.assertEqual((updates[0][3], [t.decode() for t in updates[0][6]]), ("Couchmix 21a4", off))
        self.assertNotIn("Reset", av.members(), "no withdraw, no probing again")
        self.assertEqual(len(out), 1)

    def test_txt_update_refused_puts_it_in_again(self):
        av = FakeAvahi(fail={"UpdateServiceTxt"})
        off = ["txtvers=1", f"id={ID}", "state=off"]
        self.run_events(av, [("group", mdns.ESTABLISHED), ("txt", off)])
        self.assertEqual(av.added()[-1], ("Couchmix 21a4", off))
        self.assertIn("Reset", av.members())

    def test_txt_before_avahi_runs_goes_in_with_the_add(self):
        av = FakeAvahi(state=mdns.S_REGISTERING)
        off = ["txtvers=1", f"id={ID}", "state=off"]
        self.run_events(av, [("txt", off), ("server", mdns.S_RUNNING)])
        self.assertEqual(av.added(), [("Couchmix 21a4", off)])
        self.assertNotIn("UpdateServiceTxt", av.members())

    def test_a_collision_takes_the_next_name(self):
        av = FakeAvahi()
        out, end, rec = self.run_events(av, [("group", mdns.ESTABLISHED), ("group", mdns.COLLISION),
                                             ("group", mdns.ESTABLISHED)])
        self.assertIsNone(end)
        self.assertEqual([n for n, _ in av.added()], ["Couchmix 21a4", "Couchmix 21a4 #2"])
        self.assertEqual(out, ["published\tCouchmix 21a4\tcouchmix.local",
                               "published\tCouchmix 21a4 #2\tcouchmix.local"])

    def test_a_name_taken_here_already(self):
        av = FakeAvahi(taken={"Couchmix 21a4"})
        out, _, _ = self.run_events(av, [("group", mdns.ESTABLISHED)])
        self.assertEqual(out, ["published\tCouchmix 21a4 #2\tcouchmix.local"])

    def test_renames_run_out_unless_a_name_held(self):
        collisions = [("group", mdns.COLLISION)] * (mdns.RENAMES_MAX + 1)
        _, end, _ = self.run_events(FakeAvahi(), collisions)
        self.assertIn("collisions", end)
        # Each name held a minute before the next collision: never runs out.
        clock = Clock()

        def later():
            clock.t += mdns.RENAMES_RESET_S
        events = []
        for _ in range(mdns.RENAMES_MAX * 3):
            events += [("group", mdns.ESTABLISHED), later, ("group", mdns.COLLISION)]
        _, end, rec = self.run_events(FakeAvahi(), events, clock=clock)
        self.assertIsNone(end)
        self.assertEqual(rec.renames, 1)

    def test_a_host_name_collision_puts_it_in_again(self):
        av = FakeAvahi()

        def renamed():
            av.host = "couchmix-2.local"
        out, end, _ = self.run_events(av, [("group", mdns.ESTABLISHED), ("server", mdns.S_COLLISION), renamed,
                                           ("server", mdns.S_REGISTERING), ("server", mdns.S_RUNNING),
                                           ("group", mdns.ESTABLISHED)])
        self.assertIsNone(end)
        self.assertEqual(av.members().count("Reset"), 1)
        self.assertEqual([n for n, _ in av.added()], ["Couchmix 21a4", "Couchmix 21a4"])
        self.assertEqual(out, ["published\tCouchmix 21a4\tcouchmix.local",
                               "published\tCouchmix 21a4\tcouchmix-2.local"], "the SRV's new host")
        # RUNNING without a collision before it: left alone.
        av = FakeAvahi()
        self.run_events(av, [("group", mdns.ESTABLISHED), ("server", mdns.S_RUNNING)])
        self.assertNotIn("Reset", av.members())

    def test_avahi_leaving_or_failing_ends_it(self):
        _, end, _ = self.run_events(FakeAvahi(), [("group", mdns.ESTABLISHED), ("gone", None)])
        self.assertEqual(end, "avahi left the bus")
        _, end, _ = self.run_events(FakeAvahi(), [("group", mdns.FAILURE)])
        self.assertEqual(end, "avahi gave up on the record")
        _, end, _ = self.run_events(FakeAvahi(fail={"EntryGroupNew"}), [])
        self.assertIn("BadState", end)

    def test_txt_lines(self):
        self.assertEqual(mdns.parse_txt(b'{"txt": ["txtvers=1", "state=dev"]}'), ["txtvers=1", "state=dev"])
        for bad in (b"", b"{", b"[]", b'{"txt": "a=b"}', b'{"txt": [1]}', b'{"txt": [""]}',
                    json.dumps({"txt": ["x" * 256]}).encode(), b"\xff"):
            self.assertIsNone(mdns.parse_txt(bad), bad)

    def test_stdin(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)

        async def go():
            q = asyncio.Queue()
            mdns.StdinLines(asyncio.get_running_loop(), q, fd=r)
            os.write(w, b'{"txt": ["a=1"]}\nnot json\n\n{"txt": ["a')
            os.write(w, b'=2"]}\n')
            os.close(w)
            got = []
            while not got or got[-1][0] != "stop":
                got.append(await asyncio.wait_for(q.get(), 2))
            return got
        with contextlib.redirect_stderr(io.StringIO()):
            got = asyncio.run(go())
        self.assertEqual(got, [("txt", ["a=1"]), ("txt", ["a=2"]), ("stop", None)])

    def test_usage(self):
        for argv in ([], ["-s", "x", "_t._tcp"], ["-s", "x", "_t._tcp", "0"], ["-s", "x", "_t._tcp", "http"],
                     ["--stdin"], ["-x", "x", "_t._tcp", "7979"]):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(mdns.main(argv), 2, argv)

    def test_end_to_end_without_avahi(self):
        """The real mdns.py with no avahi to talk to: an error and exit 1,
        which Announcer takes as a dead publisher."""
        env = dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS="unix:path=/nonexistent/bus")
        r = subprocess.run([sys.executable, mdns.__file__, "--stdin", "-s", "Couchmix", "_couchmix._tcp", "7979"],
                           input="", capture_output=True, text=True, timeout=20, env=env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertTrue(r.stderr.startswith("mdns.py: "), r.stderr)
        self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()
