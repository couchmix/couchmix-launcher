# Making games for Couchmix

In Settings, enable Developer mode on the console. From a computer with the Couchmix CLI installed, run these commands and approve the pairing request on the TV.

```sh
couchmix pair --console couchmix-h7.local
couchmix new couch-pong
cd couch-pong
couchmix check
couchmix dev
```

The default project is the same LÖVE game shipped on the console. Choose `--template godot`, `web`, or `native` for another starting point. The native target runs Linux x86_64 executables and scripts. Compiled games need a compatible binary and its dependencies. LÖVE, HTML and Godot source projects can run directly.

## Launch actions

Put a standard itch.io launch manifest named `.itch.toml` at the root of your game. For an exported Linux game it can look like this.

```toml
[[actions]]
name = "play"
platform = "linux"
path = "bin/couch-pong"
args = ["--fullscreen"]
```

Couchmix prefers a Linux-compatible action named `play`, then the first compatible action. Use paths relative to the install directory. The console handles Linux executables and scripts, LÖVE folders and archives, Godot projects and packs, and HTML pages. Use Steam for Windows games. Linux ignores Windows prerequisites. Launch targets must stay within the game directory.

With no manifest, Couchmix looks for a Godot project or pack, a LÖVE project or archive, an `index.html`, or a Linux executable. Use a manifest to choose explicitly when your project has several entry points. A source file such as `main.lua` works because Couchmix supplies its runtime. For itch app users, export a Linux executable and point the play action at that executable.

## On the TV

`couchmix dev` watches the project, sends changes over SSH, and relaunches. `couchmix run` does this once. `couchmix push` keeps a game in the library. Use the Game info screen to uninstall a pushed game. Add `cover.png` or `cover.jpg` at the project root. Couchmix derives the display name from the folder, or uses the optional `name` in the laptop's `couchmix-dev.json`. Use that file for a build command, custom watch patterns or a console override.

Development games live under `~/couchmix/dev/<slug>/` on the console. Built-in games live under `/usr/share/couchmix/games/`. For local games, write configuration and saves under the supplied HOME and XDG directories. Couchmix stores those files under `~/couchmix/saves/<profile>/<source>/<id>/`. Each profile has its own playtime and recent games. Steam handles its own accounts, game files and Steam Cloud.

Use `couchmix logs`, `couchmix screenshot`, `couchmix input` and `couchmix stats` during playtesting. CPU and memory come from the game's systemd cgroup. Frame data comes from gamescope when available. Home returns to the launcher. Resume restores the game.
