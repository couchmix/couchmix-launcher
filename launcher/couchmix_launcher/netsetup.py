"""Wi-Fi from the controller and the first-time setup (milestone 018), as
part of the Console (console.py mixes this in). Without Qt, so a press's
effect is testable (tests/test_console_network.py).

couchmix-system does the work, through NetworkManager; the launcher only
draws and asks. Its state's "network" says what's there: the network in
use and its signal, Ethernet when plugged in, what's nearby, and the join
or forget under way.

Settings > Network: Ethernet (when plugged in), the Wi-Fi network in use
(A: Enter password, Forget), and the networks nearby, strongest first, a
lock on the secured ones (A: join; a saved one offers Join, Enter password
and Forget). Enter password joins with a password typed again (the
router's changed, say) as a new network would be: the connection that
works now stays until the new one does. A secured
network that isn't saved asks for its password on the password keyboard
(wifipass), its characters hidden until Show. Joining has a screen of its
own (wifijoin): progress, then Connected or a plain sentence (wrong
password, out of range, no internet) and, as couchmix-system went back to
the network that was in use, "Back on X". Forgetting asks first, on
Cancel, and the network in use asks twice.

The first-time setup runs while couchmix-system says it's wanted (its
marker file, which an image for a new household has and spike/pi/setup.sh
doesn't write). Four steps, each a screen of the design's own with "Step N
of 4" in the top bar: the pairing screen; Wi-Fi (skipped if the console is
online already); Who's playing, the Add profile screen renaming the first
profile; and the TV check, "Does this look right?", Keep or the mode
picker. It ends on home, and couchmix-system takes the marker away.
"""

import time

from . import osk
from . import profiles as prof

SETUP_STEPS = 4
SCAN_EVERY_S = 20.0  # while the Network screen, or the setup's Wi-Fi step, is up
NETS_SHOWN = 5  # nearby networks in view at once in Settings (3 with Ethernet above)
NETS_SHOWN_ETH = 3
SETUP_NETS_SHOWN = 5  # on the setup's Wi-Fi step, its last row "Set up Wi-Fi later" among them
PASSWORD_MIN = 8
NO_NM = "NetworkManager isn't answering, so Wi-Fi can't be set up here."
JOINING = {"starting": "Connecting...", "connecting": "Connecting...", "checking": "Checking the internet...",
           "forgetting": "Forgetting..."}


def signal_bars(signal):
    """0 to 4, as a Wi-Fi fan shows a network's signal."""
    if not isinstance(signal, (int, float)) or isinstance(signal, bool) or signal <= 0:
        return 0
    return 4 if signal >= 75 else 3 if signal >= 50 else 2 if signal >= 25 else 1


def why(error, ssid):
    """The plain sentence for why a join didn't work."""
    return {"wrong_password": "That password didn't work.",
            "out_of_range": f"{ssid} is out of range.",
            "no_internet": f"{ssid} has no internet.",
            "portal": f"{ssid} wants you to sign in on a web page, which the console can't do.",
            "needs_password": f"{ssid} needs a password.",
            "unsupported": f"The console can't join {ssid}: its security isn't one it supports.",
            "no_wifi": "This console has no Wi-Fi.",
            "no_network_manager": NO_NM}.get(error, "That didn't work. Try again in a moment.")


def join_words(job):
    """(title, line, tone) for a join, as it goes and once it's done.
    tone: busy, ok or bad."""
    ssid, back = job.get("ssid") or "the network", job.get("back_to")
    if job.get("state") != "done":
        if job.get("state") == "falling_back":
            return f"Joining {ssid}", f"Going back to {back}...", "busy"
        return f"Joining {ssid}", JOINING.get(job.get("state"), "Connecting..."), "busy"
    result, error = job.get("result"), job.get("error")
    if result == "joined":
        if error == "no_internet":
            return f"Connected to {ssid}", "It has no internet, though.", "bad"
        if error == "portal":
            return f"Connected to {ssid}", why("portal", ssid), "bad"
        return f"Connected to {ssid}", "", "ok"
    if result == "fell_back":
        return f"Couldn't join {ssid}", f"{why(error, ssid)} Back on {back}.", "bad"
    if result == "fallback_failed":
        return f"Couldn't join {ssid}", f"{why(error, ssid)} {back} didn't come back either.", "bad"
    return f"Couldn't join {ssid}", why(error, ssid), "bad"


def clean_network(n, safe):
    """couchmix-system's network state, every field the views read checked."""
    if not isinstance(n, dict):
        return {}

    def s(v, limit=64):
        return safe(v, limit) if isinstance(v, str) and v else None

    wifi = n.get("wifi") if isinstance(n.get("wifi"), dict) else None
    eth = n.get("ethernet") if isinstance(n.get("ethernet"), dict) else None
    nets = []
    for x in n.get("networks") if isinstance(n.get("networks"), list) else []:
        if isinstance(x, dict) and s(x.get("ssid")):
            nets.append({"ssid": s(x["ssid"]), "signal": x.get("signal") if isinstance(x.get("signal"), int) else 0,
                         "secure": x.get("secure") is True, "kind": s(x.get("kind"), 20) or "psk",
                         "in_use": x.get("in_use") is True, "saved": x.get("saved") is True})
    job = n.get("job") if isinstance(n.get("job"), dict) else None
    if job:
        job = {"n": job.get("n") if isinstance(job.get("n"), int) else None, "kind": s(job.get("kind"), 20),
               "ssid": s(job.get("ssid")), "state": s(job.get("state"), 20), "result": s(job.get("result"), 20),
               "error": s(job.get("error"), 30), "back_to": s(job.get("back_to"))}
    conn = n.get("connectivity")
    return {"available": n.get("available") if isinstance(n.get("available"), bool) else None,
            "error": s(n.get("error"), 200),
            "ethernet": {"connected": eth.get("connected") is True} if eth else None,
            "wifi": {"ssid": s(wifi.get("ssid")), "connected": wifi.get("connected") is True,
                     "signal": wifi.get("signal") if isinstance(wifi.get("signal"), int) else None,
                     "security": s(wifi.get("security"), 40)} if wifi else None,
            "connectivity": conn if conn in ("full", "limited", "portal", "none", "unknown") else "unknown",
            "networks": nets[:64], "scanning": n.get("scanning") is True, "scanned": n.get("scanned") is True,
            "saved": [s(x) for x in n.get("saved") or [] if s(x)] if isinstance(n.get("saved"), list) else [],
            "job": job}


class NetSetup:
    """Mixed into Console: Settings > Network, the password keyboard, the
    join screen, and the first-time setup."""

    def init_netsetup(self):
        self.net = {}  # couchmix-system's network, cleaned
        # A join or forget of ours: {"ssid", "kind", "n" (couchmix-system's
        # job, once it replied), "kb" (the password keyboard, for a
        # secured network), "error", "from": "settings" | "setup"}.
        self.wifi = None
        self.net_scan_at = None  # the next scan's due time, while a list of networks is up
        self.setup = None  # the first-time setup: {"step", "wifi_skipped"} while it runs
        self.setup_sel = 0  # the setup's Wi-Fi list's focus, or the TV check's button
        self.setup_first = 0
        self.setup_wanted = False
        # Done, and couchmix-system told: a state from before it took the
        # marker away still says wanted, and mustn't start it again.
        self.setup_finished = False

    # ── couchmix-system's news ──
    def on_net_state(self, n):
        before = (self.net or {}).get("job")
        self.net = clean_network(n, self.safe_text)
        job = self.net.get("job")
        w = self.wifi
        if w and job and w.get("n") == job.get("n") and job.get("state") == "done" and \
                (before or {}).get("state") != "done":
            self.wifi_done(job)
        if self.setup and self.setup["step"] == 2 and self.screen == "setupwifi" and self.online():
            # Online after all (a cable plugged in, NetworkManager's own
            # autoconnect): nothing to set up here.
            self.log("setup_wifi_online", connectivity=self.net.get("connectivity"))
            self.setup_go(3, skipped=True)

    def on_setup_state(self, s):
        wanted = isinstance(s, dict) and s.get("wanted") is True
        if not wanted:
            self.setup_finished = False
        elif self.setup_finished:
            return
        if wanted != self.setup_wanted:
            self.setup_wanted = wanted
            self.log("setup_wanted", wanted=wanted)
        self.check_setup()

    def online(self):
        n = self.net or {}
        return n.get("connectivity") == "full" or bool((n.get("ethernet") or {}).get("connected"))

    def send_net(self, cmd, **kw):
        """To couchmix-system, logged without a password."""
        self.log("system_cmd", cmd=cmd, **{k: (bool(v) if k == "password" else v) for k, v in kw.items()})
        if not self.system.send(cmd=cmd, **kw):
            self.say(self.NO_SYSTEM)
            return False
        return True

    def on_net_reply(self, rt, msg):
        w = self.wifi
        if rt in ("wifi_join", "wifi_forget") and w and w.get("n") is None and w.get("kind") == rt[5:]:
            if msg.get("ok") and isinstance(msg.get("n"), int):
                w["n"] = msg["n"]
                job = (self.net or {}).get("job") or {}
                if job.get("n") == w["n"] and job.get("state") == "done":
                    self.wifi_done(job)  # over before its reply was read
            else:
                err = msg.get("error")
                self.log("system_refused", cmd=rt, error=err)
                w["error"] = ("The console is busy with another network. Try again in a moment." if err == "busy"
                              else "That didn't work. Try again in a moment.")
                if rt == "wifi_forget" or self.screen != "wifijoin":
                    self.say(w["error"])
                    self.wifi = None if rt == "wifi_forget" else w

    # ── scanning, while a list of networks is up ──
    def scanning_wanted(self):
        return self.at_screens() and (self.screen == "setupwifi" or (
            self.screen == "settings" and self.section() == "network"))

    def scan_now(self):
        if self.scanning_wanted():
            self.log("wifi_scan_sent", screen=self.screen)
            self.system.send(cmd="wifi_scan")
            at = self.net_scan_at = self.clock() + SCAN_EVERY_S
            self.timer(SCAN_EVERY_S + 0.06, lambda: self.scan_due(at))

    def scan_due(self, at):
        if self.net_scan_at == at:
            self.net_scan_at = None
            self.scan_now()

    # ── Settings > Network ──
    def network_groups(self):
        R, G = self.setting_row, self.setting_group
        if not self.system.up:
            return [G(note=self.NO_SYSTEM, tone="bad")]
        n = self.net or {}
        if n.get("available") is None:
            return [G(note="Looking at the network...")]
        if not n.get("available"):
            return [G(note=NO_NM, tone="bad")]
        out = []
        eth = n.get("ethernet")
        if eth:
            # Above Wi-Fi when plugged in (milestone 018).
            out.append(G("Ethernet", [R("net", "Ethernet", "Connected" if eth["connected"] else "Not connected",
                                        icon="ethernet")]))
        wifi = n.get("wifi")
        if not wifi:
            return out + [G("Wi-Fi", note="This console has no Wi-Fi.")]
        job = n.get("job") or {}
        if wifi["connected"] and wifi["ssid"]:
            here = next((x for x in n["networks"] if x["ssid"] == wifi["ssid"]), {})
            status = {"full": "Connected", "portal": "Needs signing in", "limited": "No internet",
                      "none": "No internet"}.get(n.get("connectivity"), "Connected")
            cur = R("net", wifi["ssid"], status, ("netmenu", wifi["ssid"]), signal=signal_bars(wifi["signal"]),
                    lock=bool(here.get("secure", bool(wifi.get("security")))),
                    tone="" if status == "Connected" else "coral")
        elif job.get("kind") == "join" and job.get("state") != "done":
            cur = R("net", job.get("ssid") or "", "Connecting...", signal=0)
        else:
            cur = R("net", "Not connected", "", signal=0, tone="muted")
        out.append(G("Wi-Fi", [cur]))
        near = [x for x in n["networks"] if not x["in_use"]]
        rows = [R("net", x["ssid"], "Saved" if x["saved"] else "", ("netjoin", x["ssid"]),
                  signal=signal_bars(x["signal"]), lock=x["secure"]) for x in near]
        note = "" if rows else "Looking for networks..." if n.get("scanning") or not n.get("scanned") \
            else "No other networks nearby."
        out.append(G("Nearby networks", rows, note=note, window=NETS_SHOWN_ETH if eth else NETS_SHOWN))
        return out

    def network_of(self, ssid):
        return next((x for x in (self.net or {}).get("networks") or [] if x["ssid"] == ssid), None)

    def choose_network(self, ssid, frm):
        """A on a network: joined straight away if it's saved or open, else
        its password first. One the console can't join says so."""
        x = self.network_of(ssid) or {"ssid": ssid, "secure": True, "kind": "psk", "saved": False}
        self.log("network_press", ssid=ssid, saved=x["saved"], secure=x["secure"], frm=frm)
        if x["kind"] == "unsupported" and not x["saved"]:
            self.say(why("unsupported", ssid))
            return
        if x["saved"] or not x["secure"]:
            return self.start_join(ssid, None, frm)
        self.open_wifipass(ssid, frm)

    def net_picker_items(self, ssid):
        """A saved network's list: Join (unless it's the one in use), Enter
        password (a secured one) and Forget."""
        wifi = (self.net or {}).get("wifi") or {}
        here = wifi.get("connected") and wifi.get("ssid") == ssid
        x = self.network_of(ssid) or {"secure": True}
        return (([] if here else [("join", "Join", "")]) + ([("password", "Enter password", "")] if x["secure"] else [])
                + [("forget", "Forget", "")])

    def ask_forget_net(self, ssid):
        self.confirm = {"cmd": "forget_net", "id": ssid, "name": ssid}
        self.log("confirm_open", cmd="forget_net", id=ssid)

    def forget_net_answered(self, c):
        """Yes to forgetting a network. The one in use asks again: the
        console goes offline (milestone 018)."""
        wifi = (self.net or {}).get("wifi") or {}
        if wifi.get("connected") and wifi.get("ssid") == c["id"] and not c.get("again"):
            self.confirm = {"cmd": "forget_net", "id": c["id"], "name": c["name"], "again": True}
            self.log("confirm_open", cmd="forget_net", id=c["id"], again=True)
            return
        self.confirm = None
        self.log("forget_net_press", ssid=c["id"])
        if self.send_net("wifi_forget", ssid=c["id"]):
            self.wifi = {"ssid": c["id"], "kind": "forget", "n": None, "kb": None, "error": None, "from": "settings"}

    def forget_net_words(self, c):
        if c.get("again"):
            return {"kind": "confirm", "title": "Forget the network in use?",
                    "body": self.safe_text(f"The console is on {c['name']} now. It goes offline until it joins "
                                           "another network.", 400),
                    "yes": "Forget", "no": "Cancel"}
        return {"kind": "confirm", "title": self.safe_text(f"Forget {c['name']}?", 300),
                "body": "To join it again, type its password.", "yes": "Forget", "no": "Cancel"}

    # ── the password keyboard ──
    def open_wifipass(self, ssid, frm, keep=None):
        kb = keep or osk.Keyboard("", password=True)
        self.wifi = {"ssid": ssid, "kind": "join", "n": None, "kb": kb, "error": None, "from": frm}
        self.picker = None
        self.set_screen("wifipass")
        self.log("wifipass_open", ssid=ssid, frm=frm, again=keep is not None)

    def close_wifipass(self, why_):
        w = self.wifi or {}
        self.log("wifipass_close", why=why_)
        self.wifi = None
        self.net_screen_back(w.get("from"))

    def net_screen_back(self, frm):
        """Back where the network was chosen: Settings > Network, or the
        setup's Wi-Fi step."""
        if frm == "setup" and self.setup:
            self.setup_show()
        else:
            self.set_screen("settings")
            self.scan_now()

    def press_wifipass(self, action):
        w = self.wifi
        kb = w["kb"]
        if action == "back":
            return self.close_wifipass("cancel")
        before = kb.text
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        if action in moves:
            focus = (kb.row, kb.goal)
            kb.move(*moves[action])
            if (kb.row, kb.goal) != focus:
                self.log("focus_moved", screen="wifipass", **{"from": list(focus), "to": [kb.row, kb.goal]})
        elif action == "confirm":
            if kb.press() == "submit":
                return self.submit_wifipass()
        elif action == "start":
            return self.submit_wifipass()
        elif action == "x":
            kb.backspace()
        elif action == "delete":
            kb.delete()
        elif action == "y":
            kb.toggle_shift()
        elif action in ("lb", "rb"):
            kb.caret(-1 if action == "lb" else 1)
        if kb.text != before:
            w["error"] = None

    def submit_wifipass(self):
        w = self.wifi
        pw = w["kb"].value()
        if len(pw) < PASSWORD_MIN:
            w["error"] = "A Wi-Fi password has at least 8 characters."
            return
        if len(pw) > 63 and not (len(pw) == 64 and all(c in "0123456789abcdefABCDEF" for c in pw)):
            w["error"] = "That's too long for a Wi-Fi password."
            return
        self.start_join(w["ssid"], pw, w["from"], kb=w["kb"])

    def wifipass_view(self):
        w = self.wifi
        if self.screen != "wifipass" or not w or not w.get("kb"):
            return {}
        kb = w["kb"]
        k = kb.focused()
        if w.get("error"):
            note, tone = w["error"], "bad"
        elif kb.shift:
            note, tone = "Shift is on: each key types its other character.", "accent"
        else:
            note, tone = "", "dim"
        shown = kb.shown()
        return {"title": self.safe_text(w["ssid"], 64), "line": "Type the network's password. A keyboard works too.",
                "text": shown, "cursor": kb.cursor, "shift": kb.shift, "hidden": kb.hidden,
                "show": "Show" if kb.hidden else "Hide",
                "row": -1 if k is None else kb.row, "col": 0 if k is None else k.col,
                "span": osk.COLS if k is None else k.span, "note": note, "tone": tone,
                "step": self.step_text()}

    # ── joining ──
    def start_join(self, ssid, password, frm, kb=None):
        """Ask couchmix-system to join; the join screen follows it."""
        self.log("wifi_join_press", ssid=ssid, password=password is not None, frm=frm)
        if not self.send_net("wifi_join", ssid=ssid, **({"password": password} if password else {})):
            return
        self.wifi = {"ssid": ssid, "kind": "join", "n": None, "kb": kb, "error": None, "from": frm,
                     "sent": self.clock()}
        self.picker = None
        self.set_screen("wifijoin")

    def join_job(self):
        """Our join's job, as couchmix-system says it, or what it is until
        it has replied."""
        w = self.wifi or {}
        job = (self.net or {}).get("job") or {}
        if w.get("n") is not None and job.get("n") == w["n"]:
            return job
        if w.get("error"):
            return {"ssid": w.get("ssid"), "state": "done", "result": "failed", "error": "failed"}
        return {"ssid": w.get("ssid"), "state": "starting"}

    def wifi_done(self, job):
        """Our join or forget is over. Seen from elsewhere (B left the join
        screen), a toast says how it went."""
        self.log("wifi_result", job=job.get("kind"), ssid=job.get("ssid"), result=job.get("result"),
                 error=job.get("error"), back_to=job.get("back_to"))
        if job.get("kind") == "forget":
            self.wifi = None
            if job.get("result") == "forgotten":
                self.say(f"Forgot {job.get('ssid')}.")
            else:
                self.say(f"Couldn't forget {job.get('ssid')}.")
            return
        if self.screen != "wifijoin":
            title, line, _ = join_words(job)
            self.say(f"{title}. {line}" if line else f"{title}.")
            self.wifi = None

    def press_wifijoin(self, action):
        """While it joins B leaves (the toast says how it went); once it's
        done A is Done (Next in the setup), or Try again after a wrong
        password, and B is Done."""
        job = self.join_job()
        w = self.wifi or {}
        if job.get("state") != "done":
            if action == "back":
                self.log("wifijoin_leave", ssid=w.get("ssid"))
                self.net_screen_back(w.get("from"))
            return
        if action == "confirm" and self.join_again(job):
            return self.open_wifipass(w["ssid"], w["from"], keep=w["kb"])
        if action in ("confirm", "back"):
            self.finish_join(job, next_step=action == "confirm")

    def join_again(self, job):
        return job.get("error") == "wrong_password" and job.get("result") != "joined" and bool((self.wifi or {}).get("kb"))

    def finish_join(self, job, next_step):
        w = self.wifi or {}
        self.wifi = None
        ok = job.get("result") == "joined"
        self.log("wifijoin_close", ssid=w.get("ssid"), result=job.get("result"))
        if w.get("from") == "setup" and self.setup:
            if ok and next_step:
                return self.setup_go(3)
            return self.setup_show()
        self.set_screen("settings")
        self.scan_now()

    def wifijoin_view(self):
        if self.screen != "wifijoin" or not self.wifi:
            return {}
        job = self.join_job()
        title, line, tone = join_words(job)
        done = job.get("state") == "done"
        again = done and self.join_again(job)
        setup = (self.wifi or {}).get("from") == "setup" and self.setup
        button = "" if not done else "Try again" if again else "Next" if setup and job.get("result") == "joined" \
            else "Done"
        return {"title": self.safe_text(title, 120), "line": self.safe_text(line, 300), "tone": tone,
                "done": done, "button": button, "step": self.step_text()}

    # ── the first-time setup ──
    def check_setup(self):
        """Start it when couchmix-system wants it and nothing's in the
        way: no game, the screens up."""
        if (self.setup is None and self.setup_wanted and self.state_known and self.state == "idle"
                and not self.powering and self.look() == "content"):
            self.start_setup()

    def start_setup(self):
        self.setup = {"step": 1, "wifi_skipped": False}
        self.log("setup_start")
        self.close_screens()
        self.whos = None
        self.setup_show()

    def step_text(self):
        return f"Step {self.setup['step']} of {SETUP_STEPS}" if self.setup else ""

    def setup_go(self, step, skipped=False):
        s = self.setup
        if s is None:
            return
        if step == 2 and skipped is False and self.online():
            skipped = True  # online already, by cable or by the Imager's settings
        if step == 2 and skipped:
            s["wifi_skipped"] = True
            step = 3
        elif step == 3 and skipped:
            s["wifi_skipped"] = True
        elif step == 2:
            s["wifi_skipped"] = False
        if step > SETUP_STEPS:
            return self.finish_setup()
        old, s["step"] = s["step"], step
        self.log("setup_step", step=step, **{"from": old}, wifi_skipped=s["wifi_skipped"])
        self.setup_show()

    def setup_back(self):
        s = self.setup
        if not s or s["step"] <= 1:
            return
        back = s["step"] - 1
        if back == 2 and s["wifi_skipped"]:
            back = 1
        old, s["step"] = s["step"], back
        self.log("setup_step", step=back, **{"from": old}, back=True)
        self.setup_show()

    def setup_show(self):
        """The current step's screen."""
        s = self.setup
        self.picker = None
        if s["step"] == 1:
            self.pform = None
            if self.screen != "pairing":
                self.open_pairing("setup")
            self.pair_return = "setup"  # up already (no pad), it's the first step now
            self.pair_why = "setup"
        elif s["step"] == 2:
            self.setup_sel, self.setup_first = 0, 0
            self.set_screen("setupwifi")
            self.scan_now()
        elif s["step"] == 3:
            p = self.current()
            self.pform = prof.Form(self.profile, p["name"] if p else "", p["color"] if p else 0, deletable=False)
            self.pform.setup = True
            self.set_screen("profile")
            self.log("profile_form_open", id=self.profile, deletable=False, setup=True)
        else:
            self.pform = None
            self.setup_sel = 0
            self.set_screen("setuptv")

    def finish_setup(self):
        self.log("setup_done", wifi_skipped=self.setup["wifi_skipped"])
        self.setup = None
        self.setup_wanted = False
        self.setup_finished = True
        self.system.send(cmd="setup", done=True)
        self.to_home()

    # Step 2: Wi-Fi.
    def setup_wifi_items(self):
        nets = [("net", x) for x in (self.net or {}).get("networks") or []]
        return nets + [("later", None)]

    def press_setupwifi(self, action):
        items = self.setup_wifi_items()
        i = self.setup_sel = max(0, min(self.setup_sel, len(items) - 1))
        if action in ("up", "down"):
            j = max(0, min(len(items) - 1, i + (1 if action == "down" else -1)))
            if j != i:
                self.setup_sel = j
                self.log("focus_moved", screen="setupwifi", **{"from": i, "to": j})
        elif action == "back":
            self.setup_back()
        elif action == "confirm":
            kind, x = items[i]
            if kind == "later":
                self.log("setup_wifi_later")
                self.setup_go(3, skipped=True)
            else:
                self.choose_network(x["ssid"], "setup")

    def setupwifi_view(self):
        if self.screen != "setupwifi" or not self.setup:
            return {}
        items = self.setup_wifi_items()
        n = len(items)
        i = self.setup_sel = max(0, min(self.setup_sel, n - 1))
        first = max(0, min(self.setup_first, n - SETUP_NETS_SHOWN))
        first = i if i < first else i - SETUP_NETS_SHOWN + 1 if i >= first + SETUP_NETS_SHOWN else first
        self.setup_first = first
        rows = []
        for k, (kind, x) in enumerate(items):
            if kind == "later":
                rows.append({"label": "Set up Wi-Fi later", "detail": "", "signal": -1, "lock": False,
                             "focused": k == i, "later": True})
            else:
                rows.append({"label": x["ssid"], "detail": "Saved" if x["saved"] else "", "signal": signal_bars(
                    x["signal"]), "lock": x["secure"], "focused": k == i, "later": False})
        net = self.net or {}
        if not self.system.up:
            status, tone = self.NO_SYSTEM, "bad"
        elif net.get("available") is False:
            status, tone = NO_NM, "bad"
        elif len(items) == 1:
            status, tone = "Looking for networks...", "busy"
        else:
            status, tone = "", ""
        return {"title": "Connect to Wi-Fi", "line": "Choose your network. You can change it later in Settings.",
                "rows": rows[first:first + SETUP_NETS_SHOWN], "status": status, "tone": tone,
                "more": f"{first + 1}–{min(n, first + SETUP_NETS_SHOWN)} of {n}" if n > SETUP_NETS_SHOWN else "",
                "step": self.step_text()}

    # Step 3: who's playing (the profile form, profile_* in console.py).
    def setup_profile_saved(self):
        if self.setup and self.setup["step"] == 3:
            self.setup_go(4)

    # Step 4: the TV check.
    TV_BUTTONS = ("Keep", "Choose another")

    def press_setuptv(self, action):
        i = self.setup_sel = max(0, min(self.setup_sel, len(self.TV_BUTTONS) - 1))
        if action in ("left", "right"):
            j = 0 if action == "left" else 1
            if j != i:
                self.setup_sel = j
                self.log("focus_moved", screen="setuptv", **{"from": i, "to": j})
        elif action == "back":
            self.setup_back()
        elif action == "confirm":
            if i == 0:
                self.log("setup_tv", answer="keep", mode=self.tv_mode_name())
                self.setup_go(SETUP_STEPS + 1)
            else:
                self.log("setup_tv", answer="choose")
                self.open_picker("modes")

    def tv_mode_name(self):
        o = self.output()
        if not o:
            return None
        if o["override"]:
            return o["override"]["name"]
        return (o["auto"] or o["mode"] or {}).get("name")

    def setuptv_view(self):
        if self.screen != "setuptv" or not self.setup:
            return {}
        o = self.output()
        name = self.tv_mode_name()
        if not self.system.up:
            line = "The console can't read the TV right now. Keep goes on, and Settings has the TV's modes later."
        elif not o or not name:
            line = "The console couldn't read the TV's modes. Settings has them later."
        elif o["override"]:
            line = f"The TV is showing {name}."
        else:
            line = f"The TV is showing {name}, picked automatically."
        return {"title": "Does this look right?", "line": self.safe_text(line, 300),
                "buttons": list(self.TV_BUTTONS), "focus": self.setup_sel, "step": self.step_text()}
