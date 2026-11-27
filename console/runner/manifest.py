"""The Godot cartridge format shared by the packer, installer and runner."""

import json
import os

from runner import renderer as _renderer

FORMAT = 1
RUNTIME = "couchmix-godot"
ADAPTER = "godot-4"
PAYLOAD_MAX = 1024 << 20
RUNTIMES_DIR = "/usr/lib/couchmix/runtimes"
JAIL_RUNTIMES = "/run/couchmix/runtimes"
MiB = 1 << 20
SAVE_DEFAULT = 64 * MiB
SAVE_CAP = 256 * MiB
SAVE_FILES_CAP = 10000
MANIFEST_MAX = 64 * 1024


class Refused(Exception):
    """A cart this console can't run, with the reason the library records
    and a sentence for the game page."""

    def __init__(self, reason, detail):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _no_dup_keys(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise Refused("manifest_damaged", f"manifest.json has the key {k[:64]!r} twice")
        seen.add(k)
    return dict(pairs)


def loads(data):
    """manifest.json's bytes as a dict, or Refused."""
    if len(data) > MANIFEST_MAX:
        raise Refused("manifest_damaged", f"manifest.json is over {MANIFEST_MAX >> 10} KiB")
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_no_dup_keys)
    except (UnicodeDecodeError, ValueError):
        raise Refused("manifest_damaged", "manifest.json isn't JSON") from None
    except RecursionError:
        raise Refused("manifest_damaged", "manifest.json is nested too deeply") from None
    if not isinstance(obj, dict):
        raise Refused("manifest_damaged", "manifest.json isn't a JSON object")
    return obj


def path_inside(s):
    """A relative path inside the tree: no leading /, no empty, . or ..
    component."""
    if not isinstance(s, str) or not s or s.startswith("/") or "\0" in s:
        return False
    return all(part not in ("", ".", "..") for part in s.split("/"))


def _whole(v):
    return isinstance(v, int) and not isinstance(v, bool) or isinstance(v, float) and v.is_integer()


class Manifest:
    """What the runner needs from a manifest, checked."""

    def __init__(self, obj):
        fmt = obj.get("couchmix")
        if isinstance(fmt, bool) or not isinstance(fmt, (int, float)):
            raise Refused("manifest_damaged", "manifest.json has no \"couchmix\" format number")
        if fmt != FORMAT:
            raise Refused("format_unsupported", f"made for cart format {fmt}; this console plays format {FORMAT}")
        self.raw = obj
        name = obj.get("name")
        self.name = name if isinstance(name, str) else None

        self.runtime = obj.get("runtime")
        if self.runtime != RUNTIME:
            raise Refused("runtime_unsupported", f"this console requires runtime {RUNTIME}")
        if "exec" in obj:
            raise Refused("bad_exec", "a Godot cart cannot specify a program")
        if obj.get("env", {}) != {}:
            raise Refused("bad_env", "a Godot cart cannot set environment variables")
        if obj.get("net") not in (None, {}, {"endpoints": []}):
            raise Refused("manifest_damaged", "Godot carts run offline")
        if obj.get("keymap") is not None:
            raise Refused("manifest_damaged", "Godot carts do not use keymap presets")
        self.adapter = obj.get("adapter")
        if self.adapter != ADAPTER:
            raise Refused("runtime_unsupported", f"this console requires adapter {ADAPTER}")
        self.payload = obj.get("payload")
        if (not path_inside(self.payload) or not self.payload.startswith("payload/")
                or not self.payload.lower().endswith((".pck", ".zip"))):
            raise Refused("bad_exec", "a Godot cart needs a .pck or .zip file under payload/")
        self.is_source_zip = self.payload.lower().endswith(".zip")

        save = obj.get("save", {})
        if not isinstance(save, dict):
            raise Refused("manifest_damaged", "\"save\" isn't an object")
        mb = save.get("max_bytes", SAVE_DEFAULT)
        if not _whole(mb) or mb < 0:
            raise Refused("manifest_damaged", "\"save\".\"max_bytes\" isn't a whole number of bytes")
        if mb > SAVE_CAP:
            raise Refused("save_too_large",
                          f"wants {mb / MiB:.0f} MiB of saves; this console allows {SAVE_CAP // MiB} MiB")
        self.save_max = int(mb)

        # A 4K TV is a 1920x1080 screen to a game: the shim hides its
        # scale (COUCHMIX_HIDE_SCALE, jail.py). With this, nothing is
        # hidden, and a game that draws at its window's size in pixels
        # draws at the TV's.
        native = obj.get("native_scale", False)
        if not isinstance(native, bool):
            raise Refused("manifest_damaged", "\"native_scale\" isn't true or false")
        self.native_scale = native

        # The renderer the cart asks for (runner/renderer.py): a request the
        # console grants up to what the board allows. None: the board's
        # default. Anything but a preset's name is refused, as "native_scale".
        r = obj.get("renderer")
        self.renderer = None if r is None else _renderer.normalize(r)
        if r is not None and self.renderer is None:
            raise Refused("manifest_damaged",
                          "\"renderer\" isn't \"compatibility\", \"mobile\" or \"forward_plus\"")

    def check_files(self, files):
        """Check the allowed archive contents in both packed and unpacked carts."""
        cover = self.raw.get("cover")
        total = 0
        found = False
        for rel, size in files:
            if rel == self.payload:
                found = True
                if not size:
                    raise Refused("bad_exec", f"the payload {rel} is empty")
            if rel.startswith("payload/"):
                total += size
            elif rel != "manifest.json" and rel != cover:
                raise Refused("bad_tree", f"{rel} is outside the cart's payload")
        if not found:
            raise Refused("bad_exec", f"the payload {self.payload} is missing")
        if total > PAYLOAD_MAX:
            raise Refused("file_too_large", f"payload exceeds the {RUNTIME} size cap")
        return total

    def host_exec(self, renderer=None):
        """The adapter's command in the jail; renderer, a preset the jail
        chose (runner/renderer.py), becomes its --renderer."""
        cmd = [os.path.join(JAIL_RUNTIMES, RUNTIME), "--adapter", self.adapter, "/app/" + self.payload]
        if renderer is not None:
            cmd += ["--renderer", renderer]
        return cmd
