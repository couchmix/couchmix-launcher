# Running native CI carts on the ROCK 5C

On December 2, 2026 the installed Couchmix CLI on each native runner built the SDL3 starter as C and as C++ with iostream. The workflow packed the games and retained their manifests and SHA-256 receipts. Before sending each archive to the board, the verification host matched its digest to both the sibling manifest and the CI receipt, and independently checked the executable digest inside the ZIP. [Linux build artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46911905188) · [Windows build artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46912580538)

The physical ROCK 5C ran the prepacked archives over the normal hardware SSH transport. Each test held a board claim and used a temporary checkout supervisor, isolated saves, and a private 1080p labwc compositor. All games rendered, ran past the watchdog check, acknowledged Home and Resume, and saved the starter color on SIGTERM. The board claims were released after cleanup.

| Native build host | Language | First frame (s) | SIGTERM to exit (s) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: |
| Linux ARM64 | C | 0.293 | 0.037 | 144.9 |
| Linux ARM64 | C++ | 0.323 | 0.052 | 128.9 |
| Linux x64 | C | 0.347 | 0.044 | 128.5 |
| Linux x64 | C++ | 0.326 | 0.042 | 129.0 |
| Windows 11 ARM64 | C | 0.305 | 0.056 | 144.6 |
| Windows 11 ARM64 | C++ | 0.331 | 0.045 | 128.6 |
| Windows Server 2025 x64 | C | 0.311 | 0.036 | 128.5 |
| Windows Server 2025 x64 | C++ | 0.335 | 0.029 | 129.1 |

The CLI used on the board's development host matched the CI candidate digest `997f69d61241cc78f8cf9df44ae01027532f3d6afe721343dd1d1067380851f9`. Each executable used the AArch64 glibc loader, met the 16 KiB alignment requirement, and needed only `libSDL3.so.0` and `libc.so.6`. The [native SDK receipts](native-sdk-receipts.json) identify the run, artifact, cart and executable used for each host.
