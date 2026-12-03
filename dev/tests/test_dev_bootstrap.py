"""Simulator setup overlaps the SDK and opens the viewer on the first successful launch."""
from argparse import Namespace
from contextlib import contextmanager, nullcontext, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import time
import threading
import unittest
from unittest.mock import Mock, patch

from test_tool import load_tool

cli = load_tool()
cli.dev_modules()
import msb_host
from sdk import bootstrap
from sdk.progress import BootstrapProgress
import terminal_ui
from viewer_push import Attachment


class DevBootstrap(unittest.TestCase):
    def test_sdk_and_first_compile_overlap_guest_boot(self):
        sim = cli.Sim()
        project = Mock(cfg={"toolchain": "couchmix-1"}, build_cmd="make", _sdk_env=None)
        built = threading.Event()

        def compile(*, tick, profile):
            self.assertEqual(profile, "dev")
            self.assertEqual(project._sdk_env["CC"], "prepared")
            built.set()
            return (True, "compiled", .12)

        project.build.side_effect = compile
        project.scan.return_value = {"main.c": (0, 10)}
        sdk_started = threading.Event()
        display = BootstrapProgress("demo", io.StringIO())

        with tempfile.TemporaryDirectory() as path:
            mark = Path(path, "image-started")
            worker = ("import sys, time, pathlib; print('{\"progress\": [\"download\", 0, 128]}', flush=True); "
                      "p = pathlib.Path(sys.argv[1]); deadline = time.monotonic()+3\n"
                      "while not p.exists() and time.monotonic()<deadline: time.sleep(.01)\n"
                      "assert p.exists(); print('{\"environment\": {\"CC\": \"prepared\"}}')")
            @contextmanager
            def sdk(progress):
                setup = bootstrap.Preparation([sys.executable, "-c", worker, str(mark)], progress)
                try:
                    yield setup
                finally:
                    setup.cancel()

            def image(*args, **kwargs):
                self.assertTrue(sdk_started.wait(3))
                mark.touch()
                self.assertTrue(built.wait(5), "compilation waited for the VM")

            render_update = display.update

            def update(step, *event):
                render_update(step, *event)
                if step == 3:
                    sdk_started.set()

            with display, patch.object(sim, "image", return_value="pinned"), \
                    patch.object(msb_host, "sim_host_issue", return_value=None), \
                    patch.object(sim, "lifecycle", return_value=nullcontext()), \
                    patch.object(sim, "record", return_value=None), patch.object(sim, "run", side_effect=image), \
                    patch.object(sim, "wait_ready"), patch.object(msb_host, "ensure_msb", return_value="runtime"), \
                    patch.object(bootstrap, "prepare", sdk), patch.object(display, "update", side_effect=update):
                with cli.prepare_dev_sim(Namespace(mode=None), sim, project, display) as future:
                    self.assertEqual(future.result(), (True, "compiled", .12))
                    self.assertEqual(future.snapshot, {"main.c": (0, 10)})
                self.assertEqual([row.status for row in display.steps], ["done", "done", "done", "active"])

    def test_failed_boot_cancels_an_in_flight_build(self):
        sim = Mock()
        sim.lifecycle.return_value = nullcontext()
        setup = Mock()
        setup.result.return_value = {"CC": "prepared"}
        project = Mock(cfg={"toolchain": "couchmix-1"}, build_cmd="make")
        started = threading.Event()
        stopped = threading.Event()

        def compile(*, tick, profile):
            started.set()
            try:
                while True:
                    tick()
                    time.sleep(.01)
            finally:
                stopped.set()

        def boot(*args, **kwargs):
            self.assertTrue(started.wait(3))
            raise cli.Fail("boot failed")

        project.build.side_effect = compile
        sim.up.side_effect = boot
        with patch.object(bootstrap, "prepare", return_value=nullcontext(setup)), \
                self.assertRaisesRegex(cli.Fail, "boot failed"):
            with cli.prepare_dev_sim(Namespace(mode=None), sim, project, Mock()):
                self.fail("guest was never ready")
        self.assertTrue(stopped.is_set())
        setup.cancel.assert_called_once_with()

    def test_edit_after_early_compile_rebuilds_in_watch_loop(self):
        sim = cli.Sim()
        project = Mock(build_cmd="make", name="demo", created_outputs=None)
        project.scan.return_value = {"main.c": (2, 10)}
        project.build.return_value = (True, "edited", 0.0)
        compiled = Mock(snapshot={"main.c": (1, 10)})
        compiled.result.return_value = (True, "first", 0.0)
        logs = Mock()
        logs.proc.poll.return_value = None
        watcher = Mock()
        builds = []

        def cycle(*args, build, **kwargs):
            builds.append(build[1])
            if len(builds) == 2:
                raise cli.DevQuit()
            return True, None, False

        with BootstrapProgress("demo", io.StringIO()) as display, \
                patch.object(cli, "dev_agent", return_value=nullcontext(Mock())), \
                patch.object(sim, "python"), patch.object(cli, "report", return_value=0), \
                patch.object(terminal_ui, "Terminal", return_value=nullcontext(Mock(tty=False))), \
                patch.object(terminal_ui, "LiveLog", return_value=logs), \
                patch.object(cli, "project_watcher", return_value=nullcontext(watcher)), \
                patch.object(cli, "viewer_attachment", return_value=nullcontext()), \
                patch.object(cli, "viewer_post"), patch.object(cli, "cycle", side_effect=cycle), \
                patch.object(cli, "announce_sim_viewer"), redirect_stdout(io.StringIO()), \
                self.assertRaises(cli.DevQuit):
            cli.dev_session(Namespace(no_open=True, verbose=False, viewer_port=None), project, sim, set(), display, compiled)
        self.assertEqual(builds, ["first", "edited"])
        project.build.assert_called_once()

    def test_failed_preflight_never_starts_sdk(self):
        sim = cli.Sim()
        project = Namespace(cfg={"toolchain": "couchmix-1"}, build_cmd="make")
        with patch.object(sim, "lifecycle", return_value=nullcontext()), \
                patch.object(sim, "image", return_value="pinned"), \
                patch.object(msb_host, "sim_host_issue", return_value="unsupported"), \
                patch.object(bootstrap, "prepare") as prepare:
            for mode, error in [("wrong", "mode"), (None, "unsupported")]:
                with self.subTest(mode=mode), self.assertRaisesRegex(cli.Fail, error):
                    with cli.prepare_dev_sim(Namespace(mode=mode), sim, project, Mock()):
                        self.fail("unsupported configuration started a session")
            prepare.assert_not_called()

    def test_cancel_reaps_a_stalled_sdk_worker_and_its_helper(self):
        progress = Mock()
        ready = threading.Event()
        progress.update.side_effect = lambda *event: ready.set()
        # The helper inherits stdout. The reader reaches EOF only after both exit.
        code = ("import subprocess, sys, time; "
                "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
                "print('{\"progress\": [\"extracting\", null, null]}', flush=True); child.wait()")
        setup = bootstrap.Preparation([sys.executable, "-c", code], progress)
        try:
            self.assertTrue(ready.wait(5))
            start = time.monotonic()
            setup.cancel()
            self.assertLess(time.monotonic() - start, 5)
            self.assertIsNotNone(setup.process.returncode)
            self.assertFalse(setup.reader.is_alive())
        finally:
            setup.cancel()

    def test_closed_progress_pipe_reaps_worker(self):
        progress = Mock()
        progress.update.side_effect = progress.fail.side_effect = BrokenPipeError("closed pipe")
        code = "import time; print('{\"progress\": [\"download\", 0, 128]}', flush=True); time.sleep(30)"
        setup = bootstrap.Preparation([sys.executable, "-c", code], progress)
        try:
            self.assertTrue(setup.finished.wait(3))
            with self.assertRaisesRegex(RuntimeError, "closed pipe"):
                setup.result()
            self.assertIsNotNone(setup.process.returncode)
        finally:
            setup.cancel()

    def test_quit_while_waiting_for_bootstrap_reaps_sdk_worker(self):
        with BootstrapProgress("demo", io.StringIO()) as display:
            setup = bootstrap.Preparation([sys.executable, "-c", "import time; time.sleep(30)"], display)
            self.addCleanup(setup.cancel)
            quit_key = Mock(side_effect=cli.DevQuit)
            with self.assertRaises(cli.DevQuit), cli.cancel_bootstrap_on_error(display, setup):
                setup.result(tick=quit_key)
            quit_key.assert_called_once_with()
            self.assertTrue(display.closed)
            self.assertIsNotNone(setup.process.poll())
            self.assertFalse(setup.reader.is_alive())

    def test_interrupted_workers_stop_before_dev_session_cleanup(self):
        setup = Mock()
        with BootstrapProgress("demo", io.StringIO()) as progress:
            progress.start(3, "Preparing SDK")
            with self.assertRaises(KeyboardInterrupt):
                try:
                    with cli.cancel_bootstrap_on_error(progress, setup):
                        raise KeyboardInterrupt()
                finally:
                    self.assertTrue(progress.closed)
                    setup.cancel.assert_called_once_with()
            self.assertEqual(progress.steps[2].detail, "Interrupted")

    def test_pairing_change_logs_through_the_bootstrap_display(self):
        display = Mock(closed=False, tty=True)
        token = cli.bootstrap_display.set(display)
        try:
            viewer = Attachment(5999, None, lambda: False, None, None, cli.say)
            with patch.object(sys.stdout, "isatty", return_value=True), patch.object(viewer, "exchange"), viewer:
                viewer.thread.join(3)
            display.log.assert_called_once_with("The selected TV pairing changed. Push to paired TV is detached.")
        finally:
            cli.bootstrap_display.reset(token)

    def test_external_build_skips_sdk(self):
        sim = Mock()
        sim.lifecycle.return_value = nullcontext()
        with patch.object(bootstrap, "prepare", side_effect=AssertionError("unexpected SDK setup")):
            with cli.prepare_dev_sim(Namespace(mode=None), sim, Namespace(build_cmd="make", cfg={}), Mock()) as future:
                self.assertIsNone(future)
        sim.up.assert_called_once()

    def test_viewer_waits_through_failed_sdk_setup_and_opens_only_once(self):
        for no_open in (False, True):
            with self.subTest(no_open=no_open):
                sim = cli.Sim()
                cycles = []
                project = Mock(build_cmd="build", name="demo", created_outputs=None)
                project.scan.return_value = {}
                project.build.return_value = (True, "", 0.0)
                first_build = Mock(snapshot={})
                first_build.result.side_effect = RuntimeError("\x1b[2JSDK download failed")
                terminal = Mock(tty=True)
                keys = []
                terminal.key.side_effect = lambda: keys.pop() if keys else ""
                watcher = Mock()
                def next_iteration(timeout):
                    if len(cycles) >= 3:
                        raise KeyboardInterrupt()
                    keys.append("r")
                watcher.wait.side_effect = next_iteration
                logs = Mock()
                logs.proc.poll.return_value = None

                original_cycle = cli.cycle
                terminal.style.side_effect = lambda line, kind: f"\x1b[31m{line}\x1b[0m"

                def cycle(*args, build, **kwargs):
                    cycles.append(build[0])
                    if not build[0]:
                        return original_cycle(*args, build=build, **kwargs)
                    return True, None, False

                stream = io.StringIO()
                with redirect_stdout(stream), BootstrapProgress("demo", stream) as display, \
                        patch.object(cli, "dev_agent", return_value=nullcontext(Mock())), \
                        patch.object(sim, "python"), patch.object(cli, "report", return_value=0), \
                        patch.object(terminal_ui, "Terminal", return_value=nullcontext(terminal)), \
                        patch.object(terminal_ui, "LiveLog", return_value=logs), \
                        patch.object(cli, "project_watcher", return_value=nullcontext(watcher)), \
                        patch.object(cli, "viewer_attachment", return_value=nullcontext()), \
                        patch.object(cli, "viewer_post"), patch.object(cli, "cycle", side_effect=cycle), \
                        patch.object(cli, "open_viewer",
                            side_effect=lambda url, **kwargs: self.assertEqual(cycles, [False, True])) as browser, \
                        self.assertRaises(KeyboardInterrupt):
                    cli.dev_session(Namespace(no_open=no_open, verbose=False, viewer_port=None),
                                    project, sim, set(), display, first_build)
                output = stream.getvalue()
                self.assertLess(output.index("Edit to retry"), output.index("\x1b[31m"))
                self.assertNotIn("Building & launching demo  Building", output)
                self.assertIn("SDK download failed\x1b[0m", output)
                self.assertNotIn("\x1b[2J", output)
                self.assertEqual(cycles, [False, True, True])
                self.assertEqual(browser.call_count, 0 if no_open else 1)
