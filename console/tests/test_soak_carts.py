"""The soak's default cart needs nothing put on the console first: a name
that isn't in --list or --carts-dir is built from the Toybox template of
that name, as the Studio packs one."""

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(CONSOLE, "bench"))
sys.path.insert(0, CONSOLE)

import soak  # noqa: E402
from library import validate  # noqa: E402


def read(path):
    with open(path, "rb") as f:
        return f.read()


class DefaultCart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "cache")
        self.dev = os.path.join(self.tmp.name, "carts")  # a fresh console's: empty
        os.makedirs(self.dev)
        self.logged = []

    def cache_it(self, names):
        soak.ensure_cache(self.cache, names, None, self.dev, log=self.logged.append)

    def test_the_default_is_a_toybox_template(self):
        for name in soak.DEFAULT_CARTS:
            self.assertIn(name, soak.toybox_templates())

    def test_the_default_builds_with_no_dev_carts(self):
        self.cache_it(soak.DEFAULT_CARTS)
        for name in soak.DEFAULT_CARTS:
            path = os.path.join(self.cache, name + ".cmx")
            res = validate.validate(path, full=True)
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["program"]["source_zip"])
        # The same build every time, so a second run doesn't add it again
        # as a new one.
        self.cache_it(soak.DEFAULT_CARTS)
        self.assertEqual(len(self.logged), len(soak.DEFAULT_CARTS), self.logged)

    def test_a_dev_cart_comes_before_the_template(self):
        name = soak.DEFAULT_CARTS[0]
        with open(os.path.join(self.dev, name + ".cmx"), "wb") as f:
            f.write(b"ours")
        self.cache_it([name])
        self.assertEqual(read(os.path.join(self.cache, name + ".cmx")), b"ours")

    def test_a_cart_from_nowhere_says_where_it_looked(self):
        with self.assertRaises(RuntimeError) as cm:
            self.cache_it(["probe"])
        msg = str(cm.exception)
        self.assertIn(os.path.join(self.dev, "probe.cmx"), msg)
        self.assertIn("Toybox template", msg)
        self.assertIn(soak.DEFAULT_CARTS[0], msg)
        self.assertEqual(os.listdir(self.cache), [])

    def test_the_template_isnt_written_to(self):
        name = soak.DEFAULT_CARTS[0]
        tpl = os.path.join(soak.TOYBOX, "templates", name)
        before = sorted(os.listdir(tpl))
        self.cache_it([name])
        self.assertEqual(sorted(os.listdir(tpl)), before)


if __name__ == "__main__":
    unittest.main()
