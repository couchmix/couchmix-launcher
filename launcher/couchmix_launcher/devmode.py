"""Developer mode (milestone 020), as part of the Console (console.py mixes
this in). Without Qt, so a press's effect is testable
(tests/test_console_devmode.py).

Every console runs the same image: no SSH, and the console's user can't
sudo. Developer mode turns them on, for someone working on Couchmix Launcher, and
couchmix-system does it (its devmode.py, and a root helper it starts
through polkit); the launcher only draws and asks.

The way in is hidden, as a phone's is: in Settings > About, A pressed
VERSION_TAPS times on the version line (its first row, the launcher's
version), with a toast counting down from the third press. The Developer
mode screen (devmode) says whether it's on, and:

- off: Turn on (focus on Cancel: the presses that got here mustn't carry
  on into it). Once it's on it shows a code at once.
- the code: 6 digits, big, and the command that sends a key with it
  (couchmix-dev enroll, on a computer on this network). It works for
  5 minutes; three wrong tries bring a new one, and too many stop it.
  Done ends it, and so does leaving the screen: the code is only good
  while it's on the TV.
- a key with the right code: its fingerprint, to compare with the one
  couchmix-dev printed, and Add key or Don't add (focus on Don't add, and
  no A taken for a moment as it appears: a press meant for Done mustn't
  add it). Only Add key adds it ("Added me@mac's key"); the network can't
  be trusted with the code, so this is what keeps another key out.
- on: SSH, keys, the bench's tools; Add a key (a new code) and Turn off,
  which asks first, on Cancel.
- on a console set up by console/pi/setup.sh (the dev Pi, or one whose user
  can sudo anyway): "On, set up by setup.sh", and no Turn off.

Once it's on, Settings says so (About's section: "Developer mode on"),
and one A on the version line opens the screen.
"""

VERSION_TAPS = 7
CONFIRM_SETTLE_S = 0.6  # A on a key that's just come up isn't taken before this
TAPS_SHOWN = 3  # the count-down's toast from this press on
TAP_GAP_S = 4.0  # presses further apart than this start again
TITLE = "Developer mode"
OFF_LINE = ("Developer mode turns on SSH for a computer on this network, and gives it full control of the "
            "console. It's for working on Couchmix Launcher.")
NOT_INSTALLED = "This console doesn't have developer mode."
ERRORS = {"failed": "That didn't work. Try again in a moment.",
          "timeout": "That took too long. Try again in a moment.",
          "not_installed": NOT_INSTALLED,
          "not_allowed": "The console's system doesn't allow it here.",
          "locked": "Developer mode stays on here: this console was set up by setup.sh.",
          "busy": "Still working on the last change. Try again in a moment.",
          "port_busy": "Something else is using the port it listens on.",
          "not_on": "Developer mode isn't on."}
EXTRAS = {"installing": "Installing...", "installed": "Installed", "failed": "Couldn't install",
          "none": "Not installed"}


def clean_devmode(d, safe):
    """couchmix-system's devmode state, every field the views read checked."""
    if not isinstance(d, dict):
        return {}

    def s(v, limit=80):
        return safe(v, limit) if isinstance(v, str) and v else None

    e = d.get("enroll") if isinstance(d.get("enroll"), dict) else None
    if e:
        code = e.get("code") if isinstance(e.get("code"), str) and e["code"].isdigit() and len(e["code"]) == 6 \
            else None
        key = e.get("key") if isinstance(e.get("key"), dict) else None
        pending = e.get("pending") if isinstance(e.get("pending"), dict) else None
        if pending and not s(pending.get("fingerprint"), 80):
            pending = None
        e = {"code": code, "for_s": e["for_s"] if isinstance(e.get("for_s"), int) else 300,
             "tries_left": e["tries_left"] if isinstance(e.get("tries_left"), int) else 3,
             "ended": e.get("ended") if e.get("ended") in ("enrolled", "expired", "too_many", "declined", "error")
             else None,
             "error": s(e.get("error"), 40),
             "key": {"fingerprint": s(key.get("fingerprint"), 80) or "", "comment": s(key.get("comment"), 100) or "",
                     "added": key.get("added") is not False} if key else None,
             "pending": {"fingerprint": s(pending.get("fingerprint"), 80), "comment": s(pending.get("comment"), 100)
                         or "", "peer": s(pending.get("peer"), 64) or ""} if pending else None}
    keys = d.get("keys")
    return {"available": d.get("available") is True, "on": d.get("on") is True,
            "locked": s(d.get("locked"), 20), "busy": d.get("busy") if d.get("busy") in ("on", "off") else None,
            "how": s(d.get("how"), 10), "ssh": s(d.get("ssh"), 20),
            "keys": keys if isinstance(keys, int) and not isinstance(keys, bool) and keys >= 0 else 0,
            "user": s(d.get("user"), 32) or "couchmix", "host": s(d.get("host"), 64) or "couchmix",
            "extras": d.get("extras") if d.get("extras") in EXTRAS else "none",
            "error": s(d.get("error"), 30), "enroll": e}


def spaced(code):
    """123456 as the screen shows it: 123 456."""
    return f"{code[:3]} {code[3:]}"


class DevModeScreen:
    """Mixed into Console: the version line's presses, the Developer mode
    screen, and Turn off's question."""

    def init_devmode(self):
        self.dev = {}  # couchmix-system's devmode, cleaned
        self.dev_taps = 0
        self.dev_tap_at = None
        self.dev_toasts = set()  # the count-down's toasts: each takes the last one's place
        self.dev_stopped = None  # a code off the screen that couchmix-system was asked to end
        # The screen, while it's up: {"key": the focused button, "state":
        # the state it was focused in, "want_code": Turn on was pressed, so
        # a code once it's on, "error": what our last ask was refused for}.
        self.devscreen = None

    # ── couchmix-system's news ──
    def on_dev_state(self, d):
        was = self.dev
        self.dev = clean_devmode(d, self.safe_text)
        ds = self.devscreen
        if ds is None or self.screen != "devmode":
            code = (self.dev.get("enroll") or {}).get("code")
            if code and code != self.dev_stopped:
                self.dev_stopped = code  # asked once for each
                self.dev_enroll(False, "not_on_screen")  # nobody can see it
            return
        pending = (self.dev.get("enroll") or {}).get("pending")
        if pending and pending["fingerprint"] != ds.get("pending_fp"):
            # A key on the TV: no A taken for a moment, and the focus on Don't add.
            ds["pending_fp"], ds["pending_at"] = pending["fingerprint"], self.clock()
            self.log("devmode_key_shown", fingerprint=pending["fingerprint"], peer=pending["peer"])
        if ds.get("want_code") and self.dev.get("on") and not self.dev.get("busy"):
            # On, as Turn on asked: the code at once.
            ds["want_code"] = False
            self.dev_enroll(True, "turned_on")
        if was.get("busy") and not self.dev.get("busy") and self.dev.get("error"):
            ds["want_code"] = False
            self.log("devmode_failed", error=self.dev["error"])

    def on_dev_reply(self, rt, msg):
        if msg.get("ok"):
            return
        err = msg.get("error")
        self.log("system_refused", cmd=rt, error=err)
        if self.devscreen is not None:
            self.devscreen["error"] = err if err in ERRORS else "failed"
            self.devscreen["want_code"] = False

    def dev_enroll(self, start, why):
        self.log("devmode_enroll", start=start, why=why)
        self.system.send(cmd="devmode_enroll", **({"start": True} if start else {"stop": True}))

    # ── About's version line ──
    def version_press(self):
        now = self.clock()
        if self.dev.get("on") or self.dev.get("busy"):
            return self.open_devmode()  # nothing hidden about it any more
        if self.dev_tap_at is None or now - self.dev_tap_at > TAP_GAP_S:
            self.dev_taps = 0
        self.dev_taps += 1
        self.dev_tap_at = now
        self.log("version_press", n=self.dev_taps)
        left = VERSION_TAPS - self.dev_taps
        if left <= 0:
            self.dev_taps, self.dev_tap_at = 0, None
            self.drop_countdown()
            return self.open_devmode()
        if self.dev_taps >= TAPS_SHOWN:
            self.countdown("Press A once more for developer mode." if left == 1 else
                           f"Press A {left} more times for developer mode.")

    def countdown(self, text):
        """A toast that takes the place of the count-down's last, rather
        than queueing behind it."""
        if self.toast in self.dev_toasts:
            self.toast = self.safe_text(text, 300)
            self.toasts_said.append(self.toast)
            self.log("toast", text=self.toast)
        else:
            self.toast_queue[:] = [t for t in self.toast_queue if t not in self.dev_toasts]
            self.say(text)
        self.dev_toasts.add(self.safe_text(text, 300))

    def drop_countdown(self):
        self.toast_queue[:] = [t for t in self.toast_queue if t not in self.dev_toasts]
        if self.toast in self.dev_toasts:
            self.toast = None

    # ── the screen ──
    def open_devmode(self):
        self.devscreen = {"key": None, "want_code": False, "error": None}
        self.picker = None
        self.set_screen("devmode")
        self.system.send(cmd="devmode")  # as it is now
        self.log("devmode_open", on=self.dev.get("on"), locked=self.dev.get("locked"))

    def devmode_left(self):
        """Off the screen: a code that's up goes, and so does how the last
        one ended (it's said once)."""
        self.devscreen = None
        if (self.dev.get("enroll") or {}).get("code") or (self.dev.get("enroll") or {}).get("ended"):
            self.dev_enroll(False, "left")

    def close_devmode(self):
        self.log("devmode_close")
        self.set_screen("settings")  # About, as it was (set_screen ends the code)

    def devmode_state(self):
        """What the screen shows: "nosystem", "unavailable", "busy",
        "confirm" (a key on the TV), "code", "ended", "on" or "off"."""
        d = self.dev
        if not self.system.up or not d:
            return "nosystem"
        if not d.get("available"):
            return "unavailable"
        if d.get("busy"):
            return "busy"
        e = d.get("enroll") or {}
        if d.get("on") and e.get("code") and e.get("pending"):
            return "confirm"
        if d.get("on") and e.get("code"):
            return "code"
        if d.get("on") and e.get("ended"):
            return "ended"
        return "on" if d.get("on") else "off"

    def devmode_buttons(self):
        """[(id, label)] and the id focused when the screen comes to them."""
        st = self.devmode_state()
        if st in ("nosystem", "unavailable"):
            return [("back", "Back")], "back"
        if st == "busy":
            return [], None
        if st == "confirm":
            return [("add", "Add key"), ("decline", "Don't add")], "decline"
        if st == "code":
            return [("done", "Done")], "done"
        if st == "ended":
            e = self.dev["enroll"]
            if e["ended"] == "enrolled":
                return [("done", "Done")], "done"
            return [("code", "New code"), ("done", "Done")], "code"
        if st == "off":
            return [("on", "Turn on"), ("back", "Cancel")], "back"
        if self.dev.get("locked"):
            return [("code", "Add a key"), ("back", "Done")], "code"
        return [("code", "Add a key"), ("off", "Turn off")], "code"

    def devmode_focus(self):
        buttons, first = self.devmode_buttons()
        ids = [b for b, _ in buttons]
        ds = self.devscreen
        if ds["key"] not in ids or ds.get("state") != self.devmode_state():
            ds["key"], ds["state"] = first, self.devmode_state()
        return ids.index(ds["key"]) if ds["key"] in ids else 0

    def press_devmode(self, action):
        ds = self.devscreen
        if ds is None:
            return self.close_devmode()
        buttons, _ = self.devmode_buttons()
        i = self.devmode_focus()
        if action in ("left", "right") and buttons:
            j = max(0, min(len(buttons) - 1, i + (1 if action == "right" else -1)))
            if j != i:
                ds["key"] = buttons[j][0]
                self.log("focus_moved", screen="devmode", **{"from": buttons[i][0], "to": buttons[j][0]})
            return
        if action == "back":
            return self.devmode_back()
        if action != "confirm" or not buttons:
            return
        what = buttons[i][0]
        if self.devmode_state() == "confirm" and self.clock() - (ds.get("pending_at") or 0) < CONFIRM_SETTLE_S:
            self.log("devmode_press_early", button=what)
            return
        self.log("devmode_press", button=what, state=self.devmode_state())
        ds["error"] = None
        if what == "back":
            self.close_devmode()
        elif what == "done":
            self.devmode_back()
        elif what == "on":
            if self.send_system("devmode", on=True):
                ds["want_code"] = True
        elif what == "code":
            self.dev_enroll(True, "asked")
        elif what in ("add", "decline"):
            self.log("devmode_key_answer", accept=what == "add")
            self.system.send(cmd="devmode_enroll", accept=what == "add")
        elif what == "off":
            self.confirm = {"cmd": "devmode_off", "id": "devmode", "name": TITLE}
            self.log("confirm_open", cmd="devmode_off")

    def devmode_back(self):
        """B, or Done: a code up (or how it ended) goes, and the screen
        stays; once there's nothing of the kind, B leaves."""
        e = self.dev.get("enroll") or {}
        if e.get("code") or e.get("ended"):
            self.dev_enroll(False, "done")
            # Not waiting for the state: the code's gone from the screen now.
            self.dev["enroll"] = None
            return
        self.close_devmode()

    def devmode_off_answered(self):
        self.confirm = None
        self.log("devmode_off_press")
        self.send_system("devmode", on=False)

    def devmode_off_words(self):
        return {"kind": "confirm", "title": "Turn off developer mode?",
                "body": "SSH stops, and its keys, sudo and the bench's tools are taken away.",
                "yes": "Turn off", "no": "Cancel"}

    def devmode_view(self):
        if self.screen != "devmode" or self.devscreen is None or not self.at_screens():
            return {}
        d, st = self.dev, self.devmode_state()
        buttons, _ = self.devmode_buttons()
        v = {"title": TITLE, "line": "", "tone": "muted", "code": "", "command": "", "status": {}, "rows": [],
             "key": {}, "note": "", "buttons": [label for _, label in buttons],
             "focus": self.devmode_focus() if buttons else -1}
        err = self.devscreen.get("error") or (d.get("error") if st in ("off", "on") else None)
        if st == "nosystem":
            v["line"] = self.NO_SYSTEM
        elif st == "unavailable":
            v["line"] = NOT_INSTALLED
        elif st == "busy":
            v["line"] = OFF_LINE if d["busy"] == "on" else ""
            v["status"] = {"icon": "busy", "text": "Turning on..." if d["busy"] == "on" else "Turning off...",
                           "tone": "busy"}
        elif st == "confirm":
            p = d["enroll"]["pending"]
            v["line"] = "A computer sent a key with the code. Add it only if it's the one couchmix-dev shows."
            v["key"] = {"comment": p["comment"] or "A key with no name", "fingerprint": p["fingerprint"],
                        "peer": f"Sent from {p['peer']}" if p["peer"] else ""}
            v["note"] = "If it isn't, choose Don't add: something else on this network has the code."
        elif st == "code":
            e = d["enroll"]
            v["line"] = "On a computer on this network, in a Couchmix Launcher checkout:"
            v["code"] = spaced(e["code"])
            v["command"] = f"dev/couchmix-dev enroll {e['code']}"
            minutes = max(1, round(e["for_s"] / 60))
            left = e["tries_left"]
            v["note"] = (f"A wrong code was sent: {'1 try' if left == 1 else f'{left} tries'} left." if left < 3
                         else f"The code works for {minutes} minute{'s' if minutes != 1 else ''}, for one key.")
        elif st == "ended":
            e = d["enroll"]
            v["line"] = self.dev_on_line()
            if e["ended"] == "enrolled":
                k = e["key"] or {}
                whose = f"{k['comment']}'s key" if k.get("comment") else "the key"
                v["status"] = {"icon": "check", "tone": "ok", "detail": k.get("fingerprint") or "",
                               "text": f"Added {whose}." if k.get("added", True) else
                               f"{whose[0].upper()}{whose[1:]} was there already."}
                v["note"] = f"Connect with ssh {d['user']}@{d['host']}.local"
            else:
                v["status"] = {"icon": "bad", "tone": "bad", "detail": "Choose New code for another.",
                               "text": {"expired": "The code ran out.",
                                        "too_many": "Too many wrong codes, so it stopped.",
                                        "declined": "The key wasn't added.",
                                        "error": ERRORS.get(e.get("error") or "", "It couldn't listen for a key.")}
                               [e["ended"]]}
        elif st == "off":
            v["line"] = OFF_LINE
        else:
            v["line"] = self.dev_on_line()
            v["rows"] = self.dev_rows()
        if err and st in ("off", "on", "code", "confirm", "ended"):
            v["note"], v["tone"] = ERRORS.get(err, ERRORS["failed"]), "bad"
        return v

    def dev_on_line(self):
        if self.dev.get("locked"):
            return "This console was set up from a computer, so developer mode stays on."
        return "SSH is on, for keys only, and the console's user can use sudo."

    def dev_rows(self):
        d = self.dev
        rows = [{"label": "Developer mode", "detail": "On, set up by setup.sh" if d.get("locked") else "On",
                 "tone": ""},
                {"label": "SSH", "detail": f"{d['user']}@{d['host']}.local" if d.get("ssh") in ("active", None)
                 else "Not running", "tone": "" if d.get("ssh") in ("active", None) else "coral"},
                {"label": "Keys", "detail": str(d.get("keys") or 0) if d.get("keys") else "None yet",
                 "tone": "" if d.get("keys") else "muted"}]
        if not d.get("locked"):
            x = d.get("extras") or "none"
            rows.append({"label": "Bench tools", "detail": EXTRAS[x],
                         "tone": "coral" if x == "failed" else "muted" if x in ("installing", "none") else ""})
        return rows

    def devmode_hints(self):
        st = self.devmode_state()
        buttons, _ = self.devmode_buttons()
        if st == "confirm":
            return [("B", "Don't add"), ("A", "Select")]
        if st in ("code", "ended"):
            return [("B", "Done"), ("A", "Select")] if len(buttons) > 1 else [("A", "Done")]
        if not buttons:
            return [("B", "Back")]
        if len(buttons) == 1:
            return [("A", buttons[0][1])]
        return [("B", "Back"), ("A", "Select")]
