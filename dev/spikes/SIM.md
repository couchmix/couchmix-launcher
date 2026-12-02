# Installed Linux simulator verification

## First interactive launch from a clean installation

On December 2, 2026, a Linux x86_64 KVM host installed the rendered `fed7338` kit with a fresh home, configuration and SDK cache. The installed CLI SHA-256 was `911942b7f8b0f8184cc79cec567e421529e1b73f0e26f44a04a93d0b3344e6cf`. The operator ran `couchmix new first-game`, changed into the project and ran `couchmix dev --target sim` in a terminal. The managed cache and PATH contained no `msb` executable. Responding `y` to the install prompt fetched microsandbox 0.8.4 from its upstream release. The same session downloaded Zig 0.15.2 from ziglang.org and verified both downloads against the CLI pins. The unpublished zipapp and sysroot came from the downloaded kit. An external fixture tool had imported the verified release OCI archive into a private image catalog under its pinned GHCR digest. [Private rehearsal and artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235)

The CLI opened Chromium on the local viewer after 2.966 s. The first cart launch completed 222.959 s after starting `dev`, including the cold toolchain download and build. The terminal HUD showed 67.3 FPS, p99 19.9 ms, 257.7 MB RSS and a 960×540 game buffer. The noVNC canvas was 1920×1080. Editing `src/main.c` changed the background and added an SDL log line. The watcher rebuilt in 0.10 s, the restarted cart rendered its first frame after 0.95 s and the live terminal showed `FRESH_DEV_RELOAD`. Chromium observed the background change from RGB (19, 26, 45) to (118, 53, 143) within 1.511 s of the edit. Ctrl-C returned status 130. Cleanup removed the guest, volume and private caches and verified the viewer port had closed.

## Earlier browser checks

On the four-host release rehearsal at `0d7d667`, Chromium reported four standard gamepads with sparse browser indexes. Each held a different face button. The jailed SDL3 cart sampled all four SDL devices and rendered a marker that noVNC displayed only while all four inputs were present. Releasing one player's button changed the marker. The same run recovered the starter's saved color after restart. These were synthetic browser inputs. [Four-player runtime receipt](four-player-sim.json)

On December 2, 2026 the installed Linux x86_64 CLI created a four-vCPU, 4 GiB KVM guest with microsandbox 0.8.4. A fresh microsandbox catalog pulled the two-architecture candidate by its immutable index digest from a private loopback registry. A second test installed the release candidate with its rendered installer, verified its exact CLI SHA-256 and loaded the same OCI archive under its pinned GHCR reference. The release CLI SHA-256 was `27fef40d2fe4f5811ad586b4e1759b329cc7bf8f46d581ea6b0b99971d264aee`. Both runs used index `sha256:6fd05abde5f64bd97a56265c52f3b26ab3b96804dd800371577c56318e905b8f`. [Build and runtime receipts](installed-sim-linux.json)

Chromium connected over a real OpenSSH local forward to the simulator's IPv4 loopback port 5901. The SSH server, client identity and pinned host key were created for this test on the Linux host. The generated SDL3 game rendered in noVNC at 1920×1080. Opening the HUD, enabling the overscan overlay, switching to 3840×2160 and back, downloading the 1080p PNG, and pressing Home all succeeded. A standard Gamepad API report injected into Chromium changed the visible player's color through the guest input service and the jailed ARM64 game. The game played two tones through its SDL audio stream. The release run received non-silent stereo PCM in WebAudio on three consecutive audio connections. The physical gamepad was simulated in Chromium.

The release CLI's runtime check recorded a first frame in 2.686 s, cooperative pause/resume, peak RSS of 261,939,200 bytes and normal exit 0.142 s after SIGTERM. With the game paused, `couchmix down` took 2.354 s. A fresh `up` reopened the viewer in 1.185 s. Relaunching the cart recovered the saved orange player through the noVNC canvas. The x86_64 guest exercises cart behavior under QEMU; its frame times describe this functional test.

A separate interactive terminal run exercised the normal `dev` loop. A source edit rebuilt in 0.15 s and the live log showed the restarted game's SDL message. The terminal HUD showed FPS, p99, RSS and resolution. The `r` key rebuilt, `s` moved the previous save aside, `h` paused the cart, `p` wrote a compositor PNG and `c` passed the runtime check. Ctrl-C restored the terminal and returned status 130. A synthetic `couchmix input --pad 1 A` followed by shutdown produced a durable one-file save and normal supervisor termination. Restarting recovered the expected value.

## ARM64 Linux release rehearsal on ROCK 5C

On a fresh ARM64 KVM guest from release rehearsal `74517f76`, the CLI's readiness endpoint returned HTTP 503 at 5.374 seconds and HTTP 200 at 10.752 seconds. `couchmix up` returned at 10.811 seconds with the compositor's `/tmp/xdg/launcher-mapped` file present. Temporarily moving that file kept regular HUD metrics available while a second `up` waited for 4.001 seconds. Restoring the original file allowed it to complete. The SDL3 cart rendered 224 frames and produced a 1280×720 screenshot. A direct `msb stop` took 2.542 seconds with the save probe running. On restart, the new kernel boot had a fresh marker, and the volume held the expected 290-frame save. The guest, volume and test directory were removed and the claim was released. [Readiness rehearsal](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970) · [Boot transitions, marker identity and save receipt](arm64-launcher-readiness.json)

On December 2, 2026 a claimed ROCK 5C installed the private rehearsal's rendered `install.sh` into a disposable home directory. The installed CLI matched the downloadable zipapp byte for byte. Its managed microsandbox 0.8.4 imported the full 750,192,640-byte OCI archive under the pinned GHCR index reference and selected the expected ARM64 child. The guest reported `aarch64`. The CLI launched `hello_sdl3.cmx`, reported 221 frames at 59.46 FPS and captured a 1280×720 compositor PNG. [Private release rehearsal](https://github.com/couchmix/couchmix-launcher/actions/runs/46925592058) · [Artifact digests and board measurements](installed-sim-arm64.json)

With `probe.cmx` running, a direct `msb --local stop -t 30 rehearsal-arm` completed in 2.538 seconds. After `couchmix up --target sim --no-open` restarted the guest, the persisted save contained the expected magic value and 294 frames. The supervisor recorded one synced file and a normal quit with exit code 0. The private sandbox, volume and staging directory were removed, the loopback viewer port closed and the claim was released. The physical console reported idle before and after the test. [Shutdown and cleanup receipt](installed-sim-arm64.json)

The corrected release rehearsal, `e84bae3`, repeated the same physical test with its own downloaded installer, CLI and full OCI archive. The ARM64 child from index `sha256:2865ff5acb96cd05e44caa42ba72c7774def0d5a5e77b410a210418da1188eff` rendered 216 SDL3 frames at 59.54 FPS, and the CLI captured a 1280×720 PNG. A direct stop took 2.479 seconds. Restarting recovered the expected save with 292 frames. The private resources were removed and the claim was released. [Corrected release artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46927931669) · [ARM64 image, screenshot and save receipt](release-sim-arm64.json)

## Browser push to a physical ROCK 5C

The four-host release rehearsal at `0d7d667` installed its Linux x64 CLI and booted its pinned simulator image. The CLI built and launched a new SDL3 starter with `couchmix dev --target sim --console ID`. Chromium opened the Dev HUD and clicked **Push to paired TV**. The request returned HTTP 200 and the HUD displayed **Pushed** after 1.623 seconds. The board’s committed install contained the same SHA-256 for `bin/game` as the host build. A separate cart running in the board’s isolated supervisor retained its PID throughout the push. The button was hidden before the dev session and after Ctrl-C. [Release rehearsal](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998) · [Browser and board receipt](paired-tv-hud.json) · [Observed HUD](paired-tv-hud.png)

The test began at the post-pairing stage. A disposable client profile associated the ROCK’s actual console ID with its previously verified SSH host key and existing client identity. The claimed board used a private supervisor and compositor, and the production launcher reported idle before and after the test. Cleanup removed the guest, named volume and test directories and released the board claim. [Verification details](paired-tv-hud.json)

## Repeat

Use a supported Linux host with KVM, a release CLI on PATH, Python Playwright and Chromium. Use an unused simulator name and volume so the smoke test can start and stop its own console. A published release pulls its pinned image. For an unpublished candidate, pass `--image-archive console.oci.tar --expected-index sha256:DIGEST`. The test checks the archive's index bytes and platform descriptors against the installed CLI and the expected digest before loading the image with that release's managed microsandbox.

```sh
export COUCHMIX_DEV_CONTAINER=couchmix-smoke-test
export COUCHMIX_DEV_VOLUME=couchmix-smoke-test-state
python3 dev/spikes/installed-sim.py --receipt sim-result.json
```

For an existing SSH local forward, pass `--browser-url http://127.0.0.1:PORT` to exercise that tunnel. Pass `--chromium /path/to/chromium` to select a browser executable. The script stops the guest and retains the named volume for inspection.

## Apple Silicon hosted hypervisor check

On December 2, 2026 the standard `macos-15` Actions runner reported macOS 15.8.2 (24H232) and `hw.optional.arm64=1`. Its kernel lacked the `kern.hv_support` sysctl. The SHA-256-verified native microsandbox 0.8.4 bundle found its matching libkrunfw. `msb doctor` returned 0 and reported the host ready, but creating an ARM64 guest returned 1 from `VmSetup(VmCreate)` before any guest command ran. The hosted runner therefore did not verify a successful HVF guest boot. The same runner type built both native SDK carts that ran on the ROCK 5C. [Hosted preflight](https://github.com/couchmix/couchmix-launcher/actions/runs/46920823187/job/143613145234) · [Raw sysctl, doctor and guest results](https://github.com/couchmix/couchmix-launcher/actions/runs/46920823187/artifacts/15629003375) · [Physical cart results](NATIVE-CARTS.md)

```sh
msb doctor
msb --local run --cpus 2 --memory 2G --name couchmix-hvf-smoke \
  python@sha256:9cf2fdca7b3dd6082fd160ff5b8664f108c7441e200018a36554b2e8028f45df \
  -- python3 -c 'import platform; print(platform.machine(), "couchmix-hvf-ready")'
```
