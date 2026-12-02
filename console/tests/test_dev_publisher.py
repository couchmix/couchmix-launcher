"""Paired publishers retain exact project scope through the stock library stack."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

CONSOLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CONSOLE))
from library import catalog, dev_publisher, fetch
from library import urls
from fault_server import FaultServer
from test_library_kit import DEFAULT_MANIFEST, PNG, Supervisor, cart, cart_manifest_bytes

HOST = "192.168.101.2"
PREFIX = "/cmx/" + "12" * 16 + "/"


class Publisher(unittest.TestCase):
    def test_literal_lan_scope(self):
        base = f"http://{HOST}:8940{PREFIX}"
        expected = (HOST, 8940, "12" * 16)
        self.assertEqual(dev_publisher.scope(base + "packs/Caf%C3%A9%20EP"), expected)
        default_port = base.replace(":8940", ":80") + "cart"
        self.assertEqual(dev_publisher.for_request(default_port, urls.normalize(default_port)),
                         (HOST, 80, "12" * 16))
        for authority in (HOST + ":", HOST + ":0", HOST + ":080"):
            self.assertIsNone(dev_publisher.scope(base.replace(HOST + ":8940", authority) + "cart"))
        for ending in ("", "../file", "%2e%2e/file", "packs%2fescape", "%5cwindows", "file?q=x"):
            self.assertIsNone(dev_publisher.scope(base + ending))
        for host in ("127.0.0.2", "publisher.local", "93.184.216.34", "0.0.0.0"):
            self.assertIsNone(dev_publisher.scope(base.replace(HOST, host) + "cart"))
        self.assertIsNone(dev_publisher.for_request("https://public.example/game", base + "cart"))
        self.assertIsNone(catalog._manifest_url(base + "game.cmx.json", "http://public.example/catalog"))
        self.assertIsNone(dev_publisher.for_request(base + "manifest", base.replace(":8940", ":8888") + "game"))
        self.assertFalse(dev_publisher.allowed(expected, HOST, 8940, "127.0.0.1", 8940))
        self.assertFalse(dev_publisher.allowed(expected, HOST, 8940, HOST, 22))
        with self.assertRaises(fetch.Fail):
            fetch._check_endpoint(expected, HOST, 8940, ("93.184.216.34", 8940), False)

    def test_stock_add_update_cover_and_packs(self):
        if not all(shutil.which(cmd) for cmd in ("unshare", "ip")) or not sys.platform.startswith("linux"):
            self.skipTest("requires a Linux network namespace")
        # Only the isolated child gets a private address. No HTTP listener
        # opens on a physical LAN interface on the test machine.
        prefix = ["unshare", "-Urn", "--"]
        if subprocess.run(prefix + ["true"], capture_output=True).returncode:
            self.skipTest("user and network namespaces unavailable")
        subprocess.run(prefix + [sys.executable, __file__, "isolated"], check=True, timeout=50)


def isolated():
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    subprocess.run(["ip", "addr", "add", HOST + "/32", "dev", "lo"], check=True)
    # hold() receives the CLI's explicit port. The library canonicalizes
    # port 80 away when following catalog, manifest, cover and pack URLs.
    with FaultServer(host=HOST, port=80) as srv, tempfile.TemporaryDirectory() as root:
        add = urls.normalize(srv.url(PREFIX + "game.cmx.json"))
        publisher = srv.url(PREFIX + "catalog.json")
        env = dict(os.environ, PYTHONPATH=str(CONSOLE), SSH_CONNECTION=f"{HOST} 41122 192.168.101.3 22")
        with subprocess.Popen([sys.executable, "-c", "import sys; from library.dev_publisher import hold; hold(sys.argv[1])",
                               publisher], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as lease:
            try:
                assert lease.stdout.readline() == b"ready\n"
                run_library(srv, root, add, publisher)
            finally:
                lease.stdin.close()
        assert lease.returncode == 0
        with unittest.TestCase().assertRaises(fetch.Fail):
            catalog.fetch_catalog(publisher)


def run_library(srv, root, add, publisher):
    srv.put(PREFIX + "catalog.json", json.dumps({"couchmix_catalog": 1, "name": "Probe",
                                                "games": [{"manifest": "game.cmx.json"}]}).encode())
    content = b"entire content pack"
    pack_url = "packs/Caf%C3%A9%20chapter"
    cover_url = "Caf%C3%A9%20cover.png"
    bundle = {"id": "chapter", "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
              "delivery": "essential", "url": pack_url}
    obj = {**DEFAULT_MANIFEST, "cover": cover_url, "packs": {"items": [bundle]}}
    srv.put(PREFIX + pack_url, content)
    srv.put(PREFIX + cover_url, PNG)

    def release(number):
        data = cart(files=[("release", str(number).encode())])
        filename = f"game-r{number}.cmx"
        srv.put(PREFIX + filename, data)
        srv.put(PREFIX + "game.cmx.json", cart_manifest_bytes(data, obj, cart_url=filename, release=number))

    # A public-origin HTTP redirect to the active publisher is denied. The
    # synthetic public address exists only on this child's loopback device.
    public_ip = "93.184.216.34"
    subprocess.run(["ip", "addr", "add", public_ip + "/32", "dev", "lo"], check=True)
    with FaultServer(host=public_ip) as public:
        public.always("/catalog", {"kind": "redirect", "to": publisher})
        with unittest.TestCase().assertRaises(fetch.Fail):
            catalog.fetch_catalog(public.url("/catalog"))

    release(1)
    sup = Supervisor(root, allow_private=False)
    c = sup.start()
    try:
        reply = c.call("add", url=publisher)
        cid = reply["catalog"]["id"]
        end = time.monotonic() + 10
        while time.monotonic() < end:
            shelf = c.call("catalog", id=cid)
            if shelf.get("games"):
                break
            time.sleep(.05)
        assert shelf["games"][0]["manifest"] == add, shelf
        mark = c.mark()
        gid = c.call("add", url=add)["id"]
        assert c.wait_event("download", mark, 10, id=gid, state="installed"), sup.output()
        installed = Path(sup.dirs["library"]) / gid
        end = time.monotonic() + 8
        while time.monotonic() < end and not (installed / "packs/chapter").exists():
            time.sleep(.1)
        assert (installed / "packs/chapter").read_bytes() == content
        assert (installed / "cover.png").read_bytes() == PNG
        lease = dev_publisher.scope(add)
        wrong = (socket.AF_INET, socket.SOCK_STREAM, 0, "", (HOST, lease[1] + 1))
        with mock.patch("socket.getaddrinfo", return_value=[wrong]), unittest.TestCase().assertRaises(fetch.Fail):
            catalog.fetch_catalog(publisher)
        release(2)
        mark = c.mark()
        assert c.call("check_update", id=gid)["ok"]
        assert c.wait_event("update_check", mark, 10, id=gid, state="available")
        mark = c.mark()
        assert c.call("update", id=gid)["ok"]
        assert c.wait_event("download", mark, 10, id=gid, state="installed")
        assert (installed / "root/release").read_bytes() == b"2"
    finally:
        sup.cleanup()


if __name__ == "__main__":
    if sys.argv[1:] == ["isolated"]:
        isolated()
    else:
        unittest.main()
