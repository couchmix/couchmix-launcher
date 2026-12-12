"""Offline OARS 1.1 vocabulary for the console and developer kit.

https://github.com/hughsie/oars/blob/master/specification/oars-1.1.md
Include money-advertising for compatibility with the official generator.
"""

VERSION = "oars-1.1"
VALUES = ("none", "mild", "moderate", "intense", "unknown")
# Labels are also the order used in Game info, approval and the questionnaire.
LABELS = {
    "violence-cartoon": "Cartoon violence",
    "violence-fantasy": "Fantasy violence",
    "violence-realistic": "Realistic violence",
    "violence-bloodshed": "Blood and gore",
    "violence-sexual": "Sexual violence",
    "violence-desecration": "Human remains",
    "violence-slavery": "Slavery",
    "drugs-alcohol": "Alcohol",
    "drugs-narcotics": "Illegal drugs",
    "drugs-tobacco": "Tobacco",
    "sex-nudity": "Nudity",
    "sex-themes": "Sexual themes",
    "language-profanity": "Swearing",
    "language-humor": "Humor",
    "language-discrimination": "Discrimination",
    "social-chat": "Online play and text chat",
    "social-info": "Information sharing",
    "social-audio": "Voice or video chat",
    "social-location": "Location sharing",
    "social-contacts": "Sharing contact details",
    "money-purchasing": "Purchases and donations",
    "money-advertising": "Advertising",
    "money-gambling": "Gambling",
}


def validate(slug, entry):
    """Reject authoring mistakes in the CLI only. Existing games remain playable."""
    if "content_rating" not in entry:
        return
    path = f"games.{slug}.content_rating"
    rating = entry["content_rating"]
    if not isinstance(rating, dict) or not rating:
        raise ValueError(f"{path} must be an object containing {VERSION}")
    for version, attributes in rating.items():
        if version != VERSION:
            raise ValueError(f"{path}.{version} is unsupported. Use {VERSION}.")
        if not isinstance(attributes, dict):
            raise ValueError(f"{path}.{version} must be an object")
        for key, value in attributes.items():
            field = f"{path}.{version}.{key}"
            if key not in LABELS:
                raise ValueError(f"{field} is an unknown content attribute")
            if value not in VALUES:
                raise ValueError(f"{field} must be one of {', '.join(VALUES)}")


def declaration(entry):
    """Preserve flat declarations, including future IDs, without copying nested junk.

    None means absent. An invalid object, even explicit null, stays incomplete.
    """
    if "content_rating" not in entry:
        return None
    rating = entry["content_rating"]
    if not isinstance(rating, dict):
        return {}
    return {
        version: {key: value if isinstance(value, str) else None for key, value in attributes.items()}
        if isinstance(attributes, dict) else None
        for version, attributes in rating.items()
    }


def notes(rating):
    """Only display known labels and intensities, even from future declarations."""
    content, interactive = [], []
    status = "Content information unavailable"
    if rating is not None:
        attributes = rating.get(VERSION)
        incomplete = len(rating) != 1 or not isinstance(attributes, dict)
        if isinstance(attributes, dict):
            incomplete |= bool(attributes.keys() - LABELS.keys())
            for key, label in LABELS.items():
                value = attributes.get(key, "none")
                if value not in VALUES:
                    incomplete = True
                elif value != "none":
                    group = interactive if key.startswith(("money-", "social-")) else content
                    group.append(f"{label} — {value.title()}")
        if incomplete:
            status = "Incomplete content information"
        elif content or interactive:
            status = ""
        else:
            status = "No applicable content reported"
    return {"status": status, "content": content, "interactive": interactive}
