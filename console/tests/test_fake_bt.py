import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest

from fake_bt import FakeBt


class BluetoothFixture(unittest.TestCase):
    def test_close_retires_the_listener_and_connected_workers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "bt.sock")
            previous_threads = set(threading.enumerate())
            peer = FakeBt(path)
            self.addCleanup(peer.close)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(path)
                client.sendall(b'{"cmd":"status"}\n')
                with client.makefile("rb") as replies:
                    self.assertTrue(json.loads(replies.readline())["ok"])
                    workers = set(threading.enumerate()) - previous_threads
                    self.assertTrue(workers)
                    peer.close()
                    self.assertEqual(replies.readline(), b"")
            self.assertFalse(Path(path).exists())
            self.assertFalse(any(thread.is_alive() for thread in workers))
