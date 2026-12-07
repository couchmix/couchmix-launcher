"""Exercise Steam's pre-consent boundary on a freshly booted test image."""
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
