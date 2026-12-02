"""GitHub source shared by the kit builder and its two installer templates."""
from pathlib import Path
import re

DEFAULT_REPOSITORY = "couchmix/couchmix-launcher"


def repository_name(value):
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", value)
            or value.partition("/")[2] in (".", "..")):
        raise ValueError("release repository must be a GitHub OWNER/REPO")
    return value


def image_repository(repository):
    owner = repository_name(repository).split("/", 1)[0].lower()
    return f"ghcr.io/{owner}/dev-console"


def installer_bytes(name, tag, digest, repository):
    template = Path(__file__).with_name(name).read_text(encoding="utf-8")
    return (template.replace("@COUCHMIX_TAG@", tag)
            .replace("@COUCHMIX_SHA256@", digest)
            .replace("@COUCHMIX_REPOSITORY@", repository_name(repository))).encode("utf-8")
