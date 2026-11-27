"""Narrow CLI bridge invoked by AI agents inside a Couchmix game workspace.

`couchmix-verify` (the wrapper on the agent's PATH) runs
`python3 -m studio.cli verify "${1:-$PWD}"`: it prints a report the agent
can act on and exits 0 when the game is ready, 1 when it isn't.
"""

import argparse
import json
import os
import shutil
import sys
import tempfile

CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE_DIR not in sys.path:
    sys.path.insert(0, CONSOLE_DIR)

from studio import verify  # noqa: E402


def main(argv=None):
    p = argparse.ArgumentParser(prog="couchmix-studio-tool",
                                description="Workspace pack, verify, and Toybox helper for AI agents.")
    sub = p.add_subparsers(dest="cmd", required=True)

    pv = sub.add_parser("verify", help="Check, parse, pack, validate and boot-test the workspace's game.")
    pv.add_argument("workspace", default=".", nargs="?")
    pv.add_argument("-o", "--output", default=None, help="Output .cmx path (defaults to a temp file)")
    boot = pv.add_mutually_exclusive_group()
    boot.add_argument("--sandbox", action="store_true",
                      help="Require the sandboxed boot test (fail when the runtime isn't installed)")
    boot.add_argument("--no-boot", action="store_true", help="Skip the sandboxed boot test")
    pv.add_argument("--json", action="store_true", help="Print the report as JSON")

    pp = sub.add_parser("pack", help="Pack workspace into a source-included .cmx cartridge.")
    pp.add_argument("workspace", default=".", nargs="?")
    pp.add_argument("-o", "--output", required=True)

    sub.add_parser("toybox", help="Print the Console Toybox manifest JSON.")

    args = p.parse_args(argv)
    if args.cmd == "toybox":
        mpath = os.path.join(CONSOLE_DIR, "toybox", "manifest.json")
        if os.path.isfile(mpath):
            with open(mpath, "r", encoding="utf-8") as f:
                print(f.read())
            return 0
        print(json.dumps({"error": "toybox_missing"}), file=sys.stderr)
        return 1

    if args.cmd == "pack":
        try:
            res = verify.pack_source_cart(args.workspace, args.output)
        except Exception as e:  # noqa: BLE001 - an error the agent can act on, not a traceback
            print(f"couchmix-studio-tool pack: FAILED: {e}", file=sys.stderr)
            return 1
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "verify":
        out = args.output
        cleanup = None
        if not out:
            cleanup = tempfile.mkdtemp(prefix="cmx-cli-vfy-")
            out = os.path.join(cleanup, "check.cmx")
        mode = "require" if args.sandbox else ("off" if args.no_boot else "auto")
        try:
            rep = verify.verify_workspace(os.path.abspath(args.workspace), out, run_sandbox=mode)
            if cleanup and not args.output:
                rep["cart_path"] = None  # it's about to go
            print(json.dumps(rep, indent=2) if args.json else verify.format_report(rep))
            return 0 if rep["ok"] else 1
        finally:
            if cleanup:
                shutil.rmtree(cleanup, ignore_errors=True)
    return 2


if __name__ == "__main__":
    sys.exit(main())
