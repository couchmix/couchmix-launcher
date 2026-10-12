# GPU profiling host integration

This integration updates the native runner from
`da27a38a7f3fc544b2b4d29d6f67e907379ca3ab` to
`139619c1615e72e09fa649a8c7ca20798bfd140b` in the Pi setup and simulator
Dockerfile, and matches the library's import metadata to that runner.
The shared Pi was updated through the standard deployment script on
2026-10-11, after the building test released its claim and the supervisor
was idle. Deployed Couchmix revision: `a63db2ac9260`. The runner was rebuilt
on the Pi; its SHA-256 is
`e41299d6ab94627ec852e7de8cf0aca8ea0201b57a2285327700ce5dce32ba4d`.
All five console services were active afterward; no reboot was needed.

The runner adds capability-gated timer query callbacks, including 16 newly
registered core/EXT aliases. The validator recognizes registered imports;
it does not promise that the current GL context supports timer queries.
The runner exposes only supported timer extensions and reports errors for
unsupported timer calls. An unknown query variant still appears in the
library's fallback-stub metadata.

Profiling remains opt-in. The separately tested runtime workflow lives in
the pinned wasmcart-native `README.md` section "GPU timing",
`test/gl_timer_test.c`, `test/gpu_profile_test.sh`, and
`test/gl_timer_egl_test.sh`. It uses a bounded standalone run:

```sh
wasmcart-run game.wasc --gpu-profile profile.jsonl --frames 1200
```

It captures GPU completion timestamps around the cart frame, asynchronous
availability/readback, rejected disjoint/invalid samples and separate CPU
wall durations. The interval excludes the frontend blit, present and vsync
wait, and can include driver scheduling or command starvation. It is not
GPU busy-cycle time. Unsupported contexts emit null GPU durations. The
cart's simulation clock is unchanged. Read the capabilities and summary
records before interpreting samples; compare profile-off/on runs of the
same controlled workload to assess overhead.

The test runner built from this source has SHA-256
`a298e6ba74bba08179fb4bd20202439d32438722548f7abf1810ed31306d4ba1`.
The isolated Pi campaign on 2026-10-11 completed off/on/off/on runs and
accepted all 2,912 queried frames without losses, invalid values or disjoint
samples. The controlled 0/1/8/32-pass workload measured GPU completion
interval medians of 1.735/4.036/25.816/102.516 ms; process CPU overhead was
64.65–79.38 µs per frame across two pairs. Its exact hashes, raw evidence,
scope and limitations are recorded in
`couchmix-gamebox/tools/gpu-profile/RESULTS.md`. The installed runner's hash
and stamp remained unchanged during that predeployment campaign. The
subsequent installed rebuild has its own verification recorded in
`couchmix-gamebox/tools/gpu-profile/DEPLOYMENT.md`.
Record each Couchmix rebuild's own checksum with its evidence. Keep
predeployment timing evidence and installed rebuild validation distinct.
Rebuilding the simulator or installing the Pi runner requires the pinned
fork revision to be available remotely.

## Local validation

The library validator tests construct carts importing the full query
interface through both `gl` and `env`, and check that unregistered query
variants retain fallback-stub metadata. Run without building or deploying:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 spike/tests/test_library_validator.py -v
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s image/tests -p test_pipeline.py -v
bash -n spike/pi/setup.sh spike/pi/steps/runner.sh
```

Before changing this pin, compare `RUNNER_GL` against `gl_table` in
`src/gl_imports.cpp` from the exact native pin. The expected table has 228
entries, with no missing or extra validator names; the 16 additions should
be the entire set difference against the old runner pin. Both build paths
must still check out `WASMCART_NATIVE_REV`. This integration changes neither
their build flags nor the launcher command, so ordinary launches do not
enable profiling.
