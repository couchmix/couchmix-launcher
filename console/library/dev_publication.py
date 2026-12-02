"""Undo a staged developer source promotion interrupted before its commit point.

The carts directory and install metadata may live on different filesystems. Keep
each backup on the same filesystem as its target. The undo record in supervisor
metadata becomes durable before the first rename and disappears only after all
three destination names are durable. Replay also tolerates a crash during undo.
"""

import hashlib
import json
import os
import re
import stat
import uuid

from library import dev_archive
from runner import manifest as mf


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def locator(base, cart):
    name = hashlib.sha256(os.fsencode(os.path.abspath(cart))).hexdigest()
    return os.path.join(base, ".installed-v1", "sources", name + ".json")


def unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def identity(path):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    # Same-filesystem backups preserve the inode. Links and renames change
    # ctime, while device numbers can change across a reboot.
    return [st.st_ino, st.st_size, st.st_mtime_ns]


class Promotion:
    def __init__(self, cart, loc, token):
        self.carts = os.path.dirname(os.path.abspath(cart))
        self.sources = os.path.dirname(loc)
        self.intent = loc.removesuffix(".json") + ".undo"
        self.token = token
        self.cart = os.path.basename(cart)
        self.backups = os.path.join(self.carts, ".push-undo-" + token + ".tmp")
        self.pending = os.path.join(self.sources, ".receipt-intent-" + token)
        self.entries = (
            (cart, os.path.join(self.backups, "archive")),
            (mf.sidecar_path(cart), os.path.join(self.backups, "manifest")),
            (loc, os.path.join(self.sources, ".receipt-undo-" + token)),
        )
        self.prior = []
        self.staged = []

    def check_targets(self):
        if any(identity(path) != old for (path, _), old in zip(self.entries, self.prior, strict=True)):
            raise OSError("the destination changed while the developer cart was being prepared")

    def begin(self):
        if os.path.lexists(self.intent):
            raise OSError("an interrupted developer cart publication needs recovery")
        os.mkdir(self.backups, 0o700)
        try:
            for idx, (path, backup) in enumerate(self.entries):
                try:
                    if idx == 0:
                        dev_archive.propagate_plan(path, lambda p=path, b=backup: os.link(p, b, follow_symlinks=False))
                    else:
                        os.link(path, backup, follow_symlinks=False)
                except FileNotFoundError:
                    self.prior.append(None)
                    continue
                st = os.lstat(backup)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError("the prior developer cart publication contains a nonregular file")
                self.prior.append([st.st_ino, st.st_size, st.st_mtime_ns])
            sync_dir(self.backups)
            sync_dir(self.carts)
            with open(self.pending, "x") as out:
                json.dump({"cart": self.cart, "token": self.token,
                           "prior": self.prior, "staged": self.staged}, out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(self.pending, self.intent)
            sync_dir(self.sources)
        except BaseException:
            # If the intent rename succeeded, it might be visible after restart.
            # Preserve its backups until its removal has been synchronized.
            unlink(self.intent)
            sync_dir(self.sources)
            self.clean()
            raise

    def restore(self):
        if not stat.S_ISDIR(os.lstat(self.backups).st_mode):
            raise ValueError("invalid developer cart backup directory")
        # A direct filesystem upload can supersede this worker. Preserve its
        # pair if either name is no longer ours. Restoring the previous locator
        # makes the next Play revalidate any independently changed source.
        restore_pair = all(identity(path) in (before, staged)
                           for (path, _), before, staged in
                           zip(self.entries[:2], self.prior[:2], self.staged, strict=True))
        for (path, backup), prior in zip(self.entries, self.prior, strict=True):
            if not restore_pair and path != self.entries[-1][0]:
                continue
            if prior is None:
                unlink(path)
                continue
            st = os.lstat(backup)
            if not stat.S_ISREG(st.st_mode) or [st.st_ino, st.st_size, st.st_mtime_ns] != prior:
                raise ValueError("developer cart backup was replaced")
            if identity(path) != prior:
                # Never consume the only durable backup during undo. A crash
                # before the destination directory fsync can replay this step.
                temporary = backup + ".restore"
                unlink(temporary)
                os.link(backup, temporary, follow_symlinks=False)
                os.replace(temporary, path)

    def commit(self, publish, recycle=False):
        # Make the cancellation check and the commit rename one guarded step.
        publish(lambda: os.replace(self.intent, self.pending))
        try:
            sync_dir(self.sources)
        except BaseException:
            os.replace(self.pending, self.intent)
            sync_dir(self.sources)
            raise
        if recycle:
            # The old inode is no longer a live source or needed for undo.
            # A later worker takes this spare by rename and rejects any file
            # that still has another link before writing a single byte.
            try:
                spare = os.path.join(self.carts, dev_archive.SPARE)
                dev_archive.propagate_plan(self.entries[0][1], lambda: os.replace(self.entries[0][1], spare))
            except OSError:
                pass
        self.clean()

    def clean(self):
        # A failure after commit cannot undo the published version. The startup
        # sweep recognizes all three backup names and the completed intent.
        try:
            for _, backup in self.entries:
                unlink(backup + ".restore")
                unlink(backup)
            unlink(self.pending)
            os.rmdir(self.backups)
        except OSError:
            pass

    def undo(self, guard):
        guard(self.restore)
        sync_dir(self.carts)
        sync_dir(self.backups)
        sync_dir(self.sources)
        unlink(self.intent)
        sync_dir(self.sources)
        self.clean()


def begin(cart, loc, staged_key):
    promotion = Promotion(cart, loc, uuid.uuid4().hex)
    promotion.staged = [list(staged_key[1:4]), list(staged_key[6:9])]
    promotion.begin()
    return promotion


def recover(base, carts):
    sources = os.path.join(base, ".installed-v1", "sources")
    if not os.path.isdir(sources):
        return
    for name in os.listdir(sources):
        if not re.fullmatch(r"[0-9a-f]{64}\.undo", name):
            continue
        intent = os.path.join(sources, name)
        fd = os.open(intent, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > 8192:
                raise ValueError("invalid developer cart undo record")
            record = json.loads(source.read(8193))
        cart = record["cart"]
        if (not isinstance(cart, str) or not cart.endswith(".cmx") or "/" in cart or "\\" in cart
                or not re.fullmatch(r"[0-9a-f]{32}", record["token"])):
            raise ValueError("invalid developer cart undo record")
        target = os.path.join(carts, cart)
        promotion = Promotion(target, locator(base, target), record["token"])
        if promotion.intent != intent or not isinstance(record["prior"], list) or len(record["prior"]) != 3:
            raise ValueError("developer cart undo record does not match its source")
        promotion.prior = record["prior"]
        promotion.staged = record["staged"]
        promotion.undo(lambda operation: operation())
