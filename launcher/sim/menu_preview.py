"""Open the native menu prototype with the simulator's design library.

Run with the launcher's Python environment on a desktop. Arrow keys move,
Enter selects, Escape goes back, and F1 returns Home.
"""
import os
import sys
from pathlib import Path
from unittest.mock import patch

from PySide6.QtGui import QGuiApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "launcher" / "tests"))


def main():
    # Create the visible native window's platform integration before importing
    # the test driver, whose own headless sessions select the offscreen plugin.
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    app = QGuiApplication(sys.argv)
    from test_system_ui import Screens
    from fake_library_supervisor import Fake

    class PreviewLibrary(Fake):
        def summary(self, game):
            row = super().summary(game)
            row["players"] = 2 if game["id"] in ("columns", "unit-4", "blocks4") else 1
            return row

        def handle(self, msg):
            cmd = msg["cmd"]
            if cmd == "catalog_list":
                titles = ("Lantern Keep", "Starfield Racer") if msg["catalog"] == "portmaster" else ()
                games = []
                for title in titles:
                    gid = title.lower().replace(" ", "-")
                    games.append(dict(id=gid, item_id=gid, title=title, catalog=msg["catalog"],
                                      cover_path=str(ROOT / "launcher/assets/covers" / (gid + ".jpg"))))
                return dict(ok=True, catalog=msg["catalog"], games=games)
            if cmd == "streaming_status":
                return dict(ok=True, consoles=[], cloud_accounts={})
            if cmd in ("gog_library", "cloud_catalog"):
                return dict(ok=True, provider=msg.get("provider"), linked=False, games=[])
            if cmd in ("moonlight_discover", "chiaki_discover"):
                return dict(ok=True, hosts=[], discovered=[])
            return super().handle(msg)

    preview = Screens()
    preview.menu_prototype = True
    preview.setUp()
    try:
        with patch("fake_library_supervisor.Fake", PreviewLibrary):
            preview.ready()
        preview.look("light")
        preview.view.resize(1280, 720)
        preview.view.setTitle("Couchmix · Menu prototype")
        return app.exec()
    finally:
        preview.doCleanups()


if __name__ == "__main__":
    sys.exit(main())
