# Running native CI carts on the ROCK 5C

## Four-host release acceptance

On December 2, 2026, the claimed ROCK 5C ran the eight C and C++ carts from release rehearsal `0d7d667`. The development hosts were Apple Silicon macOS, Linux x64 and ARM64, and Windows x64. Each archive and executable matched its native CI receipt. The release CLI deployed each cart by pinned SSH and ran `couchmix check --target console` using a private 1080p compositor and isolated saves. All eight showed their first frame in 0.300–0.491 seconds, remained alive beyond three seconds, acknowledged Home and Resume, and saved the expected color on SIGTERM. Exits took 0.033–0.073 seconds and peak RSS ranged from 128.1 to 144.5 MiB. The private supervisor and compositor exited, both test directories were removed, the production console remained idle, and the board claim was released. [Four-host workflow](https://github.com/couchmix/couchmix-launcher/actions/runs/46933723998) · [Artifact IDs, hashes and board timings](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/four-host-native-carts.json)

## Historical five-host rehearsals

The earlier December 2 rehearsals included Windows ARM64. The installed Couchmix CLI on each runner built the SDL3 starter as C and as C++ with iostream. The workflow packed the games and retained their manifests and SHA-256 receipts. Before sending each archive to the board, the verification host matched its digest to both the sibling manifest and the CI receipt, and independently checked the executable digest inside the ZIP. [Native build artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46912580538)

The physical ROCK 5C ran the prepacked archives over the normal hardware SSH transport. Each test held a board claim and used a temporary checkout supervisor, isolated saves, and a private 1080p labwc compositor. All games rendered, ran past the watchdog check, acknowledged Home and Resume, and saved the starter color on SIGTERM. The board claims were released after cleanup.

| Native build host | Language | First frame (s) | SIGTERM to exit (s) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: |
| Linux ARM64 | C | 0.345 | 0.035 | 128.7 |
| Linux ARM64 | C++ | 0.327 | 0.043 | 128.9 |
| Linux x64 | C | 0.337 | 0.026 | 128.3 |
| Linux x64 | C++ | 0.301 | 0.035 | 128.8 |
| macOS Apple Silicon | C | 0.308 | 0.040 | 128.3 |
| macOS Apple Silicon | C++ | 0.462 | 0.048 | 128.9 |
| Windows 11 ARM64 | C | 0.305 | 0.056 | 144.6 |
| Windows 11 ARM64 | C++ | 0.331 | 0.045 | 128.6 |
| Windows Server 2025 x64 | C | 0.311 | 0.036 | 128.5 |
| Windows Server 2025 x64 | C++ | 0.335 | 0.029 | 129.1 |

The CLI used on the board's development host matched the CI candidate digest `997f69d61241cc78f8cf9df44ae01027532f3d6afe721343dd1d1067380851f9`. Each executable used the AArch64 glibc loader, met the 16 KiB alignment requirement, and needed only `libSDL3.so.0` and `libc.so.6`. The [native SDK receipts](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/native-sdk-receipts.json) identify the run, artifact, cart and executable used for each host.

## Integrated CLI candidate

The five-host matrix used for this candidate passed after the simulator and Windows standard-user fixes landed. In that historical matrix, the Windows ARM64 job requested simulator installation, observed the then-current host check before any runtime download, and built both hardware carts. The exact full release CLI ran all ten fresh artifacts on the claimed ROCK 5C. Each cart acknowledged Home and Resume and saved on SIGTERM. Both claims were released. [Final native CI](https://github.com/couchmix/couchmix-launcher/actions/runs/46922680611) · [Cart hashes and board measurements](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/integrated-native-carts.json)

## Private release rehearsal

The rendered installer for rehearsal `f5ff6ee` installed the same CLI that compiled all ten SDK artifacts, SHA-256 `09a0b9c9a3cf7a721c6638cbbc2f5c0f8ddf2c5cf1155635bfb4afe50cc6d328`. Linux and Windows each produced C and C++ carts on x64 and ARM64. The original macOS job was cancelled before assignment. A separate Apple Silicon job on `macos-26` downloaded the same private kit and produced the C and C++ carts. [Linux and Windows build artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46925592058) · [Apple Silicon build artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46929138370/job/143632459302)

All ten exact archives passed `couchmix check --target console` on the claimed ROCK 5C. First frames appeared in 0.299–1.910 seconds and peak RSS ranged from 127.6 to 129.1 MiB. Each game remained alive beyond three seconds, cooperatively paused and resumed, exited on SIGTERM in 0.024–0.101 seconds, and saved the expected color. Both private supervisors and displays were removed. The physical launcher reported idle after each batch and both claims were released. [Rehearsal cart hashes, artifact IDs and individual measurements](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/rehearsal-native-carts.json)

## Corrected rehearsal at `e84bae3`

The corrected run for `e84bae3` supplied the installer, CLI, and ten C and C++ cart archives built on Apple Silicon macOS, Linux x64 and ARM64, and Windows x64 and ARM64. After verifying each cart and executable against its CI receipt, the installed CLI ran all ten through `couchmix check --target console` under one ROCK 5C claim. First frames appeared in 0.279–2.033 seconds, peak RSS ranged from 127.4 to 144.3 MiB, and SIGTERM exits took 0.037–0.102 seconds. All ten remained alive beyond three seconds, cooperatively paused and resumed, and saved their expected color. The private supervisor and compositor exited, the physical launcher remained idle, and the claim was released. [Downloadable release run](https://github.com/couchmix/couchmix-launcher/actions/runs/46927931669) · [Cart hashes, artifact IDs and board measurements](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/release-native-carts.json)
