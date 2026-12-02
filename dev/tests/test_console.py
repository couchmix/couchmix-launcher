"""Opt-in production guest checks. Set COUCHMIX_TEST_SIM_IMAGE to its digest reference.

Uses msb on PATH. Install Playwright and Chromium for the separate browser
check. COUCHMIX_DEV_SHOTS saves the compositor and browser captures.
"""
import importlib.util
import os
from pathlib import Path
import time
import unittest

from devconsole import Console, Frame

IMAGE = os.environ.get("COUCHMIX_TEST_SIM_IMAGE")
SHOTS = os.environ.get("COUCHMIX_DEV_SHOTS")
# Both the compositor and the browser should show the library heading.
TEXT = ((25, 25, 21), (245, 245, 244))


def is_text(pixel):
    return any(all(abs(a - b) <= 8 for a, b in zip(pixel, ink)) for ink in TEXT)


class FrameTests(unittest.TestCase):
    def test_capture_crop_and_png(self):
        red, blue = (255, 0, 0), (0, 0, 255)
        frame = Frame(2, 2, bytes(red + blue + blue + red))
        self.assertEqual(frame.share(lambda pixel: pixel == red, 1), .5)
        self.assertEqual(frame.crop(1, 1, 1, 1).rgb, bytes(red))
        self.assertTrue(frame.png().startswith(b"\x89PNG\r\n\x1a\n"))


@unittest.skipUnless(IMAGE, "set COUCHMIX_TEST_SIM_IMAGE to a pinned development console")
class Keyboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.console = Console(IMAGE)
        cls.addClassCleanup(cls.console.close)
        cls.console.cli("up", "--no-open")
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)

    def test_the_library_is_on_screen(self):
        deadline = time.monotonic() + 30
        while True:
            frame = self.console.screen()
            self.assertEqual((frame.width, frame.height), (1920, 1080))
            if frame.crop(120, 45, 115, 42).share(is_text, 1) > .05:
                break
            if time.monotonic() >= deadline:
                self.fail("the compositor never showed the library heading")
            time.sleep(.25)
        if SHOTS:
            frame.save(Path(SHOTS) / "library.png")

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "requires Playwright and Chromium")
    def test_browser_receives_the_library_frame(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as browser_tools:
            browser = browser_tools.chromium.launch(executable_path=os.getenv("COUCHMIX_TEST_CHROMIUM"))
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{self.console.port}")
                page.wait_for_function("""() => {
                    const canvas = document.querySelector('#display canvas');
                    if (canvas?.width !== 1920 || canvas.height !== 1080) return false;
                    const rgba = canvas.getContext('2d').getImageData(120,45,115,42).data;
                    let matches = 0;
                    for (let i=0; i<rgba.length; i+=4) {
                        if ([[25,25,21],[245,245,244]].some(ink =>
                            ink.every((c,j) => Math.abs(rgba[i+j]-c)<=8))) matches++;
                    }
                    return matches/(115*42)>.05;
                }""", timeout=30000)
                if SHOTS:
                    page.screenshot(path=str(Path(SHOTS) / "browser-library.png"))
            finally:
                browser.close()
