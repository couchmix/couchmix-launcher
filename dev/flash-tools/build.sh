#!/usr/bin/env bash
# Build in an empty work directory. Native Linux/macOS; Windows is cross-built
# with pinned LLVM-MinGW on Linux. No USB hardware or elevation is required.
set -eo pipefail
target=${1:?target}
out=$(mkdir -p "${2:?output directory}" && cd "$2" && pwd)
recipe=$(cd "$(dirname "$0")" && pwd)
pi_rev=2a2d584a5d9c292ce9f82add97a7af4a561574d3
rk_rev=304f073752fd25c854e1bcf05d8e7f925b1f4e14
radxa_rev=69de99907a4b51e4012c704502d234ea3c0f0423
usb_sha=5977fc950f8d1395ccea9bd48c06b3f808fd3c2c961b44b0c2e6e29fc3a70a85
llvm_sha=a6e2251b0e80035795726afe6b8f5be7c095826ff28434188ce18c4b82f0802b

source_tree() {
    git init -q "$1"
    git -C "$1" fetch -q --depth 1 "https://github.com/$2.git" "$3"
    git -C "$1" checkout --quiet --detach FETCH_HEAD
    test "$(git -C "$1" rev-parse HEAD)" = "$3"
}

download() {
    curl -fsSL --retry 3 --proto '=https' --proto-redir '=https' "$2" -o "$1"
    python3 -c 'import hashlib,pathlib,sys
if hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest() != sys.argv[2]:
    raise SystemExit("download checksum mismatch for " + sys.argv[1])' "$1" "$3"
}

source_tree pi raspberrypi/usbboot "$pi_rev"
source_tree rk rockchip-linux/rkdeveloptool "$rk_rev"
download libusb.tar.bz2 https://github.com/libusb/libusb/releases/download/v1.0.29/libusb-1.0.29.tar.bz2 "$usb_sha"
tar -xjf libusb.tar.bz2

if [[ "$target" == common ]]; then
    cp pi/mass-storage-gadget64/boot.img "$out/pi5-boot.img"
    cp pi/mass-storage-gadget64/config.txt "$out/pi5-config.txt"
    cp pi/firmware/bootfiles.bin "$out/pi5-bootfiles.bin"
    # Extract Pi's signed driver catalog and unmodified INF from the official
    # Imager installer. This build never executes the installer.
    download imager.exe https://github.com/raspberrypi/rpi-imager/releases/download/v2.0.12/imager-v2.0.12.exe \
        98bff90afe23339d0768915f6f68d35ac254740ec1eac2082ebeaa9ba41bc8e3
    source_tree inno russellbanks/inno 28093a681b94c74d24eb3ca9ca5b420a75f2b74c
    cargo run --quiet --locked --manifest-path inno/Cargo.toml -- imager.exe -e "$out" -f 'rpiboot-winusb\.(cat|inf)$'
    test -s "$out/rpiboot-winusb.cat" && test -s "$out/rpiboot-winusb.inf"
    # This version is byte-identical to Radxa's ROCK 5C recommended loader.
    download "$out/rk3588_spl_loader_v1.22.114.bin" \
        "https://raw.githubusercontent.com/radxa/rkbin/$radxa_rev/bin/rk35/rk3588_spl_loader_v1.22.114.bin" \
        a18c9a2f50df132242e3fb1d770672d829872a6bfffae1997e64cb6cfeb1d932
    source_tree rkbin radxa/rkbin "$radxa_rev"
    cat pi/LICENSE pi/LICENSE.firmware rk/license.txt libusb-1.0.29/COPYING rkbin/LICENSE > "$out/LICENSES.txt"
    printf '\nRaspberry Pi Imager WinUSB driver files, Copyright (C) 2025 Raspberry Pi Ltd, Apache-2.0.\n' >> "$out/LICENSES.txt"
    cp pi/mass-storage-gadget64/README.md "$out/firmware-sources.txt"
    printf '\nPi firmware and blobs: https://github.com/raspberrypi/usbboot/tree/%s\nRadxa RK3588 loader: https://github.com/radxa/rkbin/tree/%s\n' "$pi_rev" "$radxa_rev" >> "$out/firmware-sources.txt"
    mkdir sources
    git -C pi archive --prefix=usbboot/ HEAD -- '*.c' '*.h' LICENSE LICENSE.firmware Makefile msd/bootcode.bin msd/start.elf | tar x -C sources
    git -C rk archive --prefix=rkdeveloptool/ HEAD | tar x -C sources
    cp libusb.tar.bz2 "$recipe"/*.patch "$recipe/build.sh" "$recipe/windows-stream.h" "$recipe/windows.manifest" "$recipe/"*bind-rockusb.c sources/
    tar czf "$out/flash-tools-source.tar.gz" -C sources .
    exit
fi

git -C pi apply "$recipe/rpiboot.patch"
git -C rk apply "$recipe/rkdeveloptool.patch"
cp "$recipe/windows-stream.h" pi/
prefix="$PWD/local"
configure=()
link=()
resource=()
suffix=
case "$target" in
    linux-*) configure+=(--disable-udev); link+=(-static) ;;
    darwin-*) export MACOSX_DEPLOYMENT_TARGET=12.0 ;;
    windows-*)
        llvm=llvm-mingw-20261202-ucrt-ubuntu-22.04-x86_64
        download llvm.tar.xz "https://github.com/mstorsjo/llvm-mingw/releases/download/20261202/$llvm.tar.xz" "$llvm_sha"
        tar xJf llvm.tar.xz
        export PATH="$PWD/$llvm/bin:$PATH"
        case "$target" in
            windows-arm64) host=aarch64-w64-mingw32 ;;
            windows-x64) host=x86_64-w64-mingw32 ;;
            *) exit 2 ;;
        esac
        export CC=$host-gcc CXX=$host-g++
        configure+=("--host=$host")
        link+=(-static)
        suffix=.exe
        cp "$recipe/windows.manifest" .
        echo '1 24 "windows.manifest"' > manifest.rc
        "$host-windres" manifest.rc -o manifest.o
        resource+=("$PWD/manifest.o")
        binder="$out/bind-rockusb-$target.exe"
        binding_flags=(-municode -O2 -Wall -Wextra -static)
        binding_libs=(manifest.o -lsetupapi -lcfgmgr32 -ladvapi32)
        "$CC" "${binding_flags[@]}" "$recipe/bind-rockusb.c" "${binding_libs[@]}" -o "$binder"
        if [[ -n "${WINDOWS_SMOKE_DIR:-}" ]]; then
            mkdir -p "$WINDOWS_SMOKE_DIR"
            "$CC" "${binding_flags[@]}" "$recipe/test-bind-rockusb.c" "${binding_libs[@]}" \
                -o "$WINDOWS_SMOKE_DIR/test-bind-rockusb.exe"
        fi
        ;;
    *) exit 2 ;;
esac

(cd libusb-1.0.29 && ./configure --prefix="$prefix" --disable-shared --enable-static "${configure[@]}" && make -j4 && make install)
export PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig"
# pkg-config emits linker tokens (including platform framework pairs).
read -r -a usb_libs <<< "$(pkg-config --static --libs libusb-1.0)"
# Do not embed earlier boards' default firmware in the executable. Pi 5 always
# gets bootcode from the pinned bootfiles.bin and uses the supplied boot.img.
echo 'unsigned char msd_bootcode_bin[] = {0}; unsigned int msd_bootcode_bin_len = 0;' > pi/msd/bootcode.h
echo 'unsigned char msd_start_elf[] = {0}; unsigned int msd_start_elf_len = 0;' > pi/msd/start.h
echo '#define PACKAGE_VERSION "1.32 (Couchmix 304f0737)"' > rk/config.h
pi="$out/rpiboot-$target$suffix"
rk="$out/rkdeveloptool-$target$suffix"
"${CC:-cc}" -O2 -I"$prefix/include/libusb-1.0" -DGIT_VER='"2a2d584a"' -DPKG_VER='"couchmix"' \
    -DBUILD_DATE='"2026/12/02"' -DDEFAULT_MSG_DIR='"mass-storage-gadget64/"' \
    pi/main.c pi/bootfiles.c pi/decode_duid.c "${resource[@]}" "${usb_libs[@]}" "${link[@]}" -o "$pi"
"${CXX:-c++}" -std=gnu++11 -O2 -fno-strict-aliasing -D_FILE_OFFSET_BITS=64 -D_LARGE_FILE \
    -I"$prefix/include/libusb-1.0" rk/*.cpp "${resource[@]}" "${usb_libs[@]}" "${link[@]}" -o "$rk"
if [[ "$target" == darwin-* ]]; then
    for binary in "$pi" "$rk"; do
        codesign --force --sign - "$binary"
        codesign --verify "$binary"
        if otool -L "$binary" | tail -n +2 | grep -Ev '^[[:space:]]+(/System/Library/|/usr/lib/)'; then
            echo "unexpected external dylib" >&2; exit 1
        fi
    done
elif [[ "$target" == windows-* ]]; then
    for binary in "$pi" "$rk" "$binder"; do
        if "$host-objdump" -p "$binary" | grep -Ei 'DLL Name: (lib|cyg|msys)'; then
            echo "unexpected external DLL" >&2; exit 1
        fi
    done
elif readelf -l "$pi" "$rk" | grep -q INTERP; then
    echo "unexpected dynamic ELF interpreter" >&2; exit 1
fi
