#!/usr/bin/python3
"""Exercise physical, local-only and Steam Input controller paths in QEMU."""
from pathlib import Path
import subprocess
import tempfile
import time
from evdev import AbsInfo, UInput, ecodes as e

stick = AbsInfo(0, -32768, 32767, 0, 0, 0)
caps = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST, e.BTN_NORTH, e.BTN_WEST, e.BTN_MODE],
        e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick)]}
with UInput(caps, name="Couchmix QA controller", phys="qa/usb0") as physical, \
     UInput(caps, name="Couchmix QA clone", phys="couchmix/pad9") as clone, \
     UInput(caps, name="Couchmix QA local clone", phys="couchmix/local/pad8") as local:
    subprocess.run(["udevadm", "settle"], check=True)
    real = Path(physical.device.path)
    event = Path(clone.device.path)
    by_slot = Path("/dev/couchmix-pads/event9")
    by_kernel = by_slot.parent / "by-kernel" / event.name
    for _ in range(30):
        if by_kernel.exists():
            break
        time.sleep(0.1)
    props = subprocess.check_output(["udevadm", "info", "-q", "property", str(real)], text=True)
    assert "ID_INPUT_JOYSTICK=1" in props, props
    access = [
        ("couchmix", real, False), ("couchmix-input", real, True),
        ("couchmix", event, True), ("couchmix", by_slot, True), ("couchmix", by_kernel, True),
        ("couchmix", Path(local.device.path), False), ("couchmix", by_slot.parent / "event8", True),
        ("couchmix", Path("/dev/uinput"), True),
    ]
    for node, session_access in ((real, False), (Path(local.device.path), False), (event, True)):
        joysticks = list((Path("/sys/class/input") / node.name / "device").glob("js*"))
        assert joysticks, node
        for js in joysticks:
            access.extend([("couchmix", real.parent / js.name, session_access),
                           ("couchmix-input", real.parent / js.name, True)])
    # The QEMU USB keyboard also exercises the raw-HID path used by Steam Input.
    hidraw = list(Path("/dev").glob("hidraw*"))
    assert hidraw, "No physical USB HID device in the guest"
    for path in hidraw:
        access.extend([("couchmix", path, False), ("couchmix-input", path, True)])
    for user, path, expected in access:
        ok = subprocess.run(["runuser", "-u", user, "--", "test", "-r", path]).returncode == 0
        assert ok == expected, (user, path, ok, path.stat(), subprocess.check_output(["id", user], text=True),
                                subprocess.check_output(["udevadm", "info", "-q", "property", path], text=True))
    assert by_slot.stat().st_rdev == by_kernel.stat().st_rdev == event.stat().st_rdev
    # Run the remapper with the real session's credentials. Its input is a
    # Couchmix clone; the game opens its Valve virtual output via /dev/input.
    remapper = """
import subprocess, sys
from contextlib import closing
from pathlib import Path
from evdev import AbsInfo, InputDevice, UInput, ecodes as e
caps = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST], e.EV_ABS: [(e.ABS_X, AbsInfo(0, -1, 1, 0, 0, 0)),
                                                         (e.ABS_Y, AbsInfo(0, -1, 1, 0, 0, 0))]}
with closing(InputDevice(sys.argv[1])) as source, UInput(caps, name="Microsoft X-Box 360 pad 0",
        vendor=0x28de, product=0x11ff, phys="") as output:
    subprocess.run(["udevadm", "settle"], check=True)
    node = output.device.path
    props = subprocess.check_output(["udevadm", "info", "-q", "property", node], text=True)
    assert "COUCHMIX_STEAM_VIRTUAL=1" in props, props
    assert not (Path("/dev/couchmix-pads/by-kernel") / Path(node).name).exists()
    print("ready", flush=True)
    for event in source.read_loop():
        if event.type == e.EV_KEY and event.code == e.BTN_EAST:
            output.write(e.EV_KEY, e.BTN_SOUTH, event.value)
            output.syn()
            if event.value == 0:
                break
    sys.stdin.readline()  # keep the output device attached until the game exits
"""
    player = ["runuser", "-u", "couchmix", "--", "timeout", "15"]
    with tempfile.TemporaryDirectory() as folder, subprocess.Popen(
            [*player, "python3", "-c", remapper, str(event)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True) as remap:
        assert remap.stdout.readline().strip() == "ready"
        game_dir = Path(folder)
        game_dir.chmod(0o755)
        (game_dir / "conf.lua").write_text(
            "function love.conf(t) t.window=false; t.modules.graphics=false; t.modules.audio=false end")
        (game_dir / "main.lua").write_text("""
local pad, signals, released = nil, {}, nil
function love.load()
    io.stdout:setvbuf("no")
    for _, j in ipairs(love.joystick.getJoysticks()) do
        local vendor, product = j:getDeviceInfo()
        if vendor == 0x28de and product == 0x11ff then pad = j end
    end
    assert(pad, "SDL did not enumerate the remapped pad")
    print("ready")
end
function love.joystickpressed(j, b)
    if j == pad then table.insert(signals, "press" .. b) end
end
function love.joystickreleased(j, b)
    if j == pad then table.insert(signals, "release" .. b); released = love.timer.getTime() end
end
function love.update()
    if released and love.timer.getTime() - released > 0.1 then
        local result = table.concat(signals, ",")
        print(result)
        love.event.quit(result == "press1,release1" and 0 or 1)
    end
end
""")
        # Steam enables this SDL hint for the games that consume its virtual output.
        with subprocess.Popen([*player, "env", "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD=1",
                               "SDL_VIDEODRIVER=dummy", "SDL_JOYSTICK_HIDAPI=0",
                               "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1", "love", folder],
                              stdout=subprocess.PIPE, text=True) as game:
            started = game.stdout.readline().strip()
            assert started == "ready", (started, game.stdout.read())
            for value in (1, 0):
                clone.write(e.EV_KEY, e.BTN_EAST, value)
                clone.syn()
                time.sleep(.05)
            result = game.communicate(timeout=10)[0].strip()
            assert game.returncode == 0 and result == "press1,release1", result
        remap.stdin.close()
        assert remap.wait(timeout=20) == 0
print("Physical inputs stayed private. A LÖVE game received one remapped press and release through SDL.")
