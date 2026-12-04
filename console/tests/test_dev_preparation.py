"""Slow dev-cart disk work must not hold the supervisor's control loop."""
from pathlib import Path
import hashlib
import json
import signal
import subprocess
import time
import unittest

from test_library_kit import DEFAULT_MANIFEST, PNG, SUPERVISOR, cart, cart_manifest_bytes, write_cart
from test_library_supervisor import Base
from library import dev_install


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
original_replace = os.replace
def replace(src, dst, *args, **kwargs):
    result = original_replace(src, dst, *args, **kwargs)
    if os.environ.get("TEST_KILL_DURING_UNDO") and os.fspath(src).endswith(".restore"):
        os.kill(os.getpid(), 9)
    held("renamed", dst)
    return result
os.replace = replace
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
        reply = self.c.call("launch", cart="probe.cmx", timeout=2)
        self.assertTrue(reply["ok"] and reply["preparing"], reply)
        self.assertIsNone(reply["pid"])
        self.assertLess(time.monotonic() - started, 1)
        self.entered()
        started = time.monotonic()
        status = self.c.call("status", timeout=2)
        self.assertEqual((status["state"], status["cart"], status["pid"]), ("launching", "probe.cmx", None))
        self.assertTrue(self.c.call("sync", timeout=2)["ok"])
        self.assertFalse(self.c.call("launch", cart="probe.cmx")["ok"])
        self.assertFalse(self.c.call("home")["ok"])
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.starts(), [])
        gate.unlink()
        self.running(mark)
        self.clean_staging()
        replies = [m for m in self.c.msgs[mark:] if m.get("reply_to") == "launch"]
        self.assertEqual(len(replies), 2, "one accepted request and one refused concurrent request")
        self.assertEqual(len(self.starts()), 1)

    def test_dev_session_cleanup_matches_only_its_launch(self):
        self.dev_cart()
        old, new = "a" * 32, "b" * 32
        gate = self.hold()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx", dev_session=old)
        self.entered()
        self.assertTrue(self.c.call("quit_dev_session", dev_session=old)["cancelled"])
        self.assertEqual(self.ended(mark)["reason"], "cancelled")
        gate.unlink()
        mark = self.c.mark()
        reply = self.c.call("launch", cart="probe.cmx", dev_session=new)
        self.assertTrue(reply["ok"], reply)
        self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="running"), self.c.msgs[mark:])
        self.assertFalse(self.c.call("quit_dev_session", dev_session=old)["stopping"])
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertTrue(self.c.call("quit_dev_session", dev_session=new)["stopping"])
        self.assertEqual(self.ended(mark)["reason"], "quit")

    def test_cancel_detaches_a_blocked_worker_and_it_cannot_affect_a_new_launch(self):
        self.dev_cart(data=cart(files=[("payload/version", b"old")]))
        gate = self.hold()
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["preparing"])
        self.entered()
        self.assertTrue(self.c.call("quit", timeout=2)["cancelled"])
        self.assertEqual(self.ended(mark, timeout=2)["reason"], "cancelled")
        self.assertEqual(self.starts(), [])
        # A replacement can start while the cancelled worker is still stuck.
        self.dev_cart(data=cart(files=[("payload/version", b"new")]))
        new_mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["preparing"])
        gate.unlink()
        self.running(new_mark)
        self.clean_staging()
        self.assertEqual((self.tree() / "payload/version").read_bytes(), b"new")
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual(self.c.events("terminated", new_mark), [])

    def test_changed_source_is_refused_and_preserves_the_previous_tree(self):
        self.dev_cart(data=cart(files=[("payload/version", b"old")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)
        self.c.call("quit")
        self.ended(mark)
        candidate = cart(files=[("payload/version", b"candidate")])
        self.dev_cart(data=candidate)
        candidate_sha = dev_install.cart_digest(Path(self.root) / "carts/probe.cmx")
        gate = self.hold()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.entered()
        self.dev_cart(data=cart(files=[("payload/version", b"changed again")]))
        gate.unlink()
        rejected = self.c.wait_event("rejected", mark, 5)
        self.assertIsNotNone(rejected, self.sup.output())
        self.assertIn("changed", rejected["detail"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="idle"))
        # Idle precedes Borrower.close, which can create retirement trash after
        # the preparation staging directory has already disappeared.
        self.clean_staging(retired_sha=candidate_sha)
        self.assertEqual((self.tree() / "payload/version").read_bytes(), b"old")
        self.assertEqual(len(self.starts()), 1)

    def test_cached_relaunch_reuses_installed_content_through_the_worker(self):
        self.dev_cart()
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["preparing"])
        self.running(mark)
        self.c.call("quit")
        self.ended(mark)
        gate = self.hold()
        mark = self.c.mark()
        reply = self.c.call("launch", cart="probe.cmx")
        self.assertTrue(reply["ok"] and reply["preparing"], reply)
        self.assertIsNone(reply["pid"])
        self.running(mark)
        reused = [row for row in self.sup.events() if row["kind"] == "dev_install" and row["phase"] == "reuse"]
        self.assertTrue(reused)
        self.assertEqual(reused[-1]["asset_install_bytes"], 0)
        self.assertFalse((Path(self.root) / "entered-extract-probe.cmx").exists())
        gate.unlink()

    def test_slow_cached_metadata_keeps_status_and_cancel_responsive(self):
        self.dev_cart(data=cart(files=[("payload/level.pck", b"bundled content")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)
        bundle = self.tree() / "payload/level.pck"
        before = bundle.stat()
        self.c.call("quit")
        self.ended(mark)
        gate = self.hold("cache", "receipt")
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["preparing"])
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
        self.dev_cart(data=cart(files=[("payload/level.pck", b"bundled content")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)
        installed = self.tree()
        before = (installed / "payload/level.pck").stat()
        self.c.call("quit")
        self.ended(mark)
        self.sup.kill()
        gate = self.hold()
        self.c = self.sup.start()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)
        after = (installed / "payload/level.pck").stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns, before.st_ctime_ns),
                         (after.st_ino, after.st_mtime_ns, after.st_ctime_ns))
        self.assertFalse((Path(self.root) / "entered-extract-probe.cmx").exists())
        reused = [row for row in self.sup.events() if row["kind"] == "dev_install" and row["phase"] == "reuse"]
        self.assertTrue(reused)
        self.assertEqual(reused[-1]["asset_install_bytes"], 0)
        gate.unlink()

    def test_warm_launch_repairs_a_missing_bundle_before_starting(self):
        self.dev_cart(data=cart(files=[("payload/level.pck", b"bundled content")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)
        bundle = self.tree() / "payload/level.pck"
        self.c.call("quit")
        self.ended(mark)
        bundle.unlink()
        gate = self.hold()
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["preparing"])
        self.entered()
        self.assertEqual(len(self.starts()), 1)
        gate.unlink()
        self.running(mark)
        self.assertEqual(bundle.read_bytes(), b"bundled content")

    def test_missing_installed_bundle_requires_reinstallation(self):
        self.dev_cart(data=cart(files=[("payload/level.pck", b"bundled content")]))
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)
        bundle = self.tree() / "payload/level.pck"
        self.c.call("quit")
        self.ended(mark)
        self.sup.kill()
        bundle.unlink()
        self.c = self.sup.start()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)
        self.assertEqual(bundle.read_bytes(), b"bundled content")
        phases = [row["phase"] for row in self.sup.events() if row["kind"] == "dev_install"]
        self.assertEqual(phases.count("installed"), 2)

    def test_pads_ready_during_preparation_are_used_by_the_existing_start_flow(self):
        self.dev_cart()
        inp = self.sup.client()
        inp.call("status", makes_pads=True)
        inp.call("set_pads", pads={"0": "pad-a"})
        gate = self.hold()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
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
        self.c.call("launch", cart="probe.cmx")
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
        self.c.call("launch", cart="probe.cmx")
        self.entered()
        time.sleep(.7)
        self.assertEqual(self.c.call("status")["state"], "launching")
        gate.unlink()
        self.running(mark)
        self.assertEqual(self.c.events("rejected", mark), [])

    def test_failed_validation_rejects_without_starting_and_clears_the_reservation(self):
        self.dev_cart(data=b"not a cartridge")
        mark = self.c.mark()
        reply = self.c.call("launch", cart="probe.cmx")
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
        self.c.call("launch", cart="probe.cmx")
        self.entered()
        stale = list((Path(self.root) / "dev-trees").glob(".prepare-*"))
        self.assertEqual(len(stale), 1)
        self.sup.kill()
        self.assertTrue(stale[0].exists())
        (Path(self.root) / "entered-extract-probe.cmx").unlink()
        self.c = self.sup.start()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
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
        self.c.call("launch", cart="probe.cmx")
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
        self.c.call("launch", cart="probe.cmx")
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

    def stage_cart(self, data, staged=".push-test.cmx.tmp", manifest=None):
        path = Path(self.root) / "carts" / staged
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        man_name = staged[:-4] + ".json.tmp" if staged.endswith(".tmp") else staged + ".json.tmp"
        man_path = path.parent / man_name
        man_path.write_bytes(cart_manifest_bytes(data) if manifest is None else cart_manifest_bytes(data, manifest))
        return path, man_path, dev_install.cart_digest(path, man_path)

    def test_prepare_dev_cart_staged_installs_without_launching_and_play_reuses(self):
        data = cart(files=[("payload/level.pck", b"reef world v1")])
        staged_path, staged_man, sha = self.stage_cart(data)
        mark = self.c.mark()
        reply = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=staged_path.name,
                            staged_manifest=staged_man.name, expected_sha256=sha, timeout=10)
        self.assertTrue(reply["ok"] and reply["ready"], reply)
        self.assertFalse(reply["reused"])
        self.assertEqual(reply["sha256"], sha)
        self.assertFalse(staged_path.exists())
        self.assertFalse(staged_man.exists())
        self.assertEqual((Path(self.root) / "carts/probe.cmx").read_bytes(), data)
        self.assertTrue((Path(self.root) / "carts/probe.cmx.json").is_file())
        self.assertEqual(self.c.call("status")["state"], "idle")
        self.assertEqual(self.starts(), [])
        self.assertIsNotNone(self.c.wait_event("carts_changed", mark, 2))
        self.clean_staging()

        # Pressing Play afterwards must reuse the installed tree with no extraction.
        gate = self.hold()
        play_mark = self.c.mark()
        launch_reply = self.c.call("launch", cart="probe.cmx")
        self.assertTrue(launch_reply["ok"] and launch_reply["preparing"], launch_reply)
        self.running(play_mark)
        self.assertFalse((Path(self.root) / "entered-extract-probe.cmx").exists())
        reused = [row for row in self.sup.events()
                  if row.get("kind") == "dev_install" and row.get("phase") == "reuse"]
        self.assertTrue(reused, self.sup.events())
        self.assertTrue(reused[-1]["reused"])
        self.assertEqual(reused[-1]["asset_install_bytes"], 0)
        self.assertNotIn("extraction", reused[-1])
        gate.unlink()

    def test_sigkill_between_source_publication_renames_restores_previous_playable_cart(self):
        initial = cart(files=[("payload/version", b"first world")])
        stage, sidecar, old_sha = self.stage_cart(initial)
        old_manifest = sidecar.read_bytes()
        reply = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=stage.name,
                            staged_manifest=sidecar.name, expected_sha256=old_sha, timeout=10)
        self.assertTrue(reply["ready"], reply)
        source = Path(self.root) / "carts/probe.cmx"
        sources = Path(self.root) / "dev-trees/.installed-v1/sources"
        locator = Path(dev_install.locator(str(Path(self.root) / "dev-trees"), str(source)))
        new = cart(files=[("payload/version", b"next world")])
        for dest in (source.name, source.name + ".json", locator.name):
            with self.subTest(killed_after_rename=dest):
                stage, sidecar, new_sha = self.stage_cart(new)
                gate = self.hold("renamed", dest)
                self.c.sock.sendall((json.dumps({"cmd": "prepare_dev_cart", "cart": source.name,
                    "staged": stage.name, "staged_manifest": sidecar.name, "expected_sha256": new_sha})
                    + "\n").encode())
                self.entered("renamed", dest)
                self.sup.kill(signal.SIGKILL)
                gate.unlink()
                if dest == locator.name:
                    # Kill the recovering supervisor too, just after restoring
                    # the archive. The next startup must finish the same undo.
                    killed = subprocess.run(self.sup.cmd, env={**self.sup.env, "TEST_KILL_DURING_UNDO": "1"},
                                            capture_output=True, timeout=10)
                    self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr)
                self.c = self.sup.start()
                self.assertEqual(source.read_bytes(), initial)
                self.assertEqual(source.with_suffix(".cmx.json").read_bytes(), old_manifest)
                self.assertEqual(json.loads(locator.read_text())["sha256"], old_sha)
                self.assertEqual(list(sources.glob("*.undo")), [])
                gate = self.hold("extract", source.name)
                mark = self.c.mark()
                self.assertTrue(self.c.call("launch", cart=source.name)["ok"])
                self.running(mark)
                self.assertEqual((self.tree() / "payload/version").read_bytes(), b"first world")
                self.assertFalse((Path(self.root) / ("entered-extract-" + source.name)).exists())
                self.c.call("quit")
                self.ended(mark)
                gate.unlink()

    def test_prepare_dev_cart_identical_repeat_and_changed_detection(self):
        data = cart(files=[("payload/level.pck", b"reef world v1")])
        staged_path, staged_man, sha = self.stage_cart(data)
        reply = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=staged_path.name,
                            staged_manifest=staged_man.name, expected_sha256=sha, timeout=10)
        self.assertTrue(reply["ok"] and reply["ready"] and not reply["reused"], reply)

        # Identical repeat check reports ready + reused with zero extraction.
        gate = self.hold()
        repeat = self.c.call("prepare_dev_cart", cart="probe.cmx",
                             expected_sha256=sha, expected_size=len(data), timeout=10)
        self.assertTrue(repeat["ok"] and repeat["ready"] and repeat["reused"], repeat)
        self.assertEqual(repeat["sha256"], sha)
        self.assertFalse((Path(self.root) / "entered-extract-probe.cmx").exists())
        gate.unlink()

        # Different digest asks the caller to upload.
        changed = self.c.call("prepare_dev_cart", cart="probe.cmx",
                              expected_sha256="0" * 64, expected_size=len(data), timeout=10)
        self.assertTrue(changed["ok"] and not changed["ready"] and changed["need_upload"], changed)

    def test_prepare_dev_cart_failed_update_keeps_previous_version_playable(self):
        v1 = cart(files=[("payload/version", b"v1")])
        staged_v1, staged_v1_man, sha_v1 = self.stage_cart(v1, ".push-v1.cmx.tmp")
        r1 = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=staged_v1.name,
                         staged_manifest=staged_v1_man.name, expected_sha256=sha_v1, timeout=10)
        self.assertTrue(r1["ok"] and r1["ready"], r1)

        # Push a broken archive over the same cart name: must fail and leave v1 untouched.
        bad = b"not a valid zip archive"
        staged_bad, staged_bad_man, sha_bad = self.stage_cart(bad, ".push-bad.cmx.tmp")
        r_bad = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=staged_bad.name,
                            staged_manifest=staged_bad_man.name, expected_sha256=sha_bad, timeout=10)
        self.assertFalse(r_bad["ok"], r_bad)
        self.assertEqual(r_bad["reason"], "malformed")
        self.assertFalse(staged_bad.exists(), "failed staged upload must be cleaned up")
        self.assertFalse(staged_bad_man.exists(), "failed staged manifest must be cleaned up")
        self.assertEqual((Path(self.root) / "carts/probe.cmx").read_bytes(), v1)
        self.assertEqual((self.tree() / "payload/version").read_bytes(), b"v1")

        # Previous version launches cleanly with reuse and no extraction.
        gate = self.hold()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)
        self.assertFalse((Path(self.root) / "entered-extract-probe.cmx").exists())
        self.assertEqual((self.tree() / "payload/version").read_bytes(), b"v1")
        gate.unlink()

    def test_prepare_dev_cart_while_old_version_running_keeps_session_and_retires_on_exit(self):
        v1 = cart(files=[("payload/version", b"v1")])
        staged_v1, staged_v1_man, sha_v1 = self.stage_cart(v1, ".push-v1.cmx.tmp")
        self.assertTrue(self.c.call("prepare_dev_cart", cart="probe.cmx", staged=staged_v1.name,
                                    staged_manifest=staged_v1_man.name, expected_sha256=sha_v1, timeout=10)["ok"])
        v1_tree = self.tree()
        mark = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark)

        # Push v2 while v1 is actively running.
        v2 = cart(files=[("payload/version", b"v2")])
        staged_v2, staged_v2_man, sha_v2 = self.stage_cart(v2, ".push-v2.cmx.tmp")
        r2 = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=staged_v2.name,
                         staged_manifest=staged_v2_man.name, expected_sha256=sha_v2, timeout=10)
        self.assertTrue(r2["ok"] and r2["ready"], r2)
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertTrue(v1_tree.is_dir(), "active game's tree must stay alive while it runs")
        self.assertEqual((v1_tree / "payload/version").read_bytes(), b"v1")
        self.assertEqual((self.tree() / "payload/version").read_bytes(), b"v2")

        # Once the old session ends, v1's tree is retired automatically and next Play runs v2 via reuse.
        self.c.call("quit")
        self.ended(mark)
        self.clean_staging(retired_sha=sha_v1)
        self.assertFalse(v1_tree.parent.exists())

        gate = self.hold()
        mark2 = self.c.mark()
        self.c.call("launch", cart="probe.cmx")
        self.running(mark2)
        self.assertFalse((Path(self.root) / "entered-extract-probe.cmx").exists())
        self.assertEqual((self.tree() / "payload/version").read_bytes(), b"v2")
        gate.unlink()

    def test_prepare_dev_cart_disconnect_cancels_and_cleans_staged(self):
        v1 = cart(files=[("payload/version", b"v1")])
        staged_v1, staged_v1_man, sha_v1 = self.stage_cart(v1, ".push-v1.cmx.tmp")
        self.assertTrue(self.c.call("prepare_dev_cart", cart="probe.cmx", staged=staged_v1.name,
                                    staged_manifest=staged_v1_man.name, expected_sha256=sha_v1, timeout=10)["ok"])
        v2 = cart(files=[("payload/version", b"v2")])
        staged_v2, staged_v2_man, sha_v2 = self.stage_cart(v2, ".push-cancel.cmx.tmp")
        gate = self.hold("extract", staged_v2.name)
        client2 = self.sup.client()
        client2.sock.sendall((json.dumps({
            "cmd": "prepare_dev_cart",
            "cart": "probe.cmx",
            "staged": staged_v2.name,
            "staged_manifest": staged_v2_man.name,
            "expected_sha256": sha_v2,
        }) + "\n").encode())
        self.entered("extract", staged_v2.name)
        # Drop the pushing client mid-extract; controls stay responsive and staged is cleaned up.
        client2.close()
        gate.unlink()
        deadline = time.monotonic() + 5
        while staged_v2.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(staged_v2.exists())
        self.assertFalse(staged_v2_man.exists())
        self.clean_staging()
        self.assertEqual((Path(self.root) / "carts/probe.cmx").read_bytes(), v1)
        self.assertEqual((self.tree() / "payload/version").read_bytes(), b"v1")

    def test_prepare_dev_cart_rejects_invalid_staged_and_reaps_stale_on_startup(self):
        self.dev_cart()
        for bad in ("../escape.tmp", "probe.cmx", ".push-no-suffix"):
            r = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=bad, staged_manifest=".push-sidecar.tmp")
            self.assertFalse(r["ok"], (bad, r))
            self.assertEqual(r["error"], "bad_staged")
        link = Path(self.root) / "carts/.push-link.cmx.tmp"
        link.symlink_to(Path(self.root) / "carts/probe.cmx")
        r = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=link.name, staged_manifest=".push-sidecar.tmp")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["error"], "bad_staged")
        link.unlink()
        archive, _, _ = self.stage_cart(cart())
        r = self.c.call("prepare_dev_cart", cart="probe.cmx", staged=archive.name)
        self.assertEqual(r["error"], "bad_staged")

        # Startup reaps abandoned staged files without removing real carts.
        abandoned = Path(self.root) / "carts/.push-crashed.cmx.tmp"
        abandoned.write_bytes(b"partial upload")
        self.sup.kill()
        self.c = self.sup.start()
        deadline = time.monotonic() + 5
        while abandoned.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(abandoned.exists())
        self.assertTrue((Path(self.root) / "carts/probe.cmx").is_file())

    def test_couchmix_dev_push_end_to_end_against_real_supervisor(self):
        import argparse
        import importlib.machinery
        import importlib.util
        import os
        import sys
        from unittest import mock

        tool = Path(__file__).resolve().parents[2] / "dev" / "couchmix-dev"
        loader = importlib.machinery.SourceFileLoader("cmdev_e2e", str(tool))
        spec = importlib.util.spec_from_loader("cmdev_e2e", loader)
        cmdev = importlib.util.module_from_spec(spec)
        loader.exec_module(cmdev)

        # Link ~/couchmix -> self.root in a temporary HOME so AGENT talks to this Supervisor.
        fake_home = Path(self.root) / "fake-home"
        fake_home.mkdir()
        os.symlink(self.root, fake_home / "couchmix")
        sock = self.sup.sock

        class LocalTarget:
            name = "console"

            def __str__(self):
                return "test-console"

            def ready(self):
                pass

            def python(self, script, *args):
                return [
                    "env", f"HOME={fake_home}", f"COUCHMIX_SOCKET={sock}",
                    sys.executable, "-c", script, *args,
                ]

        local_dir = Path(self.root) / "local-carts"
        local_dir.mkdir()
        cart_file = local_dir / "reefraff.cmx"
        v1 = cart(files=[("payload/level.pck", b"reef v1")])
        write_cart(cart_file, v1)
        v1_digest = dev_install.cart_digest(cart_file)
        lines = []

        with mock.patch.object(cmdev, "say", lambda msg, stream=None: lines.append(msg)):
            # 1. Plain push installs durably and leaves the game closed.
            cmdev.cmd_push(argparse.Namespace(cart=str(cart_file), launch=False), LocalTarget(), None)
            self.assertEqual(self.c.call("status")["state"], "idle")
            self.assertEqual(self.starts(), [])
            self.assertIn("installed in", lines[-1])

            # 2. Pressing Play reuses the installed tree with zero extraction.
            gate = self.hold("extract", "reefraff.cmx")
            mark = self.c.mark()
            self.c.call("launch", cart="reefraff.cmx")
            self.running(mark)
            self.assertFalse((Path(self.root) / "entered-extract-reefraff.cmx").exists())
            reused = [row for row in self.sup.events()
                      if row.get("kind") == "dev_install" and row.get("phase") == "reuse"
                      and row.get("cart") == "reefraff.cmx"]
            self.assertTrue(reused)
            self.assertTrue(reused[-1]["reused"])
            self.assertEqual(reused[-1]["asset_install_bytes"], 0)
            gate.unlink()

            # 3. Identical repeat push skips upload while v1 is running.
            with mock.patch.object(cmdev.Agent, "put", side_effect=AssertionError("unexpected re-upload")):
                cmdev.cmd_push(argparse.Namespace(cart=str(cart_file), launch=False), LocalTarget(), None)
            self.assertIn("(already installed)", lines[-1])

            # 4. Push v2 while v1 is running keeps v1 alive, then next Play runs v2 via reuse.
            v2 = cart(files=[("payload/level.pck", b"reef v2")])
            write_cart(cart_file, v2)
            cmdev.cmd_push(argparse.Namespace(cart=str(cart_file), launch=False), LocalTarget(), None)
            self.assertEqual(self.c.call("status")["state"], "running")
            self.c.call("quit")
            self.ended(mark)
            self.clean_staging(retired_sha=v1_digest)

            # 5. Failed push preserves v2 and leaves it playable with reuse.
            cart_file.write_bytes(b"corrupt cartridge")
            with self.assertRaisesRegex(cmdev.Fail, r"reefraff\.cmx was refused: malformed"):
                cmdev.cmd_push(argparse.Namespace(cart=str(cart_file), launch=False), LocalTarget(), None)
            self.assertEqual((Path(self.root) / "carts/reefraff.cmx").read_bytes(), v2)

            gate2 = self.hold("extract", "reefraff.cmx")
            mark2 = self.c.mark()
            self.c.call("launch", cart="reefraff.cmx")
            self.running(mark2)
            self.assertFalse((Path(self.root) / "entered-extract-reefraff.cmx").exists())
            self.assertEqual((self.tree() / "payload/level.pck").read_bytes(), b"reef v2")
            gate2.unlink()

            # 6. Two dev carts that both declare cover="cover.png" keep distinct covers.
            dir_a = local_dir / "game_a"
            dir_b = local_dir / "game_b"
            dir_a.mkdir()
            dir_b.mkdir()
            png_a = PNG + b"AAAA"
            png_b = PNG + b"BBBB"
            (dir_a / "cover.png").write_bytes(png_a)
            (dir_b / "cover.png").write_bytes(png_b)
            cart_a = dir_a / "alpha.cmx"
            cart_b = dir_b / "beta.cmx"
            write_cart(cart_a, cart(files=[("payload/a", b"a")]),
                       manifest={**DEFAULT_MANIFEST, "name": "Alpha", "cover": "cover.png"})
            write_cart(cart_b, cart(files=[("payload/b", b"b")]),
                       manifest={**DEFAULT_MANIFEST, "name": "Beta", "cover": "cover.png"})
            cmdev.cmd_push(argparse.Namespace(cart=str(cart_a), launch=False), LocalTarget(), None)
            cmdev.cmd_push(argparse.Namespace(cart=str(cart_b), launch=False), LocalTarget(), None)
            listed = self.c.call("list")
            self.assertIn("alpha.cmx", listed["covers"])
            self.assertIn("beta.cmx", listed["covers"])
            self.assertNotEqual(listed["covers"]["alpha.cmx"], listed["covers"]["beta.cmx"])
            self.assertEqual(Path(listed["covers"]["alpha.cmx"]).read_bytes(), png_a)
            self.assertEqual(Path(listed["covers"]["beta.cmx"]).read_bytes(), png_b)


class _SimIdleBase(Base):
    def sup_env(self):
        # A disposable stand-in for the guest start shell receives the
        # supervisor's TERM. Never signal the test runner's shell.
        self.start_shell = subprocess.Popen(["sleep", "30"])
        self.addCleanup(self.start_shell.wait)
        self.addCleanup(self.start_shell.terminate)
        return {"COUCHMIX_DEV_START_PID": str(self.start_shell.pid)}


class SimIdleStop(_SimIdleBase):
    extra = ("--drain-on-stop",)

    def test_reuse_cancels_timer_and_other_sessions_prevent_shutdown(self):
        first, next_session = "a" * 32, "b" * 32
        second = self.sup.client()
        self.assertTrue(self.c.call("status", dev_session=first)["ok"])
        second.call("status", dev_session=next_session)
        for session in (first, next_session):
            self.assertFalse(self.c.call("sim_idle_stop", seconds=0, dev_session=session)["accepted"])
        self.c.close()
        self.assertTrue(second.call("sim_idle_stop", seconds=.2, dev_session=next_session)["accepted"])
        second.call("status", retain_sim=True)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.start_shell.wait(timeout=1.5)
        self.assertFalse(second.call("sim_idle_stop", seconds=.2, dev_session=next_session)["accepted"])
        second.call("status", dev_session=next_session)
        self.assertTrue(second.call("sim_idle_stop", seconds=.2, dev_session=next_session)["accepted"])
        self.assertEqual(self.start_shell.wait(timeout=4), -signal.SIGTERM)

    def test_launcher_game_pauses_armed_timeout_and_idle_restarts_it(self):
        self.dev_cart()
        session = "c" * 32
        self.c.call("status", dev_session=session)
        self.assertTrue(self.c.call("sim_idle_stop", seconds=.6, dev_session=session)["accepted"])
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="running"))
        with self.assertRaises(subprocess.TimeoutExpired):
            self.start_shell.wait(timeout=1.5)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark)["reason"], "quit")
        self.assertEqual(self.start_shell.wait(timeout=5), -signal.SIGTERM)

    def test_last_remaining_dev_session_can_request_shutdown(self):
        first, newest = "a" * 32, "b" * 32
        self.c.call("status", dev_session=first)
        second = self.sup.client()
        second.call("status", dev_session=newest)
        second.close()
        deadline = time.monotonic() + 2
        while not self.c.call("sim_idle_stop", seconds=0, dev_session=first)["accepted"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)

    def test_launch_reclaims_or_clears_dev_session_ownership(self):
        self.dev_cart()
        session = "c" * 32
        self.c.call("status", dev_session=session)
        self.c.call("status", retain_sim=True)
        self.assertFalse(self.c.call("sim_idle_stop", seconds=0, dev_session=session)["accepted"])
        mark = self.c.mark()
        reply = self.c.call("launch", cart="probe.cmx", dev_session=session)
        self.assertTrue(reply["ok"], reply)
        self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="running"), self.c.msgs[mark:])
        self.assertTrue(self.c.call("quit_dev_session", dev_session=session)["stopping"])
        self.assertEqual(self.ended(mark)["reason"], "quit")
        self.assertTrue(self.c.call("sim_idle_stop", seconds=0, dev_session=session)["accepted"])
        # A non-dev launch clears ownership so an earlier dev session cannot stop the VM.
        mark = self.c.mark()
        reply = self.c.call("launch", cart="probe.cmx")
        self.assertTrue(reply["ok"], reply)
        self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="running"), self.c.msgs[mark:])
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark)["reason"], "quit")
        self.assertFalse(self.c.call("sim_idle_stop", seconds=0, dev_session=session)["accepted"])

    def test_base_idle_stop_arms_without_dev_session_and_respects_retain(self):
        # Hold the simulator open with a retaining client while a short base
        # timeout is armed; once that client disconnects, the idle timer fires.
        retainer = self.sup.client()
        self.assertTrue(retainer.call("status", retain_sim=True)["ok"])
        self.assertTrue(self.c.call("sim_idle_stop", seconds=0.3)["accepted"])
        with self.assertRaises(subprocess.TimeoutExpired):
            self.start_shell.wait(timeout=1.2)
        # Disabling with seconds=0 keeps the simulator up even after the retainer leaves.
        self.assertTrue(self.c.call("sim_idle_stop", seconds=0)["accepted"])
        retainer.close()
        with self.assertRaises(subprocess.TimeoutExpired):
            self.start_shell.wait(timeout=1.2)
        # Re-arming without dev_session stops the idle simulator automatically.
        self.assertTrue(self.c.call("sim_idle_stop", seconds=0.2)["accepted"])
        self.assertEqual(self.start_shell.wait(timeout=4), -signal.SIGTERM)

    def test_sim_activity_delays_idle_stop(self):
        self.assertTrue(self.c.call("sim_idle_stop", seconds=0.8)["accepted"])
        for _ in range(5):
            time.sleep(0.25)
            self.assertTrue(self.c.call("sim_activity")["ok"])
            self.assertIsNone(self.start_shell.poll(), "sim_activity should keep pushing back the deadline")
        self.assertEqual(self.start_shell.wait(timeout=4), -signal.SIGTERM)

    def test_dev_keep_running_disables_base_idle_stop(self):
        session, other = "d" * 32, "e" * 32
        self.assertTrue(self.c.call("sim_idle_stop", seconds=0.5)["accepted"])
        self.assertTrue(self.c.call("status", dev_session=session)["ok"])
        self.assertFalse(self.c.call("sim_idle_stop", dev_session=session, seconds=1, keep_running=True)["ok"])
        denied = self.c.call("sim_idle_stop", dev_session=other, seconds=0, keep_running=True)
        self.assertTrue(denied["ok"] and not denied["accepted"])
        reply = self.c.call("sim_idle_stop", dev_session=session, seconds=0, keep_running=True)
        self.assertEqual((reply["ok"], reply["accepted"], reply["state"]), (True, True, "idle"))
        with self.assertRaises(subprocess.TimeoutExpired):
            self.start_shell.wait(timeout=1.3)


class SimBaseIdleStop(_SimIdleBase):
    extra = ("--drain-on-stop", "--sim-idle-timeout", "0.4")

    def test_base_alone_stops(self):
        self.assertEqual(self.start_shell.wait(timeout=4), -signal.SIGTERM)

    def test_base_survives_dev_then_retaining_command(self):
        session = "a" * 32
        dev = self.sup.client()
        self.assertTrue(dev.call("status", dev_session=session)["ok"])
        self.assertTrue(dev.call("sim_idle_stop", dev_session=session, seconds=0.4)["accepted"])
        dev.close()
        retainer = self.sup.client()
        self.assertTrue(retainer.call("status", retain_sim=True)["ok"])
        retainer.close()
        self.assertEqual(self.start_shell.wait(timeout=4), -signal.SIGTERM)

    def test_base_survives_dev_session_that_dies(self):
        session = "b" * 32
        dev = self.sup.client()
        self.assertTrue(dev.call("status", dev_session=session)["ok"])
        dev.close()
        self.assertEqual(self.start_shell.wait(timeout=4), -signal.SIGTERM)

    def test_dev_keep_running_overrides_cli_base_timeout(self):
        session = "c" * 32
        dev = self.sup.client()
        self.assertTrue(dev.call("status", dev_session=session)["ok"])
        reply = dev.call("sim_idle_stop", dev_session=session, seconds=0, keep_running=True)
        self.assertEqual((reply["ok"], reply["accepted"], reply["state"]), (True, True, "idle"))
        dev.close()
        with self.assertRaises(subprocess.TimeoutExpired):
            self.start_shell.wait(timeout=1.3)


if __name__ == "__main__":
    unittest.main()
