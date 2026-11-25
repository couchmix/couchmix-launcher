"""The runner (milestone 021): a cart's native program, or a built-in
runtime adapter and its payload, in a bubblewrap jail.

manifest     a cart's manifest.json and its program's ELF header
jail         the bwrap command line, the seccomp filter, the game's pid
run          couchmix-run, the same jail from a shell (tests, tools, devs)
pack         the .cmx packer
saves        the save watcher
diagnostics  the thread sampler
wayland      the game's own Wayland security-context socket
network*     the per-launch pasta namespace, managed DNS, nftables endpoint
             policy, Moonlight lan_stream firewall and per-invocation grants
runtimes/    the built-in runtime adapters (runtimes/adapters.list)
shim.c       couchmix-shim.so, with shim_pulse.c, preloaded into the game:
             heartbeat, pause, audio fade and fullscreen
"""
