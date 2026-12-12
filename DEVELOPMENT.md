# Couchmix development

## Testing

Run tests from the repository root. The launcher suite works without a
console and skips the Qt tests if PySide6 is missing.

```sh
./test --list
./test --suite launcher
```

Run `./test` for all suites or `./test --suite runner-c --sanitize` for
the native runner with sanitizers. [CI](.github/workflows/ci.yml) lists
the Linux dependencies. Before deploying to the shared Raspberry Pi or
running hardware tests on it, [claim the Pi](CLAUDE.md#claim-the-pi-before-you-use-it).
