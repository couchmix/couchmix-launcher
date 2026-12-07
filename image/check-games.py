#!/usr/bin/env python3
"""Exercise the packaged CLI and installed runtimes on an idle test console over SSH."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def wait_until(check, message, timeout=45):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(.25)
    raise RuntimeError(message)


def smoke(host):
    with tempfile.TemporaryDirectory(prefix="h7-game-test-") as temp:
        work = Path(temp)
        kit = work / "couchmix.pyz"
        subprocess.run([sys.executable, ROOT / "dev/build-zipapp.py", "-o", kit], check=True)
        cli = runpy.run_path(str(kit))
        target = cli["Console"](host)
        command = [sys.executable, str(kit), "--console", host]
        project = work / work.name
        subprocess.run([*command, "new", str(project)], check=True)

        def run(*args, directory=project):
            result = subprocess.run([*command, "-C", str(directory), *args], capture_output=True,
                                    text=True, timeout=90)
            if result.returncode:
                raise RuntimeError(f"{args[0]} failed: {result.stderr}")
            return result.stdout

        checked = json.loads(run("check", "--json"))
        gid = checked["game"]
        test_games = [gid]
        if checked.get("runtime") != "love":
            raise RuntimeError(f"Unexpected starter target: {checked}")
        with closing(cli["Agent"](target)) as agent:
            def rpc(cmd, **params):
                return cli["checked"](agent, cmd, **params)

            def running(game):
                status = rpc("status")
                return status if status.get("game") == game and status["state"] == "running" else None

            if rpc("status")["state"] != "idle":
                raise RuntimeError("Use an idle test console so its current game can keep running.")
            dev = None
            pad_used = False
            try:
                had_save = rpc("game", id="builtin:star-haul")["game"]["has_save"]
                rpc("launch", game="builtin:star-haul")
                wait_until(lambda: running("builtin:star-haul"), "Built-in game did not reach its window.")
                rpc("quit")
                wait_until(lambda: rpc("status")["state"] == "idle", "Built-in game did not stop.")
                if not had_save and rpc("game", id="builtin:star-haul")["game"]["has_save"]:
                    raise RuntimeError("Starting Star Haul created save data.")
                with (work / "dev.log").open("w+") as output:
                    dev = subprocess.Popen([*command, "-C", str(project), "dev", "-v"],
                                           stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
                    try:
                        status = wait_until(lambda: running(gid), "Live development did not launch the game.")
                        if rpc("game", id=gid)["game"]["pinned"]:
                            raise RuntimeError("Live development pinned the game.")
                        source = project / "main.lua"
                        source.write_text('io.stdout:setvbuf("no")\n'
                                          'assert(os.getenv("SDL_GAMECONTROLLER_USE_BUTTON_LABELS") == "0")\n'
                                          'assert(os.getenv("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS") == "1")\n'
                                          'local net = assert(io.open("/proc/net/dev"))\n'
                                          'local online = net:read("*a"):find("cmx0:", 1, true)\n'
                                          'print("Public game link " .. (online and "up" or "off"))\n'
                                          'net:close()\n'
                                          'local pack = assert(io.open(assert(os.getenv("COUCHMIX_DATA_DIR")) .. "/test-pack", "wb"))\n'
                                          'assert(pack:write("test content"))\n'
                                          'assert(pack:close())\n'
                                          'print("Couchmix edit is live")\n'
                                          + source.read_text(encoding="utf-8"), encoding="utf-8")

                        def reloaded():
                            current = running(gid)
                            return current and current["log_path"] != status["log_path"]

                        wait_until(reloaded, "Saving an edit did not restart the game.")
                    except Exception:
                        output.flush()
                        print((work / "dev.log").read_text(errors="replace"), file=sys.stderr)
                        raise
                    finally:
                        dev.terminate()
                        dev.wait(timeout=15)
                log = run("logs", "--no-follow")
                if "Couchmix edit is live" not in log or "Public game link up" not in log:
                    raise RuntimeError(f"Edited game or public network did not come up: {log}")
                stats = json.loads(run("stats", "--once", "--json"))
                if stats["game"] != gid or not stats["memory_bytes"] or not stats["pids"]:
                    raise RuntimeError(f"Missing scope stats: {stats}")
                pad_used = True
                run("input", "--pad", "1", "a", "right:300ms")
                capture = json.loads(run("screenshot", "--json", "-o", str(work / "game.png")))
                if not capture.get("ok") or not (capture["width"] and capture["height"]):
                    raise RuntimeError(f"Missing graphics: {capture}")
                run("input", "--pad", "1", "home")
                wait_until(lambda: rpc("status")["state"] == "paused", "Home did not suspend the game.")
                run("input", "--pad", "1", "home")
                wait_until(lambda: running(gid), "Home did not resume the game.")
                print(run("push").strip())
                if not rpc("game", id=gid)["game"]["pinned"]:
                    raise RuntimeError("Pushed game was not pinned.")
                if rpc("status").get("game") == gid:
                    rpc("quit")
                    wait_until(lambda: rpc("status")["state"] == "idle", "Game did not stop.")
                wait_until(lambda: rpc("game", id=gid)["game"].get("data_bytes") == len(b"test content"),
                           "Shared downloads did not survive the push.")
                rpc("set_internet", id=gid, enabled=False)
                rpc("launch", game=gid)
                wait_until(lambda: running(gid), "Game did not launch with internet blocked.")
                if "Public game link off" not in run("logs", "--no-follow"):
                    raise RuntimeError("The game still had public networking after blocking internet.")
                rpc("quit")
                wait_until(lambda: rpc("status")["state"] == "idle", "Offline game did not stop.")
                rpc("clear_data", id=gid)
                wait_until(lambda: rpc("game", id=gid)["game"].get("data_bytes") == 0, "Shared downloads did not clear.")
                godot = work / (work.name + "-godot")
                run("new", str(godot), "--template", "godot")
                test_games.append(json.loads(run("check", "--json", directory=godot))["game"])
                (godot / "pilot.gd").write_text(
                    'extends Node2D\nfunc _ready():\n'
                    '    var texture = load("res://cover.png")\n'
                    '    print("Imported cover width: ", texture.get_width())\n', encoding="utf-8")
                run("run", directory=godot)
                wait_until(lambda: "Imported cover width: 960" in run("logs", "--no-follow", directory=godot),
                           "Godot could not import and load the PNG from a fresh source project.")
                if rpc("game", id=test_games[-1])["game"]["has_save"]:
                    raise RuntimeError("A fresh Godot project reported save data before writing a save.")
                print(f"Passed built-in launch, edit and restart, Godot PNG import, logs, push, Home/Resume, "
                      f"per-game internet and shared downloads, "
                      f"{capture['width']}×{capture['height']} capture, and scope stats {stats['memory_bytes']} bytes.")
            finally:
                if dev and dev.poll() is None:
                    dev.kill()
                    dev.wait()
                if rpc("status").get("game") in ["builtin:star-haul", *test_games]:
                    rpc("quit")
                    wait_until(lambda: rpc("status")["state"] == "idle", "Test game did not stop.")
                for game in test_games:
                    if agent.sup("game", id=game).get("ok"):
                        rpc("remove", id=game)
                if pad_used:
                    run("input", "--pad", "1", "disconnect")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("console", help="SSH host or user@host. Set COUCHMIX_DEV_SSH for a VM port and identity.")
    smoke(parser.parse_args().console)
