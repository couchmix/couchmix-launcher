#!/usr/bin/python3
"""Exercise a pre-account game history and profile across A -> B -> A."""
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, "/opt/couchmix/console")
from library.store import Store

home = Path.home() / "couchmix"
creating = sys.argv[1:] == ["seed"]
if creating:
    meta = home / "meta"
    meta.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(meta / "library.sqlite3") as db:
        db.executescript("""
            CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, avatar INTEGER NOT NULL, created REAL NOT NULL);
            INSERT INTO profiles VALUES('legacy','Original player',0,0);
            CREATE TABLE current(slot INTEGER PRIMARY KEY CHECK(slot=1), profile TEXT NOT NULL);
            INSERT INTO current VALUES(1,'legacy');
        """)
        db.execute("""CREATE TABLE history(profile TEXT, game TEXT, last_played REAL, playtime_s REAL,
                      play_count INTEGER, save_cleared_at REAL, PRIMARY KEY(profile,game))""")
        db.execute("INSERT INTO history VALUES('legacy','test-cart',12,37,2,NULL)")

store = Store(home)
try:
    if creating:
        made = store.profile_command("add_profile", {"name": "Saved player", "avatar": 1}, False)
        if "id" not in made:
            sys.exit(f"could not create test profile: {made}")
    records = [row for row in store.profiles() if row["name"] == "Saved player"]
    history = tuple(store.db.execute("SELECT profile,game,playtime_s,play_count FROM history "
                                     "WHERE game='test-cart'").fetchone())
    if len(records) != 1 or history != ("legacy", "test-cart", 37, 2):
        sys.exit("profile or migrated game history did not survive the slot switch")
    print(json.dumps([records[0]["id"], history]))
finally:
    store.close()
