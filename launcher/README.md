# Couchmix Launcher UI

Qt Quick renders the RoomGlass interface. The Python backend handles controller input, library and Steam sessions, profiles, device setup and USB installation. The normal first-run path goes through pairing, optional TV and Wi-Fi steps, Steam sign-in and the profile form. A live USB with an eligible installation target offers installation first.

Run `./test launcher` at the repository root. The Qt integration tests use PySide6 and the offscreen software renderer. The console's systemd user service starts the launcher in the labwc session.
