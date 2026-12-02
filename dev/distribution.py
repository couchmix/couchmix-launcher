"""Serve Couchmix release files on the LAN or publish them to GitHub Releases."""
import copy
from contextlib import contextmanager, nullcontext
import functools
import hashlib
import http.server
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from urllib.parse import quote, unquote, urljoin, urlsplit
import zipfile


def register(sub, common, here):
    serve = sub.add_parser("serve", parents=[common], help="serve the game catalog and content packs on the LAN")
    serve.add_argument("--bind", metavar="IP", help="IPv4 address to listen on (default: this machine's LAN address)")
    serve.add_argument("--port", type=int, default=8940, help="HTTP port (default: 8940)")
    publish = sub.add_parser("publish", parents=[here], help="publish a game release and its stable catalog to GitHub")
    publish.add_argument("--repo", metavar="OWNER/REPO", help="GitHub repository (default: this checkout's repository)")


def _json(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _asset(ref, roots):
    """Resolve a relative local asset without following links outside the project."""
    from runner import manifest
    uri = urlsplit(ref)
    if uri.scheme in ("https", "http") and uri.netloc:
        return None
    path = unquote(uri.path)
    if uri.netloc or uri.scheme or not manifest.path_inside(path) or "\\" in path or PureWindowsPath(path).drive:
        raise ValueError(f"expected a local asset path or a complete HTTP(S) URL: {ref!r}")
    for root in roots:
        asset = root / path
        if asset.resolve() != root.resolve() / path:
            raise ValueError(f"refused a symlink in {asset}")
        if asset.is_file():
            return asset
    raise ValueError(f"missing local distribution asset {ref!r}")


def _repack(cart, output, obj):
    """Recompress an existing, validated developer archive without extracting its paths."""
    from library import validate
    from runner import manifest
    result = validate.validate(str(cart), manifest_obj=obj)
    if not result["ok"]:
        raise ValueError(f"{cart}: {result['reason']}: {result['detail']}")
    if obj.get("cart", {}).get("sha256") and _sha(cart) != obj["cart"]["sha256"].lower():
        raise ValueError(f"{cart} differs from its sibling manifest's SHA-256")
    with zipfile.ZipFile(cart) as src, zipfile.ZipFile(output, "w") as dst:
        for member in src.infolist():
            entry = copy.copy(member)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry._compresslevel = 9
            with src.open(member) as reader, dst.open(entry, "w", force_zip64=entry.file_size >= 1 << 31) as writer:
                shutil.copyfileobj(reader, writer, 1 << 20)
    return manifest.build_sidecar(output, obj)


def _stage(project, output, obj, release):
    from runner import manifest, pack
    cart = Path(project.cart)
    stem = f"{project.name}-r{release}"
    filename = stem + ".cmx"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        roots = [cart if project.tree else cart.parent, Path(project.dir)]
        if project.tree:
            pack.pack(str(cart), str(work / filename), release=release, compress=True)
            sidecar = manifest.read_file(work / (filename + ".json"))
            shutil.move(str(work / filename), output / filename)
            roots.insert(0, work)
        else:
            sidecar = _repack(cart, output / filename, obj)
        sidecar["cart"]["url"] = filename
        sidecar["release"] = release
        cover = sidecar.get("cover")
        if cover:
            local = _asset(cover, roots)
            if local is not None:
                ext = local.suffix.lower()
                if ext not in (".png", ".jpg", ".jpeg"):
                    with local.open("rb") as f:
                        ext = ".png" if f.read(8) == b"\x89PNG\r\n\x1a\n" else ".jpg"
                name = stem + "-cover" + ext
                shutil.copyfile(local, output / name)
                sidecar["cover"] = name
        packs = manifest.pack_catalog(sidecar, "http://couchmix.test/", allow_http=True)
        for descriptor, item in zip(sidecar.get("packs", {}).get("items", []), packs["items"]):
            local = _asset(descriptor["url"], roots)
            if local is None:
                continue
            name = f"packs/{item['id']}"
            dest = output / name
            dest.parent.mkdir(exist_ok=True)
            with dest.open("xb") as writer:
                pack._verify_pack(local, item, copy_to=writer)
            descriptor["url"] = name
    _write_sidecar(sidecar, output / (project.name + ".cmx.json"), "http://couchmix.test/", allow_http=True)


def _write_sidecar(sidecar, path, base, allow_http=False):
    from runner import manifest
    raw = _json(sidecar)
    if len(raw) > manifest.MANIFEST_MAX:
        raw = json.dumps(sidecar, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    manifest.parse_remote(raw, base + path.name, allow_http=allow_http)
    path.write_bytes(raw)


def _catalog(obj, stable, name):
    if obj is None:
        obj = {"couchmix_catalog": 1, "name": name, "games": []}
    if (not isinstance(obj, dict) or type(obj.get("couchmix_catalog")) is not int
            or obj["couchmix_catalog"] != 1 or not isinstance(obj.get("name"), str)
            or not obj["name"].strip() or not isinstance(obj.get("games"), list)):
        raise ValueError("catalog.json needs couchmix_catalog 1, a name and a games array")
    if stable and not any(isinstance(e, dict) and e.get("manifest") in (stable, "./" + stable) for e in obj["games"]):
        obj["games"].append({"manifest": stable})
    return obj


def _catalog_bytes(obj, url):
    """Generate a catalog the TV can open with every advertised game visible."""
    from library import Fail, catalog
    raw = _json(obj)
    if len(raw) > catalog.CATALOG_MAX:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        listing = catalog.parse_catalog(raw, url)
    except Fail as error:
        raise ValueError(f"catalog.json: {error.detail}") from None
    if len(listing["games"]) != len(obj["games"]):
        raise ValueError("catalog.json contains a duplicate or a manifest URL the TV cannot open")
    return raw


def _lan_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.0.2.1", 9))  # Route selection only; no datagram is sent.
            return sock.getsockname()[0]
        except OSError:
            return socket.gethostbyname(socket.gethostname())


def _qr(url):
    try:
        from couchmix_qr import encode
    except ModuleNotFoundError:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "launcher"))
        from couchmix_launcher.qr import encode
    code = encode(url)
    n, modules = code["size"], code["modules"]
    rows = []
    for y in range(-4, n + 4):
        row = []
        for x in range(-4, n + 4):
            black = 0 <= x < n and 0 <= y < n and modules[y * n + x]
            row.append("\x1b[40m  " if black else "\x1b[47m  ")
        rows.append("".join(row) + "\x1b[0m")
    return "\n".join(rows)


def _serve(args, project, obj, root, lan_grant, lan_token):
    address = args.bind or _lan_address()
    if not 0 <= args.port <= 65535:
        raise ValueError("--port must be in the range 0 to 65535")
    if (lan_grant is None) != (lan_token is None):
        raise ValueError("a console LAN grant needs its project token")
    output = root
    if lan_token is not None:
        if not re.fullmatch(r"[0-9a-f]{32}", lan_token):
            raise ValueError("invalid project LAN token")
        output = root / "cmx" / lan_token
        output.mkdir(parents=True)
    _stage(project, output, obj, int(obj.get("release") or 1))
    catalog = _catalog(None, project.name + ".cmx.json", obj.get("name") or project.name)
    class Handler(http.server.SimpleHTTPRequestHandler):
        def list_directory(self, path):
            self.send_error(404)
            return None

        def log_message(self, fmt, *values):
            # Python 3.9's HTTP handler prints remote request text verbatim.
            message = "".join(c if c.isprintable() else "?" for c in fmt % values)
            print(message, file=sys.stderr)

    handler = functools.partial(Handler, directory=str(root))
    with http.server.ThreadingHTTPServer((address, args.port), handler) as server:
        host = server.server_address[0]
        if host == "0.0.0.0":
            host = getattr(args, "publisher_host", None) or _lan_address()
        origin = f"http://{host}:{server.server_port}"
        url = origin + "/" + (output / "catalog.json").relative_to(root).as_posix()
        (output / "catalog.json").write_bytes(_catalog_bytes(catalog, url))
        with lan_grant(url) if lan_grant else nullcontext():
            print(_qr(url))
            if lan_grant is None:
                print("Pair a development console to grant access to this private publisher.", flush=True)
            print(url, flush=True)
            server.serve_forever()


def _gh(*args, missing_ok=False):
    cmd = ["gh", *args]
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode:
        if missing_ok and ("release not found" in proc.stderr.lower() or "HTTP 404" in proc.stderr):
            return None
        raise ValueError(proc.stderr.strip() or f"gh {args[0]} failed ({proc.returncode})")
    return proc.stdout.strip()


def _release(repo, tag=None):
    data = _gh("release", "view", *([tag] if tag else []), "-R", repo,
               "--json", "tagName,databaseId,body,isDraft,assets", missing_ok=True)
    return json.loads(data) if data is not None else None


def _download(repo, release, name, out):
    if name not in {a["name"] for a in release["assets"]}:
        raise ValueError(f"{name} is missing from release {release['tagName']}")
    _gh("release", "download", release["tagName"], "-R", repo, "--pattern", name, "--dir", str(out))
    return out / name


def _manifest_identity(repo, ref):
    from library import urls
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("catalog entry needs a manifest URL")
    base = f"https://github.com/{repo}/releases/latest/download/"
    result = urls.manifest_url(urls.normalize(urljoin(base, ref.strip())))
    repo_url = f"https://github.com/{repo}/"
    if result[:len(repo_url)].lower() == repo_url.lower():
        result = repo_url + result[len(repo_url):]
    if not result.startswith("https://"):
        raise ValueError("a published HTTPS catalog needs HTTPS manifest URLs")
    return result


def _merge_catalogs(repo, remote, local, stable, name):
    # The latest published snapshot owns existing entries and their metadata.
    catalogs = [copy.deepcopy(obj) for obj in (remote, local) if obj is not None]
    games = {}
    for obj in catalogs:
        for entry in _catalog(obj, None, name)["games"]:
            if not isinstance(entry, dict):
                raise ValueError("catalog game must name a manifest")
            games.setdefault(_manifest_identity(repo, entry.get("manifest")), entry)
    games.setdefault(_manifest_identity(repo, stable), {"manifest": stable})
    result = catalogs[0] if catalogs else _catalog(None, stable, name)
    result["games"] = list(games.values())
    return result


def _carry_manifests(repo, previous, catalog, stable, output):
    """Keep other games' stable identities when this release becomes latest."""
    from runner import manifest
    base = f"https://github.com/{repo}/releases/latest/download/"
    for entry in catalog["games"]:
        ref = entry["manifest"]
        address = _manifest_identity(repo, ref)
        if not address.startswith(base):
            if not urlsplit(ref).scheme:
                raise ValueError(f"catalog manifest needs an absolute URL: {ref!r}")
            continue
        rel = address[len(base):]
        if rel == stable:
            continue
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.cmx\.json", rel):
            raise ValueError(f"GitHub catalogs need a flat asset filename or absolute URL: {ref!r}")
        if (output / rel).exists():
            continue
        if not previous:
            raise ValueError(f"{rel} must already be published or have an absolute catalog URL")
        existing = _download(repo, previous, rel, output)
        previous_base = f"https://github.com/{repo}/releases/download/{quote(previous['tagName'], safe='')}/"
        body = manifest.read_file(existing)
        body["cart"]["url"] = urljoin(previous_base + rel, body["cart"].get("url") or rel[:-5])
        if body.get("cover"):
            body["cover"] = urljoin(previous_base + rel, body["cover"])
        for item in body.get("packs", {}).get("items", []):
            item["url"] = urljoin(previous_base + rel, item["url"])
        raw = _json(body)
        manifest.parse_remote(raw, previous_base + rel)
        existing.write_bytes(raw)


def _snapshot(release):
    if release is None:
        return None
    return [release["databaseId"], release["tagName"], sorted(
        [item["name"], item.get("id"), item.get("digest"), item.get("updatedAt"), item.get("size")]
        for item in release["assets"])]


def _reserve_tag(repo, attempt):
    """Create the release's own annotated tag once. Never force-update a ref."""
    tag = attempt["tag"]
    note = f"{attempt['notes']}\nPublication {attempt['owner']}"
    endpoint = f"repos/{repo}/git"
    ref_url = f"{endpoint}/ref/tags/{tag}"
    raw = _gh("api", ref_url, missing_ok=True)
    if raw is None:
        head = _gh("api", f"repos/{repo}/commits/HEAD", "--jq", ".sha")
        oid = _gh("api", endpoint + "/tags", "-f", f"tag={tag}", "-f", f"message={note}",
                  "-f", "type=commit", "-f", f"object={head}", "--jq", ".sha")
        # POST fails if a competitor created this tag after the GET. A retry
        # reads the winner, including when the POST succeeded but its reply was lost.
        _gh("api", endpoint + "/refs", "-f", f"ref=refs/tags/{tag}", "-f", f"sha={oid}")
        return
    obj = json.loads(raw)["object"]
    if obj["type"] == "tag":
        message = _gh("api", f"{endpoint}/tags/{obj['sha']}", "--jq", ".message")
        if message == note:
            return
    raise ValueError(f"another publication owns tag {tag}; retry after that publication finishes")


def _verified_assets(repo, release, hashes, *, recover=False):
    """Check the assets on an owned release. A failed draft upload can leave a placeholder."""
    names = set()
    for asset in release["assets"]:
        name = asset["name"]
        if name not in hashes or name in names:
            raise ValueError(f"unexpected release asset {name!r}")
        if asset.get("state") == "starter":
            if not (recover and release["isDraft"] and asset.get("size") == 0):
                raise ValueError(f"incomplete release asset {name!r}")
            # GitHub reserves the filename on a 502. Delete only that specific
            # empty placeholder by ID, so a retry never clobbers uploaded bytes.
            endpoint = f"repos/{repo}/releases/assets/"
            match = re.fullmatch(re.escape("https://api.github.com/" + endpoint) + r"([0-9]+)",
                                 asset.get("apiUrl", ""), re.IGNORECASE | re.ASCII)
            if not match:
                raise ValueError(f"cannot identify incomplete asset {name!r}")
            _gh("api", "--method", "DELETE", endpoint + match[1])
            continue
        digest = asset.get("digest")
        if not digest:  # Older gh versions omit the API's digest field.
            with tempfile.TemporaryDirectory() as tmp:
                digest = "sha256:" + _sha(_download(repo, release, name, Path(tmp)))
        if digest != hashes[name]:
            raise ValueError(f"existing {name} differs from the release candidate")
        names.add(name)
    return names


def _publish_files(repo, attempt, output):
    tag = attempt["tag"]
    files = sorted(output.iterdir())
    hashes = {f.name: "sha256:" + _sha(f) for f in files}
    notes = "Couchmix distribution " + hashlib.sha256(_json(hashes)).hexdigest()
    if notes != attempt["notes"]:
        raise ValueError("saved publication files failed their integrity check")
    release = _release(repo, tag)
    if release is None or release["isDraft"]:
        _reserve_tag(repo, attempt)
    if release is None:
        _gh("release", "create", tag, "-R", repo, "--draft", "--verify-tag", "--title", attempt["title"], "--notes", notes)
        release = _release(repo, tag)
    if not release or release["body"].strip() != notes:
        raise ValueError(f"another publication owns release {tag}; retry after that publication finishes")
    remote = _verified_assets(repo, release, hashes, recover=True)
    missing = [str(f) for f in files if f.name not in remote]
    if release["isDraft"]:
        if missing:
            _gh("release", "upload", tag, "-R", repo, *missing)
        verified = _release(repo, tag)
        if (not verified or verified["body"].strip() != notes
                or _verified_assets(repo, verified, hashes) != set(hashes)):
            raise ValueError(f"GitHub has not verified all assets for {tag}; rerun publish to resume")
        if _snapshot(_release(repo)) != attempt["parent"]:
            raise ValueError("latest release changed during upload; rerun publish to merge the new catalog")
        _gh("release", "edit", tag, "-R", repo, "--draft=false", "--latest")
    elif missing:
        raise ValueError(f"published release {tag} is missing assets")


def _sync_directory(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sync_tree(root):
    for directory, _, files in os.walk(root, topdown=False):
        for name in files:
            with (Path(directory) / name).open("rb+") as stream:
                os.fsync(stream.fileno())
        _sync_directory(directory)


def _save_bytes(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        if path.exists():
            os.chmod(tmp.name, path.stat().st_mode & 0o777)
        os.replace(tmp.name, path)
        _sync_directory(path.parent)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@contextmanager
def _publish_lock(repo, project):
    """Serialize journals for this checkout. Kernel locks release on process exit."""
    state = os.environ.get("XDG_STATE_HOME") or os.environ.get("LOCALAPPDATA") or Path.home() / ".local/state"
    key = hashlib.sha256(_json([repo.lower(), str(Path(project.dir).resolve()), project.name])).hexdigest()
    root = Path(state) / "couchmix/publish" / key
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / "lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("another publish is running from this checkout") from None
        yield root


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _build(project):
    from runner import pack
    ok, log, _ = project.build()
    if not ok:
        raise ValueError(log)
    path = Path(project.cart) / "manifest.json" if project.tree else Path(project.cart + ".json")
    return path, pack._load_manifest_obj(str(path.parent), manifest_path=path)


def _freeze(project, root, manifest_path, obj):
    """Save the immutable game bytes before any write to GitHub."""
    from runner import manifest, pack
    source = Path(project.dir) / "manifest.json"
    source_copy = (project.tree and source != manifest_path and source.is_file()
                   and pack._load_manifest_obj(str(source.parent), source) == obj)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp) / "pending"
        seed = work / "game"
        seed.mkdir(parents=True)
        release = manifest.Manifest(obj).release or 0
        _stage(project, seed, obj, release or 1)
        state = {"name": obj.get("name") or project.name, "local_release": release, "owner": secrets.token_hex(16),
                 "manifest": str(manifest_path.resolve()), "source_copy": source_copy}
        (work / "state.json").write_bytes(_json(state))
        _sync_tree(work)
        work.rename(root / "pending")
        _sync_directory(root)


def _release_assets(seed, output, project_name, number, base):
    """Attach the frozen game to its new immutable release URLs without rebuilding."""
    stable = project_name + ".cmx.json"
    body = _read_json(seed / stable)
    stem = f"{project_name}-r{number}"
    def asset(ref, target):
        if urlsplit(ref).scheme:
            return ref
        src = seed / ref
        try:
            os.link(src, output / target)
        except OSError:
            shutil.copyfile(src, output / target)
        return base + target
    body["release"] = number
    body["cart"]["url"] = asset(body["cart"]["url"], stem + ".cmx")
    if body.get("cover"):
        body["cover"] = asset(body["cover"], stem + "-cover" + Path(body["cover"]).suffix)
    for item in body.get("packs", {}).get("items", []):
        item["url"] = asset(item["url"], stem + "-pack-" + item["id"])
    _write_sidecar(body, output / stable, base)


def _published_catalog(repo, previous, tmp):
    if previous and any(a["name"] == "catalog.json" for a in previous["assets"]):
        return _read_json(_download(repo, previous, "catalog.json", tmp))
    return None


def _prepare(repo, project, pending, previous, remote, local, tmp):
    from runner import manifest
    state = _read_json(pending / "state.json")
    stable = project.name + ".cmx.json"
    catalog = _merge_catalogs(repo, remote, local, stable, state["name"])
    last = state["local_release"]
    if previous and any(asset["name"] == stable for asset in previous["assets"]):
        old = manifest.read_file(_download(repo, previous, stable, tmp))
        last = max(last, manifest.Manifest(old).release or 0)
    number = last + 1
    # One successor tag per catalog generation. Concurrent Couchmix writers
    # compete for the same release instead of promoting two different snapshots.
    parent = _snapshot(previous)
    # Derive the tag from catalog content, not optional fields in a particular
    # gh version's release-asset representation.
    generation = f"{previous['databaseId']}-{hashlib.sha256(_json(remote)).hexdigest()[:16]}" if previous else "initial"
    tag = f"couchmix-catalog-{generation}"
    work = tmp / "batch"
    output = work / "files"
    output.mkdir(parents=True)
    _release_assets(pending / "game", output, project.name, number,
                    f"https://github.com/{repo}/releases/download/{tag}/")
    _carry_manifests(repo, previous, catalog, stable, output)
    url = f"https://github.com/{repo}/releases/latest/download/catalog.json"
    (output / "catalog.json").write_bytes(_catalog_bytes(catalog, url))
    hashes = {f.name: "sha256:" + _sha(f) for f in sorted(output.iterdir())}
    attempt = {"tag": tag, "owner": state["owner"], "title": f"{project.name}-r{number}", "number": number,
               "parent": parent, "notes": "Couchmix distribution " + hashlib.sha256(_json(hashes)).hexdigest()}
    (work / "receipt.json").write_bytes(_json(attempt))
    batch = pending / "batch"
    if batch.exists():
        # A rebase may be interrupted between renames. The original game in
        # pending/game remains available to regenerate either snapshot.
        batch.rename(tmp / "superseded")
    _sync_tree(work)
    work.rename(batch)
    _sync_directory(pending)
    return attempt


def _publish(args, project):
    from runner import manifest, pack
    repo = args.repo or _gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*/[a-zA-Z0-9_.-]+", repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError("--repo must be a GitHub OWNER/REPO")
    catalog_path = Path(project.dir) / "catalog.json"
    with _publish_lock(repo, project) as root:
        pending = root / "pending"
        if not pending.exists():
            path, obj = _build(project)
            _freeze(project, root, path, obj)
        state = _read_json(pending / "state.json")
        batch = pending / "batch"
        attempt = _read_json(batch / "receipt.json") if batch.exists() else None
        previous = _release(repo)
        local = _read_json(catalog_path) if catalog_path.exists() else None
        with tempfile.TemporaryDirectory(dir=root) as tmp_dir:
            tmp = Path(tmp_dir)
            remote = _published_catalog(repo, previous, tmp)
            completed = False
            if attempt and attempt["parent"] != _snapshot(previous):
                # A prior edit may have succeeded even if its response or local
                # finalization was interrupted. Never promote that release again.
                published = _release(repo, attempt["tag"])
                completed = bool(published and not published["isDraft"] and published["body"].strip() == attempt["notes"])
                if not completed:
                    attempt = None
            if not attempt:
                attempt = _prepare(repo, project, pending, previous, remote, local, tmp)
            _publish_files(repo, attempt, batch / "files")
            # On recovery, latest may already include other games added since
            # this batch completed. Retain those entries in the local catalog.
            published_catalog = remote if completed and remote else _read_json(batch / "files/catalog.json")
            local = _read_json(catalog_path) if catalog_path.exists() else None
            catalog = _merge_catalogs(repo, published_catalog, local, project.name + ".cmx.json", state["name"])
            url = f"https://github.com/{repo}/releases/latest/download/catalog.json"
            _save_bytes(catalog_path, _catalog_bytes(catalog, url))
            paths = [Path(state["manifest"])]
            if state["source_copy"]:
                paths.append(Path(project.dir) / "manifest.json")
            for path in paths:
                if not path.exists():
                    continue
                current = pack._load_manifest_obj(str(path.parent), path)
                if (manifest.Manifest(current).release or 0) < attempt["number"]:
                    original = manifest.read_file(path)
                    original["release"] = attempt["number"]
                    _save_bytes(path, _json(original))
            pending.rename(tmp / "finished")
            _sync_directory(root)
    print(repo)


def run(args, project, lan_grant=None, lan_token=None):
    from runner import manifest
    try:
        if not project:
            raise ValueError("run this command in a project with couchmix-dev.json")
        if args.command == "publish":
            _publish(args, project)
        else:
            _, obj = _build(project)
            with tempfile.TemporaryDirectory(prefix="couchmix-dist-") as tmp:
                _serve(args, project, obj, Path(tmp), lan_grant, lan_token)
        return 0
    except (OSError, ValueError, manifest.Refused, zipfile.BadZipFile) as e:
        message = "".join(c if c.isprintable() or c == "\n" else "?" for c in str(e))
        print(f"couchmix {args.command}: {message}", file=sys.stderr)
        return 1
