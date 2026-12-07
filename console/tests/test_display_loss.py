import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from supervisor.couchmix_supervisor import connected_display


class DisplayLoss(unittest.TestCase):
    def test_real_connectors_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            drm = Path(tmp)
            self.assertTrue(connected_display(drm))
            for name in ("card1-HDMI-A-1", "card1-Writeback-1"):
                folder = drm / name
                folder.mkdir()
                (folder / "status").write_text("connected" if "Writeback" in name else "disconnected")
            self.assertFalse(connected_display(drm))
            (drm / "card1-HDMI-A-1/status").write_text("connected")
            self.assertTrue(connected_display(drm))
