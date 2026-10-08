#!/usr/bin/env python3
"""boot_time.py's journal reads (milestone 020): a console from the image
in developer mode may not be able to read the journal as its user, and the
profile mustn't leave the user units' marks out without a word. Stand-ins
for journalctl and sudo on PATH; standard library only:

  python3 -m unittest tests.test_boot_time      (from spike/)
"""

import os
import shutil
import stat
import sys
import tempfile
import unittest

SPIKE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(SPIKE, "bench"))

import boot_time  # noqa: E402

ENTRY = '{"MESSAGE_ID": "39f53479d3a045ac8e11786248231fbf", "USER_UNIT": "couchmix-system.service", ' \
        '"__MONOTONIC_TIMESTAMP": "8123456"}'
DENIED = "No journal files were opened due to insufficient permissions."


class Journal(unittest.TestCase):
    def setUp(self):
        self.bin = tempfile.mkdtemp(prefix="m20-journal-")
        self.addCleanup(shutil.rmtree, self.bin)
        self.path = os.environ["PATH"]
        os.environ["PATH"] = self.bin + os.pathsep + self.path
        self.addCleanup(os.environ.__setitem__, "PATH", self.path)
        boot_time.JOURNAL_NOTES.clear()

    def tool(self, name, body):
        p = os.path.join(self.bin, name)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)

    def test_readable(self):
        self.tool("journalctl", f"echo '{ENTRY}'")
        self.assertEqual(boot_time.user_unit_events(), {"couchmix-system.service": {"started": 8.123}})
        self.assertEqual(boot_time.JOURNAL_NOTES, [])

    def test_unreadable_as_the_user_but_with_sudo(self):
        self.tool("journalctl", f"echo '{DENIED}' >&2; exit 1")
        self.tool("sudo", f"[ \"$1\" = -n ] && shift && [ \"$1\" = journalctl ] && echo '{ENTRY}'")
        self.assertEqual(boot_time.user_unit_events(), {"couchmix-system.service": {"started": 8.123}})
        self.assertEqual(boot_time.JOURNAL_NOTES, ["read with sudo"])

    def test_unreadable_is_said(self):
        self.tool("journalctl", f"echo '{DENIED}' >&2; exit 1")
        self.tool("sudo", "echo 'sudo: a password is required' >&2; exit 1")
        self.assertEqual(boot_time.user_unit_events(), {})
        self.assertEqual(len(boot_time.JOURNAL_NOTES), 1)
        self.assertIn("unreadable", boot_time.JOURNAL_NOTES[0])


if __name__ == "__main__":
    unittest.main()
