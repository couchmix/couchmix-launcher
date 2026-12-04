#!/usr/bin/env python3
"""Verify an installed CLI and its real browser console in a disposable sim and volume.

Requires Python Playwright and Chromium on the verification host. Set COUCHMIX_DEV_CONTAINER
and COUCHMIX_DEV_VOLUME to unused names and select a free loopback COUCHMIX_DEV_PORT.
An existing SSH local forward can be exercised by passing its loopback --browser-url.
"""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
import zipfile


BROWSER_PROBE = """
window.pad = {index: 0, mapping: "standard", buttons: [], axes: [0,0,0,0]};
window.pads = [window.pad];
Object.defineProperty(navigator, "getGamepads", {value: () => window.pads});
window.audioBlocks = 0;
window.peak = [0, 0];
const start = AudioBufferSourceNode.prototype.start;
AudioBufferSourceNode.prototype.start = function(...args) {
    if (this.buffer?.numberOfChannels === 2) {
        ++window.audioBlocks;
        for (let ch = 0; ch < 2; ++ch) {
            for (const value of this.buffer.getChannelData(ch))
                window.peak[ch] = Math.max(window.peak[ch], Math.abs(value));
        }
    }
    return start.apply(this, args);
};
window.sampleCanvas = () => {
    const source = document.querySelector("#display canvas");
    if (!source || source.width < 100) return null;
    const canvas = document.createElement("canvas");
    canvas.width = 160; canvas.height = 90;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(source, 0, 0, 160, 90);
    return ctx.getImageData(0, 0, 160, 90).data;
};
window.hasColor = rgb => {
    const data = window.sampleCanvas();
    if (!data) return false;
    let matching = 0;
    for (let i = 0; i < data.length; i += 4)
        if (rgb.every((value, channel) => Math.abs(value - data[i + channel]) < 18)) ++matching;
    return matching >= 4;
};
// probe.c draws 4 rows x 14 cells in 320x180 logical space:
// cell (pad, button) sits at (16 + button*20, 20 + pad*30), size 16x20:
// disconnected (30, 30, 40), connected unpressed (60, 60, 80), pressed gold (255, 200, 40).
window.cellColor = (pad, button, rgb, tolerance) => {
    const data = window.sampleCanvas();
    if (!data) return false;
    const x0 = 8 + button * 10, y0 = 10 + pad * 15;
    let matching = 0;
    for (let y = y0 + 1; y < y0 + 9; ++y) {
        for (let x = x0 + 1; x < x0 + 7; ++x) {
            const offset = (y * 160 + x) * 4;
            if (rgb.every((value, channel) => Math.abs(value - data[offset + channel]) < tolerance))
                ++matching;
        }
    }
    return matching >= 4;
};
window.cellLit = (pad, button) => window.cellColor(pad, button, [255, 200, 40], 25);
window.padConnected = pad => window.cellColor(pad, 0, [60, 60, 80], 14);
"""


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kit_source import DEFAULT_REPOSITORY, image_repository, installed_app


def default_cart():
    return Path(__file__).resolve().parents[2] / "console/carts/out/probe.cmx"


def candidate_reference(cli, archive, expected, repository):
    """Verify that the archive and installed kit identify the same multi-arch index."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", expected):
        raise ValueError("invalid expected OCI index digest")
    with zipfile.ZipFile(cli) as kit:
        pin = json.loads(kit.read("kit/dev-console.json"))
    reference = pin["reference"]
    image = image_repository(repository)
    if (pin["digest"] != expected or reference != image + "@" + expected
            or pin["image"] != image + ":" + pin["tag"]):
        raise ValueError("the installed CLI and candidate build pinned different image digests")
    with tarfile.open(archive) as image:
        def metadata(name):
            member = image.getmember(name)
            if not member.isfile() or member.size > 1024 * 1024:
                raise ValueError(f"invalid OCI metadata in {name}")
            with image.extractfile(member) as stream:
                return stream.read()
        descriptor, = json.loads(metadata("index.json"))["manifests"]
        data = metadata("blobs/sha256/" + expected.split(":")[1])
    index_type = "application/vnd.oci.image.index.v1+json"
    if (descriptor["digest"] != expected or descriptor["size"] != len(data)
            or descriptor["mediaType"] != index_type or "sha256:" + hashlib.sha256(data).hexdigest() != expected):
        raise ValueError("candidate archive does not contain the expected OCI index")
    index = json.loads(data)
    if index["mediaType"] != index_type or len(index["manifests"]) != 2:
        raise ValueError("candidate must have an OCI index for both supported guest architectures")
    platforms = {m["platform"]["os"] + "/" + m["platform"]["architecture"]: m["digest"]
                 for m in index["manifests"]}
    if set(platforms) != {"linux/amd64", "linux/arm64"} or platforms != pin["platforms"]:
        raise ValueError("candidate platform digests differ from the installed CLI")
    return reference


def parse_probe_quit(log_text):
    matches = re.findall(r"probe: quit frame=(\d+) count=(\d+), saved", log_text)
    if not matches:
        raise RuntimeError(f"expected probe save confirmation in logs:\n{log_text}")
    frame_str, count_str = matches[-1]
    return int(frame_str), int(count_str)


def verify_save_persistence(check_frame, check_count, down_frame, down_count, recheck_frame, recheck_count):
    if down_count <= check_count or down_count - (down_frame - 1) != check_count:
        raise RuntimeError(
            f"down did not save from the Playwright run "
            f"(check_frame={check_frame}, check_count={check_count}, "
            f"down_frame={down_frame}, down_count={down_count})"
        )
    if recheck_count - (recheck_frame - 1) != down_count:
        raise RuntimeError(
            f"save written during down did not persist across restart "
            f"(down_count={down_count}, recheck_frame={recheck_frame}, recheck_count={recheck_count})"
        )
    return {
        "check_count": check_count,
        "down_frame": down_frame,
        "down_count": down_count,
        "recheck_frame": recheck_frame,
        "recheck_count": recheck_count,
    }


def verify(cli, browser_url, browser_binary, work, cart_path=None):
    from playwright.sync_api import sync_playwright
    address = urllib.parse.urlsplit(browser_url)
    if address.scheme != "http" or address.hostname not in ("127.0.0.1", "localhost", "::1") or address.username:
        raise ValueError("--browser-url must point at the loopback viewer or a local SSH forward")
    source_cart = Path(cart_path).resolve() if cart_path else default_cart()
    source_sidecar = Path(str(source_cart) + ".json")
    if not source_cart.is_file() or not source_sidecar.is_file():
        raise ValueError(f"missing probe cart or sidecar at {source_cart}")

    project = work / ("viewer-" + uuid.uuid4().hex[:12])
    project.mkdir(parents=True)
    shutil.copyfile(source_cart, project / "probe.cmx")
    shutil.copyfile(source_sidecar, project / "probe.cmx.json")

    cli = str(Path(cli).resolve())
    receipt = {"cli_sha256": hashlib.sha256(installed_app(cli).read_bytes()).hexdigest()}

    def run(*args):
        cmd = [cli, *map(str, args)]
        # Project commands receive absolute paths. Start host tools from the
        # install directory so a runtime helper cannot lock the test workspace.
        result = subprocess.run(cmd, cwd=Path(cli).parent, stdout=subprocess.PIPE, timeout=600)
        output = result.stdout.decode("utf-8", errors="replace")
        if result.returncode:
            raise RuntimeError(f"{' '.join(cmd)} exited {result.returncode}: {output}")
        return output

    def cart(*args):
        return run("-C", project, *args, "--target", "sim")

    def read_probe_quit():
        return parse_probe_quit(cart("logs", "--no-follow", "-n", "40"))

    run("-C", project, "init", "--cart", "probe.cmx")

    def visit(browser):
        page = browser.new_page()
        page.add_init_script(BROWSER_PROBE)
        page.goto(browser_url)
        page.locator("summary").click()
        page.wait_for_function("document.querySelector('#pads').textContent === '1 controller'")
        page.wait_for_function("document.querySelector('#status').textContent === ''")
        return page

    try:
        ready = run("up", "--target", "sim", "--no-open")
        if sys.platform == "win32":
            # WHP must expose the installed viewer exclusively on loopback.
            port = address.port or 80
            command = f"(Get-NetTCPConnection -State Listen -LocalPort {port} -ErrorAction Stop).LocalAddress"
            listener = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                               text=True, timeout=30).split()
            if not listener or not all(ipaddress.ip_address(ip).is_loopback for ip in listener):
                raise RuntimeError(f"unexpected Windows viewer listener on port {port}: {listener}")
            receipt["viewer_listeners"] = listener
        key = re.search(r"#access=([0-9a-f]{64})", ready)
        if key:
            browser_url = browser_url.split("#", 1)[0] + key.group(0)
        with urllib.request.urlopen(browser_url, timeout=5) as response:
            if response.status != 200 or b"<html" not in response.read(4096).lower():
                raise RuntimeError("the simulator viewer did not serve its HTML page")
        receipt["check"] = json.loads(cart("check", "--json"))
        if not receipt["check"]["ok"]:
            raise RuntimeError(receipt["check"])
        check_frame, check_count = read_probe_quit()
        cart("run")
        with sync_playwright() as playwright, playwright.chromium.launch(executable_path=browser_binary) as browser:
            page = visit(browser)
            page.wait_for_function("window.hasColor([80,220,120])")
            receipt["video"] = page.locator("#display canvas").evaluate("c => [c.width, c.height]")
            receipt["audio_connections"] = []
            for attempt in range(3):
                before = page.evaluate("() => { window.peak = [0,0]; return audioBlocks; }")
                if attempt:
                    page.locator("#audio").click()
                page.wait_for_function("previous => audioBlocks >= previous + 5 && Math.min(...peak) > .02",
                                       arg=before)
                receipt["audio_connections"].append(page.evaluate(
                    "previous => ({stereo_buffers:audioBlocks - previous, peak})", before))
                page.locator("#audio").click()
                page.wait_for_function("document.querySelector('#audio').getAttribute('aria-pressed') === 'false'")
            page.wait_for_function("window.padConnected(0)")
            page.evaluate("window.pad.buttons = [{pressed:true, value:1}]")
            page.wait_for_function("window.cellLit(0, 0)")
            for slot, index in enumerate((2, 5, 8), start=1):
                page.evaluate(
                    "index => window.pads.push({index, mapping:'standard', buttons:[], axes:[0,0,0,0]})",
                    index,
                )
                page.wait_for_function("slot => window.padConnected(slot)", arg=slot)
            page.wait_for_function("document.querySelector('#pads').textContent === '4 controllers'")
            page.evaluate("""for (let i = 1; i < 4; ++i)
                window.pads[i].buttons[i] = {pressed:true, value:1}""")
            page.wait_for_function("window.cellLit(0,0) && window.cellLit(1,1) && window.cellLit(2,2) && window.cellLit(3,3)")
            page.evaluate("window.pads[2].buttons = []")
            page.wait_for_function("window.cellLit(0,0) && window.cellLit(1,1) && !window.cellLit(2,2) && window.cellLit(3,3)")
            receipt["independent_sdl_gamepads"] = 4
            page.evaluate("for (const pad of window.pads) pad.buttons = []")
            page.locator("#overscan").click()
            if not page.locator("#safe").is_visible():
                raise RuntimeError("overscan did not become visible")
            page.wait_for_function("document.querySelector('#metrics').textContent.includes('FPS')")
            receipt["hud"] = page.locator("#metrics").inner_text()
            page.get_by_role("button", name="Switch to 4K", exact=True).click()
            page.wait_for_function("document.querySelector('#display canvas')?.width === 3840")
            receipt["video_4k"] = page.locator("#display canvas").evaluate("c => [c.width, c.height]")
            page.get_by_role("button", name="Switch to 1080p", exact=True).click()
            page.wait_for_function("document.querySelector('#display canvas')?.width === 1920")
            with page.expect_download() as capture:
                page.locator("#screenshot").click()
            png = Path(capture.value.path()).read_bytes()
            if png[:8] != bytes.fromhex("89504e470d0a1a0a") or struct.unpack_from(">II", png, 16) != (1920, 1080):
                raise RuntimeError("invalid 1080p compositor capture")
            receipt["screenshot_sha256"] = hashlib.sha256(png).hexdigest()
            page.locator("#home").click()
            page.wait_for_function("document.querySelector('#metrics').textContent.includes('paused')")
            start = time.monotonic()
            run("down", "--target", "sim")
            receipt["stop_s"] = round(time.monotonic() - start, 3)
            page.close()
            start = time.monotonic()
            run("up", "--target", "sim", "--no-open")
            receipt["restart_s"] = round(time.monotonic() - start, 3)
            # Verify `down` saved a higher frame count from the Playwright run before shutdown,
            # then launch and cleanly stop again to confirm that exact save survived the VM restart.
            down_frame, down_count = read_probe_quit()
            recheck = json.loads(cart("check", "--json"))
            if not recheck["ok"]:
                raise RuntimeError(recheck)
            recheck_frame, recheck_count = read_probe_quit()
            receipt["recovered_save"] = verify_save_persistence(
                check_frame, check_count, down_frame, down_count, recheck_frame, recheck_count
            )
    except BaseException:
        try:
            # The probe's slot and edge lines show which pad or press the game missed.
            print(cart("logs", "--no-follow", "-n", "80"), file=sys.stderr)
        except Exception as error:
            print(f"Could not read the game's log: {error}", file=sys.stderr)
        try:
            run("down", "--target", "sim")
        except Exception as cleanup:
            print(f"Simulator cleanup also failed: {cleanup}", file=sys.stderr)
        raise
    else:
        run("down", "--target", "sim")
        return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default=shutil.which("couchmix"))
    parser.add_argument("--browser-url", default="http://127.0.0.1:" + os.environ.get("COUCHMIX_DEV_PORT", "5901"))
    parser.add_argument("--chromium", default=os.environ.get("COUCHMIX_TEST_CHROMIUM"))
    parser.add_argument("--cart", type=Path, help="prebuilt probe .cmx archive (with .cmx.json sidecar)")
    parser.add_argument("--image-archive", type=Path, help="load an unpublished release OCI layout archive")
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY, help="GitHub OWNER/REPO selected for release")
    parser.add_argument("--expected-index", help="verified index digest from the console image build")
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    if not args.cli or not all(os.environ.get(name) for name in ("COUCHMIX_DEV_CONTAINER", "COUCHMIX_DEV_VOLUME")):
        parser.error("select the installed CLI and set a disposable COUCHMIX_DEV_CONTAINER and COUCHMIX_DEV_VOLUME")
    if bool(args.image_archive) != bool(args.expected_index):
        parser.error("--image-archive and --expected-index must be supplied together")
    if args.image_archive:
        ref = candidate_reference(installed_app(args.cli), args.image_archive, args.expected_index, args.repository)
        # The rendered installer has verified the CLI. Use that exact release's
        # runtime installer and checksum, including when the host starts clean.
        sys.path.insert(0, str(installed_app(args.cli)))
        from msb_host import ensure_msb
        subprocess.run([ensure_msb(), "image", "load", "-i", args.image_archive, "--tag", ref], check=True)
    with tempfile.TemporaryDirectory() as temporary:
        result = verify(args.cli, args.browser_url, args.chromium, Path(temporary), args.cart)
    args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
