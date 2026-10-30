"""Slow dev-cart disk work must not hold the supervisor's control loop."""
from pathlib import Path
import hashlib
import json
import signal
import time
import unittest

from test_library_kit import SUPERVISOR, cart
from test_library_supervisor import Base, ENDPOINT, net_cart


class DevPreparation(Base):
    def setUp(self):
        super().setUp()
        self.sup.kill()
        wrapper = Path(self.root) / "supervisor-wrapper.py"
        wrapper.write_text('''import importlib.util, os, time
from pathlib import Path
spec = importlib.util.spec_from_file_location("real_supervisor", %r)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
root = Path(%r)
original_validate, original_extract = mod.validate.validate, mod.validate.extract
def held(stage, path):
    gate = root / ("hold-" + stage + "-" + Path(path).name)
    if gate.exists():
        (root / ("entered-" + stage + "-" + Path(path).name)).touch()
        while gate.exists():
            time.sleep(.01)
def validate(path, *args, **kwargs):
    result = original_validate(path, *args, **kwargs)
    held("validate", path)
    return result
def extract(path, *args, **kwargs):
    result = original_extract(path, *args, **kwargs)
    held("extract", path)
    return result
mod.validate.validate, mod.validate.extract = validate, extract
original_cache_valid = mod.dev_install.cache_valid
def cache_valid(files):
    held("cache", "receipt")
    return original_cache_valid(files)
mod.dev_install.cache_valid = cache_valid
original_flush = mod.store.Writer.flush
def flush(self):
    held("shutdown", "writer")
    return original_flush(self)
mod.store.Writer.flush = flush
mod.DEV_PREPARE_SECONDS = float(os.environ.get("TEST_PREPARE_SECONDS", "120"))
mod.main()
''' % (SUPERVISOR, self.root))
        self.sup.cmd[2] = str(wrapper)
        self.c = self.sup.start()

    def hold(self, stage="extract", name="probe.cmx"):
        gate = Path(self.root) / ("hold-" + stage + "-" + name)
        gate.touch()
        return gate

    def entered(self, stage="extract", name="probe.cmx"):
        marker = Path(self.root) / ("entered-" + stage + "-" + name)
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(marker.exists(), self.sup.output())

    def running(self, mark):
        self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="running"), self.sup.output())

    def tree(self):
        base = Path(self.root) / "dev-trees/.installed-v1"
        sources = list((base / "sources").glob("*.json"))
        if not sources:
            return Path(self.root) / "dev-trees/not-installed"
        source = json.loads(sources[0].read_text())
        return base / source["sha256"] / "root"

    def clean_staging(self, retired_sha=None):
        deadline = time.monotonic() + 5
        if retired_sha is not None:
            def retired():
                return any(row.get("kind") == "dev_install_retirement"
                           and row.get("phase") == "retired" and row.get("sha256") == retired_sha
                           for row in self.sup.events())
            while not retired() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(retired(), self.sup.output())
        while list((Path(self.root) / "dev-trees").glob(".prepare-*")) and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(list((Path(self.root) / "dev-trees").glob(".prepare-*")), [])

    def test_slow_extract_acknowledges_once_and_keeps_controls_responsive(self):
        self.dev_cart()
        gate = self.hold()
        mark = self.c.mark()
        started = time.monotonic()
        reply = self.c.call("launch", cart="probe.cmx", async_prepare=True, timeout=2)
        self.assertTrue(reply["ok"] and reply["preparing"], reply)
        self.assertIsNone(reply["pid"])
        self.assertLess(time.monotonic() - started, 1)
        self.entered()
        started = time.monotonic()
        status = self.c.call("status", timeout=2)
        self.assertEqual((status["state"], status["cart"], status["pid"]), ("launching", "probe.cmx", None))
        self.assertTrue(self.c.call("sync", timeout=2)["ok"])
        self.assertFalse(self.c.call("launch", cart="probe.cmx", async_prepare=True)["ok"])
        self.assertFalse(self.c.call("home")["ok"])
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.starts(), [])
        gate.unlink()
        self.running(mark)
        self.clean_staging()
        replies = [m for m in self.c.msgs[mark:] if m.get("reply_to") == "launch"]
        self.assertEqual(len(replies), 2, "one accepted request and one refused concurrent request")
        self.assertEqual(len(self.starts()), 1)

    def test_legacy_launch_defers_its_one_process_reply_without_blocking_controls(self):
        self.dev_cart()
        gate = self.hold()
        mark = self.c.mark()
        self.c.sock.sendall(b'{"cmd":"launch","cart":"probe.cmx"}\n')
        self.entered()
        self.assertFalse([m for m in self.c.msgs[mark:] if m.get("reply_to") == "launch"])
        self.assertEqual(self.c.call("status", timeout=2)["state"], "launching")
        gate.unlink()
        reply = self.c.wait(lambda m: m.get("reply_to") == "launch", mark, 5)
        self.assertTrue(reply and reply["ok"] and reply["pid"], reply)
        self.running(mark)
        self.assertEqual(len([m for m in self.c.msgs[mark:] if m.get("reply_to") == "launch"]), 1)

    def test_legacy_cancel_answers_the_pending_launch_once(self):
        self.dev_cart()
        gate = self.hold()
        mark = self.c.mark()
        self.c.sock.sendall(b'{"cmd":"launch","cart":"probe.cmx"}\n')
        self.entered()
        self.assertTrue(self.c.call("quit")["cancelled"])
        reply = self.c.wait(lambda m: m.get("reply_to") == "launch", mark, 2)
        self.assertEqual((reply["ok"], reply["pid"], reply["ended"]), (True, None, "cancelled"))
        self.ended(mark)
        gate.unlink()
        self.clean_staging()
        self.assertEqual(self.starts(), [])
        self.assertEqual(len([m for m in self.c.msgs[mark:] if m.get("reply_to") == "launch"]), 1)

    def test_cancel_detaches_a_blocked_worker_and_it_cannot_affect_a_new_launch(self):
        self.dev_cart(data=cart(files=[("assets/version", b"old")]))
        gate = self.hold()
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx", async_prepare=True)["preparing"])
        self.entered()
        self.assertTrue(self.c.call("quit", timeout=2)["cancelled"])
        self.assertEqual(self.ended(mark, timeout=2)["reason"], "cancelled")
        self.assertEqual(self.starts(), [])
        # A replacement can start while the cancelled worker is still stuck.
        self.dev_cart(data=cart(files=[("assets/version", b"new")]))
        new_mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx", async_prepare=True)["preparing"])
        gate.unlink()
        self.running(new_mark)
        self.clean_staging()
        self.assertEqual((self.tree() / "assets/version").read_bytes(), b"new")
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual(self.c.events("terminated", new_mark), [])

    def test_changed_source_is_refused_and_preserves_the_previous_tree(self):
        self.dev_cart(data=cart(files=[("assets/version", b"old")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.running(mark)
        self.c.call("quit")
        self.ended(mark)
        candidate = cart(files=[("assets/version", b"candidate")])
        self.dev_cart(data=candidate)
        gate = self.hold()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.entered()
        self.dev_cart(data=cart(files=[("assets/version", b"changed again")]))
        gate.unlink()
        rejected = self.c.wait_event("rejected", mark, 5)
        self.assertIsNotNone(rejected, self.sup.output())
        self.assertIn("changed", rejected["detail"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="idle"))
        # Idle precedes Borrower.close, which can create retirement trash after
        # the preparation staging directory has already disappeared.
        self.clean_staging(retired_sha=hashlib.sha256(candidate).hexdigest())
        self.assertEqual((self.tree() / "assets/version").read_bytes(), b"old")
        self.assertEqual(len(self.starts()), 1)

    def test_cached_relaunch_reuses_installed_content_through_the_worker(self):
        self.dev_cart()
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx", async_prepare=True)["preparing"])
        self.running(mark)
        self.c.call("quit")
        self.ended(mark)
        gate = self.hold()
        mark = self.c.mark()
        reply = self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.assertTrue(reply["ok"] and reply["preparing"], reply)
        self.assertIsNone(reply["pid"])
        self.running(mark)
        reused = [row for row in self.sup.events() if row["kind"] == "dev_install" and row["phase"] == "reuse"]
        self.assertTrue(reused)
        self.assertEqual(reused[-1]["asset_install_bytes"], 0)
        self.assertFalse((Path(self.root) / "entered-extract-probe.cmx").exists())
        gate.unlink()

    def test_slow_cached_metadata_keeps_status_and_cancel_responsive(self):
        self.dev_cart(data=cart(files=[("assets/world.cmxbundle", b"bundled content")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.running(mark)
        bundle = self.tree() / "assets/world.cmxbundle"
        before = bundle.stat()
        self.c.call("quit")
        self.ended(mark)
        gate = self.hold("cache", "receipt")
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx", async_prepare=True)["preparing"])
        self.entered("cache", "receipt")
        started = time.monotonic()
        self.assertEqual(self.c.call("status", timeout=2)["state"], "launching")
        self.assertTrue(self.c.call("quit", timeout=2)["cancelled"])
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.ended(mark)["reason"], "cancelled")
        gate.unlink()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.c.call("status")["state"] == "idle":
                break
            time.sleep(.01)
        after = bundle.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns, before.st_ctime_ns),
                         (after.st_ino, after.st_mtime_ns, after.st_ctime_ns))
        self.assertEqual(len(self.starts()), 1)

    def test_supervisor_restart_reuses_a_durable_install_without_extracting(self):
        self.dev_cart(data=cart(files=[("assets/world.cmxbundle", b"bundled content")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.running(mark)
        installed = self.tree()
        before = (installed / "assets/world.cmxbundle").stat()
        self.c.call("quit")
        self.ended(mark)
        self.sup.kill()
        gate = self.hold()
        self.c = self.sup.start()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.running(mark)
        after = (installed / "assets/world.cmxbundle").stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns, before.st_ctime_ns),
                         (after.st_ino, after.st_mtime_ns, after.st_ctime_ns))
        self.assertFalse((Path(self.root) / "entered-extract-probe.cmx").exists())
        reused = [row for row in self.sup.events() if row["kind"] == "dev_install" and row["phase"] == "reuse"]
        self.assertTrue(reused)
        self.assertEqual(reused[-1]["asset_install_bytes"], 0)
        gate.unlink()

    def test_warm_launch_repairs_a_missing_bundle_before_starting(self):
        self.dev_cart(data=cart(files=[("assets/world.cmxbundle", b"bundled content")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.running(mark)
        bundle = self.tree() / "assets/world.cmxbundle"
        self.c.call("quit")
        self.ended(mark)
        bundle.unlink()
        gate = self.hold()
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx", async_prepare=True)["preparing"])
        self.entered()
        self.assertEqual(len(self.starts()), 1)
        gate.unlink()
        self.running(mark)
        self.assertEqual(bundle.read_bytes(), b"bundled content")

    def test_missing_installed_bundle_requires_reinstallation(self):
        self.dev_cart(data=cart(files=[("assets/world.cmxbundle", b"bundled content")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.running(mark)
        bundle = self.tree() / "assets/world.cmxbundle"
        self.c.call("quit")
        self.ended(mark)
        self.sup.kill()
        bundle.unlink()
        self.c = self.sup.start()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.running(mark)
        self.assertEqual(bundle.read_bytes(), b"bundled content")
        phases = [row["phase"] for row in self.sup.events() if row["kind"] == "dev_install"]
        self.assertEqual(phases.count("installed"), 2)

    def test_restart_of_a_changed_archive_prepares_it_and_retains_arguments(self):
        self.dev_cart(data=cart(files=[("assets/version", b"old")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True, args=["--level", "2"])
        self.running(mark)
        self.dev_cart(data=cart(files=[("assets/version", b"new")]))
        gate = self.hold()
        mark = self.c.mark()
        reply = self.c.call("restart")
        self.assertTrue(reply["ok"] and reply["preparing"], reply)
        self.entered()
        gate.unlink()
        self.running(mark)
        self.assertEqual((self.tree() / "assets/version").read_bytes(), b"new")
        self.assertEqual(len(self.starts()), 2)
        self.assertEqual(self.starts()[-1]["cmd"][-2:], ["--level", "2"])

    def test_async_preparation_preserves_final_manifest_network_grant_checks(self):
        for index, (grant, reason) in enumerate((
                ([{**ENDPOINT, "host": "other.example.com"}], "policy_changed"),
                ([{**ENDPOINT, "port": "invalid"}], "bad_network_grant"))):
            name = "policy-%d.cmx" % index
            self.dev_cart(name, net_cart("scores.example.com"))
            mark = self.c.mark()
            reply = self.c.call("launch", cart=name, async_prepare=True, network_grant=grant)
            self.assertTrue(reply["ok"] and reply["preparing"], reply)
            rejected = self.c.wait_event("rejected", mark, 5)
            self.assertIsNotNone(rejected, self.sup.output())
            self.assertEqual(rejected["reason"], reason)
            self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="idle"))
        self.assertEqual(self.starts(), [])

    def test_pads_ready_during_preparation_are_used_by_the_existing_start_flow(self):
        self.dev_cart()
        inp = self.sup.client()
        inp.call("status", makes_pads=True)
        inp.call("set_pads", pads={"0": "pad-a"})
        gate = self.hold()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.entered()
        node = Path(self.root) / "pad-event"
        node.touch()
        self.assertTrue(inp.call("pads_ready", pads=[{"slot": 0, "node": str(node)}])["waited"])
        gate.unlink()
        self.running(mark)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(len([m for m in self.c.msgs[mark:] if m.get("reply_to") == "launch"]), 1)
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "pads"][-1]["ready"], True)

    def test_preparation_timeout_is_bounded_even_while_disk_work_is_blocked(self):
        self.sup.kill()
        self.sup.env["TEST_PREPARE_SECONDS"] = ".3"
        self.c = self.sup.start()
        self.dev_cart()
        gate = self.hold("validate")
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.entered("validate")
        rejected = self.c.wait_event("rejected", mark, 2)
        self.assertIsNotNone(rejected, self.sup.output())
        self.assertEqual(rejected["reason"], "launch_timeout")
        self.assertIsNotNone(self.c.wait_event("state", mark, 2, state="idle"))
        gate.unlink()
        time.sleep(.1)
        self.assertEqual(self.starts(), [])

    def test_preparation_does_not_consume_the_games_launch_deadline(self):
        self.sup.kill()
        self.sup.cmd.extend(["--launch-deadline", ".5"])
        self.c = self.sup.start()
        self.dev_cart()
        gate = self.hold()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.entered()
        time.sleep(.7)
        self.assertEqual(self.c.call("status")["state"], "launching")
        gate.unlink()
        self.running(mark)
        self.assertEqual(self.c.events("rejected", mark), [])

    def test_failed_validation_rejects_without_starting_and_clears_the_reservation(self):
        self.dev_cart(data=b"not a cartridge")
        mark = self.c.mark()
        reply = self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.assertTrue(reply["preparing"])
        rejected = self.c.wait_event("rejected", mark, 5)
        self.assertIsNotNone(rejected, self.sup.output())
        self.assertEqual(rejected["reason"], "malformed")
        self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="idle"))
        self.assertEqual(self.starts(), [])
        self.assertEqual(len([m for m in self.c.msgs[mark:] if m.get("reply_to") == "launch"]), 1)

    def test_sigkill_during_preparation_reclaims_only_the_abandoned_tree(self):
        self.dev_cart()
        gate = self.hold()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.entered()
        stale = list((Path(self.root) / "dev-trees").glob(".prepare-*"))
        self.assertEqual(len(stale), 1)
        self.sup.kill()
        self.assertTrue(stale[0].exists())
        (Path(self.root) / "entered-extract-probe.cmx").unlink()
        self.c = self.sup.start()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.entered()
        deadline = time.monotonic() + 5
        while stale[0].exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(stale[0].exists())
        self.assertEqual(len(list((Path(self.root) / "dev-trees").glob(".prepare-*"))), 1)
        gate.unlink()
        self.running(mark)
        self.assertEqual(len(self.starts()), 1)

    def test_restart_reaps_crashed_preparations_without_removing_a_current_one(self):
        self.sup.kill()
        stale = Path(self.root) / "dev-trees/.prepare-crashed/root/assets"
        stale.mkdir(parents=True)
        (stale / "payload").write_bytes(b"abandoned")
        self.c = self.sup.start()
        self.dev_cart()
        gate = self.hold()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.entered()
        deadline = time.monotonic() + 5
        while stale.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(stale.exists())
        self.assertEqual(len(list((Path(self.root) / "dev-trees").glob(".prepare-*"))), 1)
        gate.unlink()

    def test_shutdown_cancels_a_preparation_before_flushing_writers(self):
        self.dev_cart()
        gate = self.hold()
        self.c.call("launch", cart="probe.cmx", async_prepare=True)
        self.entered()
        shutdown = self.hold("shutdown", "writer")
        self.sup.proc.send_signal(signal.SIGTERM)
        self.entered("shutdown", "writer")
        gate.unlink()
        self.clean_staging()
        self.assertEqual(self.starts(), [])
        self.assertFalse(self.tree().exists())
        shutdown.unlink()
        self.assertEqual(self.sup.proc.wait(timeout=5), 0)


if __name__ == "__main__":
    unittest.main()
