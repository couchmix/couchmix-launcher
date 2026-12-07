"""Couch-friendly free Steam games. Artwork stays on Valve's CDN until requested."""

# appid, title, couch players, controller support, short description
FREE = (
    ("291550", "Brawlhalla", 4, "partial", "Pick a fighter and knock your friends off the platform."),
    ("312990", "The Expendabros", 4, "full", "Rescue your squad and blast through ten side-scrolling missions."),
    ("1572920", "SuperTux", 1, "full", "Run and jump across icy islands as Tux the penguin."),
)


def cover_url(appid, image="library_600x900_2x.jpg"):
    return f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/{image}"


def discovery():
    games = []
    for appid, title, players, controller, description in FREE:
        games.append(dict(id=f"steam:{appid}", source="steam", title=title, name=title, kind="game",
                          state="store", players=players, controller_support=controller,
                          description=description, store_url=f"https://store.steampowered.com/app/{appid}/",
                          cover_url=cover_url(appid, "header.jpg" if appid == "312990" else "library_600x900_2x.jpg"),
                          size=0, pinned=False, install_dir="", download_bytes=0, download_total=0,
                          deck_rating=None, progress=None, update_needed=False, fully_installed=False))
    return games
