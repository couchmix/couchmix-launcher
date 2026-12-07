"""The single hidden Steam client and temporary visits to Valve's confirmations."""
import asyncio
from collections import deque
import shutil
import time

from library import steam
from runner import hardware, runtime, steam_client

IDLE_SECONDS = 300
HANDOFF_SECONDS = 300
SIGN_OUT_SETTLE_SECONDS = 1
STARTUP_SECONDS = 900
RESERVE = 256 << 20


def refusal(reason, detail):
    return {"ok": False, "error": reason, "reason": reason, "detail": detail}


class SteamLifecycle:
    def __init__(self, supervisor):
        self.sup = supervisor
        self.root = supervisor.args.steam_root
        self.marker = supervisor.args.data / "steam-consent-v1"
        self.session = None
        self.phase = "idle" if self.marker.is_file() else "unavailable"
        self.download_progress = None
        self.progress = None
        self.error = None
        self.operation = None
        self.visible = None
        self.prompt_since = None
        self.queue = deque()
        self.operation_account = None
        self.signed_out_since = None
        self.dispatched = False
        self.next_poll = self.next_idle_check = self.next_mute = 0
        self.ready = False
        self.idle_since = 0
        self.deadline = self.start_deadline = 0

    def status(self):
        return {"steam_session": self.session is not None, "steam_account": self.sup.steam_account,
                "steam_library_scope": self.sup.store.steam_library_scope(self.sup.account_id()),
                "steam_consent": self.marker.is_file(), "steam_bootstrap": self.phase,
                "steam_download_progress": self.download_progress, "steam_progress": self.progress,
                "steam_handoff": self.visible, "steam_pending": self.operation, "steam_prompt": self.prompt_since is not None,
                "steam_error": self.error}

    def notify(self):
        self.sup.broadcast("steam_status", **self.status())

    def access(self, signed=True):
        if signed:
            try:
                self.sup.observe_account(steam.account(self.root, strict=True))
            except (OSError, ValueError):
                return refusal("steam_account_changing", "Steam is updating the account. Try again in a moment.")
            if not self.sup.account_id():
                return refusal("steam_auth_required", "Sign in to Steam to continue.")
        if not self.marker.is_file():
            return refusal("steam_consent_required", "Accept the Steam download notice in Settings.")
        return None

    async def ensure(self):
        if not self.marker.is_file():
            raise ValueError("Steam download consent is required.")
        if self.session and self.session.process.returncode is None:
            return
        # A local game may already own the default nested compositor window.
        alongside = bool(self.sup.session and not self.sup.session.steam)
        self.session = await runtime.start(None, self.root, None, self.sup.logs, self.sup.args.scope,
                                           steam_consent=self.marker, alongside_steam=alongside)
        self.start_deadline = time.monotonic() + STARTUP_SECONDS
        self.idle_since = time.monotonic()
        self.next_poll = 0
        self.ready = False
        self.error = None
        self.download_progress = None
        self.phase = "starting" if (self.root / "ubuntu12_32/steam").is_file() else "downloading"
        self.notify()

    async def bootstrap(self, msg):
        if msg.get("consent") is not True and not self.marker.is_file():
            return self.access(signed=False)
        self.marker.touch(mode=0o600, exist_ok=True)
        await self.ensure()
        return self.status()

    async def show(self, purpose):
        if purpose == "link":
            if not await runtime.mapped(self.session, client_ui=True):
                return False
        elif self.sup.args.focus != "none" and not await runtime.mapped(self.session):
            return False
        if not await self.sup.focus(self.session.window):
            return False
        self.visible = purpose
        self.sup.transition(self.sup.state)
        self.notify()
        await runtime.audio(self.session, False)
        return True

    async def hide(self):
        self.operation = self.visible = self.prompt_since = None
        self.operation_account = None
        self.signed_out_since = None
        self.queue.clear()
        self.dispatched = False
        self.idle_since = time.monotonic()
        await self.sup.focus("couchmix-launcher")
        self.sup.transition(self.sup.state)
        self.notify()
        if self.session and self.session.process.returncode is None:
            await runtime.audio(self.session, True)

    def install_queue(self, msg):
        ids = msg.get("ids", [msg.get("id")])
        if not isinstance(ids, list) or not 1 <= len(ids) <= 256:
            raise ValueError("Select between one and 256 Steam games to install.")
        queued = []
        sizes = []
        for gid in ids:
            if not isinstance(gid, str) or not gid.startswith("steam:") or not steam.APPID.fullmatch(gid[6:]):
                raise ValueError("Select an owned Steam game.")
            if gid[6:] in queued:
                continue
            row = self.sup.store.game(gid)
            if row["state"] in ("installed", "queued", "downloading", "updating"):
                continue
            if row["state"] not in ("not_installed", "paused"):
                raise ValueError("Select an owned Steam game to install.")
            # Steam has already allocated space for a paused download or update.
            # Its client checks the remaining space when the player resumes it.
            if row["state"] == "not_installed":
                sizes.append(row["download_total"] or row["size"] or 0)
            queued.append(gid[6:])
        if sizes:
            # Steam's confirmation chooses the actual library and checks the final
            # depot size. Do not reject an external library merely because root is full.
            libraries = [p for p in steam.libraries(self.root) if p.is_dir()]
            available = {p.stat().st_dev: max(0, shutil.disk_usage(p).free - RESERVE)
                         for p in libraries or [self.sup.args.data]}
            if not max(available.values()) or max(sizes) > max(available.values()) or sum(sizes) > sum(available.values()):
                raise ValueError("There is not enough free space for these games.")
        return queued

    async def begin(self, operation, msg):
        if self.operation or self.sup.game:
            raise ValueError("Finish the current game or Steam confirmation first.")
        if failure := self.access(signed=operation != "link"):
            return failure
        ids = []
        if operation == "install":
            ids = self.install_queue(msg)
            if not ids:
                return {"ids": []}
        elif operation == "remove":
            gid = msg["id"]
            if not steam.APPID.fullmatch(gid[6:]) or self.sup.store.game(gid)["state"] not in (
                "installed", "queued", "downloading", "updating", "paused"
            ):
                raise ValueError("Select an installed Steam game.")
            ids = [gid[6:]]
        await self.ensure()
        self.operation = operation
        self.operation_account = self.sup.account_id()
        self.queue = deque(ids)
        self.dispatched = False
        self.deadline = time.monotonic() + HANDOFF_SECONDS if self.ready else 0
        self.next_poll = 0
        self.notify()
        return {"pending": operation, "ids": ["steam:" + app for app in ids]}

    async def poll_operation(self, now):
        op = self.operation
        if not self.ready:
            return
        if not self.deadline:
            self.deadline = now + HANDOFF_SECONDS
        if now >= self.deadline:
            await self.hide()
            self.sup.broadcast("rejected", reason="steam_timeout", detail="Steam confirmation timed out. Try again.")
            return
        # An incomplete file is normal while Steam is rewriting the snapshot.
        # It cannot confirm a sign-out or an uninstall.
        if op in ("link", "sign_out"):
            try:
                account = steam.account(self.root, strict=True)
            except (ValueError, OSError):
                return
            current = account["steamid64"] if account and account["signed_in"] else None
            if op == "sign_out" and current is None and self.session.process.returncode is None:
                self.sup.observe_account(account)
                # The picker can briefly clear the selection between two users.
                if self.signed_out_since is None:
                    self.signed_out_since = now
                if now - self.signed_out_since < SIGN_OUT_SETTLE_SECONDS:
                    return
            else:
                self.signed_out_since = None
            if (op == "link" and current) or (op == "sign_out" and current != self.operation_account):
                self.sup.observe_account(account)
                await self.hide()
                if current:
                    self.sup.broadcast("steam_linked", steam_account=account)
                # Steam may be switching accounts via its picker. Leave the
                # client behind Couchmix until the normal idle shutdown so a
                # sign-in or active download can continue in the same process.
                self.sup.rescan.set()
                return
        if self.session.process.returncode is not None:
            return
        if op in ("install", "remove"):
            if self.access() or self.sup.account_id() != self.operation_account:
                await self.hide()
                self.sup.broadcast("rejected", reason="steam_auth_required", detail="The Steam account changed.")
                return
            current = self.queue[0]
            try:
                manifest = await asyncio.to_thread(steam.manifest_state, self.root, current)
            except (ValueError, OSError):
                return
            state = (manifest or {}).get("state")
            confirmed = (state in ("queued", "downloading", "updating", "installed") if op == "install"
                         else state in (None, "uninstalling", "not_installed"))
            if confirmed:
                self.queue.popleft()
                self.dispatched = False
                self.sup.rescan.set()
                if not self.queue:
                    await self.hide()
                    return
                self.deadline = now + HANDOFF_SECONDS
                return
            if not self.dispatched:
                verb = "install" if op == "install" else "uninstall"
                await runtime.steam_uri(f"steam://{verb}/{current}")
                self.dispatched = True
        elif op == "sign_out" and not self.dispatched:
            await runtime.steam_uri("steam://settings/account")
            self.dispatched = True
        if self.visible != op:
            await self.show(op)

    async def shutdown(self):
        if self.session:
            await runtime.shutdown_steam(self.session, self.ready and steam_client.listening())
        self.session = None
        self.ready = False
        if self.phase != "failed":
            self.phase = "idle"
        self.notify()

    async def poll(self, now):
        if not self.session or now < self.next_poll:
            return
        self.next_poll = now + .5
        if self.session.process.returncode is not None:
            if self.operation:
                # Valve may exit immediately after the player confirms sign-out.
                if self.operation == "sign_out":
                    await self.poll_operation(now)
                if self.operation:
                    await self.hide()
            if not self.ready or self.session.process.returncode:
                self.phase = "failed"
                self.error = "Steam stopped during startup. Check the connection and try again."
            else:
                self.phase = "idle"
            self.session = None
            self.ready = False
            self.sup.rescan.set()
            self.notify()
            return
        if not self.ready:
            if steam_client.listening() and await runtime.mapped(self.session, client_ui=True):
                self.ready = True
                self.phase = "ready"
                self.idle_since = now
                self.download_progress = None
                self.notify()
            else:
                try:
                    value = self.session.log_path.with_suffix(".bootstrap").read_text()
                except OSError:
                    value = ""
                progress = int(value) / 100 if value.isdecimal() else None
                phase = "starting" if value == "starting" else self.phase
                if phase != self.phase or progress != self.download_progress:
                    self.phase, self.download_progress = phase, progress
                    self.notify()
                if now >= self.start_deadline:
                    if self.operation:
                        await self.hide()
                    self.phase = "failed"
                    self.error = "Steam startup timed out. Check the connection and retry."
                    await self.shutdown()
                    return
        if self.operation:
            try:
                await self.poll_operation(now)
            except (OSError, ValueError) as exc:
                await self.hide()
                self.sup.broadcast("rejected", reason="steam_failed", detail=str(exc))
        if not self.session:
            return
        game_active = self.sup.session is self.session or self.sup.appid() is not None
        hidden = not self.visible and (not game_active or self.sup.state in ("launching", "paused"))
        if hidden and self.sup.args.focus != "none" and await runtime.steam_focused(self.session):
            # Lower affects stacking. labwc can still give a newly mapped
            # updater or webhelper keyboard focus while it is below the launcher.
            target = (self.sup.session.window if self.sup.state == "running" and not game_active
                      else "couchmix-launcher")
            await self.sup.focus(target)
        if hidden and now >= self.next_mute:
            self.next_mute = now + 2
            await runtime.audio(self.session, True, self.sup.appid())
            # Retry a failed reset while the client is idle so a temporary
            # Xwayland timeout cannot carry a game's cap into the next launch.
            if not game_active and self.session.capped and await runtime.set_fps_limit(self.session, 0):
                self.session.capped = False
        if self.operation or game_active or not self.ready:
            self.idle_since = now
        elif now >= self.next_idle_check:
            self.next_idle_check = now + 5
            available = hardware.memavailable_bytes() if self.sup.game else None
            if available is not None and available < 2 << 30:
                await self.shutdown()
            elif (await asyncio.to_thread(steam.background_work, self.root)
                  or await asyncio.to_thread(runtime.shader_work, self.session)):
                self.idle_since = now
            elif now - self.idle_since >= IDLE_SECONDS:
                await self.shutdown()
