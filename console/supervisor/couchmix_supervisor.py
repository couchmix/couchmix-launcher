#!/usr/bin/env python3
"""Couchmix user-session supervisor. Its two Unix sockets speak newline-delimited JSON."""
import argparse
import asyncio
from contextlib import AsyncExitStack, suppress
from itertools import chain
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
from library.store import Store, validate_fps_limit
from runner import diagnostics, hardware, runtime
from runner.manifest import resolve
from runner.saves import data_usage, data_over
from supervisor import library_protocol
from supervisor.steam_lifecycle import SteamLifecycle, refusal

INPUT_COMMANDS = {"status", "pads_ready", "set_pads", "home", "quick_menu", "resume", "pad_lost"}
PROFILE_COMMANDS = {"profiles", "set_profile", "add_profile", "edit_profile", "delete_profile"}
STEAM_SCAN_INTERVAL = 1
COVER_NOTIFY_INTERVAL = 8
FPS_LIMIT_ERROR = "The game frame rate limiter is unavailable."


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
    writer.write(library_protocol.encode(message))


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
        self.store = Store(args.data, args.builtins, steam_root=args.steam_root)
        self.results = args.results or args.data / "results"
        self.results.mkdir(parents=True, exist_ok=True)
        self.logs = self.results / "runs"
        self.clients = set()
        self.chunk_peers = set()
        self.input_peers = set()
        self.lock = asyncio.Lock()
        self.stop = asyncio.Event()
        self.slots = {}
        self.later_slots = None
        self.game = None
        self.session = None
        self.steam = SteamLifecycle(self)
        self.launch_sent = False
        self.frame_watch = None
        self.state = "idle"
        self.quick_menu = False
        self.cpu_sample = None
        self.front_since = None
        self.last_log = None
        self.pad_deadline = 0
        self.nodes = []
        self.started = 0
        self.last_sample = 0
        self.offscreen = 0
        self.raise_hold = False
        self.raise_at = None
        self.paused_during_launch = False
        self.rescan = asyncio.Event()
        self.library_generation = 0
        self.steam_account = None
        with suppress(ValueError, OSError):
            self.steam_account = steam.account(args.steam_root, strict=True)
            account = self.steam_account or {}
            self.store.forget_other_steam_account(account.get("steamid64") if account.get("signed_in") else None)
        self.save_watch = None
        self.publication_lock = self.directory_fd = None
        self.last_save_check = 0
        self.initial_data = self.data_scan = None
        self.next_data_check = self.freeze_generation = 0
        self.counted_freeze = None
        self.final_data_scan = False

    @property
    def steam_consent(self):
        return self.steam.marker.is_file()

    def account_id(self):
        account = self.steam_account or {}
        return account.get("steamid64") if account.get("signed_in") else None

    def observe_account(self, account):
        before = self.account_id()
        self.steam_account = account
        current = self.account_id()
        cleared = self.store.forget_other_steam_account(current)
        if before != current or cleared:
            self.library_generation += 1
            self.rescan.set()
            self.broadcast("library_changed")

    def refresh_account(self):
        # A partial login file is retried without publishing a sign-out.
        with suppress(OSError, ValueError):
            self.observe_account(steam.account(self.args.steam_root, strict=True))

    def broadcast(self, kind, **fields):
        message = {"event": kind, "t": time.monotonic(), **fields}
        for peer in self.clients:
            if "covers" in fields and peer not in self.chunk_peers:
                write(peer, {"event": kind, "t": message["t"]})
            else:
                write(peer, message)
        if kind in ("state", "terminated", "rejected"):
            logging.info("%s", json.dumps({k: v for k, v in message.items() if k != "steam_account"}))

    def status(self):
        session = self.session
        return {"state": self.state, "game": self.game, "profile": self.store.active,
                "quick_menu": self.quick_menu, "paused_during_launch": self.paused_during_launch,
                "fps_limit_supported": bool(session and session.fps_limit_supported),
                "fps_limit": self.store.fps_limit(self.game) if self.game else 0,
                "controller_remap": self.store.controller_remap(self.game) if self.game else {},
                "preparing": bool(session and session.preparing),
                "slots": self.slots, "later_slots": self.later_slots, **self.steam.status(),
                "pid": session.pid if session else None, "unit": session.unit if session else None,
                "log_path": str(session.log_path) if session else self.last_log}

    def transition(self, state):
        if state != "paused":
            self.quick_menu = False
        if state != self.state:
            self.cpu_sample = None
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
        if self.steam.operation:
            raise ValueError("Finish the Steam confirmation first.")
        if self.game:
            if self.game == gid and self.state == "paused":
                await self.resume()
                return {}
            raise ValueError("Close the current game before launching another.")
        data = self.store.game(gid)
        if data["source"] == "steam":
            if failure := self.steam.access():
                return failure
            if data["state"] != "installed":
                return refusal("not_installed", "Install this game before playing.")
        else:
            path = self.store.data_dir(gid)
            usage = self.store.downloads.usage(path, priority=True)
            if usage is not None and (detail := data_over(path, usage, usage)):
                return refusal("data_too_large", detail)
            target = resolve(data["install_dir"])
            if self.steam.session and target.kind in ("native", "godot"):
                available = hardware.memavailable_bytes()
                if available is not None and available < 2 << 30:
                    await self.steam.shutdown()
        publication = directory = None
        if gid.startswith("dev:"):
            try:
                publication, directory = self.store.hold_launch(gid)
            except BlockingIOError as exc:
                raise ValueError("A deployment is in progress.") from exc
        self.publication_lock, self.directory_fd = publication, directory
        self.launch_sent = False
        self.game = gid
        self.started = time.monotonic()
        self.raise_hold = False
        self.raise_at = None
        self.pad_deadline = self.started + (1.5 if self.input_peers and self.slots else 0)
        self.nodes = []
        self.paused_during_launch = False
        self.transition("launching")
        return {"game": gid}

    async def spawn(self):
        if self.game.startswith("steam:"):
            await self.steam.ensure()
            self.session = self.steam.session
        else:
            root = self.store.game(self.game)["install_dir"]
            save = self.store.save_dir(self.game)
            path = self.store.data_dir(self.game)
            usage = self.store.downloads.usage(path, priority=True)
            if usage is None:
                return  # the initial disk reserve baseline is being counted
            if detail := data_over(path, usage, usage):
                await self.finish("data_too_large", detail)
                return
            self.session = await runtime.start(self.game, root, save, self.logs, self.args.scope,
                                               self.args.bwrap, self.store.cache_dir(self.game),
                                               alongside_steam=self.steam.session is not None,
                                               data=path, internet=self.store.internet(self.game))
            self.initial_data = usage
            self.next_data_check = time.monotonic() + 1
            self.counted_freeze = None
            self.final_data_scan = False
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
            if file != self.session.log_path and (not self.steam.session or file != self.steam.session.log_path):
                file.unlink(missing_ok=True)
                file.with_suffix(".stats").unlink(missing_ok=True)
                file.with_suffix(".stats.tmp").unlink(missing_ok=True)
                file.with_suffix(".stats-pipe").unlink(missing_ok=True)
                file.with_suffix(".ready").unlink(missing_ok=True)
                file.with_suffix(".display").unlink(missing_ok=True)
                file.with_suffix(".bootstrap").unlink(missing_ok=True)

    async def running(self):
        self.release_publication()
        if self.session.steam:
            self.session.stats_path.write_bytes(b"")
            self.steam.visible = self.steam.prompt_since = None
            self.steam.progress = None
            self.steam.notify()
            await runtime.audio(self.session, False, self.appid())
            if self.session.nested and self.args.focus != "none":
                self.frame_watch = asyncio.create_task(self.watch_game_focus(self.session, self.appid()))
        if self.session.fps_limit_supported:
            await self.apply_fps_limit(self.store.fps_limit(self.game))
        elif self.session.capped:
            await self.apply_fps_limit(0)
        self.store.played(self.game, started=True)
        self.front_since = time.monotonic()
        self.broadcast("loaded", game=self.game)
        self.transition("running")
        self.broadcast("library_changed")
        self.raise_at = time.monotonic() + (.5 if self.raise_hold else 0)

    async def watch_game_focus(self, session, appid):
        # A nested compositor can switch to its client surface before the game
        # process exits. React to the X property event, independent of PID polling.
        async for focused in runtime.focused_apps(session):
            if focused != int(appid):
                async with self.lock:
                    if self.session is session and self.appid() == appid and self.state == "running":
                        if steam.game_processes(appid):
                            await self.home()
                        else:
                            await self.finish("exited")
                            return

    def appid(self):
        return self.game.split(":")[1] if self.game and self.game.startswith("steam:") else None

    async def home(self, *, quick_menu=False):
        if quick_menu and (self.state not in ("running", "paused") or self.steam.operation
                           or self.steam.visible or self.paused_during_launch):
            raise ValueError("The quick menu is unavailable right now.")
        if self.steam.operation:
            await self.steam.hide()
            return
        if self.state == "paused":
            if self.quick_menu != quick_menu:
                self.quick_menu = quick_menu
                self.transition("paused")
            return
        if self.state == "launching":
            if not self.session or not self.session.steam:
                await self.quit()
                return
            self.paused_during_launch = True
            self.steam.visible = self.steam.prompt_since = None
            self.steam.notify()
        elif self.state != "running":
            return
        await self.focus("couchmix-launcher")
        self.raise_at = None
        # State change immediately stops couchmix-input from forwarding reports or rumble.
        self.account_time()
        self.front_since = None
        self.quick_menu = quick_menu
        self.transition("paused")
        await runtime.audio(self.session, True, self.appid())
        if not self.session.steam:
            try:
                await runtime.freeze(self.session, True)
                self.freeze_generation += 1
            except ValueError:
                await self.quit()
                raise

    async def resume(self):
        if self.state != "paused":
            return
        if self.paused_during_launch:
            self.paused_during_launch = False
            self.started = time.monotonic()
            self.transition("launching")
            return
        if self.session.steam:
            appid = self.appid()
            if not steam.game_processes(appid):
                await self.finish("exited")
                return
            if self.args.focus != "none" and not await runtime.mapped(self.session, appid):
                raise ValueError("The game window is not ready yet.")
        else:
            await runtime.freeze(self.session, False)
            if self.session.pending_fps_limit is not None:
                await self.apply_fps_limit(self.session.pending_fps_limit)
        await runtime.audio(self.session, False, self.appid())
        self.front_since = time.monotonic()
        self.transition("running")
        await self.focus(self.session.window)

    async def apply_fps_limit(self, limit, *, notify=True):
        self.session.pending_fps_limit = None
        if not limit and not self.session.capped:
            return True
        if await runtime.set_fps_limit(self.session, limit):
            self.session.capped = bool(limit)
            return True
        self.session.fps_limit_supported = False
        if notify:
            self.broadcast("rejected", game=self.game, reason="fps_limit_unavailable", detail=FPS_LIMIT_ERROR)
        return False

    def release_publication(self):
        if self.publication_lock:
            self.publication_lock.close()
            self.publication_lock = None

    async def finish(self, reason, detail=None):
        if self.initial_data is not None:
            if self.data_scan:
                self.data_scan.cancel()
                self.data_scan = None
            if not self.final_data_scan and reason != "data_too_large":
                # An explicit quit can end a game between two polls.
                path = self.store.data_dir(self.game)
                self.store.downloads.invalidate(path)
                self.store.downloads.usage(path)
            self.initial_data = None
        self.release_publication()
        if self.directory_fd is not None:
            os.close(self.directory_fd)
            self.directory_fd = None
        self.account_time()
        self.front_since = None
        await self.focus("couchmix-launcher")
        self.broadcast("terminated", game=self.game, reason=reason, detail=detail, log_path=self.last_log)
        if self.frame_watch and self.frame_watch is not asyncio.current_task():
            self.frame_watch.cancel()
        self.frame_watch = None
        if self.session and self.session.steam:
            self.steam.visible = self.steam.prompt_since = None
            self.steam.progress = None
            self.steam.idle_since = time.monotonic()
            if self.session.process.returncode is None:
                if self.session.capped:
                    await self.apply_fps_limit(0, notify=False)
                await runtime.audio(self.session, True)
            self.rescan.set()
        self.game = self.session = self.save_watch = None
        self.paused_during_launch = False
        self.raise_at = None
        self.offscreen = 0
        if self.later_slots is not None:
            self.slots, self.later_slots = self.later_slots, None
        self.transition("idle")
        self.broadcast("library_changed")

    async def quit(self):
        if not self.game:
            return
        if self.session:
            if self.appid():
                await self.focus("couchmix-launcher")
                await runtime.close_app(self.appid())
                if self.launch_sent and (self.state == "launching" or self.paused_during_launch):
                    # The URI may still be waiting on a dialog without a game
                    # PID. Closing the client cancels that pending launch too.
                    await self.steam.shutdown()
            else:
                await runtime.close(self.session, was_frozen=self.state == "paused")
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
        if self.state == "launching":
            if self.session.preparing:
                # Large first-time imports run headlessly. Window readiness and
                # its deadline start when the importer hands off to game mode.
                self.started = time.monotonic()
                return
            if appid:
                if not self.launch_sent:
                    if self.steam.ready:
                        if self.steam.access():
                            await self.finish("launch_failed", "Sign in to Steam to continue.")
                            return
                        await runtime.steam_uri(f"steam://rungameid/{appid}")
                        self.launch_sent = True
                        self.started = time.monotonic()
                    return
                if appid in processes.values() and (
                    self.args.focus == "none" or await runtime.mapped(self.session, appid)
                ):
                    await self.running()
                    return
                try:
                    manifest = await asyncio.to_thread(steam.manifest_state, self.args.steam_root, appid)
                except (ValueError, OSError):
                    return
                active = (manifest or {}).get("state") in ("downloading", "updating", "queued")
                progress = (manifest or {}).get("progress") if active else None
                if progress != self.steam.progress:
                    self.steam.progress = progress
                    self.steam.notify()
                now = time.monotonic()
                if active:
                    self.started = now
                    if self.steam.visible or self.steam.prompt_since is not None:
                        await self.steam.hide()
                elif now - self.started > 10 and not self.steam.visible:
                    if self.steam.prompt_since is None:
                        # Allow Launching.qml to paint the explanation on the TV
                        # before transferring focus and controller input.
                        self.steam.prompt_since = now
                        self.steam.notify()
                    elif now - self.steam.prompt_since >= .8:
                        await self.steam.show("launch_prompt")
                if time.monotonic() - self.started > 300:
                    await self.quit()
                    self.broadcast("rejected", reason="launch_failed", detail="Steam launch timed out.")
            else:
                ready = ((time.monotonic() - self.started > .4) if self.args.focus == "none"
                         else await runtime.mapped(self.session))
                if ready:
                    await self.running()
                elif time.monotonic() - self.started > self.args.launch_deadline:
                    await self.quit()
                    self.broadcast("rejected", reason="launch_failed", detail="Timed out waiting for the game window.")
            return
        if appid and appid not in processes.values():
            await self.finish("exited")
            return
        if self.state == "paused" and self.session.steam:
            await runtime.audio(self.session, True, self.appid())
        if self.state == "running":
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
        await self.steam.poll(time.monotonic())
        if not self.game:
            return
        if not self.session:
            if time.monotonic() >= self.pad_deadline or (self.nodes and self.pads_present()):
                await self.spawn()
            return
        if self.initial_data is not None and not await self.check_downloads():
            return
        if self.session.process.returncode is not None:
            rc = self.session.process.returncode
            if self.session.network_error:
                await self.finish("jail_failed", self.session.network_error)
            else:
                await self.finish("exited" if rc == 0 else "crashed", None if rc == 0 else f"Exited with status {rc}")
            return
        if self.raise_at is not None and time.monotonic() >= self.raise_at:
            self.raise_at = None
            if self.state == "running" and (not self.session.steam or self.args.focus == "none"
                                            or await runtime.mapped(self.session, self.appid())):
                await self.focus(self.session.window)
        interval = .2 if self.state == "launching" or (self.session.steam and not self.session.nested) else 1
        if time.monotonic() - self.last_sample >= interval:
            self.last_sample = time.monotonic()
            await self.sample()

    async def check_downloads(self):
        """Poll in a worker without delaying Home, including the last writes on exit."""
        path = self.store.data_dir(self.game)
        gone = self.session.process.returncode is not None
        if self.data_scan is not None and self.data_scan.done():
            usage, elapsed = self.data_scan.result()
            self.data_scan = None
            self.store.downloads.publish(path, usage)
            if detail := data_over(path, usage, self.initial_data):
                if not gone:
                    await runtime.close(self.session, was_frozen=self.state == "paused", close_window=False)
                await self.finish("data_too_large", detail)
                return False
            if self.final_data_scan:
                return True
            self.next_data_check = time.monotonic() + max(1., min(4., 4 * elapsed))

        frozen = self.freeze_generation if self.state == "paused" else None
        due = time.monotonic() >= self.next_data_check and (frozen is None or frozen != self.counted_freeze)
        if self.data_scan is None and (gone or due):
            self.final_data_scan = gone
            self.counted_freeze = frozen
            def measure():
                start = time.monotonic()
                return data_usage(path), time.monotonic() - start
            self.data_scan = asyncio.create_task(asyncio.to_thread(measure))
        return not gone

    async def supervise(self):
        while not self.stop.is_set():
            async with self.lock:
                try:
                    await self.tick()
                except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                    logging.exception("Game lifecycle failed")
                    if self.game:
                        if self.session and not self.session.steam:
                            with suppress(OSError, TimeoutError, ValueError):
                                await runtime.close(self.session, was_frozen=self.state == "paused" and not self.session.steam)
                        await self.finish("launch_failed", str(exc))
            await asyncio.sleep(.1)

    async def scan(self):
        previous = None
        scanner = steam.Scanner()
        covers = self.store.root / "steam-covers"
        retry = {}
        art = None
        next_art = 0
        cover_updates = {}
        cover_generation = self.library_generation
        notify_at = 0
        try:
            while not self.stop.is_set():
                forced = self.rescan.is_set()
                self.rescan.clear()
                try:
                    account = await asyncio.to_thread(steam.account, self.args.steam_root, strict=True)
                    self.observe_account(account)
                    inputs = await asyncio.to_thread(steam.scan_inputs, self.args.steam_root)
                    profile = self.store.active
                    if previous != (inputs, profile) or forced:
                        account, records, history, scope = await asyncio.to_thread(
                            scanner.snapshot, self.args.steam_root, inputs, covers,
                            last_owned_account=self.store.last_owned_steam_account())
                        # Link, logout or a profile switch may have occurred during disk I/O.
                        if not self.rescan.is_set() and self.store.active == profile:
                            account_id = account["steamid64"] if account and account["signed_in"] else None
                            latest = steam.account(self.args.steam_root, strict=True)
                            self.observe_account(latest)
                            if self.account_id() == account_id:
                                self.store.sync_steam(records, history, profile=profile, account=account_id, scope=scope)
                                previous = (inputs, profile)
                                self.broadcast("library_changed")
                except (OSError, ValueError) as exc:
                    logging.debug("Retrying Steam library scan: %s", exc)
                if cover_generation != self.library_generation:
                    # The new profile/account gets a fresh library snapshot.
                    cover_updates.clear()
                    cover_generation = self.library_generation
                if art and art.done():
                    try:
                        cover = art.result()
                    except OSError:
                        cover = None
                    if cover:
                        path = self.store.set_cached_steam_cover(gid, cover)
                        if path:
                            if not cover_updates:
                                notify_at = time.monotonic() + COVER_NOTIFY_INTERVAL
                            cover_updates[gid] = path
                    else:
                        retry[gid] = time.monotonic() + 3600
                    art = None
                now = time.monotonic()
                if self.steam_consent and not art and now >= next_art:
                    # At most one request in flight, off the manifest polling path.
                    next_art = now + STEAM_SCAN_INTERVAL
                    candidates = chain(self.store.missing_steam_covers(),
                                       (r["id"] for r in self.store.steam_free() if not r["cover"]))
                    retry = {key: value for key, value in retry.items() if value > now}
                    gid = next((key for key in candidates if key not in retry), None)
                    if gid:
                        art = asyncio.create_task(asyncio.to_thread(steam.cache_cover, gid.split(":")[1], covers))
                    else:
                        notify_at = now  # flush the final batch as soon as the queue drains
                if cover_updates and now >= notify_at:
                    self.broadcast("library_changed", covers=cover_updates.copy())
                    cover_updates.clear()
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.rescan.wait(), STEAM_SCAN_INTERVAL)
        finally:
            if art:
                art.cancel()
                await asyncio.gather(art, return_exceptions=True)

    async def command(self, cmd, msg, peer=None):
        if cmd == "status":
            if msg.get("makes_pads") is True and peer:
                self.input_peers.add(peer)
            return self.status()
        if cmd == "library":
            self.refresh_account()
            generation = self.library_generation
            profile = self.store.active
            status = self.steam.status()
            snapshot = await asyncio.to_thread(self.store.read_library, self.account_id())
            self.refresh_account()
            if self.library_generation != generation or profile != snapshot["profile"]:
                return refusal("snapshot_changed", "The active profile or Steam account changed.")
            return {**status, **snapshot}
        if cmd == "game":
            self.refresh_account()
            row = self.store.game(msg.get("id"))
            if row["source"] == "steam" and row["state"] in ("history_only", "not_installed") and not self.account_id():
                raise ValueError("This game is unavailable for the current Steam account.")
            return {"game": {**self.store.summary(row, detail=True), "running": self.game == row["id"]}}
        if cmd in PROFILE_COMMANDS:
            old_profile = self.store.active
            result = self.store.profile_command(cmd, msg, self.game)
            if cmd != "profiles" and result.get("ok") is not False:
                if old_profile != self.store.active:
                    self.library_generation += 1
                self.rescan.set()
                self.broadcast("profiles", **self.store.profile_command("profiles", {}, self.game))
                self.broadcast("library_changed")
            return result
        if cmd == "storage":
            return await asyncio.to_thread(self.store.storage)
        if cmd == "dev_register":
            slug = msg.get("slug")
            gid = self.store.register(slug, msg.get("title"), msg.get("pinned", False))
            self.broadcast("library_changed", id=gid)
            return {"id": gid}
        if cmd == "steam_bootstrap":
            return await self.steam.bootstrap(msg)
        if cmd in ("steam_refresh", "sync"):
            self.rescan.set()
            # The client can be asleep after an idle shutdown. A player refresh
            # lets Valve sync new purchases while the local scanner watches.
            if cmd == "steam_refresh" and not self.game and self.steam.access() is None:
                await self.steam.ensure()
                self.steam.idle_since = time.monotonic()
            return {}
        if cmd in ("steam_link", "steam_sign_out", "install"):
            return await self.steam.begin(cmd.removeprefix("steam_"), msg)
        if cmd == "steam_link_cancel":
            if self.steam.operation:
                await self.steam.hide()
            return {}
        if cmd in ("remove", "clear_save", "clear_data", "set_internet"):
            gid = msg.get("id")
            if self.game and self.game == gid:
                return refusal("running", "Close the game first.")
            if cmd == "remove" and isinstance(gid, str) and gid.startswith("steam:"):
                return await self.steam.begin("remove", msg)
            if cmd == "set_internet":
                result = self.store.set_internet(gid, msg.get("enabled"))
            else:
                result = {"clear_save": self.store.clear_save, "clear_data": self.store.clear_data,
                          "remove": self.store.remove}[cmd](gid)
            self.broadcast("library_changed", id=gid)
            return result
        if cmd == "launch":
            return await self.launch(msg.get("game", msg.get("id")))
        if cmd == "stats":
            if self.session:
                s = self.session
                stats = diagnostics.stats(s.pid, s.unit, s.stats_path)
                now, usage = time.monotonic(), stats["cpu_usec"]
                cpu_percent = None
                if usage is not None:
                    if self.cpu_sample:
                        before, previous = self.cpu_sample
                        if now > before and usage >= previous:
                            cpu_percent = (usage - previous) / ((now - before) * 10000)
                    self.cpu_sample = now, usage
                return {**stats, "cpu_percent": cpu_percent, "log_path": str(s.log_path)}
            return {"fps": None, "frametime_ms": None, "memory_bytes": None, "cpu_usec": None,
                    "cpu_percent": None, "pids": [], "log_path": self.last_log}
        if cmd in ("set_fps_limit", "set_controller_remap"):
            if (not self.session or self.state not in ("running", "paused") or self.paused_during_launch
                    or msg.get("game", self.game) != self.game):
                raise ValueError("The game is no longer active.")
            if cmd == "set_controller_remap":
                remap = msg.get("remap")
                self.store.set_controller_remap(self.game, remap)
                self.transition(self.state)
                return {"controller_remap": remap}
            if not self.session.fps_limit_supported:
                raise ValueError("Frame rate limiting is unavailable in this session.")
            limit = validate_fps_limit(msg.get("fps_limit"))
            staged = self.state == "paused" and not self.session.steam
            if not staged and not await self.apply_fps_limit(limit, notify=False):
                self.transition(self.state)
                return refusal("fps_limit_unavailable", FPS_LIMIT_ERROR)
            self.store.set_fps_limit(self.game, limit)
            if staged:
                self.session.pending_fps_limit = limit
            self.transition(self.state)
            return {"fps_limit": limit, "applied_on_resume": staged}
        if cmd in ("home", "quick_menu"):
            await self.home(quick_menu=cmd == "quick_menu")
        elif cmd == "resume":
            await self.resume()
        elif cmd == "quit":
            await self.quit()
        elif cmd == "hold_raise":
            self.raise_hold = self.state == "launching"
            return {"ok": self.raise_hold}
        elif cmd == "cleared":
            self.raise_hold = False
            if self.raise_at is not None:
                self.raise_at = 0
        elif cmd == "refocus":
            if self.state == "running" and self.raise_at is None and (
                not self.session.steam or self.args.focus == "none" or await runtime.mapped(self.session, self.appid())
            ):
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
            if self.state == "running" or self.steam.visible or self.quick_menu:
                await self.home()
                self.broadcast("pad_lost", key=msg.get("key"), slot=msg.get("slot"), why=msg.get("why"))
        elif cmd not in ("sync", "sync_log", "reset_failures"):
            raise ValueError(f"Unknown command {cmd!r}.")
        return {}

    async def send_library(self, writer, negotiated):
        try:
            snapshot = await self.command("library", {})
            generation = self.library_generation
            reply = {"ok": True, **snapshot, "reply_to": "library"}
            # A shelf's scope belongs to its SQLite snapshot. Window ownership,
            # bootstrap progress and other live state can change while it drains.
            if reply["ok"]:
                for field in self.steam.status():
                    if field != "steam_library_scope":
                        reply.pop(field, None)
            frames = library_protocol.frames(reply, negotiated)
            while frame := await asyncio.to_thread(next, frames, None):
                final, payload = frame
                if final:
                    self.refresh_account()
                if generation != self.library_generation:
                    write(writer, {"ok": False, "reply_to": "library", "reason": "snapshot_changed"})
                    break
                if final and reply["ok"]:
                    current = self.steam.status()
                    current.pop("steam_library_scope")
                    # Complete the same JSON object in two writes without an
                    # await. Even a legacy multi-MiB frame stays off the encoder
                    # on the control loop; only the small live suffix is encoded.
                    suffix = b"," + library_protocol.encode(current)[1:]
                    writer.write(memoryview(payload)[:-2])
                    writer.write(suffix)
                else:
                    writer.write(payload)
                await asyncio.wait_for(writer.drain(), 5)
            await asyncio.wait_for(writer.drain(), 5)
        except (OSError, TimeoutError):
            writer.close()
        except (ValueError, OverflowError, sqlite3.Error) as exc:
            write(writer, {"ok": False, "reply_to": "library", "detail": str(exc)})

    async def send_storage(self, writer):
        try:
            result = {"ok": True, **await self.command("storage", {})}
        except (OSError, ValueError, sqlite3.Error) as exc:
            result = {"ok": False, "error": str(exc), "detail": str(exc)}
        try:
            write(writer, {**result, "reply_to": "storage"})
            await asyncio.wait_for(writer.drain(), 5)
        except (OSError, TimeoutError):
            writer.close()

    async def client(self, reader, writer, restricted=False):
        self.clients.add(writer)
        reads = {}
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
                    if cmd in ("library", "storage"):
                        # Preserve legacy reply order. The launcher can send controls
                        # on the same socket during a library read or filesystem walk.
                        if cmd in reads:
                            await reads[cmd]
                        if cmd == "library":
                            negotiated = msg.get("chunks") is True
                            if negotiated:
                                self.chunk_peers.add(writer)
                            else:
                                self.chunk_peers.discard(writer)
                            read = self.send_library(writer, negotiated)
                        else:
                            read = self.send_storage(writer)
                        reads[cmd] = asyncio.create_task(read)
                        if writer not in self.chunk_peers:
                            await reads[cmd]
                        continue
                    async with self.lock:
                        result = {"ok": True, **await self.command(cmd, msg, writer)}
                except (OSError, ValueError, TypeError, OverflowError, sqlite3.Error, RecursionError) as exc:
                    result = {"ok": False, "error": str(exc), "detail": str(exc)}
                write(writer, {**result, "reply_to": cmd})
                await asyncio.wait_for(writer.drain(), 5)
        except (OSError, ValueError, TimeoutError):
            pass
        finally:
            for task in reads.values():
                task.cancel()
            await asyncio.gather(*reads.values(), return_exceptions=True)
            self.chunk_peers.discard(writer)
            self.clients.discard(writer)
            self.input_peers.discard(writer)
            writer.close()

    async def serve(self):
        loop = asyncio.get_running_loop()
        self.store.downloads.on_change = lambda: loop.call_soon_threadsafe(self.broadcast, "library_changed")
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
                self.store.downloads.on_change = None
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                async with self.lock:
                    if self.game:
                        await self.quit()
                    if self.steam.session:
                        await self.steam.shutdown()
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
