"""A game's own Wayland socket, made through labwc's security context
(wp_security_context_manager_v1; docs/MILESTONE_021.md, "The jail"): the
compositor accepts the game's connection on a socket of ours and knows it
for a sandboxed client, so it can keep the privileged protocols (screen
capture, a virtual keyboard or pointer, layer shell, other windows, the
outputs) from it.

    ctx = SecurityContext.open(display_socket, path, app_id="couchmix-game")
    ...                              # bind path into the jail as wayland-0
    ctx.close()                      # the compositor stops accepting on it

A Wayland client of a few messages, in the wire format: no libwayland.
"""

import array
import os
import socket
import struct

INTERFACE = "wp_security_context_manager_v1"


def _string(s):
    b = s.encode() + b"\0"
    return struct.pack("<I", len(b)) + b + b"\0" * (-len(b) % 4)


def _message(obj, opcode, payload=b""):
    return struct.pack("<II", obj, (8 + len(payload)) << 16 | opcode) + payload


class WaylandError(RuntimeError):
    pass


class _Conn:
    def __init__(self, path, timeout=2.0):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        self.sock.settimeout(timeout)
        self.sock.connect(path)
        self.buf = b""

    def send(self, data, fds=()):
        if fds:
            self.sock.sendmsg([data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))])
        else:
            self.sock.sendall(data)

    def events(self):
        """(object, opcode, payload) as they come."""
        while True:
            while len(self.buf) >= 8:
                obj, word = struct.unpack_from("<II", self.buf)
                size = word >> 16
                if size < 8:
                    raise WaylandError("a malformed message from the compositor")
                if len(self.buf) < size:
                    break
                payload, self.buf = self.buf[8:size], self.buf[size:]
                yield obj, word & 0xFFFF, payload
            data = self.sock.recv(65536)
            if not data:
                raise WaylandError("the compositor closed the connection")
            self.buf += data

    def close(self):
        self.sock.close()


def globals_of(conn):
    """The registry's globals: {interface: (name, version)}."""
    conn.send(_message(1, 1, struct.pack("<I", 2)))  # wl_display.get_registry -> 2
    conn.send(_message(1, 0, struct.pack("<I", 3)))  # wl_display.sync -> 3
    found = {}
    for obj, opcode, payload in conn.events():
        if obj == 2 and opcode == 0:  # wl_registry.global
            name, n = struct.unpack_from("<II", payload)
            iface = payload[8:8 + n - 1].decode()
            version = struct.unpack_from("<I", payload, 8 + n + (-n % 4))[0]
            found[iface] = (name, version)
        elif obj == 3 and opcode == 0:  # wl_callback.done
            return found
        elif obj == 1 and opcode == 0:  # wl_display.error
            raise WaylandError(f"the compositor refused: {payload[8:].split(b'\\0')[0].decode(errors='replace')}")


class SecurityContext:
    """A listening socket at path whose clients the compositor treats as
    sandboxed, until close()."""

    def __init__(self, path, listen, close_w):
        self.path = path
        self._listen = listen
        self._close_w = close_w

    @classmethod
    def open(cls, display, path, app_id="couchmix-game", instance_id="", engine="couchmix"):
        conn = _Conn(display)
        listen = None
        close_r = close_w = None
        try:
            found = globals_of(conn)
            if INTERFACE not in found:
                raise WaylandError(f"the compositor has no {INTERFACE}")
            name, _ = found[INTERFACE]
            # wl_registry.bind(name, interface, version, new_id 4)
            conn.send(_message(2, 0, struct.pack("<I", name) + _string(INTERFACE) + struct.pack("<II", 1, 4)))
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            listen = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
            listen.bind(path)
            listen.listen(16)
            close_r, close_w = os.pipe()
            # create_listener(new_id 5, fd listen, fd close): fds go with the message
            conn.send(_message(4, 1, struct.pack("<I", 5)), fds=(listen.fileno(), close_r))
            conn.send(_message(5, 1, _string(engine)))       # set_sandbox_engine
            conn.send(_message(5, 2, _string(app_id)))       # set_app_id
            if instance_id:
                conn.send(_message(5, 3, _string(instance_id)))  # set_instance_id
            conn.send(_message(5, 4))                        # commit
            conn.send(_message(5, 0))                        # destroy: the listener stays
            # A round trip, so a protocol error shows here.
            conn.send(_message(1, 0, struct.pack("<I", 6)))
            for obj, opcode, payload in conn.events():
                if obj == 6 and opcode == 0:
                    break
                if obj == 1 and opcode == 0:
                    raise WaylandError("the compositor refused the security context: "
                                       + payload[8:].split(b"\0")[0].decode(errors="replace"))
        except BaseException:
            if listen is not None:
                listen.close()
                try:
                    os.unlink(path)
                except OSError:
                    pass
            for fd in (close_r, close_w):
                if fd is not None:
                    os.close(fd)
            raise
        finally:
            conn.close()
        os.close(close_r)  # the compositor has its own copy now
        listen.close()     # and of the listening socket
        return cls(path, None, close_w)

    def close(self):
        """The compositor stops accepting on the socket (connections already
        made carry on until the game goes)."""
        if self._close_w is not None:
            os.close(self._close_w)
            self._close_w = None
        try:
            os.unlink(self.path)
        except OSError:
            pass


if __name__ == "__main__":  # python3 -m runner.wayland: the globals plain, and in a security context
    import sys
    display = os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ.get("WAYLAND_DISPLAY", "wayland-0"))
    plain = globals_of(_Conn(display))
    path = os.path.join(os.environ["XDG_RUNTIME_DIR"], f"couchmix-sc-test-{os.getpid()}")
    ctx = SecurityContext.open(display, path)
    try:
        sandboxed = globals_of(_Conn(path))
    finally:
        ctx.close()
    hidden = sorted(set(plain) - set(sandboxed))
    print("hidden from a sandboxed client:", " ".join(hidden) or "nothing")
    print("left:", " ".join(sorted(sandboxed)))
    sys.exit(0)
