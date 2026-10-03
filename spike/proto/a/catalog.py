"""The slice's twelve covers and what the game page says about them.

The supervisor's records have names but no art or description, so every
game it lists borrows one of these entries (picked by a hash of its id, so
it keeps the same one), and when it lists fewer than twelve the rest of the
grid shows the leftover entries as samples. Covers are covers/<slug>.webp,
made by make_covers.py.

A game page is the entry's blurb plus the shared sections below: about 300
words in all, which is what the milestone's text check reads at TV
distance.
"""

ENTRIES = [
    ("starfield-racer", "Starfield Racer", "Racing · 1-2 players",
     "Race a light bike down a highway that runs straight into the sunset. Every lap the "
     "road gets narrower, the music gets louder and the sun sinks a little lower. Clean "
     "lines through the corners fill your boost meter; touching the barrier empties it. "
     "Twelve tracks, a ghost of your best lap, and a split screen for two."),
    ("lantern-keep", "Lantern Keep", "Adventure · 1-2 players",
     "Every lamp in the old keep has gone out, and something in the cellars likes it that "
     "way. Carry your lantern from tower to tower, relight the beacons and work out who "
     "put them out. A second player can join as the keep's cat, who sees in the dark and "
     "fits through the gaps in the walls."),
    ("blocks-party", "Blocks Party", "Puzzle · 1-4 players",
     "Falling blocks for up to four people on one screen. Clear lines to send junk rows "
     "to everyone else, or team up and share one tall well. Rounds are three minutes "
     "long, so there is always time for one more, and a handicap setting lets a beginner "
     "play against someone who has been stacking blocks for years."),
    ("neon-drift", "Neon Drift", "Racing · 1-2 players",
     "Night races on wet city streets where the only rule is to keep the car sideways. "
     "Chain drifts together to light up the track behind you, and use the light to "
     "blind the driver chasing you. Win a race to unlock a new district; lose one and "
     "the rain gets heavier and the corners get tighter."),
    ("probe", "Probe", "Exploration · 1 player",
     "Pilot a small survey probe around a ringed planet nobody has mapped. Fuel is "
     "short, the rings are crowded and every moon has a different gravity. Bring back "
     "enough data and the next mission goes further out, with a bigger tank and a "
     "better camera, towards the gas giants at the edge of the system."),
    ("tidepool", "Tidepool", "Relaxing · 1 player",
     "Look after a rock pool between tides. Move stones, plant weed and see what the sea "
     "brings in overnight. There is no score and no way to lose; the pool just gets "
     "busier the longer you care for it. Crabs move in, anemones open, and once in a "
     "while something very strange arrives with the morning tide."),
    ("moss-and-mortar", "Moss & Mortar", "Building · 1-2 players",
     "Build a village on the hills one stone at a time. Walls that face the wind last "
     "longer, moss holds the roofs together, and the villagers will tell you, loudly, "
     "when you put the well in the wrong place. A second player can quarry and haul "
     "stone while the first one builds."),
    ("paper-kites", "Paper Kites", "Co-op · 2-4 players",
     "Fly paper kites over a coast at sunset, each player holding one string. Catch the "
     "updrafts, dodge the gulls and loop around each other to braid the tails together "
     "for bonus height. The wind changes every evening, and the lighthouse keeper keeps "
     "a record of the highest kite anyone has flown."),
    ("hollow-pines", "Hollow Pines", "Stealth · 1 player",
     "A forest where the fog never lifts and the trees are taller than they should be. "
     "Find your way home by sound alone: water to the north, wind chimes to the east, "
     "and something heavy moving between them. Play it with headphones if you can, and "
     "with the lights off if you dare."),
    ("deep-signal", "Deep Signal", "Puzzle · 1 player",
     "A radio telescope picks up a signal that repeats every eleven minutes. Tune the "
     "dishes, filter out the noise and decode it piece by piece before the source "
     "drops below the horizon. Each night the sky turns a little further, and each "
     "night the message says something new."),
    ("sunny-side-golf", "Sunny Side Golf", "Sports · 1-4 players",
     "Mini golf on a course built across a cliff top. Wind matters, the windmill is "
     "unfair, and hole fourteen is famous for a reason. Pass the controller or give "
     "everyone their own, pick nine holes or all eighteen, and settle arguments with "
     "the replay of every shot."),
    ("comet-kitchen", "Comet Kitchen", "Co-op · 2-4 players",
     "Run a diner on the tail of a comet. Orders come in from passing ships, the "
     "kitchen tilts with every course correction, and the fridge is on the other side "
     "of an airlock. Cook together, shout at each other, and try not to serve a "
     "hungry admiral a burnt pancake."),
]

SECTIONS = [
    ("Controls",
     "Move with the left stick or the d-pad. A jumps, picks things up and confirms "
     "choices; B cancels or drops what you are holding. X and Y are the game's two "
     "actions, shown at the bottom of the screen whenever they do something new. Press "
     "Home at any time to pause and open the console menu. Hold B to skip a scene you "
     "have already seen."),
    ("Saving",
     "The game saves by itself at checkpoints and whenever you quit to the library, so "
     "you can stop in the middle of a level and pick up from the same spot next time. "
     "Each console keeps one save per game. Clearing it from the game's page starts "
     "the story over without removing anything else."),
    ("Playing together",
     "Every controller that is switched on gets a player number, shown on its lights. "
     "Players can drop in and out between rounds; the game pauses if a controller "
     "disconnects in the middle of one, and carries on once it is back. Up to four can "
     "play at once."),
    ("Settings",
     "Text size, subtitles and the colour-blind palettes are in the game's own options, "
     "under Start. The console keeps them with your save, so whoever plays next finds "
     "them as you left them."),
    ("Network",
     "This game doesn't use the internet. Everything it needs came in the cartridge, so "
     "it plays the same with the network unplugged, and nothing you do in it leaves "
     "the console."),
]


def page_words(i):
    """How many words entry i's game page shows."""
    text = ENTRIES[i][3] + " " + " ".join(h + " " + b for h, b in SECTIONS)
    return len(text.split())
