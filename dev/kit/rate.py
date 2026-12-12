"""Edit an optional content declaration for one game in the root catalog."""

import json
from pathlib import Path
import stat
import tempfile

from cli_common import Fail, say
from runner import manifest, oars
from . import catalog

# Examples follow the OARS questionnaire. Some attributes use fewer levels.
# https://hughsie.github.io/oars/generate.html
_CONFLICT = "mild = danger, moderate = fighting, intense = graphic violence"
_SUBSTANCE = "mild = mentioned, moderate = consumed"
GUIDE = {
    "violence-cartoon": _CONFLICT,
    "violence-fantasy": _CONFLICT,
    "violence-realistic": _CONFLICT,
    "violence-bloodshed": "mild = stylized blood, moderate = realistic blood, intense = mutilation",
    "violence-sexual": "intense = sexual assault",
    "violence-desecration": "mild = visible, moderate = exposed outdoors, intense = graphic desecration",
    "violence-slavery": "mild = historical, moderate = present day, intense = graphic present-day scenes",
    "drugs-alcohol": _SUBSTANCE,
    "drugs-narcotics": _SUBSTANCE,
    "drugs-tobacco": _SUBSTANCE,
    "sex-nudity": "mild = brief artistic scenes, moderate = sustained, intense = explicit",
    "sex-themes": "mild = suggestive, moderate = sexual references, intense = graphic sex",
    "language-profanity": "mild = occasional, moderate = stronger, intense = frequent or very strong",
    "language-humor": "mild = slapstick, moderate = crude, intense = adult jokes",
    "language-discrimination": "mild = stereotyping, moderate = targeted insults, intense = overt persecution",
    "social-chat": "mild = online play without chat, moderate = moderated chat, intense = unrestricted chat",
    "social-info": "mild = online services, moderate = anonymous diagnostics, intense = identifiable data",
    "social-audio": "moderate = monitored calls, intense = unrestricted calls",
    "social-location": "intense = players can share their physical location",
    "social-contacts": "intense = players can share email addresses or social handles",
    "money-purchasing": "mild = donations, intense = purchases with real money",
    "money-advertising": "mild = product placement, moderate = brand names, intense = direct sales pitches",
    "money-gambling": "mild = tokens, moderate = fictional currency, intense = real money",
}


def questionnaire(slug, entry):
    try:
        oars.validate(slug, entry)
    except ValueError as error:
        say(str(error))
        say("The current declaration is invalid. Start over and replace it only if you confirm.")
        previous = {}
    else:
        previous = entry.get("content_rating", {}).get(oars.VERSION, {})
    say(f"Content for {slug} ({oars.VERSION}). Include features players can turn on.")
    say("Choose none if absent, unknown if unsure, or mild, moderate or intense as shown.")
    say("Press Enter to keep the bracketed choice or type q to cancel.")
    answers = {}
    for key, label in oars.LABELS.items():
        default = previous.get(key, "none")
        say(f"\n{label} ({key})\n  {GUIDE[key]}")
        while True:
            value = input(f"  Choice [{default}] ").strip().lower() or default
            if value == "q":
                return None
            if value in oars.VALUES:
                break
            say(f"Choose one of {', '.join(oars.VALUES)}.")
        if value != "none":
            answers[key] = value

    if answers:
        say(f"\nContent for {slug}")
        for key, value in answers.items():
            say(f"  {oars.LABELS[key]} — {value.title()}")
        say("All other categories will be marked as none.")
    else:
        say(f"\nThis declares that no content categories apply to {slug}.")
    if input("Write this declaration to couchmix.json? [y/N] ").strip().lower() in ("y", "yes"):
        return {oars.VERSION: answers}
    return None


def edit(start, game):
    start = Path(start).resolve()
    repo = catalog.locate(start)
    path = repo / "couchmix.json"
    original = catalog.read_bytes(repo)
    try:
        games = manifest.games(original)
        document = manifest.loads(original)
    except manifest.Refused as error:
        raise Fail(str(error)) from error
    # Preserve root metadata, original spelling of slugs and all sibling games.
    slug = catalog.choose(start, game, repo, games)
    entry = next(entry for name, entry in document["games"].items() if name.lower() == slug)
    try:
        result = questionnaire(slug, entry)
    except EOFError:
        result = None
    if result is None:
        say("Cancelled. No changes written.")
        return
    entry["content_rating"] = result
    data = (json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    if len(data) > manifest.MANIFEST_MAX:
        # A compact catalog close to the limit may have no room for indentation.
        data = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(data) > manifest.MANIFEST_MAX:
        raise Fail("The edited couchmix.json exceeds 64 KiB. No changes written.")
    temp = tempfile.NamedTemporaryFile(dir=repo, prefix=".couchmix.", delete=False)
    staged = Path(temp.name)
    try:
        with temp:
            temp.write(data)
        staged.chmod(stat.S_IMODE(path.stat().st_mode))
        if catalog.read_bytes(repo) != original:
            raise Fail("couchmix.json changed. Run couchmix rate again.")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)
    say(f"Updated content for {slug} in couchmix.json.")
