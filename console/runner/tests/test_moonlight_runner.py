"""Security, networking, jail, C runtime adapter, and live-stream shim tests
for Milestone 023 (couchmix-moonlight).

Verifies:
  1. Manifest & tree walls:
     - Untrusted .cmx, Manifest(obj), manifest.check_tree(), run.read_manifest(),
       run.unpack(), and validate.validate() refuse "runtime": "couchmix-moonlight"
       by default (Refused("runtime_unsupported")).
     - Accepted ONLY when allow_internal_runtime=True is explicitly passed.
     - COUCHMIX_LIVE_STREAM is refused in cart manifest env.
     - save.max_bytes == 0 is accepted (and default) for couchmix-moonlight.
  2. Jail & hardware decoder isolation walls:
     - couchmix-1, couchmix-libretro, couchmix-tic80, couchmix-love, and
       couchmix-web can NEVER request network_mode="lan_stream", lan_stream_host,
       moonlight_launch, moonlight_creds_dir, video_decoders, COUCHMIX_LIVE_STREAM,
       or /dev/video*, /dev/media*, /dev/mpp_service, /dev/rga, /dev/dma_heap.
     - couchmix-moonlight receives COUCHMIX_LIVE_STREAM=1, lan_stream --block-fd
       (with NO /etc/resolv.conf), read-only launch/creds binds, hardware decoder
       device binds, native_scale control, and NO writable /save bind-mount.
  3. LAN streaming network boundary:
     - network_policy.py remains SCOPE="public-internet" and RFC1918/LAN/loopback
       remain unconditionally denied for .cmx carts.
     - lan_stream validates a single unicast IPv4 target and rejects loopback,
       0.0.0.0/8, link-local, multicast, broadcast, gateway 10.0.2.2, TAP
       10.0.2.100, IPv6, hostnames, and injection strings.
     - In-namespace nftables ruleset defaults to drop and permits ONLY the single
       paired IP on TCP {47984, 47989, 48010} and UDP {47998, 47999, 48000, 48010},
       with no DNS and no loopback rule.
  4. C wrapper (couchmix-moonlight) & live-stream shim (COUCHMIX_LIVE_STREAM=1):
     - Compiles couchmix_moonlight.c cleanly with -Wall -Wextra -Werror, parses
       stream.json + stream-launch.json, launches a test double with sanitized argv
       and Wayland/SDL/Qt env while keeping LD_PRELOAD intact, and rejects tampered
       app_id, mismatched host_uuid, non-IPv4/loopback/gateway host, invalid codec/
       audio/bounds, and flag injection.
     - Compiles couchmix-shim.so and shim_live_stream_test cleanly with -Werror and
       verifies live-stream S/P/R/Q contract without blocking presentation or audio.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

CONSOLE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import validate  # noqa: E402
from runner import jail, manifest, network, network_linux, network_policy, run  # noqa: E402

RUNNER_DIR = os.path.join(CONSOLE, "runner")
RUNTIMES_SRC_DIR = os.path.join(RUNNER_DIR, "runtimes")


def _moonlight_manifest(**overrides):
    obj = {
        "couchmix": 1,
        "name": "Steam Big Picture",
        "runtime": "couchmix-moonlight",
        "adapter": "moonlight",
        "payload": "payload/stream.json",
        "save": {"max_bytes": 0},
    }
    obj.update(overrides)
    return obj


class MoonlightManifestSecurityTests(unittest.TestCase):
    def test_runtime_spec_registered_as_console_only(self):
        self.assertIn("couchmix-moonlight", manifest.RUNTIME_ADAPTERS)
        self.assertIn("couchmix-moonlight", manifest.INTERNAL_RUNTIMES)
        self.assertNotIn("couchmix-moonlight", manifest.CART_RUNTIMES)
        spec = manifest.RUNTIME_ADAPTERS["couchmix-moonlight"]
        self.assertEqual(spec["binary"], "couchmix-moonlight")
        self.assertEqual(spec["max_payload_bytes"], 16 * 1024)
        self.assertEqual(spec["default_save_bytes"], 0)
        self.assertEqual(spec["env"], {})
        self.assertTrue(spec["console_only"])
        self.assertEqual(spec["adapters"]["moonlight"]["extensions"], (".json",))
        self.assertEqual(spec["adapters"]["moonlight"]["label"], "Stream")
        self.assertEqual(manifest.adapter_label("couchmix-moonlight", "moonlight"), "Stream")

    def test_untrusted_manifest_and_check_tree_refuse_couchmix_moonlight_by_default(self):
        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest(_moonlight_manifest())
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "payload"))
            with open(os.path.join(tmp, "manifest.json"), "w") as f:
                json.dump(_moonlight_manifest(), f)
            with open(os.path.join(tmp, "payload", "stream.json"), "w") as f:
                json.dump({"host_uuid": "host-1", "app_id": 881448767}, f)

            with self.assertRaises(manifest.Refused) as ctx:
                manifest.check_tree(tmp, check_program=False)
            self.assertEqual(ctx.exception.reason, "runtime_unsupported")

            with self.assertRaises(manifest.Refused) as ctx:
                run.read_manifest(tmp)
            self.assertEqual(ctx.exception.reason, "runtime_unsupported")

            # Untrusted .cmx archive declaring couchmix-moonlight must be refused by
            # both validate.validate() and run.unpack().
            cmx = os.path.join(tmp, "evil-moonlight.cmx")
            with zipfile.ZipFile(cmx, "w") as z:
                z.writestr("manifest.json", json.dumps(_moonlight_manifest()))
                z.writestr("payload/stream.json", json.dumps({"host_uuid": "host-1", "app_id": 1}))
            res = validate.validate(cmx)
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "runtime_unsupported")

            dest = os.path.join(tmp, "unpacked")
            os.mkdir(dest)
            with self.assertRaises(manifest.Refused) as ctx:
                run.unpack(cmx, dest)
            self.assertEqual(ctx.exception.reason, "runtime_unsupported")

    def test_allow_internal_runtime_accepts_valid_moonlight_manifest_and_zero_save(self):
        m = manifest.Manifest(_moonlight_manifest(), allow_internal_runtime=True)
        self.assertEqual(m.runtime, "couchmix-moonlight")
        self.assertTrue(m.is_builtin_runtime)
        self.assertTrue(m.is_internal_runtime)
        self.assertEqual(m.adapter, "moonlight")
        self.assertEqual(m.payload, "payload/stream.json")
        self.assertEqual(m.save_max, 0)
        self.assertEqual(m.host_exec(), ["/usr/lib/couchmix/runtimes/couchmix-moonlight", "/app/payload/stream.json"])

        # Omitting save defaults to 0 bytes.
        raw = _moonlight_manifest()
        raw.pop("save")
        m2 = manifest.Manifest(raw, allow_internal_runtime=True)
        self.assertEqual(m2.save_max, 0)

        with tempfile.TemporaryDirectory() as tmp:
            rt_dir = os.path.join(tmp, "rt")
            os.makedirs(rt_dir)
            fake_bin = os.path.join(rt_dir, "couchmix-moonlight")
            open(fake_bin, "wb").close()
            os.chmod(fake_bin, 0o755)
            tree = os.path.join(tmp, "tree")
            os.makedirs(os.path.join(tree, "payload"))
            with open(os.path.join(tree, "manifest.json"), "w") as f:
                json.dump(_moonlight_manifest(), f)
            with open(os.path.join(tree, "payload", "stream.json"), "w") as f:
                json.dump({"host_uuid": "host-1", "app_id": 881448767}, f)
            checked = manifest.check_tree(tree, allow_internal_runtime=True, runtimes_dir=rt_dir)
            self.assertEqual(checked.runtime, "couchmix-moonlight")

    def test_live_stream_env_forbidden_in_cart_manifests(self):
        self.assertFalse(manifest.env_key_allowed("COUCHMIX_LIVE_STREAM"))
        self.assertIn("COUCHMIX_LIVE_STREAM", manifest.ENV_KEYS)
        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest({
                "couchmix": 1,
                "exec": ["bin/game"],
                "env": {"COUCHMIX_LIVE_STREAM": "1"},
            })
        self.assertEqual(ctx.exception.reason, "bad_env")

    def test_moonlight_manifest_rejects_exec_env_endpoints_and_bad_payload(self):
        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest(_moonlight_manifest(exec=["bin/evil"]), allow_internal_runtime=True)
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest(_moonlight_manifest(env={"FOO": "bar"}), allow_internal_runtime=True)
        self.assertEqual(ctx.exception.reason, "bad_env")

        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest(
                _moonlight_manifest(net={"endpoints": [{"host": "example.com", "port": 443, "proto": "tcp"}]}),
                allow_internal_runtime=True,
            )
        self.assertEqual(ctx.exception.reason, "manifest_damaged")

        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest(_moonlight_manifest(payload="payload/stream.sh"), allow_internal_runtime=True)
        self.assertEqual(ctx.exception.reason, "bad_exec")


class MoonlightJailWallsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-ml-jail-")
        self.runtimes = os.path.join(self.tmp, "runtimes")
        os.makedirs(self.runtimes)
        for name in ("couchmix-libretro", "couchmix-tic80", "couchmix-love", "couchmix-web", "couchmix-moonlight"):
            p = os.path.join(self.runtimes, name)
            open(p, "wb").close()
            os.chmod(p, 0o755)
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(self.root, "payload"))
        self.save = os.path.join(self.tmp, "save")
        os.makedirs(self.save)
        self.shim = os.path.join(self.tmp, "shim.so")
        open(self.shim, "wb").close()
        self.launch_json = os.path.join(self.tmp, "stream-launch.json")
        with open(self.launch_json, "w") as f:
            json.dump({"host": "192.168.1.50", "app_id": 1}, f)
        self.creds_dir = os.path.join(self.tmp, "creds")
        os.makedirs(self.creds_dir)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _other_runtime_manifests(self):
        return [
            ("couchmix-1", manifest.Manifest({"couchmix": 1, "exec": ["bin/game"]})),
            ("couchmix-libretro", manifest.Manifest({
                "couchmix": 1, "runtime": "couchmix-libretro", "adapter": "libretro-gba", "payload": "payload/g.gba",
            })),
            ("couchmix-tic80", manifest.Manifest({
                "couchmix": 1, "runtime": "couchmix-tic80", "adapter": "tic80", "payload": "payload/g.tic",
            })),
            ("couchmix-love", manifest.Manifest({
                "couchmix": 1, "runtime": "couchmix-love", "adapter": "love", "payload": "payload/g.love",
            })),
            ("couchmix-web", manifest.Manifest({
                "couchmix": 1, "runtime": "couchmix-web", "adapter": "web-html5", "payload": "payload/index.html",
            })),
        ]

    def test_other_runtimes_can_never_request_moonlight_capabilities(self):
        fake_decoders = ["/dev/video0", "/dev/media0", "/dev/mpp_service", "/dev/rga", "/dev/dma_heap"]
        for name, man in self._other_runtime_manifests():
            with self.subTest(runtime=name):
                with self.assertRaises(manifest.Refused):
                    jail.Jail(self.root, self.save, man, shim=self.shim, runtimes_dir=self.runtimes, dri=[],
                              network_mode="lan_stream", lan_stream_host="192.168.1.50")
                with self.assertRaises(manifest.Refused):
                    jail.Jail(self.root, self.save, man, shim=self.shim, runtimes_dir=self.runtimes, dri=[],
                              lan_stream_host="192.168.1.50")
                with self.assertRaises(manifest.Refused):
                    jail.Jail(self.root, self.save, man, shim=self.shim, runtimes_dir=self.runtimes, dri=[],
                              moonlight_launch=self.launch_json)
                with self.assertRaises(manifest.Refused):
                    jail.Jail(self.root, self.save, man, shim=self.shim, runtimes_dir=self.runtimes, dri=[],
                              moonlight_creds_dir=self.creds_dir)
                with self.assertRaises(manifest.Refused):
                    jail.Jail(self.root, self.save, man, shim=self.shim, runtimes_dir=self.runtimes, dri=[],
                              video_decoders=fake_decoders)

                # Even if host has decoder nodes and caller passes COUCHMIX_LIVE_STREAM in extra_env,
                # non-moonlight runtimes NEVER get them.
                with mock.patch.object(jail, "video_decoder_nodes", return_value=fake_decoders):
                    j = jail.Jail(self.root, self.save, man, shim=self.shim, runtimes_dir=self.runtimes, dri=[],
                                  environ={"COUCHMIX_LIVE_STREAM": "1"},
                                  extra_env={"COUCHMIX_LIVE_STREAM": "1"})
                    env = j.env()
                    self.assertNotIn("COUCHMIX_LIVE_STREAM", env)
                    argv = j.argv(10, 11, 12, 13)
                    joined = " ".join(argv)
                    for node in fake_decoders:
                        self.assertNotIn(node, joined)
                    self.assertNotIn(jail.JAIL_MOONLIGHT_LAUNCH, joined)
                    self.assertNotIn(jail.JAIL_MOONLIGHT_CREDS, joined)

    def test_moonlight_jail_mounts_decoders_launch_creds_live_stream_and_no_writable_save(self):
        man = manifest.Manifest(_moonlight_manifest(), allow_internal_runtime=True)
        decoders = ["/dev/video0", "/dev/media0", "/dev/mpp_service", "/dev/rga", "/dev/dma_heap"]
        j = jail.Jail(
            self.root, None, man,
            shim=self.shim, runtimes_dir=self.runtimes, dri=["/dev/dri/renderD128"],
            network_mode="lan_stream", lan_stream_host="192.168.1.50",
            moonlight_launch=self.launch_json, moonlight_creds_dir=self.creds_dir,
            native_scale=True, video_decoders=decoders,
        )
        j.network_block_r = 25
        env = j.env()
        self.assertEqual(env["COUCHMIX_LIVE_STREAM"], "1")
        self.assertEqual(env["HOME"], "/tmp")
        self.assertNotIn("COUCHMIX_HIDE_SCALE", env)
        self.assertEqual(env["COUCHMIX_SAVE_MAX"], "0")

        argv = j.argv(10, 11, 12, 13)
        joined = " ".join(argv)
        self.assertIn("--unshare-net", argv)
        self.assertIn("--block-fd 25", joined)
        self.assertNotIn("/etc/resolv.conf", joined)
        self.assertIn(f"--ro-bind {self.launch_json} {jail.JAIL_MOONLIGHT_LAUNCH}", joined)
        self.assertIn(f"--ro-bind {self.creds_dir} {jail.JAIL_MOONLIGHT_CREDS}", joined)
        self.assertIn("--dir /save", joined)
        self.assertNotIn("--bind " + self.save, joined)
        for node in decoders:
            self.assertIn(f"--dev-bind-try {node} {node}", joined)
            self.assertNotIn(f"--dev-bind {node} {node}", joined)
        self.assertIn("--ro-bind-try /sys/class/video4linux /sys/class/video4linux", joined)
        sep = argv.index("--")
        self.assertEqual(argv[sep + 1:], [f"{manifest.RUNTIMES_DIR}/couchmix-moonlight", "/app/payload/stream.json"])

        # native_scale=False keeps COUCHMIX_HIDE_SCALE=1.
        j1080 = jail.Jail(
            self.root, self.save, man,
            shim=self.shim, runtimes_dir=self.runtimes, dri=[],
            network_mode="lan_stream", lan_stream_host="192.168.1.50",
            lan_stream_https_port=48984, lan_stream_http_port=48989,
            native_scale=False, video_decoders=[],
        )
        self.assertEqual(j1080.env()["COUCHMIX_HIDE_SCALE"], "1")
        self.assertEqual(j1080.lan_stream_https_port, 48984)
        self.assertEqual(j1080.lan_stream_http_port, 48989)
        self.assertFalse(j1080.has_writable_save)
        self.assertNotIn(f"--bind {self.save} /save", " ".join(j1080.argv(10, 11, 12, 13)))

    def test_moonlight_jail_refuses_host_store_creds_dir(self):
        man = manifest.Manifest(_moonlight_manifest(), allow_internal_runtime=True)
        for forbidden in ("hosts.json", "settings.json"):
            with self.subTest(forbidden=forbidden), tempfile.TemporaryDirectory() as bad_creds:
                open(os.path.join(bad_creds, "Moonlight.conf"), "w").close()
                open(os.path.join(bad_creds, forbidden), "w").close()
                with self.assertRaises(ValueError):
                    jail.Jail(
                        self.root, None, man,
                        shim=self.shim, runtimes_dir=self.runtimes, dri=[],
                        network_mode="lan_stream", lan_stream_host="192.168.1.50",
                        moonlight_launch=self.launch_json, moonlight_creds_dir=bad_creds,
                        video_decoders=[],
                    )

    def test_video_decoder_nodes_discovery_filters_cameras(self):
        with tempfile.TemporaryDirectory() as dev_dir, tempfile.TemporaryDirectory() as sys_dir:
            for name in (
                "null", "zero", "video0", "video1", "video19", "video20",
                "media0", "media1", "media2", "mpp_service", "rga", "dma_heap", "sda",
            ):
                open(os.path.join(dev_dir, name), "wb").close()

            def write_sys(rel, content):
                p = os.path.join(sys_dir, rel)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as f:
                    f.write(content)

            # USB webcam + Pi CSI camera: MUST be excluded.
            write_sys("class/video4linux/video0/name", "UVC Camera (046d:0825)\n")
            write_sys("class/video4linux/video0/device/uevent", "DRIVER=uvcvideo\n")
            write_sys("class/video4linux/video1/name", "rp1-cfe-csi2_ch0\n")
            write_sys("bus/media/devices/media0/model", "UVC Camera (046d:0825)\n")
            write_sys("bus/media/devices/media0/device/uevent", "DRIVER=uvcvideo\n")

            # Pi 5 HEVC stateless decoder + ROCK 5C rkvdec + media controller: MUST be included.
            write_sys("class/video4linux/video19/name", "rpi-hevc-dec\n")
            write_sys("class/video4linux/video20/name", "rkvdec\n")
            write_sys("bus/media/devices/media1/model", "rpi-hevc-dec\n")
            # media2 has no sysfs metadata: fail closed (excluded).

            found = jail.video_decoder_nodes(dev_dir, sys_dir)
            self.assertEqual(
                [os.path.basename(p) for p in found],
                ["dma_heap", "media1", "mpp_service", "rga", "video19", "video20"],
            )


class LanStreamNetworkPolicyTests(unittest.TestCase):
    def test_public_internet_policy_unchanged_for_carts(self):
        self.assertEqual(network_policy.SCOPE, "public-internet")
        for lan_ip in ("192.168.1.50", "10.0.0.5", "172.16.1.1", "127.0.0.1"):
            self.assertFalse(network.public_ipv4(lan_ip))
            with self.assertRaises(network_linux.NetworkError):
                network_linux._endpoints([(lan_ip, "tcp", 47984, 30)])

    def test_validate_lan_stream_host(self):
        for ok in ("192.168.1.50", "10.0.0.42", "172.16.5.9", "100.64.1.10"):
            with self.subTest(ok=ok):
                self.assertEqual(network_linux.validate_lan_stream_host(ok), ok)

        for bad in (
            "", None, 123, "127.0.0.1", "127.0.0.53", "0.0.0.0", "0.1.2.3",
            "169.254.1.1", "224.0.0.1", "239.255.255.250", "240.0.0.1", "255.255.255.255",
            "10.0.2.2", "10.0.2.100", "::1", "fe80::1", "gaming-pc.local",
            "192.168.1.50/24", "192.168.1.50 ", " 192.168.1.50", "192.168.01.50",
            "192.168.1.50; accept", "-flag",
        ):
            with self.subTest(bad=bad), self.assertRaises(network_linux.NetworkError):
                network_linux.validate_lan_stream_host(bad)

    def test_lan_stream_nftables_ruleset_is_single_host_sunshine_ports_only(self):
        rules = network_linux.lan_stream_rules("192.168.1.50", 7)
        self.assertIn("output { type filter hook output priority filter; policy drop; }", rules)
        self.assertIn("input { type filter hook input priority filter; policy drop; }", rules)
        self.assertIn("forward { type filter hook forward priority filter; policy drop; }", rules)
        self.assertIn('output oifname != "cmx0" drop', rules)
        self.assertIn('input iifname != "cmx0" drop', rules)
        self.assertIn("output ip daddr != 192.168.1.50 drop", rules)
        self.assertIn("input ip saddr != 192.168.1.50 drop", rules)
        self.assertIn("ip daddr 192.168.1.50 tcp dport { 47984, 47989, 48010 }", rules)
        self.assertIn("ip daddr 192.168.1.50 udp dport { 47998, 47999, 48000, 48010 }", rules)
        # No loopback, no DNS, no gateway, no other IPs.
        self.assertNotIn('oifname "lo"', rules)
        self.assertNotIn('iifname "lo"', rules)
        self.assertNotIn("127.0.0", rules)
        self.assertNotIn("10.0.2.2", rules)
        self.assertNotIn("53", rules)

        # Custom Sunshine ports (finding #14): TCP {https, http, http+21}, UDP {http+9, +10, +11, +21}.
        tcp_p, udp_p = network_linux.lan_stream_ports(https_port=48984, http_port=48989)
        self.assertEqual(tcp_p, (48984, 48989, 49010))
        self.assertEqual(udp_p, (48998, 48999, 49000, 49010))
        custom_rules = network_linux.lan_stream_rules(
            "192.168.1.50", 7, https_port=48984, http_port=48989
        )
        self.assertIn("ip daddr 192.168.1.50 tcp dport { 48984, 48989, 49010 }", custom_rules)
        self.assertIn("ip daddr 192.168.1.50 udp dport { 48998, 48999, 49000, 49010 }", custom_rules)
        for bad_kwargs in (
            {"https_port": 0, "http_port": 47989},
            {"https_port": 70000, "http_port": 47989},
            {"https_port": 47984, "http_port": 65520},  # +21 overflows 65535
            {"https_port": "47984", "http_port": 47989},
            {"https_port": True, "http_port": 47989},
        ):
            with self.subTest(bad_ports=bad_kwargs), self.assertRaises(network_linux.NetworkError):
                network_linux.lan_stream_ports(**bad_kwargs)

    def test_lan_stream_session_validation(self):
        s = network.LanStreamNetwork(12345, "192.168.1.50", https_port=48984, http_port=48989)
        self.assertEqual(s.mode, "lan_stream")
        self.assertEqual(s.host, "192.168.1.50")
        self.assertEqual(s.https_port, 48984)
        self.assertEqual(s.http_port, 48989)

        s2 = network.NetworkSession(
            12345, mode="lan_stream", lan_stream_host="10.0.1.9",
            lan_stream_https_port=48984, lan_stream_http_port=48989,
        )
        self.assertEqual(s2.mode, "lan_stream")
        self.assertEqual(s2.lan_stream_host, "10.0.1.9")
        self.assertEqual(s2.lan_stream_https_port, 48984)
        self.assertEqual(s2.lan_stream_http_port, 48989)

        with self.assertRaises(network_linux.NetworkError):
            network.LanStreamNetwork(12345, "127.0.0.1")
        with self.assertRaises(network_linux.NetworkError):
            network.LanStreamNetwork(12345, "10.0.2.2")
        with self.assertRaises(network_linux.NetworkError):
            network.LanStreamNetwork(12345, "192.168.1.50", http_port=65530)
        with self.assertRaises(ValueError):
            network.NetworkSession(12345, [{"host": "example.com", "port": 443, "proto": "tcp"}],
                                   mode="lan_stream", lan_stream_host="192.168.1.50")
        with self.assertRaises(ValueError):
            network.NetworkSession(12345, lan_stream_https_port=47984)
        with self.assertRaises(ValueError):
            network.NetworkSession(12345, mode="invalid")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux C toolchain")
class MoonlightCWrapperAndShimTests(unittest.TestCase):
    def test_couchmix_moonlight_c_wrapper_validation_and_exec(self):
        with tempfile.TemporaryDirectory() as tmp:
            wrapper_bin = os.path.join(tmp, "couchmix-moonlight")
            c_res = subprocess.run(
                ["cc", "-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-Werror",
                 "-o", wrapper_bin, os.path.join(RUNTIMES_SRC_DIR, "couchmix_moonlight.c")],
                capture_output=True, text=True,
            )
            self.assertEqual(c_res.returncode, 0, c_res.stdout + c_res.stderr)
            self.assertEqual(c_res.stderr, "")

            # Strict upstream moonlight-qt v6.1.0 CLI validator test double
            # (matches app/cli/commandlineparser.cpp option & choice tables).
            fake_ml = os.path.join(tmp, "fake-moonlight-qt")
            with open(fake_ml, "w") as f:
                f.write(
                    "#!/usr/bin/env python3\n"
                    "import json, os, re, sys\n"
                    "args = sys.argv[1:]\n"
                    "if not args or args[0] != 'stream':\n"
                    "    sys.stderr.write('expected stream subcommand\\n')\n"
                    "    sys.exit(1)\n"
                    "FLAGS = {'--no-quit-after', '--quit-after', '--performance-overlay'}\n"
                    "CHOICES = {\n"
                    "    '--display-mode': {'fullscreen', 'windowed', 'borderless'},\n"
                    "    '--video-codec': {'auto', 'h.264', 'hevc', 'av1'},\n"
                    "    '--video-decoder': {'auto', 'software', 'hardware'},\n"
                    "    '--audio-config': {'stereo', '5.1-surround', '7.1-surround'},\n"
                    "}\n"
                    "VALUE_OPTS = set(CHOICES) | {'--bitrate', '--fps', '--resolution'}\n"
                    "pos = []\n"
                    "i = 1\n"
                    "while i < len(args):\n"
                    "    tok = args[i]\n"
                    "    if tok in FLAGS:\n"
                    "        i += 1\n"
                    "    elif tok in VALUE_OPTS:\n"
                    "        if i + 1 >= len(args):\n"
                    "            sys.stderr.write(f'Missing value for {tok}\\n')\n"
                    "            sys.exit(1)\n"
                    "        val = args[i + 1]\n"
                    "        if tok in CHOICES and val.lower() not in CHOICES[tok]:\n"
                    "            sys.stderr.write(f'Invalid {tok} choice: {val}\\n')\n"
                    "            sys.exit(1)\n"
                    "        if tok == '--resolution' and not re.fullmatch(r'\\d+x\\d+', val):\n"
                    "            sys.stderr.write(f'Invalid resolution: {val}\\n')\n"
                    "            sys.exit(1)\n"
                    "        i += 2\n"
                    "    elif tok.startswith('-'):\n"
                    "        sys.stderr.write(f'Unknown options: {tok}\\n')\n"
                    "        sys.exit(1)\n"
                    "    else:\n"
                    "        pos.append(tok)\n"
                    "        i += 1\n"
                    "if len(pos) != 2:\n"
                    "    sys.stderr.write(f'Expected 2 positional args, got {pos}\\n')\n"
                    "    sys.exit(1)\n"
                    "xdg_cfg = os.environ.get('XDG_CONFIG_HOME', '')\n"
                    "staged_conf = os.path.join(xdg_cfg, 'Moonlight Game Streaming Project', 'Moonlight.conf')\n"
                    "conf_text = open(staged_conf, 'r', encoding='utf-8').read() if os.path.isfile(staged_conf) else None\n"
                    "conf_mode = (os.stat(staged_conf).st_mode & 0o777) if os.path.isfile(staged_conf) else None\n"
                    "print(json.dumps({'argv': args, 'conf_text': conf_text, 'conf_mode': conf_mode, 'env': {\n"
                    "  k: os.environ.get(k) for k in (\n"
                    "    'QT_QPA_PLATFORM', 'SDL_VIDEODRIVER', 'SDL_JOYSTICK_HIDAPI',\n"
                    "    'SDL_JOYSTICK_DISABLE_UDEV', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',\n"
                    "    'COUCHMIX_MOONLIGHT_CREDS_DIR', 'LD_PRELOAD', 'HOME'\n"
                    "  )}}))\n"
                )
            os.chmod(fake_ml, 0o755)

            stream_json = os.path.join(tmp, "stream.json")
            launch_json = os.path.join(tmp, "stream-launch.json")
            creds_dir = os.path.join(tmp, "creds")
            stage_tmp = os.path.join(tmp, "stage-tmp")
            os.makedirs(creds_dir)
            os.makedirs(stage_tmp)
            sample_conf = "[General]\nuniqueid=0123456789abcdef\n[hosts]\nsize=1\n"
            with open(os.path.join(creds_dir, "Moonlight.conf"), "w", encoding="utf-8") as f:
                f.write(sample_conf)

            with open(stream_json, "w") as f:
                json.dump({"host_uuid": "a1b2c3d4-e5f6-4789-abcd-0123456789ab", "app_id": 881448767}, f)
            with open(launch_json, "w") as f:
                json.dump({
                    "host": "192.168.1.50",
                    "https_port": 47984,
                    "http_port": 47989,
                    "app_id": 881448767,
                    "app_name": "Steam Big Picture",
                    "resolution": "3840x2160",
                    "width": 3840,
                    "height": 2160,
                    "fps": 60,
                    "bitrate_kbps": 45000,
                    "codec": "hevc",
                    "audio_config": "stereo",
                    "decoder": "auto",
                    "stats_overlay": True,
                    "creds_dir": creds_dir,
                }, f)

            shim_so = os.path.join(tmp, "couchmix-shim.so")
            subprocess.run(
                ["cc", "-O2", "-fPIC", "-fvisibility=hidden", "-shared", "-o", shim_so,
                 os.path.join(RUNNER_DIR, "shim.c"), os.path.join(RUNNER_DIR, "shim_pulse.c"),
                 "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            env = dict(os.environ,
                       COUCHMIX_MOONLIGHT_BIN=fake_ml,
                       COUCHMIX_MOONLIGHT_LAUNCH=launch_json,
                       COUCHMIX_MOONLIGHT_TMPDIR=stage_tmp,
                       LD_PRELOAD=shim_so)
            r = subprocess.run([wrapper_bin, stream_json], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            out = json.loads(r.stdout)
            self.assertNotIn("--fullscreen", out["argv"])
            self.assertEqual(out["argv"], [
                "stream", "--display-mode", "fullscreen",
                "--video-codec", "HEVC",
                "--video-decoder", "auto",
                "--bitrate", "45000",
                "--fps", "60",
                "--resolution", "3840x2160",
                "--audio-config", "stereo",
                "--no-quit-after",
                "--performance-overlay",
                "192.168.1.50", "Steam Big Picture",
            ])
            self.assertEqual(out["env"]["QT_QPA_PLATFORM"], "wayland")
            self.assertEqual(out["env"]["SDL_VIDEODRIVER"], "wayland")
            self.assertEqual(out["env"]["SDL_JOYSTICK_HIDAPI"], "0")
            self.assertEqual(out["env"]["SDL_JOYSTICK_DISABLE_UDEV"], "1")
            self.assertEqual(out["env"]["XDG_CONFIG_HOME"], os.path.join(stage_tmp, "moonlight-config"))
            self.assertEqual(out["env"]["XDG_DATA_HOME"], os.path.join(stage_tmp, "moonlight-data"))
            self.assertEqual(out["env"]["COUCHMIX_MOONLIGHT_CREDS_DIR"], creds_dir)
            self.assertEqual(out["env"]["LD_PRELOAD"], shim_so)
            self.assertEqual(out["conf_text"], sample_conf)
            self.assertEqual(out["conf_mode"], 0o600)

            # Test every upstream v6.1.0 choice mapping (codec, audio, decoder, custom port).
            choice_cases = [
                ("h264", "H.264", "5.1", "5.1-surround", "rkmpp", "hardware", 48989, "192.168.1.50:48989"),
                ("av1", "AV1", "7.1", "7.1-surround", "v4l2", "hardware", 47989, "192.168.1.50"),
                ("auto", "auto", "5.1-surround", "5.1-surround", "sw", "software", 47989, "192.168.1.50"),
                ("hevc", "HEVC", "7.1-surround", "7.1-surround", "software", "software", 48000, "192.168.1.50:48000"),
            ]
            for codec_in, codec_out, audio_in, audio_out, dec_in, dec_out, port_in, host_out in choice_cases:
                with self.subTest(codec=codec_in, audio=audio_in, dec=dec_in, port=port_in):
                    with open(launch_json, "w") as f:
                        json.dump({
                            "host": "192.168.1.50",
                            "https_port": port_in - 5,
                            "http_port": port_in,
                            "app_id": 881448767,
                            "app_name": "Desktop",
                            "codec": codec_in,
                            "audio_config": audio_in,
                            "decoder": dec_in,
                            "creds_dir": creds_dir,
                        }, f)
                    cr = subprocess.run([wrapper_bin, stream_json], env=env, capture_output=True, text=True, timeout=10)
                    self.assertEqual(cr.returncode, 0, cr.stdout + cr.stderr)
                    cout = json.loads(cr.stdout)
                    self.assertEqual(cout["argv"], [
                        "stream", "--display-mode", "fullscreen",
                        "--video-codec", codec_out,
                        "--video-decoder", dec_out,
                        "--bitrate", "20000",
                        "--fps", "60",
                        "--resolution", "1920x1080",
                        "--audio-config", audio_out,
                        "--no-quit-after",
                        host_out, "Desktop",
                    ])

            # Test non-ASCII UTF-8, \uXXXX escapes (including surrogate pairs), and >100-char app_name.
            long_title = "Pokémon Café — NieR:Automata™ 🎮 " + ("A" * 160)
            for ensure_ascii in (True, False):
                with self.subTest(ensure_ascii=ensure_ascii):
                    with open(launch_json, "w", encoding="utf-8") as f:
                        json.dump({
                            "host": "192.168.1.50",
                            "app_id": 881448767,
                            "app_name": long_title,
                            "creds_dir": creds_dir,
                        }, f, ensure_ascii=ensure_ascii)
                    ur = subprocess.run([wrapper_bin, stream_json], env=env, capture_output=True, text=True, timeout=10)
                    self.assertEqual(ur.returncode, 0, ur.stdout + ur.stderr)
                    uout = json.loads(ur.stdout)
                    self.assertEqual(uout["argv"][-1], long_title)

            # Missing or symlinked Moonlight.conf must fail closed.
            missing_creds = os.path.join(tmp, "missing-creds")
            os.makedirs(missing_creds)
            with open(launch_json, "w") as f:
                json.dump({"host": "192.168.1.50", "app_id": 881448767, "creds_dir": missing_creds}, f)
            mr = subprocess.run([wrapper_bin, stream_json], env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(mr.returncode, 0)
            self.assertIn("Moonlight.conf", mr.stderr)

            os.symlink(os.path.join(creds_dir, "Moonlight.conf"), os.path.join(missing_creds, "Moonlight.conf"))
            sr = subprocess.run([wrapper_bin, stream_json], env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(sr.returncode, 0)

            # Invalid JSON escapes / control chars / lone surrogates / bad UTF-8 must fail closed.
            bad_raw_jsons = [
                '{"host":"192.168.1.50","app_id":881448767,"app_name":"bad\\u0000null","creds_dir":"' + creds_dir + '"}',
                '{"host":"192.168.1.50","app_id":881448767,"app_name":"bad\\ud800lone","creds_dir":"' + creds_dir + '"}',
                '{"host":"192.168.1.50","app_id":881448767,"app_name":"bad\\udc00lone","creds_dir":"' + creds_dir + '"}',
                '{"host":"192.168.1.50","app_id":881448767,"app_name":"bad\\u0007bell","creds_dir":"' + creds_dir + '"}',
                '{"host":"192.168.1.50","app_id":881448767,"app_name":"bad\\u007fdel","creds_dir":"' + creds_dir + '"}',
            ]
            for raw in bad_raw_jsons:
                with self.subTest(bad_raw=raw):
                    with open(launch_json, "w", encoding="utf-8") as f:
                        f.write(raw)
                    rr = subprocess.run([wrapper_bin, stream_json], env=env, capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(rr.returncode, 0, f"unexpectedly accepted {raw}")
            with open(launch_json, "wb") as f:
                f.write(b'{"host":"192.168.1.50","app_id":881448767,"app_name":"bad\xffutf8","creds_dir":"' + creds_dir.encode() + b'"}')
            br_utf8 = subprocess.run([wrapper_bin, stream_json], env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(br_utf8.returncode, 0)

            # Negative cases: tampered app_id, non-IPv4/forbidden host, bad codec,
            # bad audio, out-of-bounds bitrate, flag-injected app_name, invalid JSON.
            bad_launches = [
                {"host": "192.168.1.50", "app_id": 999, "creds_dir": creds_dir},  # mismatched app_id
                {"host": "127.0.0.1", "app_id": 881448767, "creds_dir": creds_dir},  # loopback
                {"host": "10.0.2.2", "app_id": 881448767, "creds_dir": creds_dir},  # pasta gateway
                {"host": "--evil-flag", "app_id": 881448767, "creds_dir": creds_dir},  # flag injection
                {"host": "pc.local", "app_id": 881448767, "creds_dir": creds_dir},  # hostname instead of IPv4
                {"host": "192.168.1.50", "app_id": 881448767, "codec": "vp9", "creds_dir": creds_dir},
                {"host": "192.168.1.50", "app_id": 881448767, "audio_config": "atmos", "creds_dir": creds_dir},
                {"host": "192.168.1.50", "app_id": 881448767, "fps": 999, "creds_dir": creds_dir},
                {"host": "192.168.1.50", "app_id": 881448767, "bitrate_kbps": 999999, "creds_dir": creds_dir},
                {"host": "192.168.1.50", "app_id": 881448767, "width": 100, "height": 100, "creds_dir": creds_dir},
                {"host": "192.168.1.50", "app_id": 881448767, "app_name": "--quit-after", "creds_dir": creds_dir},
                {"host": "192.168.1.50", "app_id": 881448767, "host_uuid": "wrong-uuid", "creds_dir": creds_dir},
            ]
            for idx, bad in enumerate(bad_launches):
                with self.subTest(case=idx, bad=bad):
                    with open(launch_json, "w") as f:
                        json.dump(bad, f)
                    br = subprocess.run([wrapper_bin, stream_json], env=env, capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(br.returncode, 0, f"unexpectedly accepted {bad}: {br.stdout}")

    def test_shim_live_stream_c_suite(self):
        with tempfile.TemporaryDirectory() as build:
            shim_so = os.path.join(build, "couchmix-shim.so")
            sdl2_stub = os.path.join(build, "libSDL2-stub.so")
            pulse_stub = os.path.join(build, "libpulse-stub.so")
            test_bin = os.path.join(build, "shim_live_stream_test")
            cflags = ["-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-Werror", "-fPIC"]

            def cc(*args):
                r = subprocess.run(["cc", *cflags, *args], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(r.stderr, "")

            cc("-fvisibility=hidden", "-shared", "-o", shim_so,
               os.path.join(RUNNER_DIR, "shim.c"), os.path.join(RUNNER_DIR, "shim_pulse.c"),
               "-ldl", "-lpthread")
            cc("-shared", "-o", sdl2_stub, os.path.join(RUNNER_DIR, "tests", "sdl_stub.c"))
            cc("-shared", "-o", pulse_stub, os.path.join(RUNNER_DIR, "tests", "pulse_stub.c"), "-lpthread")
            cc("-o", test_bin, os.path.join(RUNNER_DIR, "tests", "shim_live_stream_test.c"),
               f"-L{build}", "-lSDL2-stub", "-lpulse-stub", f"-Wl,-rpath,{build}", "-lpthread", "-ldl")

            env = dict(os.environ, LD_PRELOAD=shim_so)
            for cmd in ([test_bin], [test_bin, "quit-playing"]):
                r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, f"{cmd}: {r.stdout}{r.stderr}")
                self.assertIn(": ok", r.stdout)


if __name__ == "__main__":
    unittest.main()
