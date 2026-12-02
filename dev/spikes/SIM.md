# Installed Linux simulator verification

On December 2, 2026 the installed Linux x86_64 CLI created a four-vCPU, 4 GiB KVM guest with microsandbox 0.8.4. A fresh microsandbox catalog pulled the two-architecture candidate by its immutable index digest from a private loopback registry. A second test installed the release candidate with its rendered installer, verified its exact CLI SHA-256 and loaded the same OCI archive under its pinned GHCR reference. The release CLI SHA-256 was `27fef40d2fe4f5811ad586b4e1759b329cc7bf8f46d581ea6b0b99971d264aee`. Both runs used index `sha256:6fd05abde5f64bd97a56265c52f3b26ab3b96804dd800371577c56318e905b8f`. [Build and runtime receipts](installed-sim-linux.json)

Chromium connected over a real OpenSSH local forward to the simulator's IPv4 loopback port 5901. The SSH server, client identity and pinned host key were created for this test on the Linux host. The generated SDL3 game rendered in noVNC at 1920×1080. Opening the HUD, enabling the overscan overlay, switching to 3840×2160 and back, downloading the 1080p PNG, and pressing Home all succeeded. A standard Gamepad API report injected into Chromium changed the visible player's color through the guest input service and the jailed ARM64 game. The game played two tones through its SDL audio stream. The release run received non-silent stereo PCM in WebAudio on three consecutive audio connections. The physical gamepad was simulated in Chromium.

The release CLI's runtime check recorded a first frame in 2.686 s, cooperative pause/resume, peak RSS of 261,939,200 bytes and normal exit 0.142 s after SIGTERM. With the game paused, `couchmix down` took 2.354 s. A fresh `up` reopened the viewer in 1.185 s. Relaunching the cart recovered the saved orange player through the noVNC canvas. The x86_64 guest exercises cart behavior under QEMU; its frame times describe this functional test.

A separate interactive terminal run exercised the normal `dev` loop. A source edit rebuilt in 0.15 s and the live log showed the restarted game's SDL message. The terminal HUD showed FPS, p99, RSS and resolution. The `r` key rebuilt, `s` moved the previous save aside, `h` paused the cart, `p` wrote a compositor PNG and `c` passed the runtime check. Ctrl-C restored the terminal and returned status 130. A synthetic `couchmix input --pad 1 A` followed by shutdown produced a durable one-file save and normal supervisor termination. Restarting recovered the expected value.

## Repeat

Use a supported Linux host with KVM, a release CLI on PATH, Python Playwright and Chromium. Use an unused simulator name and volume so the smoke test can start and stop its own console. A published release pulls its pinned image. For an offline, unpublished candidate, load its OCI archive with the release's exact digest reference using `msb image load -i ARCHIVE --tag REFERENCE`.

```sh
export COUCHMIX_DEV_CONTAINER=couchmix-smoke-test
export COUCHMIX_DEV_VOLUME=couchmix-smoke-test-state
python3 dev/spikes/installed-sim.py --receipt sim-result.json
```

For an existing SSH local forward, pass `--browser-url http://127.0.0.1:PORT` to exercise that tunnel. Pass `--chromium /path/to/chromium` to select a browser executable. The script stops the guest and retains the named volume for inspection.
