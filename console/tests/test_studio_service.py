"""Tests for console/studio (StudioAuth, T3ServerBridge, StudioService)."""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zipfile

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from studio import auth, service, t3_bridge, verify  # noqa: E402


class StudioAuthTests(unittest.TestCase):
    def test_api_key_permissions_masking_and_unlink(self):
        with tempfile.TemporaryDirectory() as d:
            a = auth.StudioAuth(d)
            self.assertFalse(a.status()["linked"])
            bad = a.set_api_key("claude", "short")
            self.assertFalse(bad["ok"])

            secret = "sk-ant-api03-supersecret1234567890"
            res = a.set_api_key("claude", secret)
            self.assertTrue(res["ok"])
            self.assertTrue(res["linked"])
            self.assertEqual(res["active_provider"], "claude")
            self.assertEqual(os.stat(a.creds_path).st_mode & 0o777, 0o600)
            # Raw secret must NEVER appear in serialized status.
            self.assertNotIn(secret, json.dumps(a.status()))

            env, pid = a.agent_env()
            self.assertEqual(pid, "claude")
            self.assertEqual(env["ANTHROPIC_API_KEY"], secret)

            res2 = a.unlink("claude")
            self.assertTrue(res2["ok"])
            self.assertFalse(res2["linked"])

    def test_cli_login_device_code_flow(self):
        calls = []

        def fake_cli(op, provider, sid, arg):
            calls.append((op, provider, arg))
            if op == "start":
                return {
                    "state": "pending",
                    "auth_url": "https://auth.example/device",
                    "user_code": "ABCD-1234",
                    "needs_code": True,
                }
            return {"ok": True, "state": "linked"}

        with tempfile.TemporaryDirectory() as d:
            a = auth.StudioAuth(d, cli_runner=fake_cli)
            s = a.start_cli_login("claude")
            self.assertTrue(s["ok"])
            self.assertEqual(s["user_code"], "ABCD-1234")
            done = a.complete_cli_login(s["session_id"], "999999")
            self.assertTrue(done["ok"])
            self.assertTrue(a.status()["linked"])


class T3BridgeTests(unittest.TestCase):
    def test_refuses_non_loopback_and_reserved_ports(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                t3_bridge.T3ServerBridge(d, host="0.0.0.0")
            with self.assertRaises(ValueError):
                t3_bridge.T3ServerBridge(d, port=8188)

    def test_project_and_thread_calls_and_parking(self):
        seen = []

        def fake_runner(args, env=None, timeout_s=60):
            seen.append(args)
            if args[:2] == ["project", "add"]:
                return 0, "proj-1", ""
            if args[:2] == ["thread", "start"]:
                return 0, json.dumps({"threadId": "thr-42", "reply": "Built game"}), ""
            if args[:2] == ["thread", "send"]:
                return 0, json.dumps({"threadId": "thr-42", "reply": "Tweaked game"}), ""
            return 0, "{}", ""

        with tempfile.TemporaryDirectory() as d:
            b = t3_bridge.T3ServerBridge(d, command_runner=fake_runner)
            b.add_project("/tmp/ws", "My Game")
            r1 = b.start_thread("/tmp/ws", "make sumo", title="Sumo")
            self.assertEqual(r1["thread_id"], "thr-42")
            r2 = b.send_thread("thr-42", "add lava")
            self.assertEqual(r2["reply"], "Tweaked game")
            b.park()
            self.assertTrue(b.parked)
            b.resume()
            self.assertFalse(b.parked)


class StudioServiceTests(unittest.TestCase):
    def test_create_self_fix_remix_tweak_and_low_ram_parking(self):
        with tempfile.TemporaryDirectory() as d:
            prompts_seen = []
            events = []
            built = []
            done_ev = threading.Event()
            verify_calls = [0]

            def fake_t3(args, env=None, timeout_s=60):
                if args[:2] == ["project", "add"]:
                    return 0, "ok", ""
                if args[:2] == ["thread", "start"]:
                    ws, prompt = args[-2], args[-1]
                    prompts_seen.append(prompt)
                    # First create intentionally writes a Godot 3 mistake so self-fix triggers!
                    if verify_calls[0] == 0:
                        with open(os.path.join(ws, "main.gd"), "w", encoding="utf-8") as f:
                            f.write("extends KinematicBody2D\n")
                    return 0, json.dumps({"threadId": f"thr-{len(prompts_seen)}"}), ""
                if args[:2] == ["thread", "send"]:
                    prompts_seen.append(args[-1])
                    # Fix all workspaces back to valid Godot 4.7 template on self-fix/tweak.
                    for root, _, _ in os.walk(os.path.join(d, "studio", "workspaces")):
                        mgd = os.path.join(root, "main.gd")
                        if os.path.isfile(mgd):
                            shutil.copyfile(
                                os.path.join(CONSOLE, "toybox", "templates", "arena_3d", "main.gd"), mgd
                            )
                    return 0, json.dumps({"reply": "fixed"}), ""
                return 0, "{}", ""

            def counting_verify(ws, out_cmx, **kw):
                verify_calls[0] += 1
                return verify.verify_workspace(ws, out_cmx, **kw)

            def on_ev(job):
                events.append((job["mode"], job["stage"]))
                if not job.get("active"):
                    done_ev.set()

            def on_built(proj, cmx_path, auto_launch=True):
                built.append((proj["project_id"], cmx_path, auto_launch))
                return {"ok": True, "game_id": "g-" + proj["project_id"]}

            mem_2gb = os.path.join(d, "meminfo")
            with open(mem_2gb, "w", encoding="utf-8") as f:
                f.write("MemTotal:        2014617 kB\n")

            sdir = os.path.join(d, "studio")
            br = t3_bridge.T3ServerBridge(os.path.join(sdir, "t3"), command_runner=fake_t3)
            svc = service.StudioService(
                sdir, bridge=br, verifier=counting_verify,
                on_event=on_ev, on_built=on_built, meminfo_path=mem_2gb,
            )

            # Unlinked refusal
            r0 = svc.create_game("space sumo")
            self.assertFalse(r0["ok"])
            self.assertEqual(r0["error"], "ai_not_linked")

            # Link API key and create game (verifying automatic self-fix pass!)
            svc.auth.set_api_key("claude", "sk-ant-test-key-12345678")
            r1 = svc.create_game("4-player lava sumo", template="arena_3d", players=4)
            self.assertTrue(r1["ok"], r1)
            self.assertTrue(done_ev.wait(timeout=10.0))
            job1 = svc.get_job(r1["job"]["job_id"])
            self.assertEqual(job1["stage"], "ready", job1)
            self.assertIn(("create", "fixing"), events)
            self.assertEqual(len(built), 1)
            orig_cmx = built[0][1]
            proj_id = r1["project"]["project_id"]

            # Tweak on same project/thread
            done_ev.clear()
            r_tw = svc.tweak_game(proj_id, "add double jump")
            self.assertTrue(r_tw["ok"], r_tw)
            self.assertTrue(done_ev.wait(timeout=10.0))
            self.assertEqual(svc.get_job(r_tw["job"]["job_id"])["stage"], "ready")

            # Remix from created .cmx preserves parent_id and adds prompt-injection notice
            done_ev.clear()
            r_rm = svc.remix_game(orig_cmx, "make it pirate ships", parent_id="cat-parent-9")
            self.assertTrue(r_rm["ok"], r_rm)
            self.assertTrue(done_ev.wait(timeout=10.0))
            self.assertEqual(svc.get_job(r_rm["job"]["job_id"])["stage"], "ready")
            self.assertIn("UNTRUSTED SOURCE NOTICE", prompts_seen[-1])
            remixed_cmx = built[-1][1]
            with zipfile.ZipFile(remixed_cmx) as zf:
                rm_man = json.loads(zf.read("manifest.json").decode("utf-8"))
                self.assertEqual(rm_man["parent_id"], "cat-parent-9")

            # 2 GB board triggers RAM parking
            self.assertTrue(svc.should_park_for_gameplay())
            self.assertTrue(svc.park_for_gameplay())
            self.assertTrue(br.parked)


if __name__ == "__main__":
    unittest.main()
