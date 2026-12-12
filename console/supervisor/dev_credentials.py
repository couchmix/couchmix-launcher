"""Check a development grant against the same file OpenSSH reads.

Each approval creates a fresh random id in the forced command. Removing
the line invalidates even an already connected client. Re-pairing the
same public key after revocation never restores that client's id.
"""
import base64
import os
from pathlib import Path
import re
import stat


# Keep in sync with system/couchmix_system/devhelper.py, which is also
# installed standalone as a root helper. Never match text in a comment.
COMMAND = b'restrict,command="/usr/bin/env -i /usr/bin/python3 -I couchmix-console/supervisor/dev_agent.py '
ED25519 = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"


def authorized(home, credential):
    """Recheck the on-disk credential on every operation, failing closed."""
    if not isinstance(credential, str) or not re.fullmatch(r"[0-9a-f]{64}", credential):
        return False
    prefix = COMMAND + credential.encode() + b'" ssh-ed25519 '
    try:
        fd = os.open(Path(home) / ".ssh" / "authorized_keys", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as keys:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            for line in keys:
                line = line.lstrip()
                if line.startswith(prefix):
                    fields = line[len(prefix):].split(None, 1)
                    if fields and len(fields[0]) == 68:
                        blob = base64.b64decode(fields[0], validate=True)
                        if len(blob) == len(ED25519) + 32 and blob.startswith(ED25519):
                            return True
    except (OSError, ValueError):
        pass
    return False
