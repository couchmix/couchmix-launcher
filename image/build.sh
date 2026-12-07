#!/bin/bash
# Build the GPT disk as ordinary files. A user namespace supplies chroot and
# mount permissions during Debian package configuration; disk assembly needs neither.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
out="$repo/image/out"
cache="$repo/image/cache"
while (($#)); do
  case "$1" in
    --board) [[ ${2:-} == x86_64 ]] || { echo 'Supported board: x86_64' >&2; exit 2; }; shift 2 ;;
    --out) out=$(realpath -m "${2:?missing output directory}"); shift 2 ;;
    --cache) cache=$(realpath -m "${2:?missing cache directory}"); shift 2 ;;
    *) echo "Usage: image/build.sh [--board x86_64] [--out DIR] [--cache DIR]" >&2; exit 2 ;;
  esac
done
mkdir -p "$out" "$cache"
rev=$(git -C "$repo" describe --always --dirty --abbrev=12 --exclude='*')
name="couchmix-launcher-x86_64-$(date -u +%Y%m%d)-$rev"
cmd=("$repo/image/inside.sh" "$repo" "$out" "$cache" "$name" "$rev")
if [[ -z ${CONTAINER_ENGINE:-} && $(uname -sm) == 'Linux x86_64' ]] && command -v mmdebstrap >/dev/null; then
  if ((EUID == 0)); then
    unshare --mount --pid --fork --mount-proc "${cmd[@]}"
  else
    # Map nobody/nogroup explicitly: rootless containers often allocate fewer
    # than 65536 subordinate IDs. Rootfs tools need only normal service IDs
    # plus nobody, including when unpacking package ownership.
    subrange() {
      awk -F: -v user="$(id -un)" -v uid="$(id -u)" '($1==user || $1==uid) && $3>=10004 {print $2, $3; exit}' "$1"
    }
    read -r uidbase uidcount < <(subrange /etc/subuid)
    read -r gidbase gidcount < <(subrange /etc/subgid)
    range=$(( (uidcount < gidcount ? uidcount : gidcount) - 5 ))
    ((range < 65533)) || range=65533
    : "${uidbase:?allocate subordinate UIDs for this user}" "${gidbase:?allocate subordinate GIDs for this user}"
    unshare --map-root-user --map-users="1:$uidbase:$range" --map-groups="1:$gidbase:$range" \
      --map-users="65534:$((uidbase+range)):2" --map-groups="65534:$((gidbase+range)):2" \
      --mount --pid --fork --mount-proc "${cmd[@]}"
  fi
else
  engine=${CONTAINER_ENGINE:-docker}
  "$engine" build --platform linux/amd64 -t couchmix-x86-builder "$repo/image/builder"
  mapping=()
  if "$engine" --version | grep -qi podman && [[ $("$engine" info --format '{{.Host.Security.Rootless}}') == true ]]; then
    for kind in uidmap gidmap; do
      mapping+=("--$kind" 0:0:1 "--$kind" 1:1:10000 "--$kind" 65534:10001:2)
    done
  fi
  "$engine" run --rm "${mapping[@]}" --platform linux/amd64 --cap-add SYS_ADMIN --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
    -v "$repo:/repo:ro" -v "$out:/out" -v "$cache:/cache" couchmix-x86-builder \
    /repo/image/inside.sh /repo /out /cache "$name" "$rev"
fi
