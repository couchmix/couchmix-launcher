#!/usr/bin/env python3
"""The kernel command line's made-up mode (edid.py): which modes an EDID
lists, and a TV without 1080p60 not being put in the 1080p60 the kernel
made up for it. Standard library only.

The EDIDs here are built (see make_edid). The parser was also checked
against edid-decode over its corpus of real displays' EDIDs, TVs from
Samsung, LG, Sony, Sharp, VIZIO and others among them: sim/edid/.
"""

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from couchmix_system import edid  # noqa: E402
from couchmix_system.display import Display, Mode  # noqa: E402
from test_display import FakeRandr, FakeSettings  # noqa: E402

CMDLINE = "console=tty1 root=PARTUUID=0b1c2d3e-02 rootwait video=HDMI-A-1:1920x1080@60 cgroup_enable=memory"


def detailed(w, h, hz, interlaced=False):
    """An 18-byte detailed timing with some blanking, its clock picked so
    the refresh comes out at hz."""
    ht, vt = w + 370, h + 30
    clock = round(hz * ht * vt / 10_000)
    hb, vb = ht - w, vt - h
    return bytes([clock & 0xFF, clock >> 8, w & 0xFF, hb & 0xFF, (w >> 8) << 4 | hb >> 8, h & 0xFF, vb & 0xFF,
                  (h >> 8) << 4 | vb >> 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x18 | (0x80 if interlaced else 0)])


def descriptor(tag, data=b""):
    return bytes([0, 0, 0, tag, 0]) + data.ljust(13, b"\x0a")


def checksummed(block):
    block[127] = -sum(block[:127]) % 256
    return bytes(block)


def make_edid(dtds=(), std=(), vics=(), established=b"\x00\x00\x00", features=0x0A, ranges=False,
              extension=0x02, revision=3):
    """A base block (EDID 1.3) and, with vics or another extension tag, one
    extension: a CTA-861 one listing vics, or that tag's empty block."""
    base = bytearray(128)
    base[0:8] = edid.HEADER
    base[8:10] = b"\x4c\x2d"
    base[18], base[19], base[20], base[24] = 1, revision, 0x80, features
    base[35:38] = established
    pairs = list(std) + [(1, 1)] * (8 - len(std))
    for i, (a, b) in enumerate(pairs):
        base[38 + 2 * i], base[39 + 2 * i] = a, b
    slots = [detailed(*d) for d in dtds]
    if ranges:
        slots.append(descriptor(0xFD, bytes([24, 75, 26, 81, 23, 0])))
    slots.append(descriptor(0xFC, b"TEST TV"))
    slots += [descriptor(0x10)] * (4 - len(slots))
    for i, s in enumerate(slots[:4]):
        base[54 + 18 * i:72 + 18 * i] = s
    blocks = []
    if vics or extension != 0x02:
        ext = bytearray(128)
        ext[0], ext[1] = extension, 3
        if extension == 0x02:
            data = bytes([0x40 | len(vics), *vics])
            ext[4:4 + len(data)] = data
            ext[2] = 4 + len(data)
        blocks.append(checksummed(ext))
    base[126] = len(blocks)
    return checksummed(base) + b"".join(blocks)


# An old 720p TV: 720p60 first, then 720p50, 1080p24 and 1080i60 by VIC.
TV_720P = make_edid(dtds=[(1280, 720, 60)], vics=[0x84, 19, 32, 5])
# A 1080p TV: 1080p60 by VIC (marked native).
TV_1080P = make_edid(dtds=[(1920, 1080, 60)], vics=[0x90, 31, 4])


class Parsing(unittest.TestCase):
    def test_the_command_line(self):
        self.assertEqual(edid.cmdline_modes(CMDLINE), {"HDMI-A-1": (1920, 1080, 60)})
        self.assertEqual(edid.cmdline_modes("video=HDMI-A-2:1280x720M@50D quiet"), {"HDMI-A-2": (1280, 720, 50)})
        self.assertEqual(edid.cmdline_modes("video=HDMI-A-1:1920x1080-24@60,rotate=180"),
                         {"HDMI-A-1": (1920, 1080, 60)})
        self.assertEqual(edid.cmdline_modes("video=HDMI-A-1:1280x720"), {"HDMI-A-1": (1280, 720, None)})
        self.assertEqual(edid.cmdline_modes("video=HDMI-A-1:1920x1080@60i"), {}, "interlaced: wlroots leaves it out")
        self.assertEqual(edid.cmdline_modes("video=HDMI-A-1:1920x1080@60d"), {}, "the connector turned off")
        self.assertEqual(edid.cmdline_modes("video=efifb:off video=HDMI-A-1:NTSC"), {})
        self.assertEqual(edid.cmdline_modes(""), {})

    def test_a_720p_tv(self):
        self.assertIs(edid.lists(TV_720P, 1920, 1080, 60), False, "1080i60 is interlaced")
        self.assertIs(edid.lists(TV_720P, 1280, 720, 60), True)
        self.assertIs(edid.lists(TV_720P, 1280, 720, 50), True)
        self.assertIs(edid.lists(TV_720P, 1920, 1080, 24), True)
        self.assertIs(edid.lists(TV_720P, 1920, 1080), True, "any rate")

    def test_1080p60_however_its_listed(self):
        self.assertIs(edid.lists(TV_1080P, 1920, 1080, 60), True, "a native VIC 16")
        self.assertIs(edid.lists(make_edid(vics=[76]), 1920, 1080, 60), True, "the 64:27 VIC")
        self.assertIs(edid.lists(make_edid(dtds=[(1920, 1080, 60)]), 1920, 1080, 60), True, "a detailed timing")
        self.assertIs(edid.lists(make_edid(std=[(0xD1, 0xC0)]), 1920, 1080, 60), True, "a standard timing")
        self.assertIs(edid.lists(make_edid(dtds=[(1920, 1080, 59.94)]), 1920, 1080, 60), True, "59.94 rounds to 60")
        self.assertIs(edid.lists(make_edid(dtds=[(1920, 1080, 60, True)]), 1920, 1080, 60), False, "interlaced")

    def test_established_timings(self):
        e = make_edid(established=b"\x20\x00\x00")  # 640x480 at 60
        self.assertIs(edid.lists(e, 640, 480, 60), True)
        self.assertIs(edid.lists(e, 1920, 1080, 60), False)

    def test_what_it_cant_tell(self):
        self.assertIsNone(edid.lists(b"", 1920, 1080, 60), "no EDID")
        self.assertIsNone(edid.lists(TV_720P[:-1] + b"\x00", 1920, 1080, 60), "a bad checksum")
        self.assertIsNone(edid.lists(b"\x01" + TV_720P[1:], 1920, 1080, 60), "not an EDID")
        self.assertIsNone(edid.lists(make_edid(extension=0x70), 1920, 1080, 60), "a DisplayID extension")
        self.assertIsNone(edid.lists(make_edid(features=0x0B, ranges=True), 1920, 1080, 60),
                          "continuous frequency: the kernel infers modes from the range")
        self.assertIs(edid.lists(make_edid(features=0x0A, ranges=True), 1920, 1080, 60), False,
                      "range limits alone add nothing")
        self.assertIsNone(edid.lists(TV_720P, 3840, 2160, 30), "a size this doesn't judge")
        self.assertIsNone(edid.lists(TV_720P, 1366, 768, 60))


class Invented(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="couchmix-edid-test-")

    def tv(self, data, connector="HDMI-A-1"):
        d = os.path.join(self.root, f"card1-{connector}")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "edid"), "wb") as f:
            f.write(data)

    def test_only_a_mode_the_tv_doesnt_list(self):
        self.tv(TV_720P)
        self.assertEqual(edid.invented("HDMI-A-1", CMDLINE, self.root), (1920, 1080, 60))
        self.assertIsNone(edid.invented("HDMI-A-2", CMDLINE, self.root), "not on the command line")
        self.assertIsNone(edid.invented("HDMI-A-1", "quiet", self.root))
        self.tv(TV_1080P)
        self.assertIsNone(edid.invented("HDMI-A-1", CMDLINE, self.root))
        self.tv(b"")
        self.assertIsNone(edid.invented("HDMI-A-1", CMDLINE, self.root), "no EDID: no telling")

    def test_without_a_rate_its_made_up_at_60(self):
        self.tv(make_edid(dtds=[(1280, 720, 60)]))
        self.assertEqual(edid.invented("HDMI-A-1", "video=HDMI-A-1:1920x1080", self.root), (1920, 1080, 60))

    def test_shared_connector_reads_only_the_connected_tvs_edid(self):
        idle = Path(self.root) / "card0-HDMI-A-1"
        idle.mkdir()
        (idle / "edid").write_bytes(b"")
        (idle / "status").write_text("disconnected\n")
        self.tv(TV_720P)
        (Path(self.root) / "card1-HDMI-A-1/status").write_text("connected\n")
        self.assertEqual(edid.read_edid("HDMI-A-1", self.root), TV_720P)
        self.assertEqual(edid.invented("HDMI-A-1", CMDLINE, self.root), (1920, 1080, 60))
        (idle / "status").write_text("connected\n")
        self.assertIsNone(edid.invented("HDMI-A-1", CMDLINE, self.root))


def sharp_with_the_kernels_mode():
    """The Sharp 720p TV as wlr-randr shows it on the Pi: with the kernel's
    GTF 1920x1080@60 (60.001 Hz as wlroots works it out) in its list."""
    randr = FakeRandr("sharp-720p")
    randr.outs[0].modes.insert(1, Mode(1920, 1080, 60001))
    return randr


class TheRules(unittest.TestCase):
    def display(self, randr, invented):
        self.logged = []
        return Display(randr, FakeSettings(), lambda kind, **f: self.logged.append((kind, f)), time.monotonic,
                       invented=invented)

    def test_a_720p_tv_isnt_put_in_the_kernels_1080p60(self):
        randr = sharp_with_the_kernels_mode()
        d = self.display(randr, lambda name: (1920, 1080, 60) if name == "HDMI-A-1" else None)
        d.refresh("start")
        out = d.wire()["outputs"][0]
        self.assertEqual((out["mode"]["id"], out["rule"]), ("1280x720@60000", "largest"))
        self.assertNotIn("1920x1080@60001", [m["id"] for m in out["modes"]], "not offered either")
        self.assertIn("1920x1080@24000", [m["id"] for m in out["modes"]], "the TV's own 1080p modes stay")
        self.assertEqual(randr.sets, [], "720p60 is the mode it's in")
        self.assertEqual([f["modes"] for k, f in self.logged if k == "modes_invented"], [["1920x1080@60001"]])
        d.refresh("poll")
        self.assertEqual(len([k for k, _ in self.logged if k == "modes_invented"]), 1, "logged once")
        self.assertEqual(d.choose(None, "1920x1080@60001"), "This display doesn't offer that mode.")

    def test_without_the_check_it_would_be(self):
        randr = sharp_with_the_kernels_mode()
        d = self.display(randr, None)
        d.refresh("start")
        self.assertEqual(d.wire()["outputs"][0]["mode"]["id"], "1920x1080@60001")


if __name__ == "__main__":
    unittest.main()
