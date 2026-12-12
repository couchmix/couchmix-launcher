"""Public release naming and target rules shared by the CLI, CI and console."""
from urllib.parse import urlsplit

from runner.architecture import PROFILES
from .registry import github_target

# One anonymous request lists this many recent releases for both channels.
RELEASE_PAGE = 100


def _tag(release):
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if isinstance(tag, str) and 0 < len(tag) <= 257 and tag.isprintable():
        return tag
    return None


def _game_tag(tag, slug):
    if not isinstance(tag, str):
        return False
    prefix, sep, version = tag.rpartition("/")
    return (not sep or prefix == slug) and version.startswith("v") and 1 < len(version) <= 128


def assets_by_arch(release, gid, *, allow_prerelease=False):
    """Only the exact Couchmix filenames for this game, even on a dedicated tag."""
    repo, slug = github_target(gid)
    if (not _game_tag(_tag(release), slug) or release.get("draft")
            or (release.get("prerelease") and not allow_prerelease)
            or not isinstance(release.get("assets"), list)):
        return {}
    names = {f"{slug}-linux-{arch}.tar.gz": arch for arch in PROFILES}
    names[f"{slug}-web.tar.gz"] = "web"
    names[f"{slug}-html5.tar.gz"] = "web"
    assets = {}
    for asset in release["assets"]:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        url = asset.get("browser_download_url")
        if (not isinstance(name, str) or name not in names or not isinstance(url, str)
                or asset.get("state", "uploaded") != "uploaded"
                or type(asset.get("size")) is not int or asset["size"] <= 0):
            continue
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if (parsed.scheme != "https" or parsed.netloc != "github.com"
                or not parsed.path.lower().startswith("/" + repo + "/releases/download/")):
            continue
        # Prefer the canonical web filename over its alias in either upload order.
        if name != f"{slug}-html5.tar.gz" or "web" not in assets:
            assets[names[name]] = asset
    return assets
