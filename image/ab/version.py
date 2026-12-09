"""Give tagged releases and development images monotonically ordered SemVer IDs."""
import re
import subprocess

VERSION = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-(beta|rc)\.(0|[1-9][0-9]*))?")


def version():
    tags = subprocess.check_output(["git", "tag", "--points-at", "HEAD"], text=True).splitlines()
    exact = sorted(t for t in tags if VERSION.fullmatch(t))
    if len(exact) == 1:
        return exact[0][1:]
    if exact:
        raise ValueError("multiple release tags at this commit; supply COUCHMIX_AB_VERSION")
    describe = subprocess.run(["git", "describe", "--tags", "--match", "v[0-9]*", "--exclude", "*-*",
                               "--abbrev=0"], capture_output=True, text=True)
    tag = describe.stdout.strip()
    if describe.returncode == 0 and (match := VERSION.fullmatch(tag)):
        next_version = f"{match[1]}.{match[2]}.{int(match[3]) + 1}"
        commits = tag + "..HEAD"
    else:
        next_version, commits = "0.0.0", "HEAD"
    count = subprocess.check_output(["git", "rev-list", "--count", commits], text=True).strip()
    # A numeric prerelease identifier sorts before beta and rc in SemVer.
    return f"{next_version}-0.dev.{count}"


if __name__ == "__main__":
    print(version())
