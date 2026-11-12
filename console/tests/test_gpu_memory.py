#!/usr/bin/env python3
"""Unit tests for unified CPU + DRM GPU memory accounting, VRAM budget clamping, and OOM protection."""

import json
import os
import signal
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE_DIR = os.path.dirname(TESTS_DIR)
for _d in (TESTS_DIR, CONSOLE_DIR):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from supervisor import couchmix_supervisor as sup_mod  # noqa: E402


class FakeClock:
    def __init__(self, start=100.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, dt):
        self.now += float(dt)
        return self.now


class RecordingClient:
    """Minimal non-socket Client sink for capturing Supervisor.broadcast() payloads."""

    def __init__(self):
        self.out = bytearray()
        self.messages = []

    def decode_new(self):
        while b"\n" in self.out:
            line, _, rest = self.out.partition(b"\n")
            self.out = bytearray(rest)
            if line:
                self.messages.append(json.loads(line.decode("utf-8")))
        return self.messages


class MemoryReserveAndBudgetTests(unittest.TestCase):
    def _meminfo(self, root, mib):
        path = os.path.join(root, f"meminfo-{mib}")
        with open(path, "w") as f:
            f.write(f"MemTotal:       {mib * 1024} kB\nMemAvailable:   1048576 kB\n")
        return path

    def test_memory_reserve_and_auto_scaling(self):
        self.assertEqual(sup_mod.MEMORY_RESERVE, 768 << 20)
        self.assertEqual(sup_mod.VRAM_BUDGET_CEILING, 1536 << 20)

        with tempfile.TemporaryDirectory(prefix="cmx-meminfo-") as d:
            # 1 GB board clamps at the 512 MiB floor (1024 - 768 = 256 -> 512 MiB).
            self.assertEqual(sup_mod.resolve_memory_max("auto", self._meminfo(d, 1024)), 512 << 20)
            # 2 GB ROCK 5C (1,967 MiB MemTotal -> 1,199 MiB; raw 2,048 MiB -> 1,280 MiB).
            self.assertEqual(sup_mod.resolve_memory_max("auto", self._meminfo(d, 1967)), 1199 << 20)
            self.assertEqual(sup_mod.resolve_memory_max("auto", self._meminfo(d, 2048)), 1280 << 20)
            # 4 GB boards (3,788 MiB -> 3,020 MiB; raw 4,096 MiB -> 3,328 MiB).
            self.assertEqual(sup_mod.resolve_memory_max("auto", self._meminfo(d, 3788)), 3020 << 20)
            self.assertEqual(sup_mod.resolve_memory_max("auto", self._meminfo(d, 4096)), 3328 << 20)
            # 8 GB+ boards clamp at the 3.5 GiB ceiling.
            self.assertEqual(sup_mod.resolve_memory_max("auto", self._meminfo(d, 8192)), 3584 << 20)
            self.assertEqual(sup_mod.resolve_memory_max("auto", "/nonexistent/meminfo"), 3584 << 20)
            # Explicit overrides bypass auto scaling.
            self.assertEqual(sup_mod.resolve_memory_max("1G", self._meminfo(d, 1967)), 1 << 30)

    def test_resolve_vram_budget(self):
        # auto -> min(mem_max // 2, 1.5 GiB)
        self.assertEqual(sup_mod.resolve_vram_budget("auto", 1199 << 20), (1199 << 20) // 2)
        self.assertEqual(sup_mod.resolve_vram_budget("AUTO", 1200 << 20), 600 << 20)
        self.assertEqual(sup_mod.resolve_vram_budget("auto", 3584 << 20), 1536 << 20)
        # 0 or negative disables clamping
        self.assertEqual(sup_mod.resolve_vram_budget("0", 1199 << 20), 0)
        self.assertEqual(sup_mod.resolve_vram_budget(0, 1199 << 20), 0)
        self.assertEqual(sup_mod.resolve_vram_budget("-64", 1199 << 20), 0)
        self.assertEqual(sup_mod.resolve_vram_budget(-1, 1199 << 20), 0)
        # Explicit byte specs
        self.assertEqual(sup_mod.resolve_vram_budget("512M", 1199 << 20), 512 << 20)
        self.assertEqual(sup_mod.resolve_vram_budget("1G", 1199 << 20), 1 << 30)
        self.assertEqual(sup_mod.resolve_vram_budget("268435456", 1199 << 20), 268435456)

    def test_cli_flags_defaults_and_overrides(self):
        args = sup_mod.arg_parser().parse_args([])
        self.assertEqual(args.vram_budget, "auto")
        self.assertEqual(args.oom_score_adj, 300)
        self.assertEqual(args.gpu_mem_poll, 0.5)
        self.assertTrue(args.enforce_gpu_oom)

        custom = sup_mod.arg_parser().parse_args([
            "--vram-budget", "0",
            "--oom-score-adj", "0",
            "--gpu-mem-poll", "0.25",
            "--no-enforce-gpu-oom",
        ])
        self.assertEqual(custom.vram_budget, "0")
        self.assertEqual(custom.oom_score_adj, 0)
        self.assertEqual(custom.gpu_mem_poll, 0.25)
        self.assertFalse(custom.enforce_gpu_oom)


class OomScoreAdjTests(unittest.TestCase):
    def test_set_oom_score_adj_writes_proc_and_ignores_missing(self):
        with tempfile.TemporaryDirectory(prefix="cmx-proc-oom-") as proc_root:
            pid_dir = os.path.join(proc_root, "4242")
            os.makedirs(pid_dir)
            self.assertTrue(sup_mod.set_oom_score_adj(4242, 300, proc_root=proc_root))
            with open(os.path.join(pid_dir, "oom_score_adj")) as f:
                self.assertEqual(f.read(), "300\n")

            self.assertTrue(sup_mod.set_oom_score_adj(4242, 500, proc_root=proc_root))
            with open(os.path.join(pid_dir, "oom_score_adj")) as f:
                self.assertEqual(f.read(), "500\n")

            # Missing /proc or exited process returns False silently.
            self.assertFalse(sup_mod.set_oom_score_adj(999999, 300, proc_root="/nonexistent/proc/root"))
            self.assertFalse(sup_mod.set_oom_score_adj(None, 300, proc_root=proc_root))
            self.assertFalse(sup_mod.set_oom_score_adj(0, 300, proc_root=proc_root))


class DrmFdinfoParsingTests(unittest.TestCase):
    def _write_fdinfo(self, proc_root, pid, fd, text):
        d = os.path.join(proc_root, str(pid), "fdinfo")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, str(fd)), "w") as f:
            f.write(text)

    def test_panthor_and_v3d_units_and_zero_values(self):
        with tempfile.TemporaryDirectory(prefix="cmx-fdinfo-") as proc_root:
            # Missing pid -> None
            self.assertIsNone(sup_mod.drm_memory_bytes(1001, proc_root=proc_root))

            # Non-DRM fds only -> None
            self._write_fdinfo(proc_root, 1001, 0, "pos:\t0\nflags:\t02\nmnt_id:\t12\n")
            self._write_fdinfo(proc_root, 1001, 1, "pos:\t0\nflags:\t02004002\neventfd-count:\t0\n")
            self.assertIsNone(sup_mod.drm_memory_bytes(1001, proc_root=proc_root))

            # Real panthor fdinfo with KiB and bare 0
            self._write_fdinfo(
                proc_root,
                1001,
                3,
                "pos:\t0\n"
                "flags:\t02400002\n"
                "drm-driver:\tpanthor\n"
                "drm-client-id:\t7\n"
                "drm-engine-panthor:\t18492000 ns\n"
                "drm-total-memory:\t262144 KiB\n"
                "drm-shared-memory:\t16384 KiB\n"
                "drm-active-memory:\t131072 KiB\n"
                "drm-resident-memory:\t229376 KiB\n"
                "drm-purgeable-memory:\t0\n",
            )
            # 229376 KiB - 16384 KiB = 212992 KiB = 208 MiB
            self.assertEqual(sup_mod.drm_memory_bytes(1001, proc_root=proc_root), 208 << 20)

        with tempfile.TemporaryDirectory(prefix="cmx-fdinfo-units-") as proc_root:
            # Test B, kB, MiB, MB, GiB across v3d/synthetic clients
            self._write_fdinfo(
                proc_root,
                2002,
                4,
                "drm-driver:\tv3d\n"
                "drm-client-id:\t11\n"
                "drm-resident-memory:\t1 GiB\n"
                "drm-purgeable-memory:\t256 MiB\n"
                "drm-shared-memory:\t4096 B\n",
            )
            self._write_fdinfo(
                proc_root,
                2002,
                5,
                "drm-driver:\tvc4\n"
                "drm-client-id:\t12\n"
                "drm-resident-memory:\t32 MB\n"
                "drm-purgeable-memory:\t512 kB\n"
                "drm-shared-memory:\t0\n",
            )
            expected = ((1 << 30) - (256 << 20) - 4096) + ((32 << 20) - (512 << 10))
            self.assertEqual(sup_mod.drm_memory_bytes(2002, proc_root=proc_root), expected)

    def test_deduplicates_duped_render_node_fds_and_preserves_distinct_clients(self):
        with tempfile.TemporaryDirectory(prefix="cmx-fdinfo-dedup-") as proc_root:
            panthor_client_7 = (
                "drm-driver:\tpanthor\n"
                "drm-client-id:\t7\n"
                "drm-resident-memory:\t300 MiB\n"
                "drm-purgeable-memory:\t20 MiB\n"
                "drm-shared-memory:\t10 MiB\n"
            )
            # Three dup()'d fds pointing at the same (panthor, 7) DRM file description
            for fd in (3, 8, 14):
                self._write_fdinfo(proc_root, 3003, fd, panthor_client_7)

            # Second distinct Vulkan/EGL client in same process (panthor, 8)
            self._write_fdinfo(
                proc_root,
                3003,
                9,
                "drm-driver:\tpanthor\n"
                "drm-client-id:\t8\n"
                "drm-resident-memory:\t50 MiB\n"
                "drm-purgeable-memory:\t0\n"
                "drm-shared-memory:\t0\n",
            )
            # Split-DRM KMS display fd with overlapping client-id=7 on a different driver (rockchip, 7)
            self._write_fdinfo(
                proc_root,
                3003,
                10,
                "drm-driver:\trockchip\n"
                "drm-client-id:\t7\n"
                "drm-resident-memory:\t16 MiB\n"
                "drm-shared-memory:\t8 MiB\n",
            )
            # Synthetic DRM fdinfo without drm-client-id falls back to fd name
            self._write_fdinfo(
                proc_root,
                3003,
                11,
                "drm-driver:\tsynthetic\n"
                "drm-resident-memory:\t4 MiB\n",
            )
            self._write_fdinfo(
                proc_root,
                3003,
                12,
                "drm-driver:\tsynthetic\n"
                "drm-resident-memory:\t6 MiB\n",
            )
            # Expected: 270 + 50 + 8 + 4 + 6 = 338 MiB
            self.assertEqual(sup_mod.drm_memory_bytes(3003, proc_root=proc_root), 338 << 20)

    def test_subtracts_purgeable_and_shared_clamped_non_negative_and_handles_fallbacks(self):
        with tempfile.TemporaryDirectory(prefix="cmx-fdinfo-clamp-") as proc_root:
            # GLES game with massive purgeable Mesa BO cache + shared scanout > resident -> clamped at 0
            self._write_fdinfo(
                proc_root,
                4004,
                3,
                "drm-driver:\tpanfrost\n"
                "drm-client-id:\t1\n"
                "drm-total-memory:\t512 MiB\n"
                "drm-resident-memory:\t400 MiB\n"
                "drm-purgeable-memory:\t390 MiB\n"
                "drm-shared-memory:\t32 MiB\n",
            )
            self.assertEqual(sup_mod.drm_memory_bytes(4004, proc_root=proc_root), 0)

            # Older kernel fdinfo without drm-resident-* falls back to drm-total-memory
            self._write_fdinfo(
                proc_root,
                4005,
                3,
                "drm-driver:\tpanfrost\n"
                "drm-client-id:\t2\n"
                "drm-total-memory:\t128 MiB\n"
                "drm-shared-memory:\t16 MiB\n"
                "drm-purgeable-memory:\t12 MiB\n",
            )
            self.assertEqual(sup_mod.drm_memory_bytes(4005, proc_root=proc_root), 100 << 20)

            # When drm-resident-memory: 0 IS present, must NOT fall back to drm-total-memory!
            self._write_fdinfo(
                proc_root,
                4006,
                3,
                "drm-driver:\tpanthor\n"
                "drm-client-id:\t3\n"
                "drm-total-memory:\t256 MiB\n"
                "drm-resident-memory:\t0\n",
            )
            self.assertEqual(sup_mod.drm_memory_bytes(4006, proc_root=proc_root), 0)

            # Multi-region keys (drm-resident-vram0 + drm-resident-system)
            self._write_fdinfo(
                proc_root,
                4007,
                3,
                "drm-driver:\txe\n"
                "drm-client-id:\t9\n"
                "drm-resident-vram0:\t120 MiB\n"
                "drm-resident-system:\t80 MiB\n"
                "drm-purgeable-system:\t30 MiB\n"
                "drm-shared-vram0:\t20 MiB\n",
            )
            self.assertEqual(sup_mod.drm_memory_bytes(4007, proc_root=proc_root), 150 << 20)

    def test_panthor_resident_memory_kernel_bos_counted_without_double_counting_active(self):
        with tempfile.TemporaryDirectory(prefix="cmx-fdinfo-panthor-") as proc_root:
            # Real panthor_show_fdinfo output: GEM resident/shared/purgeable + driver-owned
            # CSF tiler heap & CSG ringbuffer BOs in panthor-resident-memory (+ panthor-active-memory).
            panthor_fdinfo = (
                "pos:\t0\n"
                "flags:\t02400002\n"
                "drm-driver:\tpanthor\n"
                "drm-client-id:\t7\n"
                "drm-engine-panthor:\t98432100 ns\n"
                "drm-cycles-panthor:\t78000000\n"
                "drm-maxfreq-panthor:\t1000000000 Hz\n"
                "drm-curfreq-panthor:\t1000000000 Hz\n"
                "drm-total-memory:\t262144 KiB\n"
                "drm-shared-memory:\t16384 KiB\n"
                "drm-active-memory:\t131072 KiB\n"
                "drm-resident-memory:\t229376 KiB\n"
                "drm-purgeable-memory:\t32768 KiB\n"
                "panthor-total-memory:\t65536 KiB\n"
                "panthor-resident-memory:\t65536 KiB\n"
                "panthor-active-memory:\t49152 KiB\n"
            )
            # Duplicate across two fds to verify panthor-resident-memory also deduplicates by client-id
            self._write_fdinfo(proc_root, 4010, 3, panthor_fdinfo)
            self._write_fdinfo(proc_root, 4010, 9, panthor_fdinfo)
            # GEM active unshared = (229376 - 32768 - 16384) KiB = 180224 KiB (176 MiB)
            # + panthor-resident-memory = 65536 KiB (64 MiB) -> 240 MiB (panthor-active-memory NOT added)
            self.assertEqual(sup_mod.drm_memory_bytes(4010, proc_root=proc_root), 240 << 20)

    def test_numeric_fd_order_and_max_fds_cap(self):
        with tempfile.TemporaryDirectory(prefix="cmx-fdinfo-cap-") as proc_root:
            # Populate 400 non-DRM fds (5..404) so lexicographic order ("100".."399") would
            # precede "4", plus a DRM render node at fd 4 and another DRM node at fd 410.
            for fd in range(5, 405):
                self._write_fdinfo(proc_root, 4020, fd, "pos:\t0\nflags:\t02\n")
            self._write_fdinfo(
                proc_root,
                4020,
                4,
                "drm-driver:\tpanthor\n"
                "drm-client-id:\t1\n"
                "drm-resident-memory:\t128 MiB\n",
            )
            self._write_fdinfo(
                proc_root,
                4020,
                410,
                "drm-driver:\tpanthor\n"
                "drm-client-id:\t2\n"
                "drm-resident-memory:\t64 MiB\n",
            )
            # Non-numeric junk entry ignored
            self._write_fdinfo(proc_root, 4020, "not-an-fd", "drm-resident-memory:\t999 MiB\n")

            # Default FDINFO_LIMIT (256) scans numeric fds 4..259: fd 4 IS counted, fd 410 is skipped!
            self.assertEqual(sup_mod.FDINFO_LIMIT, 256)
            self.assertEqual(sup_mod.drm_memory_bytes(4020, proc_root=proc_root), 128 << 20)
            # Raising max_fds=500 reaches fd 410 too (128 + 64 = 192 MiB)
            self.assertEqual(sup_mod.drm_memory_bytes(4020, proc_root=proc_root, max_fds=500), 192 << 20)
            # max_fds <= 0 returns None
            self.assertIsNone(sup_mod.drm_memory_bytes(4020, proc_root=proc_root, max_fds=0))


class SupervisorGpuWatchdogAndSpawnTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cmx-gpu-mem-")
        self.root = self.tmp.name
        self.proc_root = os.path.join(self.root, "proc")
        self.cgroup_dir = os.path.join(self.root, "cgroup")
        for sub in ("carts", "results", "library", "downloads", "saves", "runtime", "proc", "cgroup"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)
        self.pipes = []
        self.sups = []

    def tearDown(self):
        for sup in self.sups:
            try:
                sup.library.writer.flush()
            except Exception:
                pass
            try:
                sup.events.close(timeout=2.0)
            except Exception:
                pass
            for fd in (getattr(sup, "wake_r", None), getattr(sup, "wake_w", None)):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        for fd in self.pipes:
            try:
                os.close(fd)
            except OSError:
                pass
        self.tmp.cleanup()

    def make_supervisor(self, extra_args=()):
        base = [
            "--socket", os.path.join(self.root, "runtime", "couchmix.sock"),
            "--runtime-dir", os.path.join(self.root, "runtime"),
            "--carts", os.path.join(self.root, "carts"),
            "--results", os.path.join(self.root, "results"),
            "--library", os.path.join(self.root, "library"),
            "--downloads", os.path.join(self.root, "downloads"),
            "--saves", os.path.join(self.root, "saves"),
            "--focus", "none",
            "--no-scope",
            "--drm", "",
            "--memory-max", "1024M",
        ]
        args = sup_mod.arg_parser().parse_args(base + list(extra_args))
        sup = sup_mod.Supervisor(args)
        sup.proc_root = self.proc_root
        self.sups.append(sup)
        sup.sent_signals = []

        def fake_to_game(game, sig):
            if game.proc is None or game.exited.is_set():
                return
            sup.sent_signals.append(sig)

        sup.to_game = fake_to_game
        sup.flush_client = lambda c: c.decode_new()
        client = RecordingClient()
        sup.clients.append(client)
        sup.test_client = client
        return sup

    def attach_game(self, sup, clock, pid=5001, game_pid=5002, cgroup=None):
        game = sup.new_game(
            key="godot-fplus.cmx",
            gid=None,
            profile="default",
            label="godotfplus",
            save_dir=os.path.join(self.root, "saves", "default", "dev-godotfplus"),
            cache_dir=os.path.join(self.root, "saves", "cache"),
            spec={"cart": "godot-fplus.cmx"},
        )
        ctl_r, ctl_w = os.pipe()
        os.set_blocking(ctl_r, False)
        self.pipes.extend([ctl_r, ctl_w])
        game.proc = types.SimpleNamespace(pid=pid, poll=lambda: None, returncode=None)
        game.pid = pid
        game.game_pid = game_pid
        game.jail = types.SimpleNamespace(child_pid=pid)
        game.ctl_w = ctl_w
        game.cgroup = self.cgroup_dir if cgroup is None else cgroup
        game.started = clock.now - 5.0
        game.first_frame = clock.now - 4.0
        game.last_beat = clock.now
        game.frame_beat = clock.now
        game.pending = True
        sup.game = game
        sup.state = "running"
        return game

    def set_cgroup_current(self, nbytes):
        with open(os.path.join(self.cgroup_dir, "memory.current"), "w") as f:
            f.write(f"{int(nbytes)}\n")

    def set_drm_fdinfo(self, pid, resident_mib, purgeable_mib=0, shared_mib=0, client_id=7):
        fd_dir = os.path.join(self.proc_root, str(pid), "fdinfo")
        os.makedirs(fd_dir, exist_ok=True)
        with open(os.path.join(fd_dir, "3"), "w") as f:
            f.write(
                f"drm-driver:\tpanthor\n"
                f"drm-client-id:\t{client_id}\n"
                f"drm-total-memory:\t{resident_mib + 32} MiB\n"
                f"drm-resident-memory:\t{resident_mib} MiB\n"
                f"drm-purgeable-memory:\t{purgeable_mib} MiB\n"
                f"drm-shared-memory:\t{shared_mib} MiB\n"
            )

    def read_events(self, sup):
        sup.events.flush(timeout=2.0)
        path = os.path.join(sup.args.results, "events.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_cgroup_memory_current_helper(self):
        self.assertEqual(sup_mod.cgroup_memory_current(""), 0)
        self.assertEqual(sup_mod.cgroup_memory_current(None), 0)
        self.assertEqual(sup_mod.cgroup_memory_current("/nonexistent/cgroup"), 0)
        self.set_cgroup_current(512 << 20)
        self.assertEqual(sup_mod.cgroup_memory_current(self.cgroup_dir), 512 << 20)

    def test_spawn_game_passes_vram_budget_respects_game_env_and_sets_oom_score_adj(self):
        # Create fake proc entries for wrapper pid 7100, jail reaper child_pid 7101, and game_pid 7102
        for pid in (7100, 7101, 7102):
            os.makedirs(os.path.join(self.proc_root, str(pid)), exist_ok=True)

        def run_spawn(extra_args):
            sup = self.make_supervisor(extra_args)
            captured_jail_kwargs = {}

            class FakeJail:
                child_pid = 7101

                def __init__(self, *args, **kwargs):
                    captured_jail_kwargs.update(kwargs)

                def build(self):
                    return (["true"], ())

                def close(self):
                    pass

                def release(self):
                    pass

                def game_pid(self, timeout=10.0):
                    return 7102

            fake_proc = types.SimpleNamespace(pid=7100, poll=lambda: 0, wait=lambda *a, **k: 0, returncode=0)
            man = types.SimpleNamespace(save_max=1 << 20, endpoints=[], exec=["/cart/bin"])
            g = sup.new_game(
                key="vkcart.cmx",
                gid=None,
                profile="default",
                label="vkcart",
                save_dir=os.path.join(self.root, "saves", "default", "dev-vkcart"),
                cache_dir=os.path.join(self.root, "saves", "cache"),
                spec={"cart": "vkcart.cmx"},
                man=man,
                tree=os.path.join(self.root, "carts"),
            )
            sup.game = g
            with mock.patch.object(sup_mod.cartjail, "Jail", FakeJail), \
                 mock.patch.object(sup_mod.subprocess, "Popen", return_value=fake_proc), \
                 mock.patch.object(sup_mod.threading, "Thread", return_value=mock.Mock()):
                res = sup.spawn_game(g)
                self.assertTrue(res["ok"])
                sup.find_game(g)
            return sup, captured_jail_kwargs["extra_env"]

        # 1. Default --vram-budget auto with --memory-max 1024M -> 512 MiB, and oom_score_adj=300 on all 3 PIDs
        _, extra_env = run_spawn([])
        self.assertEqual(extra_env["COUCHMIX_VRAM_BUDGET"], str(512 << 20))
        for pid in (7100, 7101, 7102):
            with open(os.path.join(self.proc_root, str(pid), "oom_score_adj")) as f:
                self.assertEqual(f.read(), "300\n")

        # 2. --game-env COUCHMIX_VRAM_BUDGET=... overrides --vram-budget auto
        _, extra_env_override = run_spawn(["--game-env", "COUCHMIX_VRAM_BUDGET=134217728"])
        self.assertEqual(extra_env_override["COUCHMIX_VRAM_BUDGET"], "134217728")

        # 3. --vram-budget 0 and --oom-score-adj 0 omit COUCHMIX_VRAM_BUDGET and skip /proc writes
        for pid in (7100, 7101, 7102):
            os.remove(os.path.join(self.proc_root, str(pid), "oom_score_adj"))
        _, extra_env_off = run_spawn(["--vram-budget", "0", "--oom-score-adj", "0"])
        self.assertNotIn("COUCHMIX_VRAM_BUDGET", extra_env_off)
        for pid in (7100, 7101, 7102):
            self.assertFalse(os.path.exists(os.path.join(self.proc_root, str(pid), "oom_score_adj")))

    def test_watchdog_polling_cadence_and_peak_tracking(self):
        clock = FakeClock(500.0)
        with mock.patch.object(sup_mod, "drm_memory_bytes", wraps=sup_mod.drm_memory_bytes) as spy_drm, \
             mock.patch.object(sup_mod.time, "monotonic", clock):
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock)
            self.set_cgroup_current(300 << 20)
            self.set_drm_fdinfo(game.game_pid, resident_mib=250, purgeable_mib=50, shared_mib=0)  # 200 MiB active

            # First tick polls immediately (gpu_mem_checked == 0.0)
            sup.watchdog_tick(clock.now)
            self.assertEqual(spy_drm.call_count, 1)
            self.assertEqual(game.gpu_mem_current, 200 << 20)
            self.assertEqual(game.gpu_mem_peak, 200 << 20)
            self.assertEqual(game.combined_mem_peak, 500 << 20)

            # Advance < 0.5s (0.2s and 0.49s total) -> must NOT poll fdinfo again
            self.set_drm_fdinfo(game.game_pid, resident_mib=400)
            clock.advance(0.20)
            sup.watchdog_tick(clock.now)
            clock.advance(0.29)
            sup.watchdog_tick(clock.now)
            self.assertEqual(spy_drm.call_count, 1)
            self.assertEqual(game.gpu_mem_peak, 200 << 20)

            # Advance past 0.5s -> polls at 2 Hz cadence and updates peak to 400 MiB
            clock.advance(0.02)
            sup.watchdog_tick(clock.now)
            self.assertEqual(spy_drm.call_count, 2)
            self.assertEqual(game.gpu_mem_current, 400 << 20)
            self.assertEqual(game.gpu_mem_peak, 400 << 20)
            self.assertEqual(game.combined_mem_peak, 700 << 20)

            # Later drop in VRAM lowers gpu_mem_current while preserving gpu_mem_peak
            self.set_drm_fdinfo(game.game_pid, resident_mib=120)
            clock.advance(0.5)
            sup.watchdog_tick(clock.now)
            self.assertEqual(spy_drm.call_count, 3)
            self.assertEqual(game.gpu_mem_current, 120 << 20)
            self.assertEqual(game.gpu_mem_peak, 400 << 20)
            self.assertEqual(game.combined_mem_peak, 700 << 20)
            self.assertIsNone(game.kill_reason)

    def test_purgeable_gles_bo_cache_stays_safe_while_real_combined_vram_oom_terminates_cleanly(self):
        clock = FakeClock(800.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            sup = self.make_supervisor()  # MemoryMax = 1024 MiB
            game = self.attach_game(sup, clock)

            # 1. GLES game with 600 MiB cgroup + 900 MiB resident DRM, of which 800 MiB is purgeable BO cache
            # and 32 MiB is shared scanout -> only 68 MiB active unshared VRAM -> combined 668 MiB <= 1024 MiB!
            self.set_cgroup_current(600 << 20)
            self.set_drm_fdinfo(game.game_pid, resident_mib=900, purgeable_mib=800, shared_mib=32)
            sup.watchdog_tick(clock.now)
            self.assertIsNone(game.kill_reason)
            self.assertEqual(game.gpu_mem_current, 68 << 20)
            self.assertEqual(sup.sent_signals, [])

            # 2. Vulkan Forward+ game spikes to 650 MiB cgroup + 450 MiB active unshared VRAM = 1100 MiB > 1024 MiB!
            self.set_cgroup_current(650 << 20)
            self.set_drm_fdinfo(game.game_pid, resident_mib=482, purgeable_mib=0, shared_mib=32)  # 450 MiB active
            clock.advance(0.5)
            sup.watchdog_tick(clock.now)

            self.assertEqual(game.kill_reason, "oom")
            self.assertEqual(
                game.kill_detail,
                "combined memory + GPU VRAM (1100 MiB: 650 MiB cgroup + 450 MiB VRAM) exceeded MemoryMax=1024 MiB",
            )
            self.assertEqual(sup.sent_signals, [signal.SIGKILL])
            self.assertEqual(game.gpu_mem_peak, 450 << 20)

            # Concurrent quit right before proc exit must NOT clobber kill_reason="oom"
            q = sup.quit(force=False)
            self.assertTrue(q["ok"])
            self.assertEqual(game.kill_reason, "oom")

            # Finish game lifecycle -> increments consecutive_failures and emits gpu_mem_peak in terminated
            sup.game_ended(game, 128 + int(signal.SIGKILL))
            self.assertEqual(sup.state, "idle")
            self.assertEqual(sup.failures.get("godot-fplus.cmx"), 1)

            bcast_terms = [m for m in sup.test_client.messages if m.get("event") == "terminated"]
            self.assertEqual(len(bcast_terms), 1)
            self.assertEqual(bcast_terms[0]["reason"], "oom")
            self.assertIn("combined memory + GPU VRAM (1100 MiB", bcast_terms[0]["detail"])
            self.assertEqual(bcast_terms[0]["gpu_mem_peak"], 450 << 20)

            ev_terms = [e for e in self.read_events(sup) if e.get("kind") == "terminated"]
            self.assertEqual(len(ev_terms), 1)
            self.assertEqual(ev_terms[0]["reason"], "oom")
            self.assertEqual(ev_terms[0]["consecutive_failures"], 1)
            self.assertEqual(ev_terms[0]["gpu_mem_peak"], 450 << 20)

    def test_disable_gpu_poll_or_disable_enforce_gpu_oom(self):
        clock = FakeClock(900.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            # --no-enforce-gpu-oom tracks peak without killing
            sup_no_enforce = self.make_supervisor(["--no-enforce-gpu-oom"])
            game1 = self.attach_game(sup_no_enforce, clock)
            self.set_cgroup_current(700 << 20)
            self.set_drm_fdinfo(game1.game_pid, resident_mib=500)
            sup_no_enforce.watchdog_tick(clock.now)
            self.assertIsNone(game1.kill_reason)
            self.assertEqual(game1.gpu_mem_peak, 500 << 20)

            # --gpu-mem-poll 0 disables fdinfo polling completely
            sup_no_poll = self.make_supervisor(["--gpu-mem-poll", "0"])
            game2 = self.attach_game(sup_no_poll, clock)
            sup_no_poll.watchdog_tick(clock.now)
            self.assertIsNone(game2.gpu_mem_current)
            self.assertIsNone(game2.gpu_mem_peak)
            self.assertIsNone(game2.kill_reason)

    def test_watchdog_samples_gpu_and_cgroup_memory_outside_supervisor_lock(self):
        clock = FakeClock(1200.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock)
            self.set_cgroup_current(400 << 20)
            self.set_drm_fdinfo(game.game_pid, resident_mib=200)

            lock_free_checks = []
            orig_drm = sup_mod.drm_memory_bytes
            orig_cg = sup_mod.cgroup_memory_current

            def check_unlocked_from_other_thread():
                acquired = []

                def probe():
                    got = sup.lock.acquire(blocking=False)
                    if got:
                        sup.lock.release()
                    acquired.append(got)

                t = threading.Thread(target=probe)
                t.start()
                t.join(timeout=2.0)
                return acquired == [True]

            def wrapped_drm(*args, **kwargs):
                lock_free_checks.append(("drm", check_unlocked_from_other_thread()))
                return orig_drm(*args, **kwargs)

            def wrapped_cg(*args, **kwargs):
                lock_free_checks.append(("cg", check_unlocked_from_other_thread()))
                return orig_cg(*args, **kwargs)

            with mock.patch.object(sup_mod, "drm_memory_bytes", side_effect=wrapped_drm), \
                 mock.patch.object(sup_mod, "cgroup_memory_current", side_effect=wrapped_cg):
                sup.watchdog_tick(clock.now)

            self.assertEqual(lock_free_checks, [("drm", True), ("cg", True)])
            self.assertEqual(game.gpu_mem_peak, 200 << 20)
            self.assertEqual(game.combined_mem_peak, 600 << 20)

            # Verify TOCTOU safety: if a client calls quit() while unlocked fdinfo read is in flight,
            # watchdog_tick must NOT overwrite kill_reason="quit" with "oom".
            self.set_cgroup_current(700 << 20)
            self.set_drm_fdinfo(game.game_pid, resident_mib=500)  # 1200 MiB > 1024 MiB
            clock.advance(0.5)

            def quit_mid_sample(*args, **kwargs):
                res = orig_drm(*args, **kwargs)
                sup.quit(force=False)
                return res

            with mock.patch.object(sup_mod, "drm_memory_bytes", side_effect=quit_mid_sample):
                sup.watchdog_tick(clock.now)

            self.assertEqual(game.kill_reason, "quit")


if __name__ == "__main__":
    unittest.main()
