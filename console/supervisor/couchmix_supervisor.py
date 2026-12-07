#!/usr/bin/env python3
"""Couchmix user-session supervisor. Its two Unix sockets speak newline-delimited JSON."""
import argparse
import asyncio
from contextlib import AsyncExitStack, suppress
import json
import logging
import os
from pathlib import Path
import signal
import socket
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import steam
from library.store import Store
from runner import diagnostics, runtime
from runner.manifest import resolve

INPUT_COMMANDS = {"status", "pads_ready", "set_pads", "home", "resume", "pad_lost"}
PROFILE_COMMANDS = {"profiles", "set_profile", "add_profile", "edit_profile", "delete_profile"}


def sd_notify(message):
    address = os.getenv("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode(), ("\0" + address[1:]) if address.startswith("@") else address)


def arg_parser():
    rt = Path(os.getenv("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, default=rt / "couchmix.sock")
    parser.add_argument("--input-control", type=Path, default=Path("/run/couchmix-control/couchmix.sock"))
    parser.add_argument("--data", type=Path, default=Path.home() / "couchmix")
    parser.add_argument("--builtins", type=Path, default=Path("/usr/share/couchmix/games"))
    parser.add_argument("--steam-root", type=Path, default=steam.install_root())
    parser.add_argument("--results", type=Path)
    parser.add_argument("--scope", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--focus", choices=("wlrctl", "none"), default="wlrctl")
    parser.add_argument("--bwrap", default="bwrap")
    parser.add_argument("--launch-deadline", type=float, default=30)
    return parser


def write(writer, message):
    if writer.is_closing():
        return
    if writer.transport.get_write_buffer_size() > 2 << 20:
        writer.close()
        return
    writer.write((json.dumps(message, separators=(",", ":"), allow_nan=False) + "\n").encode())


def slots_from(raw):
    if not isinstance(raw, dict) or len(raw) > 64:
        raise ValueError("Invalid controller slots.")
    slots = {}
    for key, value in raw.items():
        if (not key.isascii() or not key.isdecimal() or str(int(key)) != key or int(key) >= 64
                or not isinstance(value, str) or not 0 < len(value) <= 256):
            raise ValueError("Invalid controller slot.")
        slots[key] = {"key": value, "connected": True}
    return slots


def connected_display(drm):
    connectors = [p for p in drm.glob("card*-*/status") if "-Writeback-" not in p.parent.name]
    try:
        return not connectors or any(path.read_text().strip() == "connected" for path in connectors)
    except OSError:
        return True


class Supervisor:
    def __init__(self, args):
        self.args = args
        self.store = Store(args.data, args.builtins)
        self.results = args.results or args.data / "results"
        self.results.mkdir(parents=True, exist_ok=True)
        self.logs = self.results / "runs"
        self.clients = set()
        self.input_peers = set()
        self.lock = asyncio.Lock()
        self.stop = asyncio.Event()
        self.slots = {}
        self.later_slots = None
        self.game = None
        self.session = None
        self.steam_session = None
        self.pending_steam_tile = None
        self.from_big_picture = False
        self.last_background_mute = 0
        self.state = "idle"
        self.front_since = None
        self.last_log = None
        self.pad_deadline = 0
        self.nodes = []
        self.started = 0
        self.last_sample = 0
        self.app_seen = 0
        self.offscreen = 0
        self.raise_hold = False
        self.raise_at = None
        self.paused_during_launch = False
        self.rescan = asyncio.Event()
        self.steam_account = None
        self.save_watch = None
        self.publication_lock = self.directory_fd = None
        self.last_save_check = 0

    def broadcast(self, kind, **fields):
        message = {"event": kind, "t": time.monotonic(), **fields}
        for peer in self.clients:
            write(peer, message)
        if kind in ("state", "terminated", "rejected"):
            logging.info("%s", json.dumps(message))

    def status(self):
        session = self.session
        return {"state": self.state, "game": self.game, "profile": self.store.active,
                "preparing": bool(session and session.preparing),
                "slots": self.slots, "later_slots": self.later_slots, "steam_session": bool(self.steam_session),
                "pid": session.pid if session else None, "unit": session.unit if session else None,
                "log_path": str(session.log_path) if session else self.last_log}

    def transition(self, state):
        self.state = state
        self.broadcast("state", **self.status())

    def account_time(self):
        if self.front_since is not None:
            now = time.monotonic()
            self.store.played(self.game, now - self.front_since)
            self.front_since = now

    async def focus(self, app_id):
        if self.args.focus == "none":
            return True
        return await runtime.window("focus", app_id)

    def pads_present(self):
        for node, dev in self.nodes:
            try:
                if node.stat().st_rdev != dev:
                    return False
            except OSError:
                return False
        return True

    async def launch(self, gid):
        paused_client = self.game == "steam:client" and self.state == "paused"
        if paused_client and self.session.process.returncode is not None:
            await self.finish("exited")
            paused_client = False
        if self.game:
            if self.game == gid and self.state == "paused":
                await self.resume()
                return {}
            if not paused_client:
                raise ValueError("Close the current game before launching another.")
        if gid != "steam:client":
            data = self.store.game(gid)
            if data["source"] != "steam":
                resolve(data["install_dir"])
        if gid.startswith("steam:") and not self.steam_session:
            if not (self.args.steam_root / "ubuntu12_32/steam").is_file():
                rc, state = await runtime.tool(["env", "LC_ALL=C", "nmcli", "-t", "-f", "STATE,CONNECTIVITY", "general"])
                status, _, connectivity = state.strip().partition(":")
                if rc == 0 and (status != "connected" or connectivity in ("none", "limited", "portal")):
                    return {"ok": False, "error": "steam_offline", "reason": "steam_offline",
                            "detail": "Connect to Wi-Fi to download Steam for the first time."}
        publication = directory = None
        if gid.startswith("dev:"):
            try:
                publication, directory = self.store.hold_launch(gid)
            except BlockingIOError as exc:
                raise ValueError("A deployment is in progress.") from exc
        warm_switch = paused_client and gid.startswith("steam:")
        if warm_switch:
            # The paused client already owns its scope and controller clones.
            # Keep it resumable if Steam refuses the URI.
            await runtime.activate_steam(self.steam_session, gid.split(":")[1])
        elif paused_client:
            await self.finish("background")
        self.publication_lock, self.directory_fd = publication, directory
        self.from_big_picture = False
        self.pending_steam_tile = None
        self.game = gid
        self.started = time.monotonic()
        self.raise_hold = False
        self.raise_at = None
        self.pad_deadline = self.started + (1.5 if self.input_peers and self.slots else 0)
        if not warm_switch:
            self.nodes = []
        self.paused_during_launch = False
        self.transition("launching")
        return {"game": gid}

    async def spawn(self):
        if self.game.startswith("steam:"):
            if self.steam_session and self.steam_session.process.returncode is None:
                await runtime.activate_steam(self.steam_session, self.appid())
                self.session = self.steam_session
            else:
                self.steam_session = self.session = await runtime.start(self.game, None, None, self.logs, self.args.scope)
        else:
            root = self.store.game(self.game)["install_dir"]
            save = self.store.save_dir(self.game)
            self.session = await runtime.start(self.game, root, save, self.logs, self.args.scope,
                                               self.args.bwrap, self.store.cache_dir(self.game),
                                               alongside_steam=self.steam_session is not None)
            from runner.saves import SaveWatch
            self.save_watch = await asyncio.to_thread(SaveWatch, str(save), 1 << 30)
        self.last_log = str(self.session.log_path)
        latest = self.results / "last-run.log"
        link = latest.with_suffix(".new")
        link.unlink(missing_ok=True)
        link.symlink_to(self.session.log_path)
        link.replace(latest)
        # The active log is excluded even if a long-lived Steam session is older.
        files = sorted(self.logs.glob("*.log"))
        for file in files[:-40]:
            if file != self.session.log_path and (not self.steam_session or file != self.steam_session.log_path):
                file.unlink(missing_ok=True)
                file.with_suffix(".stats").unlink(missing_ok=True)
                file.with_suffix(".ready").unlink(missing_ok=True)
                file.with_suffix(".display").unlink(missing_ok=True)

    async def running(self):
        self.release_publication()
        self.store.played(self.game, started=True)
        self.front_since = time.monotonic()
        self.broadcast("loaded", game=self.game)
        self.transition("running")
        self.broadcast("library_changed")
        self.raise_at = time.monotonic() + (.5 if self.raise_hold else 0)

    def appid(self):
        return self.game.split(":")[1] if self.game and self.game.startswith("steam:") and self.game != "steam:client" else None

    async def home(self):
        if self.state == "launching":
            if not self.session or not self.session.steam:
                await self.quit()
                return
            self.paused_during_launch = True
        elif self.state != "running":
            return
        await self.focus("couchmix-launcher")
        self.raise_at = None
        # State change immediately stops couchmix-input from forwarding reports or rumble.
        self.account_time()
        self.front_since = None
        self.transition("paused")
        await runtime.audio(self.session, True, self.appid())
        if not self.session.steam:
            try:
                await runtime.freeze(self.session, True)
            except ValueError:
                await self.quit()
                raise

    async def resume(self):
        if self.state != "paused":
            return
        if not self.session.steam:
            await runtime.freeze(self.session, False)
        await runtime.audio(self.session, False, self.appid())
        if self.paused_during_launch:
            self.paused_during_launch = False
            self.started = time.monotonic()
            self.transition("launching")
        else:
            self.front_since = time.monotonic()
            self.transition("running")
        if self.session.steam and self.args.focus != "none":
            await runtime.mapped(self.session, self.appid())
        await self.focus(self.session.window)

    def release_publication(self):
        if self.publication_lock:
            self.publication_lock.close()
            self.publication_lock = None

    async def finish(self, reason, detail=None, *, return_to_steam=False):
        self.release_publication()
        if self.directory_fd is not None:
            os.close(self.directory_fd)
            self.directory_fd = None
        self.account_time()
        self.front_since = None
        self.broadcast("terminated", game=self.game, reason=reason, detail=detail, log_path=self.last_log)
        self.pending_steam_tile = None
        self.from_big_picture = False
        if return_to_steam and self.session.process.returncode is None:
            self.game = "steam:client"
            self.session.before_app = frozenset()
            self.rescan.set()
            if self.state == "running":
                self.front_since = time.monotonic()
                if self.args.focus != "none":
                    await runtime.tool(["/usr/games/steam", "steam://open/bigpicture"], timeout=8)
                    if await runtime.mapped(self.session):
                        await self.focus(self.session.window)
            self.transition(self.state)
            self.broadcast("library_changed")
            return
        if self.session and self.session.steam:
            if self.session.process.returncode is not None:
                self.steam_session = None
            else:
                await runtime.audio(self.session, True)
            self.rescan.set()
        self.game = self.session = self.save_watch = None
        self.raise_at = None
        self.offscreen = 0
        if self.later_slots is not None:
            self.slots, self.later_slots = self.later_slots, None
        self.transition("idle")
        self.broadcast("library_changed")
        await self.focus("couchmix-launcher")

    async def quit(self, entire=False):
        if entire and self.steam_session and self.session != self.steam_session:
            # Target the background scope. Its old direct window selector may
            # have been reused by the foreground game.
            await runtime.close(self.steam_session, close_window=False)
            self.steam_session = None
            self.rescan.set()
            self.transition(self.state)
            return
        if not self.game:
            return
        if self.session:
            if self.appid() and not entire:
                await runtime.close_app(self.appid())
            elif entire or not self.session.steam:
                await runtime.close(self.session, was_frozen=self.state == "paused" and not self.session.steam)
        # Explicit Couchmix Quit (including a CLI switch) relinquishes the
        # foreground. Only Close Steam terminates the persistent client.
        await self.finish("quit")

    async def sample(self):
        if self.session.log_path.stat().st_size > 16 << 20:
            with self.session.log_path.open("r+b") as log:
                log.seek(-(256 << 10), 2)
                tail = log.read()
                log.seek(0)
                log.write(tail)
                log.truncate()
        if self.paused_during_launch:
            await runtime.audio(self.session, True, self.appid())
            return
        appid = self.appid()
        processes = steam.game_processes() if self.session.steam else {}
        if appid and appid in processes.values():
            self.app_seen = time.monotonic()
        if self.state == "launching":
            if self.session.preparing:
                # Large first-time imports run headlessly. Window readiness and
                # its deadline start when the importer hands off to game mode.
                self.started = time.monotonic()
                return
            if appid:
                ready = appid in processes.values()
                if ready and self.args.focus != "none":
                    ready = await runtime.mapped(self.session, appid)
            elif self.args.focus == "none":
                ready = time.monotonic() - self.started > .4
            else:
                ready = await runtime.mapped(self.session)
            if ready:
                await self.running()
            elif (appid and self.args.focus != "none" and time.monotonic() - self.started >= 3
                  and await runtime.mapped(self.session)):
                # Steam may need sign-in, a cloud decision or a long update.
                # Hand it the screen and pads. Track the tile if the game starts later.
                self.pending_steam_tile, self.game = self.game, "steam:client"
                await self.running()
            elif time.monotonic() - self.started > (180 if self.session.steam else self.args.launch_deadline):
                await self.quit()
                self.broadcast("rejected", reason="launch_failed", detail="Timed out waiting for the game window.")
            return
        if self.game == "steam:client" and processes:
            # Big Picture can launch a game without going through a Couchmix tile.
            ids = {r["id"] for r in self.store.db.execute("SELECT id FROM games WHERE source='steam'")}
            game = next((f"steam:{app}" for app in processes.values() if f"steam:{app}" in ids), None)
            if game and (self.args.focus == "none" or await runtime.mapped(self.session, game.split(":")[1])):
                self.from_big_picture = game != self.pending_steam_tile
                self.pending_steam_tile = None
                self.game = game
                self.app_seen = time.monotonic()
                self.store.played(game, started=True)
                self.front_since = time.monotonic() if self.state == "running" else None
                self.transition(self.state)
                self.broadcast("library_changed")
                if self.state == "running":
                    self.raise_at = time.monotonic()
        elif appid and time.monotonic() - self.app_seen > 2:
            await self.finish("exited", return_to_steam=self.from_big_picture)
            return
        if self.state == "paused" and self.session.steam:
            await runtime.audio(self.session, True, self.appid())
        if self.state == "running":
            if self.session.steam and not self.session.nested and self.args.focus != "none":
                appid = self.appid()  # Big Picture may just have started a game.
                preferred = f"steam_app_{appid}" if appid else "steamwebhelper"
                previous = self.session.window
                if (previous.casefold() != preferred and await runtime.mapped(self.session, appid)
                        and self.session.window != previous and self.raise_at is None):
                    await self.focus(self.session.window)
            if self.front_since and time.monotonic() - self.front_since >= 30:
                self.account_time()
            if connected_display(Path("/sys/class/drm")):
                self.offscreen = 0
            elif not self.offscreen:
                self.offscreen = time.monotonic()
            elif time.monotonic() - self.offscreen >= 5:
                await self.home()
        if self.save_watch and time.monotonic() - self.last_save_check > 2:
            self.last_save_check = time.monotonic()
            saved, over = await asyncio.to_thread(self.save_watch.poll)
            if over:
                await self.quit()
                self.broadcast("rejected", reason="save_limit", detail=over)
            elif saved:
                await asyncio.to_thread(self.save_watch.sync)
                self.broadcast("saved", game=self.game, bytes=self.save_watch.total)

    async def tick(self):
        if self.steam_session and self.session is not self.steam_session:
            if self.steam_session.process.returncode is not None:
                self.steam_session = None
                self.rescan.set()
                self.transition(self.state)
            elif time.monotonic() - self.last_background_mute >= 2:
                await runtime.audio(self.steam_session, True)
                self.last_background_mute = time.monotonic()
        if not self.game:
            return
        if not self.session:
            if time.monotonic() >= self.pad_deadline or (self.nodes and self.pads_present()):
                await self.spawn()
            return
        if self.session.process.returncode is not None:
            rc = self.session.process.returncode
            await self.finish("exited" if rc == 0 else "crashed", None if rc == 0 else f"Exited with status {rc}")
            return
        if self.raise_at is not None and time.monotonic() >= self.raise_at:
            self.raise_at = None
            if self.state == "running":
                await self.focus(self.session.window)
        interval = .2 if self.state == "launching" else 1
        if time.monotonic() - self.last_sample >= interval:
            self.last_sample = time.monotonic()
            await self.sample()

    async def supervise(self):
        while not self.stop.is_set():
            async with self.lock:
                try:
                    await self.tick()
                except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                    logging.exception("Game lifecycle failed")
                    if self.game:
                        if self.session:
                            with suppress(OSError, TimeoutError, ValueError):
                                await runtime.close(self.session, was_frozen=self.state == "paused" and not self.session.steam)
                        await self.finish("launch_failed", str(exc))
            await asyncio.sleep(.1)

    async def scan(self):
        previous = None
        covers = self.store.root / "steam-covers"
        retry = {}
        while not self.stop.is_set():
            forced = self.rescan.is_set()
            self.rescan.clear()
            inputs = await asyncio.to_thread(steam.scan_inputs, self.args.steam_root)
            if previous != inputs or forced:
                previous = inputs
                records = await asyncio.to_thread(steam.installed, inputs, covers)
                self.steam_account = await asyncio.to_thread(steam.account, self.args.steam_root)
                self.store.sync_steam(records)
                self.broadcast("library_changed")
            for row in self.store.db.execute("SELECT id FROM games WHERE source='steam' AND cover IS NULL").fetchall():
                gid = row[0]
                if retry.get(gid, 0) > time.monotonic():
                    continue
                cover = await asyncio.to_thread(steam.cache_cover, gid.split(":")[1], covers)
                if cover:
                    with self.store.db:
                        self.store.db.execute("UPDATE games SET cover=? WHERE id=?", (str(cover), gid))
                    self.broadcast("library_changed")
                else:
                    retry[gid] = time.monotonic() + 3600
            with suppress(TimeoutError):
                await asyncio.wait_for(self.rescan.wait(), 5)

    async def command(self, cmd, msg, peer=None):
        if cmd == "status":
            if msg.get("makes_pads") is True and peer:
                self.input_peers.add(peer)
            return self.status()
        if cmd == "library":
            return {"games": self.store.games(), "steam_account": self.steam_account}
        if cmd == "game":
            row = self.store.game(msg.get("id"))
            return {"game": {**self.store.summary(row, detail=True), "running": self.game == row["id"]}}
        if cmd in PROFILE_COMMANDS:
            result = self.store.profile_command(cmd, msg, self.game)
            if cmd != "profiles" and result.get("ok") is not False:
                self.broadcast("profiles", **self.store.profile_command("profiles", {}, self.game))
                self.broadcast("library_changed")
            return result
        if cmd == "storage":
            return self.store.storage()
        if cmd == "dev_register":
            slug = msg.get("slug")
            gid = self.store.register(slug, msg.get("title"), msg.get("pinned", False))
            self.broadcast("library_changed", id=gid)
            return {"id": gid}
        if cmd in ("remove", "clear_save"):
            gid = msg.get("id")
            if self.game == gid:
                raise ValueError("Close the game first.")
            result = self.store.clear_save(gid) if cmd == "clear_save" else self.store.remove(gid)
            self.broadcast("library_changed", id=gid)
            return result
        if cmd == "launch":
            return await self.launch(msg.get("game", msg.get("id")))
        if cmd == "stats":
            if self.session:
                s = self.session
                return {**diagnostics.stats(s.pid, s.unit, s.stats_path), "log_path": str(s.log_path)}
            return {"fps": None, "frametime_ms": None, "memory_bytes": None, "cpu_usec": None, "pids": [], "log_path": self.last_log}
        if cmd == "home":
            await self.home()
        elif cmd == "resume":
            await self.resume()
        elif cmd in ("quit", "close_steam"):
            if cmd == "quit" or self.steam_session:
                await self.quit(entire=cmd == "close_steam")
        elif cmd == "hold_raise":
            self.raise_hold = self.state == "launching"
            return {"ok": self.raise_hold}
        elif cmd == "cleared":
            self.raise_hold = False
            if self.raise_at is not None:
                self.raise_at = 0
        elif cmd == "refocus":
            if self.state == "running" and self.raise_at is None:
                await self.focus(self.session.window)
        elif cmd == "set_pads":
            slots = slots_from(msg.get("pads", {}))
            if self.game and msg.get("later"):
                self.later_slots = slots
            elif not self.game:
                self.slots, self.later_slots = slots, None
            else:
                raise ValueError("The active game owns its controller slots.")
        elif cmd == "pads_ready":
            self.nodes = []
            for pad in msg.get("pads", []):
                if not isinstance(pad, dict):
                    continue
                slot, dev = pad.get("slot"), pad.get("dev")
                if type(slot) is int and 0 <= slot < 64 and isinstance(dev, list) and len(dev) == 2:
                    self.nodes.append((Path(f"/dev/couchmix-pads/event{slot}"), os.makedev(*dev)))
        elif cmd == "pad_lost":
            if self.state == "running":
                await self.home()
                self.broadcast("pad_lost", key=msg.get("key"), slot=msg.get("slot"), why=msg.get("why"))
        elif cmd not in ("sync", "sync_log", "reset_failures"):
            raise ValueError(f"Unknown command {cmd!r}.")
        return {}

    async def client(self, reader, writer, restricted=False):
        self.clients.add(writer)
        try:
            while line := await reader.readline():
                cmd = None
                try:
                    msg = json.loads(line)
                    if not isinstance(msg, dict) or not isinstance(msg.get("cmd"), str):
                        raise ValueError("Expected a command object.")
                    cmd = msg["cmd"]
                    if restricted and cmd not in INPUT_COMMANDS:
                        raise ValueError("Command unavailable on the controller socket.")
                    async with self.lock:
                        result = {"ok": True, **await self.command(cmd, msg, writer)}
                except (OSError, ValueError, TypeError, OverflowError, sqlite3.Error, RecursionError) as exc:
                    result = {"ok": False, "error": str(exc), "detail": str(exc)}
                write(writer, {**result, "reply_to": cmd})
                await asyncio.wait_for(writer.drain(), 5)
        except (OSError, ValueError, TimeoutError):
            pass
        finally:
            self.clients.discard(writer)
            self.input_peers.discard(writer)
            writer.close()

    async def serve(self):
        if self.args.scope:
            # A hard restart can leave either of our two scopes running.
            await runtime.tool(["systemctl", "--user", "stop", runtime.LOCAL_UNIT, runtime.STEAM_UNIT], timeout=8)
        async with AsyncExitStack() as stack:
            for path, restricted in ((self.args.socket, False), (self.args.input_control, True)):
                if restricted and not path.parent.is_dir():
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                path.unlink(missing_ok=True)
                mask = os.umask(0o117 if restricted else 0o177)
                try:
                    server = await asyncio.start_unix_server(
                        lambda r, w, locked=restricted: self.client(r, w, locked), path=str(path), limit=1 << 20)
                    path.chmod(0o660 if restricted else 0o600)
                finally:
                    os.umask(mask)
                await stack.enter_async_context(server)
            tasks = [asyncio.create_task(self.supervise()), asyncio.create_task(self.scan())]
            sd_notify("READY=1")
            try:
                while not self.stop.is_set():
                    for task in tasks:
                        if task.done():
                            task.result()
                            raise RuntimeError("A supervisor worker stopped.")
                    sd_notify("WATCHDOG=1")
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self.stop.wait(), 2)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                async with self.lock:
                    if self.game and self.session is not self.steam_session:
                        await self.quit()
                    if self.game or self.steam_session:
                        await self.quit(entire=True)
                for peer in self.clients:
                    peer.close()
                self.store.db.close()


async def main():
    logging.basicConfig(level=logging.INFO)
    sup = Supervisor(arg_parser().parse_args())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, sup.stop.set)
    await sup.serve()


if __name__ == "__main__":
    asyncio.run(main())
