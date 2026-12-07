"""Shared downloads for directory games. Count and retire large trees off the control socket."""
from collections import OrderedDict
import logging
import os
import secrets
import threading
import time

from runner.saves import DataUsage, data_usage, remove_tree

EMPTY = DataUsage(0, 0, 0, False)


class GameData:
    def __init__(self, root):
        self.root = root
        self.sizes = {}
        self.jobs = OrderedDict()
        self.worker = None
        self.lock = threading.Lock()
        self.on_change = None

    def _start_worker(self):
        if self.worker is None:
            self.worker = threading.Thread(target=self._work, name="game downloads", daemon=True)
            self.worker.start()

    def usage(self, path, *, priority=False):
        with self.lock:
            if path in self.sizes:
                return self.sizes[path]
            if not os.path.lexists(path):
                return EMPTY
            self.jobs.setdefault(path, object())
            if priority:
                self.jobs.move_to_end(path, last=False)
            self._start_worker()
        return None

    def publish(self, path, usage):
        with self.lock:
            self.jobs.pop(path, None)
            self.sizes[path] = usage

    def invalidate(self, path):
        with self.lock:
            self.jobs.pop(path, None)
            self.sizes.pop(path, None)

    def retire(self, path):
        """Rename before deletion so another launch can immediately create a fresh tree."""
        with self.lock:
            self.jobs.pop(path, None)
            self.sizes.pop(path, None)
            # Keep the same parent. A game may have made /data read-only,
            # which would prevent changing its ".." entry across directories.
            trash = path.with_name(".trash-" + secrets.token_hex(12))
            try:
                path.rename(trash)
            except FileNotFoundError:
                return False
            self.jobs[trash] = None
            self._start_worker()
        return True

    def reconcile(self, games):
        if not self.root.is_dir():
            return
        installed = set(games)
        # Adopt downloads from a developer cart when its replacement directory is installed.
        for gid in installed:
            source, slug = gid.split(":", 1)
            path = self.root / source / slug
            if source == "dev":
                old = self.root / ("dev-" + slug)
                if old.is_dir() and not old.is_symlink() and not os.path.lexists(path):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    old.rename(path)
            self.usage(path)
        retired = []
        for source in ("dev", "builtin"):
            folder = self.root / source
            if folder.is_dir() and not folder.is_symlink():
                for path in list(folder.iterdir()):
                    if path.name.startswith(".trash-"):
                        retired.append(path)
                    elif f"{source}:{path.name}" not in installed:
                        self.retire(path)
        with self.lock:
            for trash in retired:
                self.jobs[trash] = None
            if self.jobs:
                self._start_worker()

    def _work(self):
        notified = 0.
        while True:
            with self.lock:
                if not self.jobs:
                    self.worker = None
                    return
                path, ticket = next(iter(self.jobs.items()))
            if ticket is None:
                try:
                    if path.is_dir() and not path.is_symlink():
                        remove_tree(path)
                    else:
                        path.unlink(missing_ok=True)
                except OSError as exc:
                    logging.warning("Could not retire downloaded game data at %s: %s", path, exc)
                with self.lock:
                    self.jobs.pop(path, None)
                continue
            usage = data_usage(path)
            with self.lock:
                if self.jobs.get(path) is not ticket:
                    continue
                self.jobs.pop(path)
                self.sizes[path] = usage
                now = time.monotonic()
                notify = self.on_change if not self.jobs or now - notified >= 1 else None
                if notify:
                    notified = now
            if notify:
                notify()
