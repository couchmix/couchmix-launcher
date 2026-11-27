"""Tests for fast remote LLM dynamic option-card generation and game source inspection."""

import json
import os
import sys
import tempfile
import unittest

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from studio import auth, options, service, verify  # noqa: E402


class StudioOptionsTests(unittest.TestCase):
    def test_curated_create_wizard_flow_and_shuffle(self):
        gen = options.OptionGenerator()
        g0 = gen.generate_create_step("genre", {}, shuffle=0)
        self.assertTrue(g0["ok"])
        self.assertEqual(g0["source"], "curated")
        self.assertEqual(len(g0["options"]), 6)

        g1 = gen.generate_create_step("genre", {}, shuffle=1)
        self.assertNotEqual([o["id"] for o in g0["options"]], [o["id"] for o in g1["options"]])

        look = gen.generate_create_step("look", {"genre": g0["options"][0]})
        self.assertEqual(len(look["options"]), 6)
        self.assertFalse(look["allow_multi"])

        mech = gen.generate_create_step("mechanics", {"genre": g0["options"][0], "look": look["options"][0]})
        self.assertTrue(mech["allow_multi"])
        self.assertEqual(mech["max_select"], 2)

        pitch = gen.generate_create_step(
            "pitch",
            {"genre": g0["options"][0], "look": look["options"][0], "mechanics": mech["options"][:2]},
        )
        self.assertEqual(len(pitch["options"]), 3)
        self.assertTrue(all(p.get("prompt") for p in pitch["options"]))
        self.assertTrue(all(p.get("template") in ("arena_3d", "arcade_2d", "party_4p") for p in pitch["options"]))

    def test_remote_fast_model_claude_haiku_and_gemini_luna(self):
        with tempfile.TemporaryDirectory() as d:
            a = auth.StudioAuth(d)
            a.set_api_key("gemini", "AIzaTestKey1234567890")
            calls = []

            def fake_http(provider, model, api_key, sys_prompt, user_prompt):
                calls.append((provider, model, api_key, user_prompt))
                return json.dumps({
                    "options": [
                        {"id": "lava_dome", "title": "Lava Dome\x00", "subtitle": "Glowing volcanic arena.", "tag": "Fire"},
                        {"id": "cloud_spire", "title": "Cloud Spire", "subtitle": "Floating sky islands.", "tag": "Sky"},
                        {"id": "neon_grid", "title": "Neon Grid", "subtitle": "Synthwave laser floor.", "tag": "Neon"},
                        {"id": "ice_rink", "title": "Glacier Rink", "subtitle": "Slick crystal arena.", "tag": "Ice"},
                    ]
                })

            gen = options.OptionGenerator(a, http_caller=fake_http)
            res = gen.generate_create_step("look", {"genre": {"title": "Arena Brawler", "template": "arena_3d"}})
            self.assertTrue(res["ok"])
            self.assertEqual(res["source"], "ai")
            self.assertIn("gemini:gemini-2.5-flash", res["model"])
            self.assertEqual(len(res["options"]), 4)
            # Control characters stripped
            self.assertEqual(res["options"][0]["title"], "Lava Dome")
            self.assertEqual(len(calls), 1)

            # Switch to Claude Haiku
            a.set_api_key("claude", "sk-ant-fasttest123456")
            res2 = gen.generate_create_step("mechanics", {"genre": {"title": "Arena Brawler"}})
            self.assertEqual(res2["source"], "ai")
            self.assertIn("claude:claude-haiku-4-5", res2["model"])

    def test_remote_error_falls_back_cleanly_to_curated(self):
        with tempfile.TemporaryDirectory() as d:
            a = auth.StudioAuth(d)
            a.set_api_key("claude", "sk-ant-fasttest123456")

            def broken_http(*_args):
                raise OSError("network unreachable")

            gen = options.OptionGenerator(a, http_caller=broken_http)
            res = gen.generate_create_step("look", {"genre": {"title": "Arena Brawler"}})
            self.assertTrue(res["ok"])
            self.assertEqual(res["source"], "curated")
            self.assertEqual(len(res["options"]), 6)

    def test_inspect_source_cmx_and_remix_options_via_service(self):
        with tempfile.TemporaryDirectory() as d:
            # Pack a real toybox arena_3d cart to inspect
            ws = os.path.join(d, "ws")
            os.makedirs(ws)
            svc = service.StudioService(os.path.join(d, "studio"))
            svc._scaffold_workspace(ws, "arena_3d", "Volcano Brawler", "Alex", 4, "4p sumo")
            cmx = os.path.join(d, "volcano.cmx")
            rep = verify.verify_workspace(ws, cmx)
            self.assertTrue(rep["ok"])

            summary = options.inspect_game_source(cmx)
            self.assertEqual(summary["title"], "Volcano Brawler")
            self.assertIn("main.gd", summary["files"])
            self.assertIn("extends", summary["code_snippet"])

            areas = svc.get_remix_options(cmx, step="areas")
            self.assertTrue(areas["ok"])
            self.assertIn("Volcano Brawler", areas["heading"])
            self.assertEqual(len(areas["options"]), 6)

            changes = svc.get_remix_options(cmx, step="changes", selections={"area": areas["options"][0]})
            self.assertTrue(changes["ok"])
            self.assertTrue(changes["allow_multi"])
            self.assertEqual(len(changes["options"]), 6)

            prompt = options.build_remix_prompt("Volcano Brawler", changes["options"][:2])
            self.assertIn("Volcano Brawler", prompt)
            self.assertIn(changes["options"][0]["title"], prompt)


if __name__ == "__main__":
    unittest.main()
