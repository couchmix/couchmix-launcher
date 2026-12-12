import os
import json


def make(d, color):
    """The project's sources, in d (couchmix-dev init writes the rest)."""
    os.makedirs(os.path.join(d, "src"), exist_ok=True)
    with open(os.path.join(d, "build.py"), "w") as f:
        f.write("")
    set_color(d, color)


def set_color(d, color):
    with open(os.path.join(d, "src", "game.cfg"), "w") as f:
        f.write(f"# The scratch game\ncolor = {color}\n")


def config(d):
    with open(os.path.join(d, "couchmix-dev.json")) as f:
        return json.load(f)
