# Developing games for Couchmix

The CLI syncs a game folder over SSH to your H7. LÖVE, Godot 4 and HTML5 source projects run with the engines installed on the console. Native games need a Linux x86_64 executable and any libraries the image does not provide.

## Install and pair

Download the release installer and run `sh install.sh` on macOS or Linux or `. ./install.ps1` in PowerShell. The installer adds `couchmix` to PATH and configures shell completion. From a checkout, run `dev/couchmix-dev` directly with Python 3.11 or later.

On the console, open Developer mode in Settings. On the laptop, run `couchmix find` followed by `couchmix pair`. Match the code shown on the TV, then select Allow. Alternatively, after flashing the USB drive, mount its EFI partition and run `couchmix prepare-usb` to seed the pairing key before first boot. Use `--wifi SSID` to seed Wi-Fi too. The original `prepare-card` command works with the same USB drive.

## Start a game

```sh
couchmix new my-game
cd my-game
couchmix check
couchmix dev
```

The default template is Star Haul, the console's built-in multiplayer LÖVE game. Join with A and steer with the left stick or D-pad. Collect ten crystals to win. The keyboard can join with Enter and steer with the arrow keys. For another engine use `couchmix new my-game --template godot`, `--template web` or `--template native`.

An existing project can use a standard itch launch action in a file named `.itch.toml`. For example, a Linux executable in a subdirectory can declare its default arguments.

```toml
[[actions]]
name = "play"
path = "bin/my-game"
platform = "linux"
args = ["--fullscreen"]
```

Couchmix can also launch `main.lua`, a LÖVE archive, a Godot project or main pack, or `index.html` directly. When the manifest is absent, `check` tries to find the entry point automatically. To publish a source project to the itch desktop app with an executable action, export a native game build first.

The project folder name supplies the console ID and default display title. Place `cover.png` or `cover.jpg` in that folder to set its library artwork. `couchmix init` writes a minimal laptop configuration and, if missing, generates a manifest using the detected entry point. Optional settings go in `couchmix-dev.json`.

```json
{
  "name": "Couch Pong",
  "build": "python3 build.py",
  "watch": ["src/**/*", "assets/**/*"],
  "console": "couchmix@couchmix-h7.local"
}
```

The build runs on the laptop. Its output must be part of the game folder. The CLI honors Git ignore rules and omits repository metadata and the laptop configuration from the transfer. Each sync sends changed files and atomically publishes a complete folder on the console. A failed or interrupted upload leaves the previous folder usable.

## Playtest and deploy

| Command | Result |
| --- | --- |
| `couchmix dev` | Launch and restart on edits, with a live log, performance display and keyboard controls. |
| `couchmix run` | Sync and launch once. Add `--reset-save` to start with a fresh save for the active profile. |
| `couchmix push` | Keep the game on the Home and Library shelves. Add `--launch` to play immediately. |
| `couchmix check --json` | Validate the local launch action and report the selected runtime. |
| `couchmix input --pad 1 a right:500ms` | Send controller input to the console. |
| `couchmix screenshot -o frame.png` | Capture the TV output. |
| `couchmix logs --no-follow` | Print the last run's log. The default follows new output. |
| `couchmix stats --once --json` | Report scope resource use and available gamescope frame statistics. |

Use `couchmix use` to choose among paired TVs and `couchmix forget` to remove a local pairing. `couchmix completion` generates shell completions. `couchmix upgrade` updates the installed kit and `couchmix uninstall` removes it.

## Verify the kit

```sh
./test dev
python3 dev/build-zipapp.py -o /tmp/couchmix.pyz
python3 /tmp/couchmix.pyz new /tmp/my-game
python3 /tmp/couchmix.pyz -C /tmp/my-game check
```
