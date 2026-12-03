"""Simulator setup overlaps the SDK and opens the viewer on the first successful launch."""
from argparse import Namespace
from contextlib import nullcontext
import io
import threading
import unittest
from unittest.mock import Mock, patch

from test_tool import load_tool

cli = load_tool()
cli.dev_modules()
import msb_host
from sdk.progress import BootstrapProgress
import terminal_ui


class DevBootstrap(unittest.TestCase):
    def test_sdk_and_image_overlap(self):
        sdk_started, image_started = threading.Event(), threading.Event()
        env = {"CC": "prepared"}
        sim = cli.Sim()
        project = Namespace(cfg={"toolchain": "couchmix-1"}, build_cmd="make", _sdk_env=None)

        def sdk(progress):
            sdk_started.set()
            self.assertTrue(image_started.wait(2))
            progress("Downloading Zig", 64, 128)
            return env

        def image(*args, **kwargs):
            self.assertTrue(sdk_started.wait(2))
            image_started.set()

        with BootstrapProgress("demo", io.StringIO()) as display, \
                patch.object(sim, "image", return_value="pinned"), \
                patch.object(sim, "lifecycle", return_value=nullcontext()), \
                patch.object(sim, "record", return_value=None), patch.object(sim, "run", side_effect=image), \
                patch.object(sim, "wait_ready"), patch.object(msb_host, "ensure_msb", return_value="runtime"), \
                patch.object(cli.sdk_module(), "build_environment", side_effect=sdk):
            with cli.prepare_dev_sim(Namespace(mode=None), sim, project, display) as future:
                self.assertIs(future.result(), env)
            self.assertEqual([row.status for row in display.steps], ["done", "done", "done", "pending"])

    def test_external_build_skips_sdk(self):
        sim = Mock()
        sim.lifecycle.return_value = nullcontext()
        with patch.object(cli, "sdk_module", side_effect=AssertionError("unexpected SDK setup")):
            with cli.prepare_dev_sim(Namespace(mode=None), sim, Namespace(build_cmd="make", cfg={}), Mock()) as future:
                self.assertIsNone(future)
        sim.up.assert_called_once()

    def test_viewer_waits_through_failed_sdk_setup_and_opens_only_once(self):
        for no_open in (False, True):
            with self.subTest(no_open=no_open):
                sim = cli.Sim()
                cycles = []
                project = Mock(build_cmd="build", name="demo")
                project.scan.return_value = {}
                project.build.return_value = (True, "", 0.0)
                sdk_future = Mock()
                sdk_future.result.side_effect = cli.Fail("SDK download failed")
                terminal = Mock(tty=False)
                terminal.key.side_effect = ["", "r", "r", KeyboardInterrupt()]
                logs = Mock()
                logs.proc.poll.return_value = None

                def cycle(*args, build, **kwargs):
                    cycles.append(build[0])
                    return build[0], None, False

                with BootstrapProgress("demo", io.StringIO()) as display, \
                        patch.object(cli, "dev_agent", return_value=nullcontext(Mock())), \
                        patch.object(sim, "python"), patch.object(cli, "report", return_value=0), \
                        patch.object(terminal_ui, "Terminal", return_value=nullcontext(terminal)), \
                        patch.object(terminal_ui, "LiveLog", return_value=logs), \
                        patch.object(cli, "project_watcher", return_value=nullcontext(Mock())), \
                        patch.object(cli, "viewer_attachment", return_value=nullcontext()), \
                        patch.object(cli, "viewer_post"), patch.object(cli, "cycle", side_effect=cycle), \
                        patch.object(cli, "say"), patch.object(cli, "open_viewer",
                            side_effect=lambda url: self.assertEqual(cycles, [False, True])) as browser, \
                        self.assertRaises(KeyboardInterrupt):
                    cli.dev_session(Namespace(no_open=no_open, verbose=False, viewer_port=None),
                                    project, sim, set(), display, sdk_future)
                self.assertEqual(cycles, [False, True, True])
                self.assertEqual(browser.call_count, 0 if no_open else 1)
