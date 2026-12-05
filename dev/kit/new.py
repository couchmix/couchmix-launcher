"""couchmix new: a game that plays on the first couchmix dev.

The starter project is starter/, beside this module: a small SDL3 game in
C where every controller (and the keyboard) is a player, its build
(build.py), and its cart with the program already built for the console
(cart/bin/game, from the sources .build-stamp names). So the first
couchmix dev plays it on the TV with no compiler at all; build.py needs
one only once src/ changes, and build.py --desktop builds it to play on
this computer.
"""
from importlib import resources
import json
import os
import re
import shlex
import shutil
import unicodedata

from cli_common import Fail, clean_text, say

DEFAULT_DIR = "my-game"
BUILD = "python3 build.py"  # the CLI runs this with its own Python
CART = "cart"
# Stored under another name in the kit, written under this one.
RENAMES = {"gitignore": ".gitignore"}
EXECUTABLES = {"build.py", "cart/bin/game"}
LEFTOVERS = {"__pycache__", ".game.new", ".DS_Store"}
# build.py --desktop's output, if the kit's own starter was played.
TOP_LEFTOVERS = {"build"}


def template():
    """{relative path: bytes}: the starter project's files."""
    files = {}

    def walk(node, prefix):
        for child in node.iterdir():
            if child.name in LEFTOVERS or child.name.endswith(".pyc") or (
                    not prefix and child.name in TOP_LEFTOVERS):
                continue
            name = prefix + child.name
            if child.is_dir():
                walk(child, name + "/")
            else:
                files[RENAMES.get(name, name)] = child.read_bytes()

    walk(resources.files("kit").joinpath("starter"), "")
    return files


def game_title(directory):
    """The name the console shows, from the directory's: my-game is My Game."""
    words = [w for w in re.split(r"[\s_-]+", clean_text(directory)) if w]
    return " ".join(w[:1].upper() + w[1:] for w in words) or "My Game"


def game_id(directory):
    """The manifest's id, from the directory's name: my-game is local.my-game.
    "local." says it's nobody's published name yet; --id gives the real one."""
    text = unicodedata.normalize("NFKD", clean_text(directory)).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:100].strip("-")
    return f"local.{slug or DEFAULT_DIR}"


def checked_id(ident):
    """ident if it's an id a manifest takes, else Fail saying why."""
    from runner import manifest
    problem = manifest.id_problem(ident, "--id")
    if problem:
        raise Fail(problem)
    return ident


def create(directory, ident=None):
    """Write the starter project into directory (new, or empty): its path.
    Its manifest's id is ident, or one made from the directory's name."""
    path = os.path.abspath(directory)
    try:
        if os.path.lexists(path) and not os.path.isdir(path):
            raise Fail(f"{directory} is there already, and isn't a directory")
        if os.path.isdir(path) and os.listdir(path):
            raise Fail(f"{directory} isn't empty: name a new directory (for a game that's in it already, "
                       "init makes it a project)")
    except OSError as e:
        raise Fail(f"can't inspect {directory}: {e.strerror or e}") from None
    files = template()
    title = game_title(os.path.basename(path))
    manifest = json.loads(files["cart/manifest.json"])
    manifest["name"] = title
    manifest["id"] = ident or game_id(os.path.basename(path))
    files["cart/manifest.json"] = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    files["README.md"] = files["README.md"].replace(b"@TITLE@", title.encode("utf-8"))
    made = not os.path.isdir(path)
    try:
        os.makedirs(path, exist_ok=True)
        for name, data in sorted(files.items()):
            target = os.path.join(path, *name.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "xb") as f:
                f.write(data)
            if name in EXECUTABLES:
                os.chmod(target, 0o755)
    except OSError as e:
        if made:
            shutil.rmtree(path, ignore_errors=True)
        raise Fail(f"can't write the new game in {directory}: {e.strerror or e}") from None
    return path


def shell_word(word):
    if os.name == "nt":
        return f'"{word}"' if re.search(r'[\s&()^%!;,]', word) else word
    return shlex.quote(word)


def run(args, init, command):
    """Make the project, then init(path, agents) records it as one (what
    couchmix init does), and say what to do next."""
    directory = args.directory or DEFAULT_DIR
    ident = getattr(args, "id", None)
    path = create(directory, checked_id(ident) if ident is not None else None)
    init(path, args.agents)
    title = game_title(os.path.basename(path))
    say(f"Made {title} in {directory}: every controller on the couch is a little blob that hops.")
    say(f"It's built for the console already, so {command} dev plays it on your TV right away;")
    say("python3 build.py --desktop plays it on this computer. Edit src/main.c and save to change it.")
    say("\nNext:")
    if os.path.realpath(path) != os.path.realpath("."):
        say(f"  cd {shell_word(directory)}")
    say(f"  {command} dev")
    return 0
