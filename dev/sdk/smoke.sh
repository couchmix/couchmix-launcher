#!/bin/bash
# Check a Couchmix SDK image from the inside: the console's libraries are
# there for aarch64, the starter game builds and passes couchmix check and
# pack, the release action's entry point publishes it (to a stand-in gh),
# and CMake links for 16 KiB pages.
#
#   docker run --rm -v "$PWD":/src:ro IMAGE bash /src/dev/sdk/smoke.sh native|cross
set -euo pipefail

way="${1:?usage: smoke.sh native|cross}"
src="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

say() { printf '== %s\n' "$*"; }

say "toolchain"
for tool in aarch64-linux-gnu-gcc aarch64-linux-gnu-g++ aarch64-linux-gnu-pkg-config \
            cmake ninja make python3 git gh couchmix; do
  command -v "$tool" >/dev/null || { echo "missing $tool" >&2; exit 1; }
done
couchmix --version

say "the couchmix-1 runtime's development files"
aarch64-linux-gnu-pkg-config --exists --print-errors \
  sdl2 SDL2_image SDL2_mixer SDL2_ttf SDL2_net sdl3 sdl3-image sdl3-ttf \
  egl glesv2 glesv1_cm gl opengl glu gbm vulkan openal libpipewire-0.3 libpulse alsa \
  wayland-client wayland-egl libdecor-0 xkbcommon x11 xext xi

say "the starter game ($way)"
cp -R "$src/dev/kit/starter" "$work/game"
cd "$work/game"
python3 build.py --force --with "$way"
grep -q 'ARM aarch64' <<< "$(file bin/game)" || { file bin/game; exit 1; }
couchmix check --json
couchmix pack --no-build --json -o "$work/game-linux-arm64.tar.gz"
packed="$(tar -tzf "$work/game-linux-arm64.tar.gz")"
grep -Eqx '(\./)?bin/game' <<< "$packed" || { echo "the packed game has no bin/game:" >&2; echo "$packed" >&2; exit 1; }

say "couchmix github-action, as couchmix/release-action runs it (gh faked)"
mkdir "$work/bin"
cat > "$work/bin/gh" <<'EOF'
#!/bin/bash
echo "$*" >> "$GH_LOG"
case "$1 $2" in
  "release view") [ -f "$GH_STATE" ] || { echo "release not found" >&2; exit 1; }; cat "$GH_STATE" ;;
  "release create") printf '{"tagName":"%s","isDraft":true,"isPrerelease":true,"assets":[]}' "$3" > "$GH_STATE" ;;
  "release upload" | "release edit") ;;
  "api repos/"*) echo '{"private":false,"topics":["couchmix-game"]}' ;;
  *) echo "unexpected: gh $*" >&2; exit 1 ;;
esac
EOF
chmod +x "$work/bin/gh"
cd "$work/game"
# A Docker action keeps an input's hyphens in its variable's name.
env PATH="$work/bin:$PATH" GH_LOG="$work/gh.log" GH_STATE="$work/gh.json" GITHUB_ACTIONS=true \
  GITHUB_REPOSITORY=couchmix/smoke-windows GITHUB_REF_TYPE=tag GITHUB_REF_NAME=v0.1.0-beta.1 \
  GITHUB_OUTPUT="$work/outputs" INPUT_DIR=. INPUT_TAG= 'INPUT_ASSET-NAME=' INPUT_PRERELEASE=auto \
  'INPUT_GENERATE-NOTES=true' INPUT_TOKEN=token \
  couchmix github-action
for line in tag=v0.1.0-beta.1 prerelease=true asset=smoke-linux-arm64.tar.gz; do
  grep -qx "$line" "$work/outputs" || { echo "no $line in the outputs:" >&2; cat "$work/outputs" >&2; exit 1; }
done
grep -q '^release upload v0.1.0-beta.1 .*/smoke-linux-arm64.tar.gz -R couchmix/smoke-windows --clobber$' \
  "$work/gh.log" || { cat "$work/gh.log" >&2; exit 1; }

say "CMake with the SDK's toolchain file"
mkdir "$work/cmake"
cd "$work/cmake"
cat > CMakeLists.txt <<'EOF'
cmake_minimum_required(VERSION 3.21)
project(probe C)
find_package(PkgConfig REQUIRED)
pkg_check_modules(SDL3 REQUIRED IMPORTED_TARGET sdl3)
add_executable(probe main.c)
target_link_libraries(probe PRIVATE PkgConfig::SDL3)
EOF
printf '#include <SDL3/SDL.h>\nint main(void) { return SDL_Init(0) ? 0 : 1; }\n' > main.c
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release >/dev/null
cmake --build build >/dev/null
grep -q 'ARM aarch64' <<< "$(file build/probe)" || { file build/probe; exit 1; }
aligns="$(readelf -lW build/probe | awk '$1 == "LOAD" { print $NF }' | sort -u)"
[ "$aligns" = 0x4000 ] || { echo "PT_LOAD alignment is $aligns, not 0x4000" >&2; exit 1; }

say "ok"
