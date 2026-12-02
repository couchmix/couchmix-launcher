# Zero-touch development kit acceptance

The December 2, 2026 private release rehearsal assembled both installers, the standalone CLI and the arm64 sysroot together. The CLI pins the OCI index built from the same commit, `f5ff6ee133f4dc5cd4a61ee6fcf2db581da8a889`. The archive was downloaded from Actions and independently checked against the CLI pin, both platform manifests and all 47 layer descriptors. [Private release rehearsal](https://github.com/couchmix/couchmix-launcher/actions/runs/46925592058)

| Release artifact | SHA-256 |
| --- | --- |
| `couchmix.pyz` | `09a0b9c9a3cf7a721c6638cbbc2f5c0f8ddf2c5cf1155635bfb4afe50cc6d328` |
| `couchmix-1` sysroot | `8834d8e6aab10babb9189f65542dbf63eb15ed8e8117a268a89f4de11010b707` |
| Two-platform OCI index | `70ce5335737f69d51ad858da070f0a6699f08117097c4f948261e4566262df90` |

## Hardware and simulator coverage

The installed CLI built the SDL3 starter as C and C++ on native Apple Silicon macOS, Linux x64 and ARM64, and Windows x64 and ARM64. The original `macos-15` job was cancelled before GitHub could assign a runner. A standard `macos-26` ARM64 runner used the same kit and passed both builds. [Apple Silicon retry](https://github.com/couchmix/couchmix-launcher/actions/runs/46929138370/job/143632459302)

A claimed physical ROCK 5C ran all ten cart archives produced by this kit. First frames took 0.299–1.910 s and SIGTERM exits took 0.024–0.101 s. Each cart paused, resumed and wrote its save. The same board installed a game, its cover and a content pack from `couchmix serve`, then updated them through the console catalog. [Ten archive hashes and physical measurements](rehearsal-native-carts.json) · [LAN distribution and Wi-Fi measurements](PUSH.md)

The 67 MB stored cart took a median 9.33 s to upload and durably prepare over Wi-Fi. Delta sync sent 32,787 game bytes for a one-file edit and completed in 4.18 s. Disconnecting a subsequent upload preserved the previous install and its running game. [Hardware benchmark](PUSH.md#physical-delta-sync-verification)

Microsandbox 0.8.4 with `--init` hands shutdown to the console's PID 1. Direct `msb stop -t 30` allowed the supervisor to finish a SIGTERM save, and restarting the guest recovered it. The spike recorded both the failing default invocation and the passing handoff, including deliberately delayed saves. [Milestone 0 evidence](M0.md)

On Halo's Linux x64 KVM host, the rehearsal kit booted the amd64 console and the jailed ARM64 starter rendered its first frame in 2.73 s. Chromium showed the 1080p and 4K displays, retrieved a compositor PNG, and received non-silent stereo on three successive audio connections. A Gamepad API button press changed the player's color. Home paused the game, shutdown took 2.38 s, and the next boot restored the saved color. [Linux x64 rehearsal receipt](release-sim-linux.json)

On hosted Ubuntu, the first run booted the viewer and subsequently lost read/write access to `/dev/kvm`. The release workflow now installs a udev rule scoped to the hosted runner's account. The repeat used the same CLI and OCI bytes, reached the first frame in 12.35 s, and passed the full browser, audio and save-recovery test. [Hosted KVM repeat](https://github.com/couchmix/couchmix-launcher/actions/runs/46928588078/job/143630486980)

The rehearsal's ARM64 guest ran under KVM on the physical ROCK 5C. `hello_sdl3.cmx` rendered 221 frames at 59.46 FPS on the private 1280×720 display. A direct `msb --local stop -t 30` with `probe.cmx` running took 2.538 s. After restart, the CLI recovered the expected save magic and a frame count of 294. The board claim was released after cleanup. [ARM64 simulator results](SIM.md)

On Windows 11 x64 with WHP, the rehearsal kit generated a fresh SDL3 starter and rendered its first frame in 7.78 s. Home paused and resumed it, and it exited 0.384 s after SIGTERM. Edge rendered the 1920×1080 noVNC canvas and received 31,680 stereo audio frames. A running probe wrote a new 417-frame save during `couchmix down`, and the next boot recovered it from the same ext4 volume. [Windows test procedure and results](WHP.md)

Remaining device checks are a physical Pi 5, a physical Bluetooth gamepad in the browser, an HVF guest boot on a capable Apple Silicon Mac, and WHP on Windows ARM64. The hosted Mac built the hardware SDK but could not create an HVF guest. The browser tests injected standard Gamepad API reports and verified the response in a rendered game. Windows ARM64 simulation is gated before runtime download. [Hosted macOS preflight and gamepad test](SIM.md) · [Windows host results](WHP.md)

## Local regression suites

| Suite | Passed | Environment skips |
| --- | ---: | ---: |
| `dev/tests` | 226 | 0 |
| `console/tests` | 772 | 38 |
| `console/runner/tests` | 49 | 9 |
| Console input tests | 77 | 16 |
| **Total** | **1,124** | **63** |
