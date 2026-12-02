# Hardware push benchmark

**The median cold push and prepare took 9.3264 seconds over Wi-Fi.** This triggered the isolated delta-sync implementation. On the same ROCK 5C, a follow-up update transferred one edited asset and took 4.1801 seconds. [Draft PR #2](https://github.com/couchmix/couchmix-launcher/pull/2)

On December 1, 2026 (Pacific time), an x86_64 Linux development host uploaded a 67,176,854-byte `ZIP_STORED` SDL3 cart to a Radxa ROCK 5C. The board's SSH return route used its Wi-Fi interface `wlan0`. The fixture includes a 64 MiB incompressible asset. Each sample used a fresh private installation on the board's cart filesystem.

| Cold install | Push and durable prepare (s) | Supervisor prepare (s) |
| --- | ---: | ---: |
| 1 | 9.3264 | 3.0751 |
| 2 | 8.1734 | 2.1816 |
| 3 | 9.3592 | 2.9823 |

Timing starts immediately before the CLI's normal `install_cart` call and ends when the supervisor confirms durable publication. The total includes upload, transfer checks, and preparation. Fixture generation, SSH setup, supervisor startup, and cleanup take place outside the timed interval.

The board's installed supervisor expected an embedded `manifest.json` and refused a cart using the checkout's sibling `.cmx.json` format. The measured runs used the checkout's supervisor, library and runner in disposable directories, with a private control socket and storage. The measured supervisor file had SHA-256 `3fadb481d22bc769a32e708d622a2cfc074034ff8bd530c3070ea686422d8c9a`. The production service stayed idle throughout the benchmark. The board was claimed with `console/pi/claim.sh` using its existing verified OpenSSH identity.

## Reproduce

From a Linux or macOS checkout, select a paired Pi 5 or ROCK 5C while the TV is idle.

```sh
python3 dev/spikes/push-benchmark.py CONSOLE_ID
```

The script takes a unique claim with the paired SSH identity, checks the Wi-Fi route, runs three cold installations, cleans up its scratch directories, and releases the claim. Its JSON result includes the model, Wi-Fi interface, cart size, individual samples, median, and delta-sync decision. This benchmark never launches a game.

## Physical starter verification

After the benchmark, a locally rendered `install.sh` installed the zipapp on the x86_64 Linux development host. The CLI created two SDL3 projects and compiled the starter as C and as C++. Each `couchmix check` used the ROCK's existing compositor, jail, and shim with a disposable checkout supervisor. Both built ELF64 AArch64 executables used `/lib/ld-linux-aarch64.so.1` and required `libSDL3.so.0` and `libc.so.6`.

| Starter | First frame (s) | Peak RSS (bytes) | SIGTERM to normal exit (s) |
| --- | ---: | ---: | ---: |
| C | 0.1733 | 83,947,520 | 0.0668 |
| C++ | 0.2202 | 84,533,248 | 0.0598 |

Both games stayed alive past three seconds, paused and resumed on Home, and wrote their color setting before exit. The CLI captured a 1920×1080 frame of each game with the expected player and background colors. The production supervisor was idle after the tests, all private supervisor and game directories were removed, and the board claim was released.

## Native arm64 Linux development host

The ROCK 5C also served as the development host. On aarch64 Armbian 26.11.1 trixie with Python 3.13.5, the rendered `install.sh` installed the final zipapp (SHA-256 `4a3b75d7fa1ff34c1edbc05f42965e3b5274df34ab57872752c60dbaedb8921a`) in a disposable home directory. The test supplied the release artifacts through `COUCHMIX_ARTIFACT_DIR`. The CLI verified and extracted the pinned Linux aarch64 Zig 0.15.2 and `couchmix-1` sysroot on the board. Both SDKs were reused locally for the final starter check.

Two fresh `couchmix new` projects exercised the final SDL3 `build.py` on one ARM core with a 768 MiB compiler memory limit. One used C. The other compiled the starter as C++ and wrote to `std::clog` to exercise the C++ standard library. Each program included a local header with a space in its filename.

| Final native starter | Initial build with extracted SDK | Unchanged repeat | Header-only edit |
| --- | ---: | ---: | ---: |
| C | 22.686 s | 0.370 s | 0.588 s |
| C++ | 98.915 s | 0.362 s | 2.496 s |

Unchanged repeats preserved the object and executable inode, modification time, and SHA-256. Editing the included header changed both output hashes. Both `couchmix check --static --json` runs passed. Each ELF had four 16,384-byte-aligned load segments, the AArch64 glibc interpreter, and only `libSDL3.so.0` and `libc.so.6` in `DT_NEEDED`. These builds ran directly on the physical Linux ARM64 host. The kit, SDK, compiler caches and projects lived entirely in temporary board storage.

## Physical delta-sync verification

The isolated [delta-sync revision](https://github.com/couchmix/couchmix-launcher/commit/ea03c58902eeae6e117aaa01c11edb9c7edf944b) passed a physical test on the same ROCK 5C over `wlan0`. The test invoked the revision's normal hardware `push DIRECTORY` command, with its supervisor and validator staged from that exact Git commit. The private supervisor advertised `dev_delta_v1` and a maximum canonical stored archive size of 17,179,869,184 bytes (16 GiB). Prepacked archives retain full-upload behavior. The CLI also falls back to a full archive if the canonical directory inventory exceeds 8 MiB.

| Directory push | Binary game payload sent | Inventory and sibling manifest sent | CLI wall time | Supervisor preparation |
| --- | ---: | ---: | ---: | ---: |
| Cold, empty private install | 67,162,536 bytes | 590 bytes | 13.1415 s | 6.26 s |
| Edit one asset | 32,787 bytes | 590 bytes | 4.1801 s | 3.23 s |

These single-sample CLI timings include local packing, hashing and SSH setup. The protocol observer recorded the size and SHA-256 of each raw payload. The incremental row contained exactly one game blob, matching the changed asset byte-for-byte. The unchanged 64 MiB asset retained inode 755546 and the executable retained inode 755544 on device 45825. Both link counts rose from one to two across verified installations. The edited asset moved from inode 755545 to inode 755614. The incremental push reduced the transfer to 32,787 game bytes, but still took more than three seconds.

A third push disconnected 8,192 bytes into a 2,097,175-byte replacement. The CLI failed with a short-transfer error. The published receipt, file digests and inodes stayed unchanged. The game retained its original PID, process start time and launch ID, paused and resumed on Home, then relaunched successfully from the prior install.

The same CLI pushed a small directory to a second private supervisor running the predecessor revision `bbf634a`, which does not advertise delta support. It transferred the complete 15,682-byte archive and its 230-byte sibling manifest. Both disposable supervisors and their storage were cleaned up, and the claim status returned `No claim.`

### Archive writes after the delta I/O fixes

On December 2, 2026, the claimed ROCK 5C repeated the Wi-Fi test at `fbf6711d`. Growing an asset from 12 KiB to 32,787 bytes left the 64 MiB asset at the same archive offset and preserved its installed inode. The cold push took 13.41 s. The edit transferred 32,787 game bytes and took 4.12 s end to end, including 3.30 s of supervisor preparation. On this workload the improvement was in bytes written. Full push time remained above three seconds. [Tested implementation](https://github.com/couchmix/couchmix-launcher/commit/fbf6711dffa76fc250d494ca2c5a0bffd22adfce)

| Supervisor counter | Warm edit (bytes) |
| --- | ---: |
| Installed tree data written | 32,787 |
| ZIP data and metadata written | 33,223 |
| Spare ZIP bytes compared before writing | 67,150,492 |
| Staged ZIP bytes reread for hashing | 33,020 |
| Source bytes hashed | 67,183,035 |

Disconnecting after 8,192 bytes of the next upload preserved the previous install and running PID. The game then paused, resumed, and relaunched from that install. A separate legacy supervisor accepted the full archive fallback. Both private services were cleaned up and the board claim was released.

## Physical LAN distribution verification

On December 2, 2026, a Linux x86_64 host installed the locally built zipapp with the rendered `install.sh` and ran `couchmix serve`. The installed artifact's SHA-256 was `cfd306a1856dfea4d49b734468db20436fb5d01c8c028dda3742a88db12a4428`. The claimed ROCK 5C reached the publisher over `wlan0`. Its temporary current-checkout supervisor used the normal URL policy and a private library. The CLI used a disposable pairing record referencing the existing verified OpenSSH host key and identity.

The probe sent the launcher's `add` command for the printed catalog URL, read its game listing, and sent `add` for the listed manifest. The board installed the cart, cover and essential content pack. The host then stopped the publisher, changed the cart and pack, bumped the release, and started `serve` again on the same port. The catalog and game manifest URLs stayed identical. `check_update` advertised version 1.0.2 and `update` replaced the cart and pack under the same game ID.

| Operation | Time through durable sync and remote file checks | Installed pack bytes | Installed pack SHA-256 |
| --- | ---: | ---: | --- |
| Add catalog and install release 1 | 1.057 s | 50,000 | `de1d48dd5452cc01d388f7e569ff61a805562d5769ed00cdf08096c9424fe890` |
| Check and apply release 2 | 1.336 s | 50,000 | `3ee46a3ee597a167a0c1fbe86259f1f494f25d3651f74f45769a49e5690c0b87` |

The HTTP log recorded successful GETs for both carts, both covers and both revisions of the pack. After each sync the board's installed executable, release marker and pack matched the source bytes by SHA-256. Exiting each publisher closed its TCP listener and revoked its SSH-backed grant. The production supervisor stayed idle. The temporary supervisor and library were removed and the board claim was released.
