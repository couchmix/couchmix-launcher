"""Open the launcher menus with the simulator's design library.

Run with the launcher's Python environment on a desktop. Arrow keys move,
Enter selects, Escape goes back, and F1 returns Home.
"""
import os
import sys
from pathlib import Path

from PySide6.QtGui import QGuiApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "launcher" / "tests"))


def main():
    # Create the visible native window's platform integration before importing
    # the test driver, whose own headless sessions select the offscreen plugin.
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    app = QGuiApplication(sys.argv)
    from test_system_ui import Screens
    preview = Screens()
    preview.setUp()
    try:
        preview.ready()
        preview.look("light")
        preview.view.resize(1280, 720)
        preview.view.setTitle("Couchmix")
        return app.exec()
    finally:
        preview.doCleanups()


if __name__ == "__main__":
    sys.exit(main())
