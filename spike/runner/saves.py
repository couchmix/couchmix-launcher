"""A game's save directory, watched from outside the jail
(docs/MILESTONE_021.md, "The runner contract", Saves).

    w = SaveWatch(path, max_bytes)
    saved, over = w.poll()      # a few times a second

saved: the directory changed since the last report and has stayed the same
for one poll since (a save written as a temporary file then renamed is one
save). over: a sentence when it holds more than max_bytes, or more than
SAVE_FILES_CAP files: the game is ended for it.
"""

import os

from runner.manifest import SAVE_FILES_CAP


def scan(path, max_files=SAVE_FILES_CAP):
    """(total bytes, files, fingerprint) of the tree under path, stopping
    once it's past max_files. Symlinks count as files and aren't followed."""
    total, files, fp = 0, 0, []
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                files += 1
                total += st.st_size
                fp.append((e.path, st.st_size, st.st_mtime_ns))
                if files > max_files:
                    return total, files, None
    return total, files, tuple(sorted(fp))


def size(n):
    return f"{n / (1 << 20):.1f} MiB" if n >= 1 << 20 else f"{n / 1024:.1f} KiB"


class SaveWatch:
    def __init__(self, path, max_bytes, max_files=SAVE_FILES_CAP):
        self.path = path
        self.max_bytes = max_bytes
        self.max_files = max_files
        _, _, self.reported = scan(path, max_files)
        self.last = self.reported
        self.total = 0

    def poll(self):
        total, files, fp = scan(self.path, self.max_files)
        self.total = total
        if files > self.max_files:
            return False, f"its saves are over {self.max_files} files"
        if total > self.max_bytes:
            return False, f"its saves take {size(total)}, more than the {size(self.max_bytes)} its manifest asks for"
        saved = fp == self.last and fp != self.reported
        if saved:
            self.reported = fp
        self.last = fp
        return saved, None
