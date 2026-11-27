"""Narrow CLI bridge invoked by AI agents inside a Couchmix game workspace."""

import argparse
import json
import os
import sys

CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE_DIR not in sys.path:
    sys.path.insert(0, CONSOLE_DIR)

from studio import verify  # noqa: E402


def main(argv=None):
    p = argparse.ArgumentParser(prog="couchmix-studio-tool",
                                description="Workspace pack, verify, and Toybox helper for AI agents.")
    sub = p.add_subparsers(dest="cmd", required=True)

    pv = sub.add_parser("verify", help="Run Godot 4.7 static checks, pack .cmx, and validate.")
    pv.add_argument("workspace", default=".", nargs="?")
    pv.add_argument("-o", "--output", default=None, help="Output .cmx path (defaults to temp file)")
    pv.add_argument("--sandbox", action="store_true", help="Also run sandboxed boot smoke test")

    pp = sub.add_parser("pack", help="Pack workspace into a source-included .cmx cartridge.")
    pp.add_argument("workspace", default=".", nargs="?")
    pp.add_argument("-o", "--output", required=True)

    sub.add_parser("toybox", help="Print the Console Toybox manifest JSON.")

    args = p.parse_args(argv)
    if args.cmd == "toybox":
        mpath = os.path.join(CONSOLE_DIR, "toybox", "manifest.json")
        if os.path.isfile(mpath):
            print(open(mpath, "r", encoding="utf-8").read())
            return 0
        print(json.dumps({"error": "toybox_missing"}), file=sys.stderr)
        return 1

    if args.cmd == "pack":
        res = verify.pack_source_cart(args.workspace, args.output)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "verify":
        import tempfile
        out = args.output
        cleanup = None
        if not out:
            cleanup = tempfile.mkdtemp(prefix="cmx-cli-vfy-")
            out = os.path.join(cleanup, "check.cmx")
        try:
            rep = verify.verify_workspace(args.workspace, out, run_sandbox=args.sandbox)
            print(json.dumps(rep, indent=2))
            return 0 if rep["ok"] else 1
        finally:
            if cleanup:
                import shutil
                shutil.rmtree(cleanup, ignore_errors=True)
    return 2


if __name__ == "__main__":
    sys.exit(main())
