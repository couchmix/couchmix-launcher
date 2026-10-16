"""The runner (milestone 021): a cart's native program in a bubblewrap jail.

manifest  a cart's manifest.json and its program's ELF header
jail      the bwrap command line, the seccomp filter, the game's pid
run       couchmix-run, the same jail from a shell (tests, tools, devs)
shim.c    couchmix-shim.so, preloaded into the game: heartbeat and pause
"""
