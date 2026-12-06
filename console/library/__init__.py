"""The cart library: URL identity, install-time validation and the download
worker. Standard library only; the supervisor imports it, and fetch.py runs
as its own process."""


import json
import os


def commit_install_metadata(directory):
    """Publish metadata after the new root is in place. Replayable until the final receipt rename."""
    receipt = os.path.join(directory, "installed.json")
    try:
        with open(receipt + ".new", encoding="utf-8") as f:
            cover = json.load(f).get("cover")
    except (ValueError, AttributeError, RecursionError) as exc:
        raise OSError("invalid staged installation receipt") from exc
    manifest = os.path.join(directory, "manifest.json")
    if os.path.isfile(manifest + ".new"):
        os.replace(manifest + ".new", manifest)
    for ext in ("png", "jpg"):
        name = f"cover.{ext}"
        path = os.path.join(directory, name)
        if name == cover:
            staged = os.path.join(directory, f"cover.new.{ext}")
            if os.path.isfile(staged):
                os.replace(staged, path)
        else:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
    os.replace(receipt + ".new", receipt)


class Fail(Exception):
    def __init__(self, kind, detail, keep_part=False, **extra):
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.keep_part = keep_part
        self.extra = extra
