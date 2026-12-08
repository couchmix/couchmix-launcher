#!/usr/bin/env python3
# A stand-in for bwrap and the game in its jail: reads the
# arguments the supervisor gives bwrap, says the jail's first process on
# --info-fd as bwrap does, and runs a fake game under a fake reaper there,
# as bwrap's reaper runs the game. The game does what <dir>/fake-mode says:
# the shim's heartbeat lines (I, F, S, R) on COUCHMIX_HEARTBEAT_FD, a
# pause on S from COUCHMIX_CONTROL_FD until R, a save into the directory
# bound at /save, and load progress (A) as a game may send it. Each start
# is recorded in fake-argv.jsonl (bwrap's arguments), and its jail's pids
# in fake-pids.jsonl. bwrap exits as the game did, a signal as 128 + n.
#
# Modes: run; stall (no frame, dies on SIGTERM); stall_deaf (ignores it);
# frame_after_term; slow_start (1 s before its first frame); chatty (2 KB of
# log a frame); crash, or trap (SIGSEGV after frame 1); crash_after_log
# (the loader's and bwrap's lines after its frames, then exit 127);
# missing_library (the loader's line, exit 127, before anything);
# jail_failed (bwrap's own failure, exit 1, no game); no_save; save_on_quit
# (its one save as it quits, not at frame 5); big_save (a
# save past COUCHMIX_SAVE_MAX at frame 10; big_save_late at frame 90); many_saves (10,001 files at
# frame 10); cache (128 KiB into its shader cache, bound at
# /var/cache/mesa, at frame 3, as Mesa writes it); big_cache (a file past
# the cache's 256 MiB cap there at frame 10); exit_early (exit 0 at frame
# 12); stuck_exit (never exits after a quit); spin (a loop at frame 30);
# load, load_log, load_twice, load_stall, load_flat, load_quiet,
# load_endless (at frame 30), load_first, load_first_endless (before the
# first frame); threads_play, threads_hang, threads_abort, threads_load
# (threads until one is refused, at frame 30), threads_at_start; slow_info
# (bwrap says the jail's pid 2 s late; the game stalls, as in stall);
# glfw (no SIGTERM handler, as GLFW has none: SIGTERM kills it; it saves
# and exits when its window is closed, which the kit's wlrctl says with
# <dir>/fake-closed; its window is <dir>/fake-window from its first frame;
# a Q writes <dir>/fake-q, "closed" or "open", as the window was then);
# glfw_deaf (the same, but it takes no notice of the close); glfw_slow
# (2.4 s to save once closed); glfw_load (a 5 s load at frame 30, which
# the close waits for); glfw_gone (closed, it takes its window down first,
# then saves 1.5 s later); slow_present (a game taking 1.8 s to present,
# before it stops at an S); stuck_paused (ignores resume and quit);
# drawn (the shim's D lines, the size it draws at, at frames 2 to 5:
# 1920x1080 twice, then 1280x720, then one that isn't numbers);
# drawn_exit (1920x1080 at frame 2, 1280x720 at frame 3, and an exit at
# frame 4).
import ctypes, json, os, signal, sys, threading, time
here = os.path.dirname(os.path.abspath(__file__))
mpath = os.path.join(here, "fake-mode")
mode = open(mpath).read().strip() if os.path.exists(mpath) else "run"
argv = sys.argv[1:]
with open(os.path.join(here, "fake-argv.jsonl"), "a") as f:
    f.write(json.dumps(argv) + "\n")
ARITY = {"--setenv": 2, "--bind": 2, "--ro-bind": 2, "--ro-bind-try": 2, "--dev-bind": 2, "--dev-bind-try": 2,
         "--symlink": 2, "--file": 2, "--perms": 1, "--size": 1, "--tmpfs": 1, "--dir": 1, "--proc": 1,
         "--dev": 1, "--chdir": 1, "--hostname": 1, "--seccomp": 1, "--info-fd": 1, "--remount-ro": 1,
         "--ro-bind-data": 2, "--block-fd": 1, "--sync-fd": 1}
env, binds, info_fd, cmd, i = {}, {}, None, [], 0
while i < len(argv):
    a = argv[i]
    if a == "--":
        cmd = argv[i + 1:]
        break
    n = ARITY.get(a, 0)
    if a == "--setenv":
        env[argv[i + 1]] = argv[i + 2]
    elif a in ("--bind", "--ro-bind", "--dev-bind"):
        binds[argv[i + 2]] = argv[i + 1]
    elif a == "--info-fd":
        info_fd = int(argv[i + 1])
    i += 1 + n
if mode == "jail_failed":
    print("bwrap: Creating new namespace failed: Operation not permitted", file=sys.stderr, flush=True)
    sys.exit(1)
save_dir = binds.get("/save")
cache_dir = binds.get("/var/cache/mesa")
xdg_cache_dir = binds.get("/var/cache/xdg")
us = lambda: int(time.monotonic() * 1e6)


def die_with(sig=signal.SIGKILL):
    # As the jail's processes die with its first: the kernel kills a pid
    # namespace's processes when its init goes.
    try:
        ctypes.CDLL(None).prctl(1, int(sig), 0, 0, 0)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def game():
    die_with()
    # The reaper's SIG_IGN isn't the game's: a game dies of SIGTERM unless
    # it handles it, as SDL's does.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    if mode == "missing_library":
        print(f"{cmd[0]}: error while loading shared libraries: libfoo.so.1: cannot open shared object file: "
              "No such file or directory", file=sys.stderr, flush=True)
        os._exit(127)
    fd = int(env.get("COUCHMIX_HEARTBEAT_FD", "-1"))

    class Heartbeat:
        """As the shim's: a supervisor that's gone (EPIPE) doesn't end the
        game, which plays on until the next supervisor stops it."""
        def __init__(self, f):
            self.f = f

        def write(self, line):
            try:
                self.f.write(line)
            except OSError:
                pass
    hb = Heartbeat(os.fdopen(fd, "w", buffering=1) if fd >= 0 else open(os.devnull, "w"))
    glfw = mode in ("glfw", "glfw_deaf", "glfw_slow", "glfw_load", "glfw_gone")
    window, closed = os.path.join(here, "fake-window"), os.path.join(here, "fake-closed")
    for f in (window, closed, os.path.join(here, "fake-q")):
        if os.path.exists(f):
            os.remove(f)
    ctl = int(env.get("COUCHMIX_CONTROL_FD", "-1"))
    held, quitting = [], []

    def control():
        while ctl >= 0:
            c = os.read(ctl, 1)
            if not c:
                return
            if c == b"S":
                held.append(1)
            elif c == b"R":
                held.clear()
            elif c == b"Q":
                if glfw:
                    with open(os.path.join(here, "fake-q"), "w") as f:
                        f.write("closed" if os.path.exists(closed) else "open")
                held.clear()
                quitting.append(1)
    threading.Thread(target=control, daemon=True).start()

    def spawn_until_refused(limit=512):
        gate = threading.Event()
        n = 0
        while n < limit:
            try:
                threading.Thread(target=gate.wait, daemon=True).start()
            except RuntimeError:
                print(f"fake: thread {n + 1} refused", flush=True)
                return n
            n += 1
        print(f"fake: {n} threads and none refused", flush=True)
        return n
    if mode == "threads_at_start":
        print("fake: starting", flush=True)
        spawn_until_refused()
        os.abort()
    if mode in ("stall", "slow_info"):
        print("fake: starting", flush=True)
        while True:
            time.sleep(1)
    if mode == "stall_deaf":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        print("fake: starting", flush=True)
        while True:
            time.sleep(1)
    if mode == "frame_after_term":
        term = []
        signal.signal(signal.SIGTERM, lambda *_: term.append(1))
        print("fake: starting", flush=True)
        while not term:
            time.sleep(0.02)
        hb.write(f"I 1 {16 << 20} {us()}\n")
        for frame in range(1, 6):
            hb.write(f"F {frame} {us()}\n")
            time.sleep(1 / 60)
        time.sleep(0.3)
        os._exit(0)
    if mode == "slow_start":
        time.sleep(1.0)
    if mode == "chatty":
        print("fake: a chatty game", flush=True)
    stop = []
    if not glfw:
        signal.signal(signal.SIGTERM, lambda *_: stop.append(1))

    def big_load(n=1, size=256 << 20, steps=12):
        for k in range(1, steps + 1):
            time.sleep(0.25)
            if mode == "load_log":
                print(f"load {n} step {k} " + "x" * 65536, flush=True)
            hb.write(f"A {n} {us()} {size * k // steps} {size}\n")

    def endless_loads():
        n = 1
        while True:
            time.sleep(0.25)
            hb.write(f"A {n} {us()} {1 << 20} {1 << 20}\n")
            n += 1
    if mode == "load_first":
        big_load()
    if mode == "load_first_endless":
        endless_loads()
    hb.write(f"I 1 {int(env.get('COUCHMIX_SAVE_MAX', '0'))} {us()}\n")
    frame = 0
    suspended = noticed = False
    while not stop:
        if held and mode == "slow_present" and not suspended and not noticed:
            # A slow frame (saving or compiling a shader) delays the next pause checkpoint.
            noticed = True
            time.sleep(1.8)
            frame += 1
            hb.write(f"F {frame} {us()}\n")
            continue
        if held:
            if not suspended:
                suspended = True
                hb.write(f"S {frame} {us()}\n")
            while mode == "stuck_paused":
                time.sleep(1)
            time.sleep(0.25)
            continue
        noticed = False
        if suspended:
            suspended = False
            if not quitting:
                hb.write(f"R {frame} {us()}\n")
        frame += 1
        hb.write(f"F {frame} {us()}\n")
        if frame == 1 and glfw:
            open(window, "w").close()
        if glfw and mode != "glfw_deaf" and os.path.exists(closed):
            break
        if frame == 1 and mode in ("crash", "trap"):
            os.kill(os.getpid(), signal.SIGSEGV)
        if frame == 3 and mode == "crash_after_log":
            print(f"{cmd[0]}: error while loading shared libraries: liblate.so.1: cannot open shared object "
                  "file: No such file or directory", flush=True)
            print("bwrap: not the jail's: a line of the game's own", flush=True)
            os._exit(127)
        if mode == "drawn" and 2 <= frame <= 5:
            hb.write({2: f"D 1920 1080 {us()}\n", 3: f"D 1920 1080 {us()}\n", 4: f"D 1280 720 {us()}\n",
                      5: f"D wide high {us()}\n"}[frame])
        if mode == "drawn_exit" and 2 <= frame <= 4:
            if frame == 4:
                os._exit(0)
            hb.write({2: f"D 1920 1080 {us()}\n", 3: f"D 1280 720 {us()}\n"}[frame])
        if frame == 5 and save_dir and mode not in ("no_save", "save_on_quit") and not glfw:
            with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
                f.write(b"fakesave")
            os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
        if (frame, mode) in ((10, "big_save"), (90, "big_save_late")) and save_dir:
            with open(os.path.join(save_dir, "huge.bin"), "wb") as f:
                f.truncate(int(env.get("COUCHMIX_SAVE_MAX", "0")) + 1)
        if frame == 3 and cache_dir and mode == "cache":
            os.makedirs(os.path.join(cache_dir, "mesa_shader_cache_db", "part0"), exist_ok=True)
            with open(os.path.join(cache_dir, "mesa_shader_cache_db", "part0", "mesa_cache.db"), "wb") as f:
                f.write(b"s" * (128 << 10))
            if xdg_cache_dir:
                with open(os.path.join(xdg_cache_dir, "app.cache"), "wb") as f:
                    f.write(b"x" * (64 << 10))
        if frame == 10 and cache_dir and mode == "big_cache":
            with open(os.path.join(cache_dir, "huge.bin"), "wb") as f:
                f.truncate((256 << 20) + 1)
        if frame == 10 and xdg_cache_dir and mode == "big_xdg_cache":
            with open(os.path.join(xdg_cache_dir, "huge-xdg.bin"), "wb") as f:
                f.truncate((256 << 20) + 1)
        if frame == 10 and save_dir and mode == "many_saves":
            os.makedirs(os.path.join(save_dir, "many"), exist_ok=True)
            for n in range(10001):
                open(os.path.join(save_dir, "many", str(n)), "w").close()
        if mode == "chatty":
            print(f"chatty {frame} " + "x" * 2000, flush=True)
        if frame == 30 and mode == "load_endless":
            endless_loads()
        if frame == 30 and mode in ("load", "load_log"):
            big_load()
        if frame == 30 and mode == "glfw_load":
            big_load(steps=20)
        if frame == 30 and mode in ("load_twice", "load_stall", "load_flat", "load_quiet"):
            loads = [(1, 256 << 20, 12)] + ([(2, 128 << 20, 6)] if mode == "load_twice" else [])
            for n, size, steps in loads:
                for k in range(1, steps + 1):
                    time.sleep(0.25)
                    if mode == "load_quiet" and k > 4:
                        while True:
                            time.sleep(1)
                    done = size * k // steps
                    if mode == "load_stall":
                        done = min(done, size // 3)
                    if mode == "load_flat":
                        done = 0
                    hb.write(f"A {n} {us()} {done} {size}\n")
            while mode in ("load_stall", "load_flat"):
                time.sleep(0.25)
                hb.write(f"A 1 {us()} {done} {size}\n")
        if frame == 30 and mode == "spin":
            while True:
                pass
        if frame == 30 and mode.startswith("threads_"):
            spawn_until_refused()
            if mode == "threads_abort":
                os.abort()
            if mode == "threads_load":
                big_load()
            while mode == "threads_hang":
                time.sleep(1)
        if frame == 12 and mode == "exit_early":
            os._exit(0)
        time.sleep(1 / 60)
    if mode == "save_on_quit" and save_dir:
        with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
            f.write(b"quitsave")
        os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
    if glfw:
        if mode == "glfw_slow":
            time.sleep(2.4)
        if mode == "glfw_gone":
            os.remove(window)
            time.sleep(1.5)
        if save_dir:
            with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
                f.write(b"closesave")
            os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
        if os.path.exists(window):
            os.remove(window)
    if mode == "stuck_exit":
        print("fake: saved, and stuck on the way out", flush=True)
        while True:
            time.sleep(1)
    os._exit(0)


def status(st):
    code = os.waitstatus_to_exitcode(st)
    return 128 - code if code < 0 else code


reaper = os.fork()
if reaper == 0:
    if "--die-with-parent" in argv:
        die_with()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a pid namespace's init has no handler
    pid = os.fork()
    if pid == 0:
        try:
            game()
        finally:
            os._exit(1)
    with open(os.path.join(here, "fake-pids.jsonl"), "a") as f:
        f.write(json.dumps({"jail": os.getpid(), "game": pid}) + "\n")
    _, st = os.waitpid(pid, 0)
    os._exit(status(st))
if info_fd is not None:
    if mode == "slow_info":
        time.sleep(2.0)  # a bwrap slow to say its jail's pid
    os.write(info_fd, json.dumps({"child-pid": reaper}).encode())
    os.close(info_fd)
_, st = os.waitpid(reaper, 0)
sys.exit(status(st))
