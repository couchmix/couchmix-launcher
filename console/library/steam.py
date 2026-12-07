"""Discovery from Steam's local KeyValues files and bounded, optional cover downloads."""
import os
from pathlib import Path
import re
import tempfile
import urllib.error
import urllib.request

from .registry import Record

TOKEN = re.compile(r'\s+|//[^\n]*|"(?:\\.|[^"\\])*"|[{}]|[^\s{}"]+')
APPID = re.compile(r"[1-9][0-9]{0,9}")
TOOLS = {"228980", "250820", "1070560", "1391110", "1628350"}


def vdf(path):
    try:
        if path.stat().st_size > 8 << 20:
            return {}
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        it = iter(token.group() for token in TOKEN.finditer(text)
                  if not token.group().isspace() and not token.group().startswith("//"))

        def string(value):
            if value in ('{', '}'):
                raise ValueError
            if value.startswith('"'):
                return re.sub(r'\\(["\\])', r'\1', value[1:-1])
            return value

        def group(depth):
            if depth > 64:
                raise ValueError
            out = {}
            for key in it:
                if key == "}":
                    if not depth:
                        raise ValueError
                    return out
                value = next(it)
                out[string(key).lower()] = group(depth + 1) if value == "{" else string(value)
            if depth:
                raise ValueError
            return out
        return group(0)
    except (OSError, ValueError, StopIteration):
        return {}


def install_root(home=None):
    home = Path.home() if home is None else Path(home)
    # Debian follows these control symlinks, then uses debian-installation
    # for a fresh install. Valve's package defaults to ~/.local/share/Steam.
    for path in (home / ".steam/steam", home / ".steam/root", home / ".steam/debian-installation",
                 home / ".local/share/Steam"):
        if path.is_dir():
            return path.resolve()
    return home / ".steam/debian-installation"


def account(root):
    users = vdf(root / "config/loginusers.vdf").get("users", {})
    if not isinstance(users, dict):
        return None
    rows = [(uid, row) for uid, row in users.items() if uid.isdecimal() and isinstance(row, dict)]
    if not rows:
        return None

    def last_login(entry):
        row = entry[1]
        try:
            timestamp = int(row.get("timestamp", 0))
        except (TypeError, ValueError):
            timestamp = 0
        return row.get("mostrecent") == "1", timestamp

    uid, row = max(rows, key=last_login)
    return {"steamid64": uid, "persona_name": row.get("personaname"), "account_name": row.get("accountname"),
            "signed_in": row.get("mostrecent") == "1"}


def libraries(root):
    folders = vdf(root / "steamapps/libraryfolders.vdf").get("libraryfolders", {})
    paths = {root}
    if isinstance(folders, dict):
        for value in folders.values():
            path = value.get("path") if isinstance(value, dict) else value
            if isinstance(path, str) and Path(path).is_absolute():
                paths.add(Path(path))
    return sorted(paths)


def scan_inputs(root):
    files = [root / "config/loginusers.vdf", root / "steamapps/libraryfolders.vdf"]
    for library in libraries(root):
        files.extend(sorted((library / "steamapps").glob("appmanifest_*.acf")))
    signatures = []
    for path in files:
        try:
            s = path.stat()
        except OSError:
            continue
        signatures.append((path, s.st_mtime_ns, s.st_size))
    return signatures


def installed(inputs, covers):
    records = {}
    for path, _, _ in inputs:
        if path.suffix != ".acf":
            continue
        data = vdf(path).get("appstate", {})
        if not isinstance(data, dict):
            continue
        appid, name, folder = (data.get(k) for k in ("appid", "name", "installdir"))
        if not isinstance(appid, str) or not APPID.fullmatch(appid) or path.stem != f"appmanifest_{appid}":
            continue
        if not isinstance(name, str) or not isinstance(folder, str) or not folder or Path(folder).name != folder or folder in (".", ".."):
            continue
        if appid in TOOLS or re.match(r"^(proton(?:$|[ -])|steam linux runtime|steamworks common redistributables)", name, re.I):
            continue
        try:
            if not int(data.get("stateflags", 0)) & 4:
                continue
            size = max(0, int(data.get("sizeondisk", "0")))
        except (TypeError, ValueError):
            continue
        install = path.parent / "common" / folder
        if not install.is_dir():
            continue
        gid = f"steam:{appid}"
        cover = covers / f"{appid}.jpg"
        records[gid] = Record(gid, "steam", name, str(install), str(cover) if cover.is_file() else None, True, size)
    return records


def cache_cover(appid, folder):
    if not APPID.fullmatch(appid):
        raise ValueError("Invalid Steam app ID.")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{appid}.jpg"
    if target.is_file():
        return target
    for image in ("library_600x900_2x.jpg", "header.jpg"):
        url = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/{image}"
        try:
            with urllib.request.urlopen(url, timeout=4) as response:
                data = response.read((4 << 20) + 1)
            if not data.startswith(b"\xff\xd8\xff") or len(data) > 4 << 20:
                continue
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
                stream.write(data)
                tmp = stream.name
            os.replace(tmp, target)
            return target
        except OSError:
            continue
    return None


def game_processes(appid=None, proc=Path("/proc"), pids=None):
    """Only inspect the session scope's processes when a scope is provided."""
    found = {}
    for path in (proc.iterdir() if pids is None else (proc / str(pid) for pid in pids)):
        if not path.name.isdecimal():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            with (path / "environ").open("rb") as env:
                match = re.search(rb"(?:^|\0)SteamAppId=([1-9][0-9]{0,9})(?:\0|$)", env.read(2 << 20))
        except OSError:
            continue
        if match:
            game = match[1].decode("ascii")
            if appid is None or appid == game:
                found[int(path.name)] = game
    return found
