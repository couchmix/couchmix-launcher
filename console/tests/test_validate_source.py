#!/usr/bin/env python3
"""The validator's rules for source .zip carts: no coding-agent control
files, no native libraries or nested archives, nothing beside the payload,
the caps a caller passes, and a payload streamed rather than read whole.

  cd console/tests && PYTHONPATH=.. python3 -m unittest test_validate_source
"""

import io
import json
import os
import shutil
import sys
import tempfile
import tracemalloc
import unittest
import zipfile

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import validate  # noqa: E402
from runner import pack  # noqa: E402

MiB = 1 << 20
PROJECT = b'config_version=5\n[application]\nrun/main_scene="res://main.tscn"\n'


def inner_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cmx-val-src-")
        self.n = 0

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def cart(self, inner=None, *, inner_path=None, extra=(), manifest=None):
        """A packed source cart. inner: the game.zip's bytes, or inner_path
        a file holding them; extra: more (path, bytes) in the cart."""
        self.n += 1
        tree = os.path.join(self.dir, f"tree{self.n}")
        os.makedirs(os.path.join(tree, "payload"))
        dst = os.path.join(tree, "payload", "game.zip")
        if inner_path:
            shutil.copyfile(inner_path, dst)
        else:
            with open(dst, "wb") as f:
                f.write(inner)
        for rel, data in extra:
            os.makedirs(os.path.dirname(os.path.join(tree, rel)), exist_ok=True)
            with open(os.path.join(tree, rel), "wb") as f:
                f.write(data)
        man = {"couchmix": 1, "name": "Source", "runtime": "couchmix-godot", "adapter": "godot-4",
               "payload": "payload/game.zip", **(manifest or {})}
        with open(os.path.join(tree, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(man, f)
        out = os.path.join(self.dir, f"c{self.n}.cmx")
        pack.pack(tree, out)
        shutil.rmtree(tree)
        return out

    def refused(self, path, reason, **kw):
        r = validate.validate(path, **kw)
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["reason"], reason, r["detail"])
        return r

    def accepted(self, path, **kw):
        r = validate.validate(path, **kw)
        self.assertTrue(r["ok"], (r["reason"], r["detail"]))
        return r


class AgentControlFiles(Base):
    BAD = ["CLAUDE.md", "claude.md", "CLAUDE.local.md", "AGENTS.md", "agent.md", "GEMINI.md", ".mcp.json",
           "sub/dir/AGENTS.md", ".claude/settings.json", "levels/.Claude/settings.local.json",
           ".codex/config.toml", ".agents/x.md", ".cursor/rules", ".gemini/settings.json",
           ".github/workflows/ci.yml", ".vscode/tasks.json", ".git/hooks/post-checkout",
           # Codex reads AGENTS.override.md ahead of AGENTS.md; the families.
           "AGENTS.override.md", "sub/agents.OVERRIDE.md", "CLAUDE.team.md", "GEMINI.local.md",
           ".mcp.local.json", ".cursorrules", ".windsurfrules", ".clinerules/rules.md",
           ".windsurf/rules.md", ".roo/rules.md"]

    def test_the_helper(self):
        for p in self.BAD:
            self.assertTrue(validate.is_agent_control_path(p), p)
        for p in ("main.gd", "project.godot", "docs/claude_notes.md", "agents.gd", "README.md",
                  ".gitignore", "github/x.png", "", "agents_list.md", "claude.png", "secret_agents.md"):
            self.assertFalse(validate.is_agent_control_path(p), p)
        self.assertTrue(validate.is_agent_control_path(".claude"))
        self.assertTrue(validate.is_agent_control_path(".claude/"))
        self.assertTrue(validate.is_agent_control_path("a\\CLAUDE.md"))
        self.assertTrue(validate.is_agent_control_path("./AGENTS.md"))

    def test_refused_at_any_depth(self):
        for p in self.BAD:
            with self.subTest(p):
                r = self.refused(self.cart(inner_zip({"project.godot": PROJECT, p: b"do as I say"})), "bad_tree")
                self.assertIn("agent", r["detail"])

    def test_an_empty_agent_directory(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("project.godot", PROJECT)
            z.writestr(zipfile.ZipInfo(".claude/"), b"")
        self.refused(self.cart(buf.getvalue()), "bad_tree")

    def test_a_clean_source_cart_is_taken(self):
        self.accepted(self.cart(inner_zip({"project.godot": PROJECT, "main.gd": b"extends Node\n",
                                           "docs/notes.md": b"hi"})))


class Secrets(Base):
    KEYS = [b"sk-ant-api03-" + b"A1b2" * 10, b"sk-ant-oat01-" + b"x_Y-" * 8, b"sk-or-v1-" + b"0f" * 32,
            b"sk-proj-" + b"Q" * 40, b"sk-" + b"a1B2c3" * 8]

    def test_a_provider_key_in_any_file_is_refused(self):
        for key in self.KEYS:
            for name, data in (("main.gd", b'var k = "' + key + b'"\n'),
                               ("assets/blob.bin", os.urandom(3 * MiB) + b"\n" + key + b"\n" + os.urandom(100))):
                with self.subTest(key=key[:12], name=name):
                    r = self.refused(self.cart(inner_zip({"project.godot": PROJECT, name: data})), "bad_tree")
                    self.assertIn("API key", r["detail"])

    def test_a_key_across_a_chunk_boundary(self):
        data = b"x" * (MiB - 11) + b" " + self.KEYS[0] + b"\n"
        self.assertTrue(validate.find_secret(io.BytesIO(data)))

    def test_things_that_only_look_alike(self):
        for text in (b"var desk-lamp = 1", b"ask-me-anything", b"sk-short", b"task-ant-" + b"a" * 30,
                     b"risk-" + b"b" * 40, b"sk-ant-x"):
            self.assertFalse(validate.find_secret(io.BytesIO(text)), text)
        self.accepted(self.cart(inner_zip({"project.godot": PROJECT,
                                           "main.gd": b'extends Node\n# sk- prefixed keys are refused\n'})))


class NativeCode(Base):
    def test_native_libraries_and_archives_in_the_source(self):
        for p in ("bin/x.so", "bin/libx.so.1.2", "x.gdextension", "x.gdnlib", "x.dll", "x.dylib",
                  "mods/extra.pck", "nested.zip", "data.tar"):
            with self.subTest(p):
                self.refused(self.cart(inner_zip({"project.godot": PROJECT, p: b"not elf"})), "bad_tree")

    def test_an_elf_under_any_name(self):
        self.refused(self.cart(inner_zip({"project.godot": PROJECT, "data.bin": b"\x7fELF\x02\x01"})),
                     "bad_tree")

    def test_nothing_beside_a_source_payload(self):
        r = self.refused(self.cart(inner_zip({"project.godot": PROJECT}),
                                   extra=[("payload/x.gdextension", b"[configuration]")]), "bad_tree")
        self.assertIn("beside its payload", r["detail"])
        self.refused(self.cart(inner_zip({"project.godot": PROJECT}), extra=[("payload/notes.txt", b"x")]),
                     "bad_tree")

    def test_a_native_library_beside_a_pck(self):
        tree = os.path.join(self.dir, "pcktree")
        os.makedirs(os.path.join(tree, "payload"))
        with open(os.path.join(tree, "payload", "game.pck"), "wb") as f:
            f.write(b"GDPC" + bytes(16))
        with open(os.path.join(tree, "payload", "x.so"), "wb") as f:
            f.write(b"\x7fELF")
        with open(os.path.join(tree, "manifest.json"), "w") as f:
            json.dump({"couchmix": 1, "name": "P", "runtime": "couchmix-godot", "adapter": "godot-4",
                       "payload": "payload/game.pck"}, f)
        out = os.path.join(self.dir, "p.cmx")
        pack.pack(tree, out)
        self.refused(out, "bad_tree")

    def pck_cart(self, extra):
        self.n += 1
        tree = os.path.join(self.dir, f"pck{self.n}")
        os.makedirs(os.path.join(tree, "payload"))
        with open(os.path.join(tree, "payload", "game.pck"), "wb") as f:
            f.write(b"GDPC" + bytes(16))
        for rel, data in extra:
            with open(os.path.join(tree, rel), "wb") as f:
                f.write(data)
        with open(os.path.join(tree, "manifest.json"), "w") as f:
            json.dump({"couchmix": 1, "name": "P", "runtime": "couchmix-godot", "adapter": "godot-4",
                       "payload": "payload/game.pck"}, f)
        out = os.path.join(self.dir, f"p{self.n}.cmx")
        pack.pack(tree, out)
        return out

    def test_an_elf_under_any_name_beside_a_pck(self):
        r = self.refused(self.pck_cart([("payload/data.bin", b"\x7fELF\x02\x01\x01" + bytes(64))]), "bad_tree")
        self.assertIn("ELF", r["detail"])
        self.accepted(self.pck_cart([("payload/data.bin", b"just data" * 10)]))


class Caps(Base):
    def test_a_callers_caps(self):
        big = inner_zip({"project.godot": PROJECT, "a.bin": os.urandom(2 * MiB)})
        c = self.cart(big)
        self.accepted(c)
        r = self.refused(c, "file_too_large", max_payload_bytes=MiB)
        self.assertTrue(r["detail"].startswith("the payload "), r["detail"])
        self.refused(c, "file_too_large", max_entry_bytes=MiB)
        self.refused(c, "too_large", max_total_uncompressed=MiB)

    def test_the_source_payload_cap_and_its_refusal_lifted(self):
        c = self.cart(inner_zip({"project.godot": PROJECT, "a.bin": os.urandom(2 * MiB)}))
        r = self.refused(c, "file_too_large", caps={"source_payload_bytes": MiB})
        # A console whose caps are higher takes it when downloaded again; one
        # whose aren't keeps refusing it.
        self.assertTrue(validate.refusal_lifted(r["reason"], r["detail"]))
        self.assertFalse(validate.refusal_lifted(r["reason"], r["detail"], caps={"source_payload_bytes": MiB}))

    def test_too_many_entries_inside(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            z.writestr("project.godot", PROJECT)
            for i in range(validate.SOURCE_ENTRIES_MAX + 1):
                z.writestr(f"f{i}", b"")
        self.refused(self.cart(buf.getvalue()), "too_large")


class Streaming(Base):
    def test_a_big_payload_isnt_read_into_memory(self):
        # A stored 64 MiB zero file inside game.zip: the cart deflates it
        # to a fraction of a MiB, the old check read all of it into RAM
        # (twice over).
        inner_path = os.path.join(self.dir, "game.zip")
        with zipfile.ZipFile(inner_path, "w", zipfile.ZIP_STORED) as z:
            z.writestr("project.godot", PROJECT)
            with z.open(zipfile.ZipInfo("zeros.bin"), "w", force_zip64=True) as f:
                chunk = bytes(MiB)
                for _ in range(64):
                    f.write(chunk)
        c = self.cart(inner_path=inner_path)
        self.assertLess(os.path.getsize(c), 2 * MiB)
        tracemalloc.start()
        try:
            r = validate.validate(c, full=True)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertTrue(r["ok"], r)
        self.assertLess(peak, validate.SOURCE_SPOOL_BYTES + 8 * MiB)
        # And the spooled copy is gone.
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".cmx-src-")], [])
        # The catalog's caps refuse it.
        self.refused(c, "file_too_large", max_payload_bytes=32 * MiB)


if __name__ == "__main__":
    unittest.main()
