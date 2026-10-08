#!/usr/bin/env python3
"""dev/Dockerfile copies the console's files one directory at a time, and
Dockerfile.dockerignore lets only those into the context: a directory new
in launcher/ or system/couchmix_system's sibling files is left out of the
dev console unless both say so (the launcher's fonts and assets were, from
milestone 014 to 017, and it never came up). No Docker needed.
"""

import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOCKERFILE = os.path.join(REPO, "dev", "Dockerfile")
IGNORE = os.path.join(REPO, "dev", "Dockerfile.dockerignore")

# What deploy.sh sends to the Pi but the console doesn't run. system's
# devmode/ and root/ are its root helpers' installs (milestone 020), which
# setup.sh and the image put in place as root: not the dev console's.
NOT_RUN = {
    "launcher": {"README.md", "deploy.sh", "install-pi.sh", "packages.txt", "sim", "systemd", "tests",
                 "results"},
    "system": {"README.md", "deploy.sh", "pi", "systemd", "tests", "sim", "devmode", "root"},
}


def copies():
    """Every COPY's sources, as repo paths."""
    with open(DOCKERFILE) as f:
        text = f.read().replace("\\\n", " ")
    out = []
    for line in text.splitlines():
        words = line.split()
        if words[:1] == ["COPY"]:
            out += [w.rstrip("/") for w in words[1:-1] if not w.startswith("--")]
    return out


def let_in():
    with open(IGNORE) as f:
        return [l[1:].strip().rstrip("/") for l in f if l.startswith("!")]


def under(path, dirs):
    return any(path == d or path.startswith(d + "/") for d in dirs)


class Image(unittest.TestCase):
    def test_every_copy_is_let_into_the_context(self):
        allowed = let_in()
        for src in copies():
            self.assertTrue(under(src, allowed), f"dev/Dockerfile copies {src}; the dockerignore leaves it out")
            self.assertTrue(os.path.exists(os.path.join(REPO, src)), f"dev/Dockerfile copies {src}: no such path")

    def test_everything_let_in_is_copied(self):
        copied = copies()
        for path in let_in():
            self.assertTrue(under(path, copied), f"the dockerignore lets in {path}; dev/Dockerfile doesn't copy it")

    def test_the_launcher_and_system_files_are_all_in(self):
        copied = copies()
        for top, skip in NOT_RUN.items():
            for name in sorted(os.listdir(os.path.join(REPO, top))):
                if name in skip or name.startswith("."):
                    continue
                self.assertTrue(under(f"{top}/{name}", copied),
                                f"{top}/{name} goes to the Pi but not into the dev console "
                                f"(copy it in dev/Dockerfile, or say why not in test_image.NOT_RUN)")

    def test_the_stand_ins_have_what_they_import(self):
        copied = copies()
        for src in copied:
            if not src.startswith("system/sim/bin/"):
                continue
            with open(os.path.join(REPO, src)) as f:
                for mod in re.findall(r"^from (\w+) import", f.read(), re.M):
                    self.assertIn(f"system/sim/{mod}.py", copied, f"{src} needs system/sim/{mod}.py")
                    with open(os.path.join(REPO, "system", "sim", mod + ".py")) as m:
                        for dep in re.findall(r"^import (fake_\w+)", m.read(), re.M):
                            self.assertIn(f"system/sim/{dep}.py", copied, f"{mod}.py needs system/sim/{dep}.py")


if __name__ == "__main__":
    unittest.main()
