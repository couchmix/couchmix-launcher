"""Web runtime selected by this OS slot. Bump only with a tested Couchmix release."""

REPO = "couchmix/couchmix-launcher"
RELEASE = "web-runtime-v1"
ELECTRON_VERSION = "44.5.1"
OS_ABI = "trixie"
ASSETS = {
    "arm64": {
        "asset": "couchmix-web-runtime-arm64.tar.zst",
        "sha256": "98fdb4fab66e46837517399d54659e250cc9c67849e7fc26def1a267654d5c3a",
        "size": 106169764,
        "unpacked_size": 301014792
    },
    "amd64": {
        "asset": "couchmix-web-runtime-amd64.tar.zst",
        "sha256": "4675bd7e35a8b2e7b6f1f10d778fab0802b5d78fee7868cd589ad2d6540a3e76",
        "size": 109276606,
        "unpacked_size": 307726208
    }
}
