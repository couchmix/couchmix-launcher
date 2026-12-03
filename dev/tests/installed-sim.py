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


# The generated starter handles Home, save-on-SIGTERM and the virtual pad. Add a
# real stereo source inside the jailed SDL game, so silent PCM cannot pass.
PROBE_SOURCE = r"""
#include <SDL3/SDL.h>
static void fill(void *userdata, SDL_AudioStream *stream, int additional, int total) {
    static unsigned frame;
    Sint16 out[480 * 2];
    while (additional > 0) {
        for (unsigned i = 0; i < 480; ++i, ++frame) {
            out[i * 2] = (frame * 440u % 48000u < 24000u) ? 11500 : -11500;
            out[i * 2 + 1] = (frame * 660u % 48000u < 24000u) ? 11500 : -11500;
        }
        if (!SDL_PutAudioStreamData(stream, out, sizeof(out))) break;
        additional -= sizeof(out);
    }
}
void start_tone(void) {
    SDL_AudioSpec spec = {.format = SDL_AUDIO_S16, .channels = 2, .freq = 48000};
    SDL_SetHint(SDL_HINT_AUDIO_DRIVER, "pulseaudio");
    if (!SDL_InitSubSystem(SDL_INIT_AUDIO)) return;
    SDL_AudioStream *stream = SDL_OpenAudioDeviceStream(SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK, &spec, fill, NULL);
    if (stream) SDL_ResumeAudioStreamDevice(stream);
}

/* Only retained by this test cart. SDL_Quit releases open devices on exit. */
static SDL_Gamepad *test_pads[4];
void observe_pad_event(const SDL_Event *event) {
    for (int i = 0; i < 4; ++i) {
        if (event->type == SDL_EVENT_GAMEPAD_ADDED && !test_pads[i]) {
            test_pads[i] = SDL_OpenGamepad(event->gdevice.which);
            return;
        }
        if (event->type == SDL_EVENT_GAMEPAD_REMOVED && test_pads[i] &&
            SDL_GetGamepadID(test_pads[i]) == event->gdevice.which) {
            SDL_CloseGamepad(test_pads[i]);
            test_pads[i] = NULL;
            return;
        }
    }
}
void draw_pad_marker(SDL_Renderer *renderer) {
    unsigned faces = 0;
    for (int i = 0; i < 4; ++i) {
        if (!test_pads[i]) return;
        unsigned held = 0;
        for (int b = 0; b < 4; ++b)
            if (SDL_GetGamepadButton(test_pads[i], (SDL_GamepadButton)(SDL_GAMEPAD_BUTTON_SOUTH + b)))
                held |= 1u << b;
        if (held && !(held & (held - 1))) faces |= held;
    }
    SDL_FRect marker = {10, 10, 20, 20};
    SDL_SetRenderDrawColor(renderer, 240, faces == 15 ? 24 : 240, faces == 15 ? 240 : 24, 255);
    SDL_RenderFillRect(renderer, &marker);
}
"""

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
window.hasColor = rgb => {
    const source = document.querySelector("#display canvas");
    if (!source || source.width < 100) return false;
    const canvas = document.createElement("canvas");
    canvas.width = 160; canvas.height = 90;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(source, 0, 0, 160, 90);
    const data = ctx.getImageData(0, 0, 160, 90).data;
    let matching = 0;
    for (let i = 0; i < data.length; i += 4)
        if (rgb.every((value, channel) => Math.abs(value - data[i + channel]) < 18)) ++matching;
    return matching >= 4;
};
"""


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kit_source import DEFAULT_REPOSITORY, image_repository, installed_app


def candidate_reference(cli, archive, expected, repository):
    """Verify that the archive and installed kit identify the same multi-arch index."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", expected):
        raise ValueError("invalid expected OCI index digest")
    with zipfile.ZipFile(cli) as kit:
        pin = json.loads(kit.read("sdk/dev-console.json"))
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


def verify(cli, browser_url, browser_binary, work):
    from playwright.sync_api import sync_playwright
    address = urllib.parse.urlsplit(browser_url)
    if address.scheme != "http" or address.hostname not in ("127.0.0.1", "localhost", "::1") or address.username:
        raise ValueError("--browser-url must point at the loopback viewer or a local SSH forward")
    project = work / ("viewer-" + uuid.uuid4().hex[:12])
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

    run("new", project)
    main = project / "src/main.c"
    text = main.read_text(encoding="utf-8")
    hook = "    signal(SIGTERM, on_term);"
    poll = "while (SDL_PollEvent(&event)) {"
    present = "SDL_RenderPresent(renderer);"
    if any(text.count(anchor) != 1 for anchor in (hook, poll, present)):
        raise ValueError("could not locate the starter's SIGTERM, event and frame hooks")
    text = text.replace(hook, "    start_tone();\n" + hook)
    text = text.replace(poll, poll + "\n            observe_pad_event(&event);")
    text = text.replace(present, "draw_pad_marker(renderer);\n        " + present)
    declarations = ("#include <SDL3/SDL.h>\nvoid start_tone(void);\n"
                    "void observe_pad_event(const SDL_Event *);\nvoid draw_pad_marker(SDL_Renderer *);\n")
    main.write_text(declarations + text, encoding="utf-8")
    (project / "src/viewer_probe.c").write_text(PROBE_SOURCE, encoding="utf-8")
    run("-C", project, "build")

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
        cart("run")
        with sync_playwright() as playwright, playwright.chromium.launch(executable_path=browser_binary) as browser:
            page = visit(browser)
            page.wait_for_function("window.hasColor([79,227,207])")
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
            page.evaluate("window.pad.buttons = [{pressed:true, value:1}]")
            page.wait_for_function("window.hasColor([245,148,65])")
            page.evaluate("""for (const index of [2,5,8])
                window.pads.push({index, mapping:"standard", buttons:[], axes:[0,0,0,0]})""")
            page.wait_for_function("window.hasColor([240,240,24])")
            page.evaluate("""for (let i = 1; i < 4; ++i)
                window.pads[i].buttons[i] = {pressed:true, value:1}""")
            page.wait_for_function("window.hasColor([240,24,240])")
            page.evaluate("window.pads[2].buttons = []")
            page.wait_for_function("window.hasColor([240,240,24])")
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
            cart("run")
            page = visit(browser)
            page.wait_for_function("window.hasColor([245,148,65])")
            receipt["recovered_saved_color"] = [245, 148, 65]
    except BaseException:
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
        result = verify(args.cli, args.browser_url, args.chromium, Path(temporary))
    args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
