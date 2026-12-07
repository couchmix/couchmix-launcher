"""Discovery from Steam's local KeyValues files and bounded, optional cover downloads."""
import http.client
import os
from pathlib import Path
import re
import tempfile
import urllib.request

from . import steam_binary, steam_free
from .registry import Record

TOKEN = re.compile(r'\s+|//[^\n]*|"(?:\\.|[^"\\])*"|[{}]|[^\s{}"]+')
APPID = re.compile(r"[1-9][0-9]{0,9}")
TOOLS = {"228980", "250820", "1070560", "1391110", "1628350"}


def vdf(path, strict=False):
    try:
        with path.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size > 32 << 20:
                raise ValueError("Oversized Steam text VDF.")
            data = stream.read((32 << 20) + 1)
        if len(data) > 32 << 20:
            raise ValueError("Oversized Steam text VDF.")
        text = data.decode("utf-8-sig", errors="replace")

        def tokens():
            pos = 0
            while pos < len(text):
                token = TOKEN.match(text, pos)
                if not token:
                    raise ValueError("Invalid Steam text VDF token.")
                pos = token.end()
                value = token.group()
                if not value.isspace() and not value.startswith("//"):
                    yield value
        it = tokens()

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
        result = group(0)
        if strict and not result:
            raise ValueError("Empty Steam text VDF.")
        return result
    except (OSError, ValueError, StopIteration) as exc:
        if strict:
            if isinstance(exc, OSError):
                raise
            raise ValueError(f"Incomplete Steam file {path.name}.") from exc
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


def account(root, strict=False):
    try:
        users = vdf(root / "config/loginusers.vdf", strict).get("users")
    except FileNotFoundError:
        return None
    if not isinstance(users, dict):
        if strict:
            raise ValueError("Incomplete Steam login file.")
        return None
    rows = [(uid, row) for uid, row in users.items() if uid.isascii() and uid.isdecimal() and len(uid) <= 20 and isinstance(row, dict)]
    if not rows:
        return None

    # Some clients use AutoLogin in place of MostRecent. AllowAutoLogin is
    # permission to reuse a login; on its own it cannot select an account.
    # A remembered name or timestamp must never unlock that person's library.
    selected = [
        (uid, row) for uid, row in rows
        if row.get("mostrecent", row.get("autologin")) == "1"
        and row.get("autologin", "1") == "1" and row.get("allowautologin", "1") == "1"
    ]
    linked = len(selected) == 1
    uid, row = selected[0] if linked else max(rows, key=lambda entry: number(entry[1].get("timestamp")))
    return {"steamid64": uid, "persona_name": row.get("personaname"), "account_name": row.get("accountname"),
            "signed_in": linked}


def libraries(root, strict=False):
    try:
        data = vdf(root / "steamapps/libraryfolders.vdf", strict)
        folders = data.get("libraryfolders")
        if strict and not isinstance(folders, dict):
            raise ValueError("Incomplete Steam libraries file.")
    except FileNotFoundError:
        folders = {}
    paths = {root}
    if isinstance(folders, dict):
        for value in folders.values():
            path = value.get("path") if isinstance(value, dict) else value
            if isinstance(path, str) and Path(path).is_absolute():
                paths.add(Path(path))
    return sorted(paths)


def account_files(root, user):
    if not user or not user["signed_in"]:
        return None, None, None
    uid = int(user["steamid64"]) - 76561197960265728
    if not 0 <= uid <= 0xffffffff:
        return None, None, None
    directory = root / "userdata" / str(uid) / "config"
    return uid, directory / "localconfig.vdf", directory / "licensecache"


def scan_inputs(root):
    files = [root / "config/loginusers.vdf", root / "steamapps/libraryfolders.vdf",
             root / "appcache/packageinfo.vdf", root / "appcache/appinfo.vdf"]
    files.extend(sorted((root / "appcache/appinfo").glob("appinfo_[0-9a-f][0-9a-f].vdf")))
    _, config, license_cache = account_files(root, account(root, strict=True))
    if config:
        files.extend((config, license_cache))
    for library in libraries(root, strict=True):
        files.extend(sorted((library / "steamapps").glob("appmanifest_*.acf")))
    signatures = []
    for path in files:
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        # A replacement can preserve both length and modification time.
        signatures.append((path, (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino), stat.st_size))
    return signatures


def number(value):
    # SQLite INTEGER is signed 64 bit. Treat bad/missing counters as unknown.
    text = str(value)
    if len(text) > 19 or not text.isascii() or not text.isdecimal():
        return 0
    return min(int(text), (1 << 63) - 1)


# Steam's EAppState bits. An app can be both fully installed and updating.
UPDATE_WORK = (256 | 1024 | 65536 | 131072 | 262144 | 524288 | 1048576 | 2097152 | 4194304)


def transfer(fields):
    flags = number(fields.get("stateflags"))
    if flags & 2048:
        state = "uninstalling"
    elif flags & 512:
        state = "paused"
    elif flags & UPDATE_WORK:
        state = "updating" if flags & 4 else "downloading"
    elif flags & 4:
        state = "installed"
    elif flags & 2:
        state = "queued"
    else:
        state = "not_installed"
    done, total = number(fields.get("bytesdownloaded")), number(fields.get("bytestodownload"))
    if not total:
        done, total = number(fields.get("bytesstaged")), number(fields.get("bytestostage"))
    return dict(state=state, fully_installed=bool(flags & 4), update_needed=bool(flags & 2),
                progress=min(1.0, done / total) if total else None,
                download_bytes=done, download_total=total, size=number(fields.get("sizeondisk")))


def _manifest(path):
    data = vdf(path, strict=True).get("appstate")
    if (not isinstance(data, dict) or not re.fullmatch(r"[0-9]{1,10}", str(data.get("stateflags", "")))
            or not APPID.fullmatch(str(data.get("appid", "")))):
        raise ValueError("Incomplete Steam app manifest.")
    if path.stem != f"appmanifest_{data['appid']}":
        raise ValueError("Mismatched Steam app manifest.")
    return data


def manifest_state(root, appid):
    if not APPID.fullmatch(str(appid)):
        return None
    for folder in libraries(root, strict=True):
        try:
            return transfer(_manifest(folder / "steamapps" / f"appmanifest_{appid}.acf"))
        except FileNotFoundError:
            continue
    return None


def background_work(root):
    try:
        for library in libraries(root, strict=True):
            for manifest in (library / "steamapps").glob("appmanifest_*.acf"):
                status = transfer(_manifest(manifest))
                if status["state"] in ("downloading", "updating", "queued", "uninstalling"):
                    return True
                if status["state"] == "installed" and status["update_needed"]:
                    return True
    except (ValueError, OSError):
        return True  # Steam may be publishing a new manifest.
    return False


def local_cover(root, appid, covers):
    art = root / "appcache/librarycache"
    return next((str(path) for path in (art / f"{appid}_library_600x900.jpg",
                 art / appid / "library_600x900.jpg", art / f"{appid}_header.jpg",
                 covers / f"{appid}.jpg") if path.is_file()), None)


def _tool(appid, name):
    return appid in TOOLS or re.match(r"^(proton(?:$|[ -])|steam linux runtime|steamworks common redistributables)", name, re.I)


def _local_data(config, *, read_licenses):
    if not config:
        return {}, None
    try:
        user = vdf(config, strict=True)["userlocalconfigstore"]
    except FileNotFoundError:
        return {}, None
    except KeyError as exc:
        raise ValueError("Incomplete Steam localconfig.") from exc
    if not isinstance(user, dict):
        raise ValueError("Invalid Steam localconfig.")
    node = user
    for key in ("software", "valve", "steam", "apps"):
        node = node.get(key, {}) if isinstance(node, dict) else {}
    history = {}
    for appid, fields in node.items() if isinstance(node, dict) else ():
        if APPID.fullmatch(appid) and isinstance(fields, dict):
            minutes, played = number(fields.get("playtime")), number(fields.get("lastplayed"))
            if minutes or played:
                history["steam:" + appid] = (played or None, min(minutes, 0xffffffff) * 60)
    # Old clients explicitly list this account's licenses in its localconfig.
    # packageinfo by itself is global and can contain packages from other users.
    licenses = user.get("licenses")
    if not read_licenses or not isinstance(licenses, dict):
        return history, None
    active = set()
    for key, row in licenses.items():
        if isinstance(row, dict) and "flags" in row:
            raw = row["flags"]
            if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,10}", raw) or int(raw) > 0xffffffff:
                raise ValueError("Invalid Steam license flags.")
            if int(raw) & steam_binary.INACTIVE_LICENSE_FLAGS:
                continue
        active.add(number(key))
    return history, active


def _controller_support(declared, categories, deck_rating):
    if declared in ("full", "partial"):
        return declared
    if number(categories.get("category_28")):
        return "full"
    if number(categories.get("category_18")):
        return "partial"
    # A supported PlayStation pad, Steam Input or a gamepad preference
    # contradicts "none" without specifying full or partial support.
    if declared == "none" and deck_rating != "verified":
        pad_categories = ("category_55", "category_56", "category_57", "category_58", "category_59", "category_60")
        if not any(number(categories.get(key)) for key in pad_categories):
            return "none"
    return None


def _metadata(common):
    if not isinstance(common, dict) or str(common.get("type", "")).lower() != "game":
        return None
    title = common.get("name")
    if not isinstance(title, str) or not title.strip():
        return None
    categories = common.get("category")
    if not isinstance(categories, dict):
        categories = {}
    couch = any(number(categories.get(key)) for key in ("category_24", "category_37", "category_39"))
    deck = common.get("steam_deck_compatibility")
    deck_rating = {1: "unsupported", 2: "playable", 3: "verified"}.get(
        number(deck.get("category")) if isinstance(deck, dict) else 0, "unknown")
    oslist = common.get("oslist")
    return dict(title=title, players=2 if couch else 1,
                controller_support=_controller_support(common.get("controller_support"), categories, deck_rating),
                deck_rating=deck_rating,
                oslist=oslist if isinstance(oslist, str) else None)


class Scanner:
    """Keep product metadata hot while Steam updates small transfer counters."""
    def __init__(self):
        self.signature = None
        self.metadata = self.owned = self.history = None
        self.scope = "pending"

    def snapshot(self, root, inputs, covers, *, last_owned_account=None):
        user = account(root, strict=True)
        manifests = {path: _manifest(path) for path, _, _ in inputs if path.suffix == ".acf"}
        account_id, config, license_cache = account_files(root, user)
        products = [item for item in inputs if item[0].name == "packageinfo.vdf"
                    or item[0].name.startswith("appinfo") or item[0] in (config, license_cache)]
        signature = (config, products, frozenset(data["appid"] for data in manifests.values()))
        if self.signature != signature:
            has_license_cache = any(path == license_cache for path, _, _ in products)
            history, licenses = _local_data(config, read_licenses=not has_license_cache)
            if has_license_cache:
                # This file is authoritative, even for an empty license list.
                # Let a failed read defer publication until Steam finishes writing.
                licenses = steam_binary.licensed_packages(license_cache, account_id)
            owned = set()
            package = root / "appcache/packageinfo.vdf"
            if package.is_file():
                owned = steam_binary.granted_apps(package, licenses or set())
            played = {int(gid.partition(":")[2]) for gid, (_, seconds) in history.items() if seconds > 0}
            wanted = owned | played | {int(data["appid"]) for data in manifests.values()}
            metadata = {}
            for path, _, _ in products:
                if path.name.startswith("appinfo"):
                    metadata.update((appid, _metadata(common)) for appid, common in steam_binary.apps(path, wanted))
            scope = "pending"
            if licenses is None:
                if any(path == config for path, _, _ in products):
                    scope = "installed_only"
            elif any(p.name.startswith("appinfo") for p, _, _ in products) and package.is_file():
                scope = "owned"
            elif licenses and last_owned_account == user["steamid64"]:
                # Preserve a committed same-account library while Steam replaces
                # its product files. A fresh account can still show its manifests.
                raise ValueError("Waiting for Steam product cache.")
        else:
            history, owned, metadata, scope = self.history, self.owned, self.metadata, self.scope
        records = {}
        for appid, meta in metadata.items():
            if not meta or _tool(str(appid), meta["title"]):
                continue
            gid = f"steam:{appid}"
            if appid in owned:
                state = "not_installed"
            elif gid in history and history[gid][1] > 0:
                state = "history_only"
            else:
                continue
            records[gid] = Record(id=gid, source="steam", install_dir="", size=0, pinned=state != "history_only",
                                  cover=local_cover(root, str(appid), covers), state=state, **meta)
        for path, data in manifests.items():
            appid = data["appid"]
            gid = "steam:" + appid
            meta = metadata.get(int(appid))
            # Steam can write a manifest before the app's product entry.
            # An indexed non-game still takes precedence over the manifest.
            if meta is None and int(appid) in metadata:
                continue
            name = (meta or {}).get("title") or data.get("name", "")
            folder = data.get("installdir")
            if not isinstance(name, str) or not name or _tool(appid, name):
                continue
            if not isinstance(folder, str) or not folder or Path(folder).name != folder or folder in (".", ".."):
                continue
            status = transfer(data)
            if status["state"] == "not_installed":
                continue
            install = path.parent / "common" / folder
            record = Record(id=gid, source="steam", install_dir=str(install), pinned=True,
                            cover=local_cover(root, appid, covers), **(meta or {"title": name}), **status)
            records[gid] = record
        if scan_inputs(root) != inputs:
            raise ValueError("Steam library changed during discovery.")
        self.signature = signature
        self.history, self.owned, self.metadata, self.scope = history, owned, metadata, scope
        return user, records, {gid: row for gid, row in history.items() if gid in records}, scope


def cache_cover(appid, folder):
    if not APPID.fullmatch(appid):
        raise ValueError("Invalid Steam app ID.")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{appid}.jpg"
    if target.is_file():
        return target
    for image in ("library_600x900_2x.jpg", "header.jpg"):
        url = steam_free.cover_url(appid, image)
        tmp = None
        try:
            with urllib.request.urlopen(url, timeout=4) as response:
                data = response.read((4 << 20) + 1)
            if not data.startswith(b"\xff\xd8\xff") or len(data) > 4 << 20:
                continue
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(data)
            os.replace(tmp, target)
            return target
        except (OSError, http.client.HTTPException):
            continue
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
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
