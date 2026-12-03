"""Local development tasks that can run in a cancellable child process."""
import json
import sys


def main():
    from sdk import toolchain

    operation = sys.argv[2]
    args = json.loads(sys.argv[3])
    try:
        if operation == "sdk":
            result = toolchain.build_environment()
        elif operation == "audit-tree":
            result = toolchain.audit_tree(**args)
        elif operation == "audit-archive":
            result = toolchain.audit_archive(**args)
        elif operation == "pack":
            from runner import pack
            hashes = pack.PackHashes() if args.pop("include_hashes") else None
            pack.pack(**args, hashes=hashes)
            result = vars(hashes) if hashes is not None else None
        else:
            raise ValueError(f"unknown build task {operation}")
    except Exception as error:
        sys.exit(str(error))
    print(json.dumps(result))
