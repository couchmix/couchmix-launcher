"""Check Steam on a fresh console or inspect an opted-in running client."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from unittest.mock import Mock

sys.path.insert(0, str(Path.home() / "couchmix-launcher"))
from couchmix_launcher.navigation import LauncherMenus


def request(command, **fields):
    with socket.socket(socket.AF_UNIX) as peer:
        peer.settimeout(5)
        peer.connect(str(Path(os.environ["XDG_RUNTIME_DIR"]) / "couchmix.sock"))
        peer.sendall((json.dumps({"cmd": command, **fields}) + "\n").encode())
        with peer.makefile("r") as stream:
            for line in stream:
                reply = json.loads(line)
                if reply.get("reply_to") == command:
                    return reply
    raise RuntimeError(f"Supervisor disconnected during {command}")


def check_fresh():
    library = request("library")
    assert library["ok"] and library["steam_consent"] is False
    menus = LauncherMenus(sup=Mock(), inp=Mock(), bt=Mock(), log=Mock(), timer=Mock())
    menus.on_sup(library)
    collections = dict(menus.collections())
    assert any(key == ("game", "builtin:star-haul") for key, _ in collections["Library"])
    free = collections["Free on Steam"]
    assert free and all(record["state"] == "store" for _, record in free)
    for shelf in collections.values():
        for key, record in shelf:
            if key[0] == "game":
                assert record and (not key[1].startswith("steam:") or key[1][6:].isdecimal()), key

    for command in ("steam_link", "steam_bootstrap", "steam_sign_out"):
        reply = request(command)
        assert not reply["ok"] and reply["reason"] in ("steam_consent_required", "steam_auth_required"), reply
    status = request("status")
    assert status["steam_session"] is False and status["steam_handoff"] is None
    assert not (Path.home() / ".steam").exists()
    assert not (Path.home() / ".local/share/Steam").exists()
    assert subprocess.run(["systemctl", "--user", "--quiet", "is-active", "couchmix-steam.scope"]).returncode != 0
    print("Fresh console shows game tiles and store discovery. Steam stayed stopped before consent.")


def proton_launch(pid):
    """Valve invokes its installed Proton script with a launch verb and the Windows target."""
    try:
        with Path(f"/proc/{pid}/cmdline").open("rb") as stream:
            args = stream.read(128 << 10).split(b"\0")
    except OSError:
        return False
    return any(path.endswith(b"/proton") and b"/steamapps/common/Proton" in path and
               verb in (b"run", b"waitforexitandrun") for path, verb in zip(args, args[1:]))


def check_live():
    status = request("status")
    if not status.get("steam_consent") or not (status.get("steam_account") or {}).get("signed_in"):
        raise SystemExit("Link Steam on this test console before running the live check.")
    gid = status.get("game") or ""
    if status.get("state") != "running" or not gid.startswith("steam:") or not gid[6:].isdecimal():
        raise SystemExit("Launch a Windows-only Steam game using the client's default compatibility settings.")

    sys.path.insert(0, str(Path.home() / "couchmix-console"))
    from library import steam, steam_binary

    root = steam.install_root()
    config = steam.vdf(root / "config/config.vdf", strict=True)
    client_settings = config.get("installconfigstore", {}).get("software", {}).get("valve", {}).get("steam", {})
    app_override = client_settings.get("compattoolmapping", {}).get(gid[6:], {})
    if app_override.get("name"):
        raise SystemExit("This title has an explicit compatibility tool configured. Use one with default settings.")
    inputs = steam.scan_inputs(root)
    rows = {int(r["id"][6:]): r for r in request("library")["games"] if r.get("source") == "steam"}
    observed_controller = observed_deck = windows_game = False
    ratings = {1: "unsupported", 2: "playable", 3: "verified"}
    for path, _, _ in inputs:
        if not path.name.startswith("appinfo"):
            continue
        for appid, common in steam_binary.apps(path, rows):
            if not isinstance(common, dict) or str(common.get("type", "")).lower() != "game":
                continue
            row = rows[appid]
            support = common.get("controller_support")
            if support in ("full", "partial"):
                assert row["controller_support"] == support, "Controller support differs from the client's appinfo"
                observed_controller = True
            deck = common.get("steam_deck_compatibility")
            rating = ratings.get(steam.number(deck.get("category"))) if isinstance(deck, dict) else None
            if rating:
                assert row["deck_rating"] == rating, "Deck rating differs from the client's appinfo"
                observed_deck = True
            if appid == int(gid[6:]):
                systems = {s.strip().lower() for s in str(common.get("oslist", "")).split(",")}
                windows_game = systems == {"windows"}
    if not observed_controller or not observed_deck:
        raise SystemExit("The library needs a title with controller support and a rated Steam Deck title for this check.")
    print("Controller support and Steam Deck ratings match the live client's appinfo.")
    if not windows_game or not any(proton_launch(pid) for pid in steam.game_processes(gid[6:])):
        raise SystemExit("Could not confirm Valve's Proton running the Windows-only game on screen.")
    print("The Windows-only game on screen is running under Valve's Proton.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="inspect a linked account during a Windows game")
    if parser.parse_args().live:
        check_live()
    else:
        check_fresh()
