#!/usr/bin/env python3
"""Rebuild couchmix new's starter cart (kit/starter/cart/bin/game) and audit it.

Run it after changing kit/starter/src/ or the flags in kit/starter/build.py,
and commit the cart and its .build-stamp with them: tests/test_new.py checks
that the stamp matches the sources. It builds in a container (Podman or
Docker), the same way a developer's build.py does without a cross compiler,
so the cart doesn't depend on this computer's toolchain.
"""
import json
from pathlib import Path
import subprocess
import sys

DEV = Path(__file__).resolve().parent
STARTER = DEV / "kit" / "starter"


def main():
    r = subprocess.run([sys.executable, str(STARTER / "build.py"), "--force", "--with", "container"])
    if r.returncode != 0:
        return r.returncode
    sys.path[:0] = [str(DEV), str(DEV.parent / "console")]
    from kit import audit
    print(json.dumps(audit.audit_tree(STARTER / "cart"), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
