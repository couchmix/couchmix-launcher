# Zero-touch development kit acceptance

The original private release candidate passed the four-host CI run and the ROCK 5C checks. Three physical checks across two setups were deferred for this milestone. The audit fixes have a separate verification record below. [Deferred device checks](#deferred-device-checks)

## Follow-up review

Two builds from the 305 verified Debian packages produced the same 175,238,203-byte sysroot, SHA-256 `7d970f6af447680401f015d02a76516cbaf4f15d9e251c34aae00de5dc1e37bc`. The SDK test builds and audits a game that links SDL2, SDL2_image, SDL2_mixer, SDL2_net and SDL2_ttf with an SDK cache path containing spaces. The installed kits on macOS 15 ARM64, Linux x64 and ARM64, and Windows x64 reported all five shared libraries in the resulting aarch64 ELF. [Four-host native verification](https://github.com/couchmix/couchmix-launcher/actions/runs/46972291699)

A Linux KVM guest served a nested 16 MiB asset from its state disk and rejected an occupied port before the CLI read the payload. On a normal direct stop, the shutdown test verified both ext4 journals and recovered the saved file after restart. With the checkpoint mount deliberately failing, the guest made five attempts, synced and powered off in 6.6 seconds. This fallback can require journal recovery on the next boot.

Chromium downloaded a successful screenshot and displayed capture failures in the live session. A separate test confirmed that the guest audio service reaped daemons that ignored SIGTERM. [Local regression suites](#local-regression-suites)

The first macOS 26 run exposed a linker failure in the native zstd decoder. Selecting Zig’s bundled Darwin headers and libSystem stubs for the host helpers fixed it. The installed kit then passed the SDL3 C and C++ builds and SDL2 CMake check on an Apple Silicon macOS 26 runner. [Initial failure](https://github.com/couchmix/couchmix-launcher/actions/runs/46971514734) · [Passing macOS 26 run](https://github.com/couchmix/couchmix-launcher/actions/runs/46972728159)

At `8f943b88` the CLI assembled independently from the two CI images matched the hosted zipapp byte for byte (SHA-256 `62725f11cedb78732b97eefa8ea02626e63b2c6b7371346c421891ac70d6a3c8`). The Linux KVM and Windows 11 x64 WHP guests on Halo rendered the first frame in 2.73 s and 9.23 s respectively. Both exercised four controllers, stereo audio, 1080p and 4K, screenshot capture, SIGTERM and save recovery after restart. Windows also deleted the caller’s working directory while the attached guest stayed ready, then shut down cleanly. [CI kit](https://github.com/couchmix/couchmix-launcher/actions/runs/46973093398/artifacts/15657714253)

The final private release rehearsal at `8f943b88` passed all required jobs, including all four native SDK builds, Windows embedded Python, and the two installed simulators. The branch rehearsal skipped publication. [Final release workflow](https://github.com/couchmix/couchmix-launcher/actions/runs/46973093398)

On hosted CI, one Linux run missed the 15-second first-frame limit and a Windows PID 1 handoff probe timed out at 30 seconds. The repeat used the same release artifacts and deadlines. Both installed simulators passed, including the Windows shutdown probe, stereo audio, four controllers and save recovery. First frame took 9.67 s on Linux and 10.70 s on Windows. [Linux timeout](https://github.com/couchmix/couchmix-launcher/actions/runs/46973093398/job/143807626798) · [Windows timeout](https://github.com/couchmix/couchmix-launcher/actions/runs/46973093398/job/143807627250) · [Passing Linux receipt](https://github.com/couchmix/couchmix-launcher/actions/runs/46973093398/artifacts/15658380813) · [Passing Windows receipt](https://github.com/couchmix/couchmix-launcher/actions/runs/46973093398/artifacts/15659066070)

## Audit fixes at `fbf6711d`

The private manual release run built the Linux AMD64 and ARM64 images and assembled the installation kit. Two independent builds produced the same 175,236,674-byte sysroot, SHA-256 `64b4b456bdff0b29dabc63cfcc2afc5428e8bf4da9daaddade19287a96c29760`. Both Linux architectures and Windows x64 installed the kit and built the C and C++ carts. Windows also passed the installer test with embedded Python. [Private release run](https://github.com/couchmix/couchmix-launcher/actions/runs/46951780700) · [Kit](https://github.com/couchmix/couchmix-launcher/actions/runs/46951780700/artifacts/15646155015)

This older kit did not receive a native macOS SDK result. GitHub cancelled two macOS 15 jobs and a macOS 26 job before checkout because it could not allocate a hosted Apple Silicon runner. [First macOS 15 attempt](https://github.com/couchmix/couchmix-launcher/actions/runs/46951780700/job/143720257823) · [macOS 15 retry](https://github.com/couchmix/couchmix-launcher/actions/runs/46951780700/job/143731419440) · [macOS 26 attempt](https://github.com/couchmix/couchmix-launcher/actions/runs/46955249949/job/143727616787)

The installed Linux and Windows x64 simulators reached the first frame in 12.33 s and 11.34 s respectively. Both browsers received stereo audio, delivered independent input from four simulated controllers, switched to 4K, and recovered the saved game color after a restart. The Windows job booted the production CLI inside the hosted runner's job object. [Linux receipt](https://github.com/couchmix/couchmix-launcher/actions/runs/46951780700/artifacts/15644934073) · [Windows WHP receipt](https://github.com/couchmix/couchmix-launcher/actions/runs/46951780700/artifacts/15644913934)

Local suites completed 1,206 tests with 72 environment skips and zero failures. A separate real KVM shutdown check verified clean ext4 journals while a process held a log open. The ROCK 5C wrote 33,223 archive bytes for a 32,787-byte edit and kept the game running through a cancelled update. [Wi-Fi results](PUSH.md#archive-writes-after-the-delta-io-fixes)

## Shared libraries, file watching and distribution

The private rehearsal at `fed7338a2b78cea93d056c08f47212faeadd62da` packages the exact source tree of `f344b0b`. Both rendered installers pin the CLI below. Verification covered the sysroot, both platform manifests and all 47 unique image layers. [Download the installers, CLI and sysroot](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235/artifacts/15637985843) · [Download the OCI image](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235/artifacts/15635254765)

| Artifact at `fed7338a` | SHA-256 |
| --- | --- |
| `couchmix.pyz` | `911942b7f8b0f8184cc79cec567e421529e1b73f0e26f44a04a93d0b3344e6cf` |
| `couchmix-1` sysroot | `8834d8e6aab10babb9189f65542dbf63eb15ed8e8117a268a89f4de11010b707` |
| Two-platform OCI index | `6855bd7e69c567445a88c0062e51dad3820afe304e6f31b33a22341ab1f03f2f` |

All four native development hosts installed the kit, cross-built C and C++ starters, and checked each cart's runtime contract. The Windows x64 job also checked the private SSH key permissions under a standard account. CI passed, and the workflow skipped public promotion on the verification branch. [Release workflow](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235) · [Apple Silicon macOS carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235/artifacts/15637479969) · [Linux x64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235/artifacts/15638331733) · [Linux ARM64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235/artifacts/15638662226) · [Windows x64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235/artifacts/15639686443)

The installed Linux x64 simulator rendered the first game frame in 14.36 s, paused and resumed cooperatively, and exited in 0.29 s after SIGTERM. Chromium displayed 1080p and 4K, received stereo audio on three connections, and delivered input from four independent browser gamepads to the SDL game. The next boot recovered its saved color. [Hosted browser and simulator measurements](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235/artifacts/15639266502)

A fresh Linux installation exercised `couchmix new` followed by `couchmix dev --target sim`. The interactive session installed the pinned runtime and compiler from upstream. A source edit appeared in both the browser and terminal log within 1.51 s. The private rehearsal supplied the unpublished CLI, sysroot and OCI image. [First-launch and hot-reload measurements](SIM.md#first-interactive-launch-from-a-clean-installation)

Windows 11 x64 booted the downloaded kit on an empty simulator volume in 27.63 s. The starter rendered its first frame in 8.91 s and exited 0.29 s after SIGTERM. Edge displayed 1080p and received 27,840 stereo frames. Stopping and restarting a live probe recovered its new 132-frame save. [Windows WHP measurements](WHP.md#cold-launch-with-the-release-kit)

The physical ROCK 5C ran all eight downloaded C and C++ carts. Each launched in 0.31–2.28 s, paused, resumed and saved after SIGTERM. On the same board, the native ARM64 simulator rendered 233 frames at 59.99 FPS. A direct `msb --local stop -t 30` took 2.65 s, and the next boot recovered the probe’s 286-frame save. The board was idle and both claims had been released when testing finished. [Eight physical carts and ARM64 save recovery](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/fed7338-rock.json)

The physical ROCK 5C ran the same SDL3 executable twice with different builds of `libcmxprobe.so.1`. After editing the CMake library and repeating `couchmix run`, the game logged and saved 83 in place of the original 17. The executable SHA-256 stayed identical. The library on the board matched the new CMake output. Both games passed Home, resume and SIGTERM checks. This test used a locally installed CLI built from `f344b0b`. [Physical library replacement measurements](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/versioned-library-rock.json)

The downloaded shell installer installed the release CLI in a clean home directory on Linux with Python 3.9.25. The CLI scaffolded and built a game, then served it over HTTP. Its source manifest referenced `./%63over.png?revision=4` and `./packs/Episode%201.pck`. The test followed the served catalog, downloaded both assets and verified that the compressed cart contained just the executable. The watcher tests also exercised an ignored directory with an escaped space outside a Git checkout, and a tracked filename beginning with `:(glob)` inside a checkout.

On Windows 11 x64, `couchmix build --bundle-from` replaced a library from a path containing spaces and Unicode while retaining the game executable's digest and modification time. The packaged cover and content pack matched their source bytes through the Windows HTTP server. A prepacked push installed the same cover on the simulator. [Windows SDK and asset measurements](WHP.md#windows-sdk-rebuild-and-distribution-acceptance)

## Launcher-readiness rehearsal

The December 2, 2026 private rehearsal passed with launcher frame readiness enabled. The release CLI waits for the launcher window to map before reporting that the TV is ready. The candidate revision `74517f76b067440ec391cae1d4dc19be11d8b8e0` has the exact source tree of `e6f4d36`. Both console image builds, kit assembly, all four native SDK jobs and the installed Linux simulator smoke test passed. The workflow skipped tag-only public promotion. [Release workflow](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970)

| Artifact at `74517f7` | SHA-256 |
| --- | --- |
| `couchmix.pyz` | `a1ef2aec53cd6b4a8eab61a7c1a097c36cbcdc09e9712146f22e73e5e9cde33c` |
| `couchmix-1` sysroot | `8834d8e6aab10babb9189f65542dbf63eb15ed8e8117a268a89f4de11010b707` |
| Two-platform OCI index | `9050f0330315bc3debb0f75ae72137e41f9a39075f241420799174766e8acbc8` |
| Extracted OCI tar file | `a57ed658b2334b6caf93de9bf286f4916fd9b38097ea6553c736f8875ec3b1af` |

The rendered installers point to the same CLI. Independent verification matched the CLI's pins to the sysroot, OCI index, both platform manifests, their source revision labels and all 47 unique image layers. [Download the installers, CLI and sysroot](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970/artifacts/15637485275) · [Download the OCI archive](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970/artifacts/15637340428)

Each native host installed the kit, built and audited the SDL3 starter as C and C++, and produced two cart archives. All eight archives matched the SHA-256 values in their receipts. The Windows x64 job verified SSH pairing-key permissions as a standard user. [Apple Silicon macOS carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970/artifacts/15637330800) · [Linux x64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970/artifacts/15637260920) · [Linux ARM64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970/artifacts/15637415598) · [Windows x64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970/artifacts/15635843478)

The physical ROCK 5C ran all eight archives from this release. First frames arrived in 0.32–1.95 s, and games exited 0.028–0.133 s after SIGTERM. Every cart paused, resumed and saved its expected color. The console returned to idle and the board claim was released. [Eight carts verified on ROCK 5C](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/readiness-native-carts.json)

On hosted Linux x64 the game rendered its first frame in 7.66 s, paused and resumed cooperatively, and exited 0.18 s after SIGTERM. The jailed SDL3 game responded independently to four controllers injected through Chromium’s Gamepad API. Chromium received stereo audio on three connections, displayed 1080p and 4K and captured a compositor screenshot. Stopping the guest took 2.87 s, restarting it took 3.39 s, and the game recovered its saved color. [Four-player browser and simulator receipt](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970/artifacts/15634903090)

On native Linux ARM64, `couchmix up` returned in 10.81 s after the launcher mapped its window. The SDL3 cart rendered 224 frames at 60.2 FPS. A direct `msb stop -t 30` took 2.54 s with the save probe running. After restarting the guest, the probe recovered its 290-frame save. [ARM64 readiness and save receipt](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/arm64-launcher-readiness.json)

On Windows 11 x64 under WHP, three fresh simulator volumes booted to a ready launcher in 29.06–32.26 s. Launching the unmodified SDL3 starter immediately afterward took 7.25, 7.24 and 7.34 s to first frame against the 15 s game-launch limit. Each game paused, resumed and exited within 0.44 s of SIGTERM. Edge rendered the 1080p console and received 33,120 stereo audio frames. With a probe playing, `couchmix down` took 3.25 s. Restarting recovered its new 149-frame save. [Windows WHP measurements](WHP.md#cold-launch-with-the-release-kit)

## Previous four-host rehearsal

The December 2, 2026 private release rehearsal passed on the four supported development hosts. Its revision `0d7d667cfff50171b34bfedcce8a12ef3a0acc96` has the same source tree as the integrated Windows x64-only revision `a567f12`. The workflow built the AMD64 and ARM64 guests, assembled the installation kit and exercised the installed Linux x64 simulator. GitHub skipped the tag-only publication job on the rehearsal branch. [Four-host release workflow](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998)

Each host used its rendered installer, then built and audited the SDL3 starter as C and C++. All eight downloaded cart archives matched the build receipts. The Windows job also verified SSH pairing-key permissions under a standard account. [Apple Silicon macOS carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998/artifacts/15636736731) · [Linux x64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998/artifacts/15636143870) · [Linux ARM64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998/artifacts/15636421825) · [Windows x64 carts](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998/artifacts/15635897246)

The downloaded kit and OCI archive were checked against the CLI's embedded pins, both platform manifests, their source revision labels and all 47 unique layers. [Installers, CLI and sysroot](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998/artifacts/15634881990) · [Two-platform OCI archive](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998/artifacts/15635973454)

| Rehearsal artifact at `0d7d667` | SHA-256 |
| --- | --- |
| `couchmix.pyz` | `7239a0a1988677e855982d1cc985707c2d626ff5a2ff3e6f71474fe08efc63e0` |
| `couchmix-1` sysroot | `8834d8e6aab10babb9189f65542dbf63eb15ed8e8117a268a89f4de11010b707` |
| Two-platform OCI index | `0317d9e9fdd855d931ec759d326c9a34bba904648bdfe9fd9ce6fa961e3be506` |
| Extracted OCI tar file | `2003b73b23fe56e84df31c44763ce6a07f5de2e88d154b1dcd22bd2ed475eeb6` |

On hosted Linux x64 the game rendered its first frame in 11.23 s, paused and resumed cooperatively, and exited 0.36 s after SIGTERM. Chromium received stereo audio on three connections, sent a gamepad button press, switched between 1080p and 4K and captured a compositor screenshot. Stopping the guest took 2.65 s and restarting it took 3.23 s. The game recovered its saved color. [Installed simulator receipt](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998/artifacts/15635921745)

A physical ROCK 5C ran the eight cart archives from `0d7d667`. Every cart saved after its pause and resume check. First frames took 0.30–0.49 s and SIGTERM exits took 0.033–0.073 s. [Physical cart hashes and measurements](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/four-host-native-carts.json)

Chromium’s **Push to Paired TV** button deployed the current build to the ROCK 5C in 1.62 s. The executable on the board matched the local build, and the previously running game kept its PID. [Browser and board measurements](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/paired-tv-hud.json)

## Earlier five-host rehearsal

The previous December 2, 2026 rehearsal also ran a Windows ARM64 SDK job. Those historical results are recorded below. [Earlier release workflow](https://github.com/couchmix/couchmix-launcher/actions/runs/46927931669)

The kit was built from `e84bae3c6b368adff849a65f691a73e474794a5d`. This revision changes the hosted Linux runner's KVM permissions. Its source for the CLI, native SDK, starter and guest matches the preceding rehearsal. Independent verification checked the CLI, sysroot, both OCI manifests and the 47 layers in the downloaded image. [Installers, CLI and sysroot](https://github.com/couchmix/couchmix-launcher/actions/runs/46927931669/artifacts/15632687617) · [Multi-architecture OCI archive](https://github.com/couchmix/couchmix-launcher/actions/runs/46927931669/artifacts/15633062011)

| Rehearsal artifact at `e84bae3` | SHA-256 |
| --- | --- |
| `couchmix.pyz` | `2a756891cbe7e68dcb36fc2bbf9ea99857e72aa04f1a5050f7118e78120aef2b` |
| `couchmix-1` sysroot | `8834d8e6aab10babb9189f65542dbf63eb15ed8e8117a268a89f4de11010b707` |
| Two-platform OCI index | `2865ff5acb96cd05e44caa42ba72c7774def0d5a5e77b410a210418da1188eff` |

A claimed ROCK 5C ran all ten C and C++ cart archives from this historical five-host matrix. Every game paused, resumed and saved. First frames took 0.28–2.03 s, SIGTERM exits took 0.037–0.102 s, and observed peak memory ranged from 127.4 to 144.3 MiB. The physical console returned to idle and the claim was released. [Final cart hashes and hardware results](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/release-native-carts.json)

The final hosted Linux x64 guest rendered its first frame in 11.00 s and exited 0.23 s after SIGTERM. Chromium received stereo audio on three connections, switched between 1080p and 4K, sent a gamepad report and recovered the saved color after restart. The same release on native ARM64 rendered 216 frames and captured a 1280×720 screenshot. Direct `msb --local stop -t 30` took 2.48 s and the reopened volume held the expected 292-frame save. [Hosted Linux x64 receipt](https://github.com/couchmix/couchmix-launcher/actions/runs/46927931669/artifacts/15631773508) · [Native ARM64 receipt](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/release-sim-arm64.json)

On Windows 11 x64 under nested WHP, Edge rendered the final kit at 1080p and received stereo audio. A shutdown during play preserved the new 635-frame save across restart. Client-observed first-frame times on two cold starts were **16.45 s and 14.77 s** against the 15 s requirement. The warm retry took 1.22 s. The supervisor measured 11.54 s and 12.49 s from jail spawn to first frame on the cold runs. Windows x64 simulation and save recovery work, with an intermittent cold-start timing failure in this nested setup. [Windows measurements](WHP.md)

## First rehearsal and physical cart verification

The December 2, 2026 private release rehearsal assembled both installers, the standalone CLI and the arm64 sysroot together. The CLI pins the OCI index built from the same commit, `f5ff6ee133f4dc5cd4a61ee6fcf2db581da8a889`. The archive was downloaded from Actions and independently checked against the CLI pin, both platform manifests and all 47 layer descriptors. [Private release rehearsal](https://github.com/couchmix/couchmix-launcher/actions/runs/46925592058)

| Release artifact | SHA-256 |
| --- | --- |
| `couchmix.pyz` | `09a0b9c9a3cf7a721c6638cbbc2f5c0f8ddf2c5cf1155635bfb4afe50cc6d328` |
| `couchmix-1` sysroot | `8834d8e6aab10babb9189f65542dbf63eb15ed8e8117a268a89f4de11010b707` |
| Two-platform OCI index | `70ce5335737f69d51ad858da070f0a6699f08117097c4f948261e4566262df90` |

### Historical hardware and simulator coverage

The installed CLI built the SDL3 starter as C and C++ on native Apple Silicon macOS, Linux x64 and ARM64, and Windows x64 and ARM64. The original `macos-15` job was cancelled before GitHub could assign a runner. A standard `macos-26` ARM64 runner used the same kit and passed both builds. [Apple Silicon retry](https://github.com/couchmix/couchmix-launcher/actions/runs/46929138370/job/143632459302)

A claimed physical ROCK 5C ran all ten cart archives produced by this kit. First frames took 0.299–1.910 s and SIGTERM exits took 0.024–0.101 s. Each cart paused, resumed and wrote its save. The same board installed a game, its cover and a content pack from `couchmix serve`, then updated them through the console catalog. [Ten archive hashes and physical measurements](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/rehearsal-native-carts.json) · [LAN distribution and Wi-Fi measurements](PUSH.md)

The 67 MB stored cart took a median 9.33 s to upload and durably prepare over Wi-Fi. Delta sync sent 32,787 game bytes for a one-file edit and completed in 4.18 s. Disconnecting a subsequent upload preserved the previous install and its running game. [Hardware benchmark](PUSH.md#physical-delta-sync-verification)

Microsandbox 0.8.4 with `--init` hands shutdown to the console's PID 1. Direct `msb stop -t 30` allowed the supervisor to finish a SIGTERM save, and restarting the guest recovered it. The spike recorded both the failing default invocation and the passing handoff, including deliberately delayed saves. [Milestone 0 evidence](M0.md)

On Halo's Linux x64 KVM host, the rehearsal kit booted the amd64 console and the jailed ARM64 starter rendered its first frame in 2.73 s. Chromium showed the 1080p and 4K displays, retrieved a compositor PNG, and received non-silent stereo on three successive audio connections. A Gamepad API button press changed the player's color. Home paused the game, shutdown took 2.38 s, and the next boot restored the saved color. [Linux x64 rehearsal receipt](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/release-sim-linux.json)

On hosted Ubuntu, the first run booted the viewer and subsequently lost read/write access to `/dev/kvm`. The release workflow now installs a udev rule scoped to the hosted runner's account. The repeat used the same CLI and OCI bytes, reached the first frame in 12.35 s, and passed the full browser, audio and save-recovery test. [Hosted KVM repeat](https://github.com/couchmix/couchmix-launcher/actions/runs/46928588078/job/143630486980)

The rehearsal's ARM64 guest ran under KVM on the physical ROCK 5C. `hello_sdl3.cmx` rendered 221 frames at 59.46 FPS on the private 1280×720 display. A direct `msb --local stop -t 30` with `probe.cmx` running took 2.538 s. After restart, the CLI recovered the expected save magic and a frame count of 294. The board claim was released after cleanup. [ARM64 simulator results](SIM.md)

On Windows 11 x64 with WHP, the rehearsal kit generated a fresh SDL3 starter and rendered its first frame in 7.78 s. Home paused and resumed it, and it exited 0.384 s after SIGTERM. Edge rendered the 1920×1080 noVNC canvas and received 31,680 stereo audio frames. A running probe wrote a new 417-frame save during `couchmix down`, and the next boot recovered it from the same ext4 volume. [Windows test procedure and results](WHP.md)

## Deferred device checks

On December 3, 2026, the `v0.1.0-alpha.1` pre-release was installed and its local HVF simulator startup flow was verified manually on an Apple Silicon Mac. The scripted installed-kit save-recovery receipt on Apple Silicon, physical Pi 5 deployment, and physical Bluetooth controller input through the browser viewer remain unrecorded. The ROCK 5C ran all eight release carts, the hosted Mac built both SDK carts, and the browser tests verified synthetic Gamepad API input in a rendered game. [Physical cart results](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/fed7338-rock.json) · [macOS preflight and browser input results](SIM.md)

- **Pi 5.** Acquire the board claim, select the paired Pi, and run `couchmix check --target console --console ID --json` from a built starter. Record the board model, cart hash, first frame, Home/resume and SIGTERM results, then release the claim. [Claim procedure](../../CLAUDE.md#claim-the-pi-before-you-use-it) · [Physical cart reference results](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/fed7338-rock.json)
- **Apple Silicon simulator receipt.** The interactive `v0.1.0-alpha.1` startup flow passed manually on Apple Silicon macOS; to record a full scripted receipt (including save recovery across restart), run the installed-kit check from [SIM.md](SIM.md#repeat).
- **Physical Bluetooth controller.** Pair the controller to the computer running the browser. Open the viewer for a fresh SDL3 starter in that browser, press a face button to expose the controller to the Gamepad API, and check the HUD’s connected count. Move the square with the D-pad and press the south face button to change its color. Record the controller model, Bluetooth connection, browser and before/after frames. This check can use the Halo simulator through an SSH forward or run alongside the Mac check.

## Local regression suites

The counts below cover the follow-up review at `8f943b88`. The console suite used an isolated filesystem for disk-space assertions. The developer suite exercised the managed SDK, Chromium, PipeWire, PowerShell and KVM. The C shim tests also passed.

| Suite | Passed | Environment skips |
| --- | ---: | ---: |
| `dev/tests` | 254 | 2 |
| `console/tests` | 779 | 34 |
| `console/runner/tests` | 49 | 9 |
| Console input tests | 77 | 16 |
| **Total** | **1,159** | **61** |
