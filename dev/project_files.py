"""Git-ignore file selection for the project watcher."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from functools import lru_cache


@lru_cache(maxsize=1)
def mac_developer_tools_available():
    try:
        return subprocess.run(["/usr/bin/xcode-select", "-p"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


def host_git(root):
    # Only use a host installation. Windows which("git") may search the
    # current directory before PATH when a project is synced from outside it.
    executable = "git.exe" if os.name == "nt" else "git"
    project = Path(root).resolve()
    for entry in os.get_exec_path():
        directory = Path(entry)
        if directory.is_absolute() and not directory.resolve().is_relative_to(project):
            git = shutil.which(str(directory / executable))
            if git and (sys.platform != "darwin" or os.path.realpath(git) != "/usr/bin/git"
                        or mac_developer_tools_available()):
                return git
    return None


def project_git_env(root):
    # A home-directory dotfiles repository describes the home checkout, not
    # every fresh game underneath it. Nested repositories keep their own rules.
    env = os.environ.copy()
    home = Path.home().resolve()
    if home in Path(root).resolve().parents:
        ceilings = env.get("GIT_CEILING_DIRECTORIES", "")
        if str(home) not in ceilings.split(os.pathsep):
            env["GIT_CEILING_DIRECTORIES"] = os.pathsep.join(filter(None, (ceilings, str(home))))
    return env


def visible_files(root, snapshot):
    """Apply Git's own ignore rules, including nested files and negations."""
    snapshot = {key: value for key, value in snapshot.items()
                if not (key.startswith("assets/") and key.rsplit("/", 1)[-1].casefold() in ("thumbs.db", "desktop.ini"))}
    if not snapshot:
        return snapshot
    git = host_git(root)
    if git:
        # Even on stdin Git interprets a leading colon as pathspec syntax.
        data = b".\0" + b"\0".join(b"./" + os.fsencode(key) for key in snapshot) + b"\0"
        result = subprocess.run([git, "-c", "core.fsmonitor=false", "-C", root, "check-ignore", "-z", "--stdin"],
                                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=project_git_env(root))
        matches = result.stdout.split(b"\0")
        if result.returncode in (0, 1) and b"." not in matches:
            excluded = {os.fsdecode(key[2:]) for key in matches if key}
            return {k: v for k, v in snapshot.items() if k not in excluded}
    # A fresh game may live below a parent repository's ignored directory.
    # In that case, as for a project outside Git, only its own ignore files apply.
    import fnmatch
    import glob
    import re

    def match_path(pattern, parts):
        # A whole ** component spans directories, while ordinary globs match
        # one component. A trailing /** matches descendants of its directory.
        @lru_cache(None)
        def visit(i, j):
            if i == len(pattern):
                return j == len(parts)
            if pattern[i] == "**":
                if i + 1 == len(pattern):
                    return j < len(parts)
                return visit(i + 1, j) or (j < len(parts) and visit(i, j + 1))
            return j < len(parts) and fnmatch.fnmatchcase(parts[j], pattern[i]) and visit(i + 1, j + 1)
        return visit(0, 0)

    @lru_cache(None)
    def rules(directory):
        try:
            lines = (Path(root) / directory / ".gitignore").read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            return []
        result = []
        for pattern in lines:
            if not pattern or pattern.startswith("#"):
                continue
            negate = pattern.startswith("!")
            pattern = pattern[1:] if negate else pattern
            # Wildcards inside a bracket expression are already literal. Outside
            # it a backslash quotes one character, including a trailing space.
            pattern = re.sub(r"\\(.)|(\[!?]?[^]]+])| +$",
                             lambda m: m[2] or glob.escape(m[1] or ""), pattern)
            if not pattern:
                continue
            dirs = pattern.endswith("/")
            anchored = "/" in pattern.rstrip("/")
            result.append((pattern.strip("/").split("/"), anchored, dirs, negate))
        return result

    @lru_cache(None)
    def ignored(path, is_dir):
        if not path.parts:
            return False
        if ignored(path.parent, True):
            return True  # Git skips the subtree, including any negations inside it.
        excluded = False
        for parent in reversed(path.parents):
            for pattern, anchored, dirs, negate in rules(parent):
                parts = path.relative_to(parent).parts if anchored else (path.name,)
                if (is_dir or not dirs) and match_path(pattern, parts):
                    excluded = not negate
        return excluded

    return {k: v for k, v in snapshot.items() if not ignored(Path(k), False)}
