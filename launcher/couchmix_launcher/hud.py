"""Layer-shell performance display. Only its small, separate window draws during play."""

import math
import os
from pathlib import Path
import sys

from PySide6.QtCore import QObject, Property, QProcess, QSocketNotifier, QTimer, QUrl, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine

from .sockets import LineSocket


class HudProcess:
    """Probe the active compositor once, on demand. Keep at most one HUD process."""

    def __init__(self, backend, args):
        self.backend = backend
        self.sockets = [args.socket, args.system_socket]
        self.checked = QGuiApplication.platformName() != "wayland"
        self.probe = None
        self.child = None
        self.target = None
        self.stopping = False

    def check(self):
        self.checked = True
        probe = self.probe = QProcess(self.backend)

        def done(*_):
            if self.probe is not probe:
                return
            self.probe = None
            self.backend.console.hud_available = b"'zwlr_layer_shell_v1'" in bytes(probe.readAllStandardOutput())
            probe.deleteLater()
            self.backend.refresh()

        probe.finished.connect(done)
        probe.errorOccurred.connect(lambda err: done() if err == QProcess.FailedToStart else None)
        probe.start("wayland-info", ["-i", "zwlr_layer_shell_v1"])

    def sync(self):
        c = self.backend.console
        if not self.checked and (c.quick_menu or c.hud_mode != "off"):
            self.check()
        playing = c.state == "running" and c.game and not c.steam_handoff and self.backend.sup.up
        wanted = (c.game, c.hud_mode) if playing and c.hud_available and c.hud_mode != "off" else None
        if self.target == wanted:
            return
        self.target = wanted
        if self.child:
            # finish() starts the latest requested HUD after the old surface is gone.
            self.stopping = True
            self.child.kill()
        elif wanted:
            self.start()

    def start(self):
        target = self.target
        self.stopping = False
        proc = self.child = QProcess(self.backend)
        proc.setProcessChannelMode(QProcess.ForwardedErrorChannel)

        def finish(*_):
            if self.child is not proc:
                return
            self.child = None
            proc.deleteLater()
            if not self.stopping:
                self.target = None
                self.backend.console.hud_available = False
                self.backend.log("hud_unavailable", error=proc.errorString(), exit=proc.exitCode())
                self.backend.refresh()
            elif self.target:
                self.start()

        proc.errorOccurred.connect(lambda err: finish() if err == QProcess.FailedToStart else None)
        proc.finished.connect(finish)
        proc.start(sys.executable, ["-m", "couchmix_launcher.hud", target[1], *self.sockets, "--managed"])

    def close(self):
        self.target = None
        processes = (self.probe, self.child)
        self.probe = self.child = None
        for proc in processes:
            if proc is not None:
                proc.kill()
                proc.waitForFinished(500)
                proc.deleteLater()


def hud_text(mode, stats, sensors):
    def reading(data, key, fmt, scale=1):
        val = data.get(key)
        return format(val / scale, fmt) if isinstance(val, (int, float)) and math.isfinite(val) else None

    fps = reading(stats, "fps", ".0f")
    lines = [f"{fps or '—'} FPS"]
    if mode == "detailed":
        ms = reading(stats, "frametime_ms", ".1f")
        if ms:
            lines[0] += f"   {ms} ms"
        cpu = reading(stats, "cpu_percent", ".0f")
        ram = reading(stats, "memory_bytes", ".2f", 1 << 30)
        gpu = reading(sensors, "gpu_busy_percent", ".0f")
        temp = reading(sensors, "temperature_c", ".0f")
        power = reading(sensors, "power_w", ".1f")
        for row in ((f"CPU  {cpu}%" if cpu else "", f"RAM  {ram} GiB" if ram else ""),
                    (f"GPU  {gpu}%" if gpu else "", f"{temp} °C" if temp else "", f"{power} W" if power else "")):
            if line := "   ".join(value for value in row if value):
                lines.append(line)
    return "\n".join(lines)


class Readings(QObject):
    changed = Signal()
    text = Property(str, lambda self: self.label, notify=changed)

    def __init__(self, mode, sup_path, system_path):
        super().__init__()
        self.mode = mode
        self.data = {"stats": {}, "telemetry": {}}
        self.label = hud_text(mode, {}, {})
        self.pending = set()
        self.sockets = {}
        for cmd, path in [("stats", sup_path), ("telemetry", system_path)]:
            if cmd == "stats" or mode == "detailed":
                self.sockets[cmd] = LineSocket(
                    path, lambda msg, key=cmd: self.receive(key, msg),
                    on_up=self.sample, on_down=lambda key=cmd: self.update(key, {}), parent=self)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.sample)
        self.timer.start(500)

    def sample(self):
        for key, sock in self.sockets.items():
            if key not in self.pending and sock.send(cmd=key):
                self.pending.add(key)

    def receive(self, key, msg):
        if msg.get("reply_to") == key:
            self.update(key, msg if msg.get("ok") else {})

    def update(self, key, data):
        self.pending.discard(key)
        self.data[key] = data
        label = hud_text(self.mode, self.data["stats"], self.data["telemetry"])
        if label != self.label:
            self.label = label
            self.changed.emit()


def main(mode, sup_path, system_path, managed=None):
    os.environ["QT_WAYLAND_SHELL_INTEGRATION"] = "layer-shell"
    app = QGuiApplication([])
    app.setDesktopFileName("couchmix-hud")
    if managed == "--managed":
        # QProcess owns the only writer to stdin. EOF also covers a launcher
        # crash before this child has created its Wayland surface.
        fd = sys.stdin.fileno()
        parent_pipe = QSocketNotifier(fd, QSocketNotifier.Type.Read, app)

        def parent_closed(*_):
            if not os.read(fd, 1):
                parent_pipe.setEnabled(False)
                app.quit()

        parent_pipe.activated.connect(parent_closed)
    readings = Readings(mode, sup_path, system_path)
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("readings", readings)
    qml = Path(__file__).resolve().parents[1] / "qml" / "PerfHud.qml"
    engine.load(QUrl.fromLocalFile(str(qml)))
    return app.exec() if engine.rootObjects() else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
