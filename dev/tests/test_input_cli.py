"""Exercise the CLI's remote protocol against a local input socket."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "couchmix-dev"))


class LocalTarget:
    def reach(self):
        pass

    def python(self, script, *args):
        return [sys.executable, "-c", script, *args]


class InputCLI(unittest.TestCase):
    def test_invalid_pulse_is_rejected_before_connect(self):
        with patch.dict(CLI["main"].__globals__, {"make_target": lambda *_: LocalTarget()}):
            with self.assertRaises(SystemExit):
                CLI["main"](["input", "up:0ms"])

    @unittest.skipUnless(hasattr(socket, "AF_UNIX"), "requires Unix sockets")
    def test_each_pulse_releases_including_home_and_duration(self):
        got = []
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(Path(tmp) / "couchmix-input.sock"))
            listener.listen(1)

            def serve():
                conn, _ = listener.accept()
                with conn, conn.makefile("rb") as stream:
                    for line in stream:
                        msg = json.loads(line)
                        got.append((time.monotonic(), msg))
                        conn.sendall(b'{"event":"pads","pads":[]}\n')
                        conn.sendall(b'{"reply_to":"dev_input","ok":true}\n')

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            with patch.dict(CLI["main"].__globals__, {"make_target": lambda *_: LocalTarget()}), \
                    patch.dict(os.environ, {"COUCHMIX_INPUT_SOCKET": str(Path(tmp) / "couchmix-input.sock")}), redirect_stdout(io.StringIO()) as out:
                CLI["main"](["input", "--json", "--pad", "4", "A", "right:150ms", "home", "disconnect"])
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(json.loads(out.getvalue()), {"ok": True, "actions": 4, "pad": 4})
        self.assertTrue(all(m["pad"] == 4 and m["cmd"] == "dev_input" for _, m in got))
        self.assertEqual([m["op"] for _, m in got], ["connect", "state", "release"] * 3 + ["disconnect"])
        self.assertEqual([m["buttons"] for _, m in got if "buttons" in m], [["a"], ["right"], ["guide"]])
        self.assertGreaterEqual(got[5][0] - got[4][0], .14)
