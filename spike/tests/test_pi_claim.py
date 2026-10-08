#!/usr/bin/env python3
"""The Pi's claim (pi/claim.py, pi/claim.sh) and the tools that wait for it
(pi/deploy.sh, launcher/deploy.sh, system/deploy.sh, pi/run-milestone.sh,
bench/couchmix_bench.py, bench/soak.py, bench/cart_sweep.py),
with no Pi: a fake ssh runs claim.py's commands here, against a claim in a
temporary home, and notes the rest without running them; a fake rsync only
notes that it ran.

Standard library only:  python3 tests/test_pi_claim.py   (from spike/)
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

SPIKE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(SPIKE, "bench"))
sys.path.insert(0, os.path.join(SPIKE, "pi"))

import claim  # noqa: E402
import cart_sweep  # noqa: E402
import couchmix_bench  # noqa: E402
import soak  # noqa: E402

CLAIM_SH = os.path.join(SPIKE, "pi", "claim.sh")
DEPLOY_SH = os.path.join(SPIKE, "pi", "deploy.sh")
LAUNCHER_DEPLOY_SH = os.path.join(os.path.dirname(SPIKE), "launcher", "deploy.sh")
SYSTEM_DEPLOY_SH = os.path.join(os.path.dirname(SPIKE), "system", "deploy.sh")
RUN_MILESTONE_SH = os.path.join(SPIKE, "pi", "run-milestone.sh")

FAKE_SSH = """#!/bin/sh
printf 'ssh %s\\n' "$*" >> "$FAKE_LOG"
while [ $# -gt 0 ]; do
  case $1 in -*) shift ;; *) break ;; esac
done
shift
case "$*" in
  "python3 -"*) cd "$FAKE_HOME" && HOME="$FAKE_HOME" exec sh -c "$*" ;;
esac
"""
FAKE_RSYNC = """#!/bin/sh
printf 'rsync %s\\n' "$*" >> "$FAKE_LOG"
"""


class Home(unittest.TestCase):
    """A temporary home with ~/couchmix, as on the Pi, and HOME pointing at
    it; COUCHMIX_WHO unset."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        os.makedirs(os.path.join(self.home, "couchmix"))
        self.path = os.path.join(self.home, "couchmix", "claim.json")
        env = mock.patch.dict(os.environ, {"HOME": self.home})
        env.start()
        os.environ.pop("COUCHMIX_WHO", None)
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def put(self, who, what="soak", left=600.0, since=None):
        c = {"who": who, "what": what, "until": time.time() + left}
        if since is not None:
            c["since"] = since
        claim.write(self.path, c)  # renamed into place, as claim.py does: a reader never sees half

    def stored(self):
        with open(self.path) as f:
            return json.load(f)


class Claim(Home):
    def test_no_claim_is_free(self):
        lines = []
        self.assertIsNone(claim.holder())
        self.assertTrue(claim.wait_turn("me", log=lines.append))
        self.assertEqual(lines, [])

    def test_take_writes_who_what_until(self):
        t = time.time()
        ok, c = claim.try_take("session-a", "deploy and bench", 30)
        self.assertTrue(ok)
        s = self.stored()
        self.assertEqual((s["who"], s["what"]), ("session-a", "deploy and bench"))
        self.assertAlmostEqual(s["until"], t + 1800, delta=2)
        self.assertIsInstance(s["until"], int)
        self.assertAlmostEqual(s["since"], t, delta=2)
        self.assertEqual(c, s)

    def test_someone_elses_claim_stops_others_and_says_who_and_what(self):
        self.put("session-b", "8 h soak")
        self.assertFalse(claim.try_take("session-a", "bench", 10)[0])
        self.assertEqual(self.stored()["who"], "session-b")
        lines = []
        self.assertFalse(claim.wait_turn("session-a", no_wait=True, log=lines.append))
        self.assertEqual(len(lines), 1)
        self.assertIn("'session-b'", lines[0])
        self.assertIn("'8 h soak'", lines[0])
        self.assertNotIn("If that's you", lines[0])
        lines.clear()
        self.assertFalse(claim.wait_turn(None, no_wait=True, log=lines.append))
        self.assertIn("If that's you, pass your name (--who", lines[0])

    def test_own_claim_lets_you_through_and_renews(self):
        self.put("session-a", "bench", left=60, since=1000)
        self.assertTrue(claim.wait_turn("session-a", no_wait=True, log=self.fail))
        ok, c = claim.try_take("session-a", "soak", 120)
        self.assertTrue(ok)
        self.assertEqual((c["what"], c["since"]), ("soak", 1000))
        self.assertAlmostEqual(c["until"], time.time() + 7200, delta=2)

    def test_expired_claim_is_ignored(self):
        self.put("session-b", left=-1)
        self.assertIsNone(claim.holder())
        self.assertTrue(claim.wait_turn(None, no_wait=True, log=self.fail))
        ok, c = claim.try_take("session-a", "bench", 5)
        self.assertTrue(ok)
        self.assertEqual(c["who"], "session-a")
        self.assertAlmostEqual(c["since"], time.time(), delta=2)

    def test_a_file_that_isnt_a_claim_counts_as_none(self):
        for body in ("{not json", "[]", '{"who": "x"}', '{"who": "x", "until": "soon"}'):
            with open(self.path, "w") as f:
                f.write(body)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertIsNone(claim.holder())
                self.assertTrue(claim.try_take("me", "bench", 1)[0], body)
            self.assertIn("not a claim", err.getvalue())

    def test_waits_until_the_claim_runs_out(self):
        self.put("session-b", left=0.4)
        lines = []
        t = time.monotonic()
        self.assertTrue(claim.wait_turn("session-a", log=lines.append, poll=0.05))
        self.assertGreater(time.monotonic() - t, 0.3)
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("Waiting; --no-wait gives up instead.", lines[0])
        self.assertEqual(lines[1], "The Pi's claim is gone; going on.")

    def test_waits_until_it_is_released_and_says_when_it_changes(self):
        self.put("session-b", "bench")
        lines = []

        def later():
            time.sleep(0.2)
            self.put("session-c", "soak")
            time.sleep(0.2)
            claim.release("session-c")

        th = threading.Thread(target=later)
        th.start()
        self.assertTrue(claim.wait_turn("session-a", log=lines.append, poll=0.02))
        th.join()
        self.assertEqual(len(lines), 3, lines)
        self.assertIn("'session-b'", lines[0])
        self.assertIn("'session-c'", lines[1])
        self.assertNotIn("Waiting", lines[1])
        self.assertIn("gone", lines[2])
        self.assertFalse(os.path.exists(self.path))

    def test_release(self):
        self.assertEqual(claim.release("me"), (True, "No claim."))
        claim.try_take("me", "bench", 5)
        self.assertEqual(claim.release("me"), (True, "Released."))
        self.assertFalse(os.path.exists(self.path))

        self.put("session-b")
        ok, msg = claim.release("me")
        self.assertFalse(ok)
        self.assertIn("Not yours", msg)
        self.assertTrue(os.path.exists(self.path))
        ok, msg = claim.release("me", force=True)
        self.assertTrue(ok)
        self.assertIn("'session-b'", msg)
        self.assertFalse(os.path.exists(self.path))

        self.put("session-b", left=-5)
        self.assertEqual(claim.release("me"), (True, "Released."))
        self.assertFalse(os.path.exists(self.path))


class Cli(Home):
    def run_claim(self, *args):
        return subprocess.run([sys.executable, os.path.join(SPIKE, "pi", "claim.py"), *args],
                              capture_output=True, text=True, timeout=30)

    def test_show_take_refuse_release(self):
        r = self.run_claim()
        self.assertEqual((r.returncode, r.stdout), (0, "No claim.\n"))
        r = self.run_claim("session-a", "bench", "15")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Claimed by 'session-a' for 'bench' until", r.stdout)
        r = self.run_claim()
        self.assertIn("'session-a' holds the Pi for 'bench'", r.stdout)
        r = self.run_claim("session-b", "soak", "60", "--no-wait")
        self.assertEqual(r.returncode, 75)
        self.assertIn("claimed by 'session-a' for 'bench'", r.stdout)
        r = self.run_claim("wait", "--no-wait")
        self.assertEqual(r.returncode, 75)
        self.assertEqual(self.run_claim("wait", "session-a", "--no-wait").returncode, 0)
        self.assertEqual(self.run_claim("release", "session-b").returncode, 1)
        r = self.run_claim("release", "session-a")
        self.assertEqual((r.returncode, r.stdout), (0, "Released.\n"))

    def test_bad_arguments(self):
        for args in (["a", "b"], ["a", "b", "soon"], ["a", "b", "0"], ["a", "b", "inf"], ["a", "b", "nan"],
                     ["", "b", "5"], ["release"]):
            self.assertEqual(self.run_claim(*args).returncode, 2, args)
        self.assertFalse(os.path.exists(self.path))


class Shell(Home):
    """claim.sh and deploy.sh from the Mac's side, through the fake ssh."""

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        for name, body in (("ssh", FAKE_SSH), ("rsync", FAKE_RSYNC)):
            p = os.path.join(self.bin, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        self.log = os.path.join(self.home, "calls.log")
        open(self.log, "w").close()

    def sh(self, *args, **env):
        e = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], FAKE_HOME=self.home,
                 FAKE_LOG=self.log, COUCHMIX_CLAIM_POLL="0.2", **env)
        return subprocess.run(list(args), capture_output=True, text=True, env=e, timeout=60)

    def calls(self):
        with open(self.log) as f:
            return f.read().splitlines()

    def test_claim_sh_takes_it_with_any_name(self):
        who, what = "Chris's \"session\"", "soak; $HOME `id` --hours 8"
        r = self.sh(CLAIM_SH, "pi@host", who, what, "90")
        self.assertEqual(r.returncode, 0, r.stderr)
        s = self.stored()
        self.assertEqual((s["who"], s["what"]), (who, what))
        self.assertAlmostEqual(s["until"], time.time() + 5400, delta=3)
        r = self.sh(CLAIM_SH, "pi@host")
        self.assertIn("holds the Pi for", r.stdout)
        r = self.sh(CLAIM_SH, "pi@host", "release", who)
        self.assertEqual((r.returncode, r.stdout), (0, "Released.\n"))
        self.assertFalse(os.path.exists(self.path))

    def test_claim_sh_gives_up_or_waits(self):
        self.put("session-b", "8 h soak")
        r = self.sh(CLAIM_SH, "pi@host", "session-a", "bench", "10", "--no-wait")
        self.assertEqual(r.returncode, 75)
        self.assertIn("claimed by 'session-b' for '8 h soak'", r.stdout)
        self.assertIn("Giving up (--no-wait).", r.stdout)
        self.assertEqual(self.stored()["who"], "session-b")

        self.put("session-b", "8 h soak", left=1.0)
        r = self.sh(CLAIM_SH, "pi@host", "session-a", "bench", "10")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.splitlines()
        self.assertIn("Waiting; --no-wait gives up instead.", out[0])
        self.assertEqual(len(out), 3, out)  # said once, not on every poll
        self.assertEqual(out[1], "The Pi's claim is gone; going on.")
        self.assertIn("Claimed by 'session-a' for 'bench'", out[2])
        self.assertEqual(self.stored()["who"], "session-a")
        # every look was a short call with --no-wait: nothing waits on the Pi
        self.assertTrue(all(c.endswith("--no-wait") for c in self.calls()), self.calls())
        self.assertGreater(len(self.calls()), 2)

    def test_deploy_waits_for_someone_elses_claim(self):
        self.put("session-b", "8 h soak")
        r = self.sh(DEPLOY_SH, "--no-wait", "pi@host")
        self.assertEqual(r.returncode, 75, r.stderr)
        self.assertIn("claimed by 'session-b' for '8 h soak'", r.stdout)
        self.assertIn("If that's you", r.stdout)
        self.assertFalse([c for c in self.calls() if not c.startswith("ssh pi@host python3 -")])

    def test_deploy_runs_on_your_own_claim_or_none(self):
        for args, env, who in ((["--who", "session a"], {}, "session a"),
                               ([], {"COUCHMIX_WHO": "session a"}, "session a"),
                               ([], {}, None)):
            if who:
                self.put(who)
            elif os.path.exists(self.path):
                os.unlink(self.path)
            open(self.log, "w").close()
            r = self.sh(DEPLOY_SH, *args, "pi@host", **env)
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = self.calls()
            self.assertEqual(sum(c.startswith("rsync ") for c in calls), 3, calls)
            self.assertEqual(calls[-1], "ssh -t pi@host bash couchmix-spike/pi/setup.sh")

    def test_deploy_usage(self):
        for args in ([], ["--who"], ["--bogus", "pi@host"], ["a@host", "b@host"]):
            r = self.sh(DEPLOY_SH, *args)
            self.assertEqual(r.returncode, 2, args)
        self.assertEqual(self.calls(), [])

    # The launcher's and couchmix-system's own deploys restart their
    # services, so they wait too.
    # (script, how its last call, the restart, ends)
    OTHER_DEPLOYS = ((LAUNCHER_DEPLOY_SH, "ssh -t pi@host bash couchmix-launcher/install-pi.sh"),
                     (SYSTEM_DEPLOY_SH, "systemctl --user restart couchmix-system.service"))

    def test_the_other_deploys_wait_for_someone_elses_claim(self):
        for script, _ in self.OTHER_DEPLOYS:
            self.put("session-b", "8 h soak")
            open(self.log, "w").close()
            r = self.sh(script, "--who", "session-a", "--no-wait", "pi@host")
            self.assertEqual(r.returncode, 75, (script, r.stderr))
            self.assertIn("claimed by 'session-b' for '8 h soak'", r.stdout)
            self.assertFalse([c for c in self.calls() if not c.startswith("ssh pi@host python3 -")], script)

            self.put("session-b", "8 h soak", left=1.0)
            open(self.log, "w").close()
            r = self.sh(script, "--who", "session-a", "pi@host")
            self.assertEqual(r.returncode, 0, (script, r.stderr))
            self.assertIn("Waiting; --no-wait gives up instead.", r.stdout)
            self.assertIn("The Pi's claim is gone; going on.", r.stdout)
            self.assertTrue(any(c.startswith("rsync ") for c in self.calls()), script)

    def test_the_other_deploys_run_on_your_own_claim_or_none(self):
        for script, last in self.OTHER_DEPLOYS:
            for args, env, who in ((["--who", "session a"], {}, "session a"),
                                   ([], {"COUCHMIX_WHO": "session a"}, "session a"),
                                   ([], {}, None)):
                if who:
                    self.put(who)
                elif os.path.exists(self.path):
                    os.unlink(self.path)
                open(self.log, "w").close()
                r = self.sh(script, *args, "pi@host", **env)
                self.assertEqual(r.returncode, 0, (script, r.stderr))
                calls = self.calls()
                self.assertEqual(sum(c.startswith("rsync ") for c in calls), 1, calls)
                self.assertTrue("\n".join(calls).endswith(last), calls)
        # install-pi.sh's own arguments still go through.
        open(self.log, "w").close()
        r = self.sh(LAUNCHER_DEPLOY_SH, "pi@host", "--units-only")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[-1], "ssh -t pi@host bash couchmix-launcher/install-pi.sh --units-only")

    def test_the_other_deploys_usage(self):
        for script, _ in self.OTHER_DEPLOYS:
            for args in ([], ["--who"], ["--bogus", "pi@host"]):
                self.assertEqual(self.sh(script, *args).returncode, 2, (script, args))
        self.assertEqual(self.sh(SYSTEM_DEPLOY_SH, "a@host", "b@host").returncode, 2)
        self.assertEqual(self.calls(), [])


class RunMilestone(Home):
    """pi/run-milestone.sh, run as on the Pi with a stand-in bench and KMS
    baseline that note how they were called. Run detached (systemd-run),
    it has no COUCHMIX_WHO but what --who gives it."""

    def setUp(self):
        super().setUp()
        spike = os.path.join(self.home, "couchmix-spike")
        for d in ("pi", "bench"):
            os.makedirs(os.path.join(spike, d))
        os.makedirs(os.path.join(self.home, "couchmix", "results"))
        os.symlink(os.path.join(SPIKE, "pi", "claim.py"), os.path.join(spike, "pi", "claim.py"))
        self.log = os.path.join(self.home, "calls.log")
        with open(os.path.join(spike, "bench", "couchmix_bench.py"), "w") as f:
            f.write("import os, sys\n"
                    f"open({self.log!r}, 'a').write('bench %s who=%s\\n' % "
                    "(' '.join(sys.argv[1:]), os.environ.get('COUCHMIX_WHO')))\n")
        with open(os.path.join(spike, "pi", "kms-baseline.sh"), "w") as f:
            f.write(f"echo kms >> {self.log}\n")

    def run_it(self, *args):
        open(self.log, "a").close()
        r = subprocess.run(["bash", RUN_MILESTONE_SH, *args], capture_output=True, text=True, timeout=60,
                           env={k: v for k, v in os.environ.items() if k != "COUCHMIX_WHO"})
        with open(self.log) as f:
            calls = f.read().splitlines()
        os.unlink(self.log)
        return r, calls

    def test_your_name_lets_it_run_and_goes_to_the_bench(self):
        self.put("me", "milestone 001 run")
        r, calls = self.run_it("--who", "me", "--no-wait")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        bench = [c for c in calls if c.startswith("bench ")]
        self.assertEqual(len(bench), 4, calls)
        self.assertTrue(all(c.endswith(" who=me") and "--no-wait" in c for c in bench), bench)
        self.assertEqual(calls[-1], "kms")

    def test_someone_elses_claim_stops_it_before_anything(self):
        self.put("session-b", "8 h soak")
        r, calls = self.run_it("--who", "me", "--no-wait")
        self.assertEqual(r.returncode, 75)
        self.assertIn("claimed by 'session-b' for '8 h soak'", r.stdout)
        self.assertEqual(calls, [])
        # Without a name, your own claim stops it too, and it says so.
        self.put("me")
        r, calls = self.run_it("--no-wait")
        self.assertEqual(r.returncode, 75)
        self.assertIn("If that's you, pass your name", r.stdout)
        self.assertEqual(calls, [])

    def test_usage(self):
        for args in (["--who"], ["--bogus"]):
            r, calls = self.run_it(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertEqual(calls, [])


class Reached(Exception):
    """The tool got past the claim, to the console."""


def reach(*_a, **_k):
    raise Reached


class Tools(Home):
    """The bench, the soak and the sweep check the claim before they touch
    the console; --no-wait gives up with 75."""

    def bench(self, *args):
        with mock.patch.object(sys, "argv", ["couchmix_bench.py", *args]), \
                mock.patch.object(couchmix_bench, "Ctx", reach), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            couchmix_bench.main()
        return out.getvalue()

    def sweep(self, *args):
        with mock.patch.object(sys, "argv", ["cart_sweep.py", *args]), \
                mock.patch.object(cart_sweep, "Sweep", reach), \
                contextlib.redirect_stdout(io.StringIO()):
            cart_sweep.main()

    def soak(self, *args):
        with mock.patch.object(soak, "Soak", reach), mock.patch.object(soak, "clean_main", reach), \
                contextlib.redirect_stdout(io.StringIO()):
            return soak.main(list(args))

    def gives_up(self, fn, *args):
        with self.assertRaises(SystemExit) as e:
            fn(*args, "--no-wait")
        self.assertEqual(e.exception.code, 75)

    def test_someone_elses_claim_stops_them(self):
        self.put("session-b")
        self.gives_up(self.bench, "checks")
        self.gives_up(self.bench, "perf")
        self.gives_up(self.bench, "audio")
        self.gives_up(self.sweep)
        self.gives_up(self.soak, "run")
        self.gives_up(self.soak, "clean")

    def test_they_say_who_and_what(self):
        self.put("session-b", "cart sweep")
        with self.assertRaises(SystemExit), \
                mock.patch.object(sys, "argv", ["couchmix_bench.py", "checks", "--no-wait"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            couchmix_bench.main()
        self.assertIn("claimed by 'session-b' for 'cart sweep'", out.getvalue())
        self.assertIn("Giving up (--no-wait).", out.getvalue())

    def test_own_claim_expired_claim_or_none_lets_them_run(self):
        for setup, args, env in ((lambda: self.put("me"), ["--who", "me"], {}),
                                 (lambda: self.put("me"), [], {"COUCHMIX_WHO": "me"}),
                                 (lambda: self.put("session-b", left=-1), [], {}),
                                 (lambda: os.path.exists(self.path) and os.unlink(self.path), [], {})):
            setup()
            with mock.patch.dict(os.environ, env):
                for fn, first in ((self.bench, ["checks"]), (self.sweep, []), (self.soak, ["run"]),
                                  (self.soak, ["clean"])):
                    with self.assertRaises(Reached, msg=(fn.__name__, first, args, env)):
                        fn(*first, *args, "--no-wait")

    def test_waits_then_runs(self):
        self.put("session-b", left=0.3)
        with mock.patch.object(claim, "POLL_S", 0.05):
            t = time.monotonic()
            with self.assertRaises(Reached):
                self.soak("run")
            self.assertGreater(time.monotonic() - t, 0.2)

    def test_offline_commands_dont_wait(self):
        self.put("session-b")
        self.assertEqual(self.bench("perf-file"), "")
        with mock.patch.object(soak, "leak_main", lambda a: None):
            self.assertEqual(self.soak("leak"), 0)


if __name__ == "__main__":
    unittest.main()
