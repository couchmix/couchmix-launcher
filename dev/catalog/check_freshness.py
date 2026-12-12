"""Manually verify what a console can read from the published URL."""

from http.client import HTTPException
import sys
import time
from urllib.request import Request, build_opener

from library import catalog
from publish import NoRedirect


def check(raw, now):
    # Validate the document first so even a clock error reports the observed age.
    generated, _ = catalog.read_snapshot(raw, 2**63 - 1)
    age = now - generated
    detail = f"generated_at={generated} age={age}s"
    if age < 0:
        raise ValueError("Future catalog generation " + detail)
    if age >= catalog.SUPPORT_TTL:
        raise ValueError("Support expired " + detail)
    return detail


def main():
    try:
        request = Request(catalog.URL, headers={"User-Agent": "Couchmix-Catalog"})
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            raw = response.read(catalog.MAX_BYTES + 1)
        print(catalog.URL, check(raw, int(time.time())))
    except (OSError, HTTPException, ValueError) as exc:
        print(f"{catalog.URL}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
