# Loop devices and mounts for the scripts that run in the builder container
# (check/inside-check.sh and check/rootfs-tar.sh). Sourced. Needs
# IMG, the image file.
#
# Loop devices belong to the Docker VM's kernel, not the container: one
# left attached stays until the VM restarts, holding its image file's
# space. Every device is detached on the way out (detach_all).

loops=()
mounts=()

# part N -> "START SIZE" of the image's partition N, in 512-byte sectors.
part() {
  sfdisk -J "$IMG" | python3 -c '
import json, sys
p = json.load(sys.stdin)["partitiontable"]["partitions"][int(sys.argv[1]) - 1]
print(p["start"], p["size"])' "$1"
}

# part_count -> number of partitions in $IMG.
part_count() {
  sfdisk -J "$IMG" | python3 -c '
import json, sys
print(len(json.load(sys.stdin)["partitiontable"]["partitions"]))'
}

# part_label -> partition table label ("dos" for MBR, "gpt" for GPT).
part_label() {
  sfdisk -J "$IMG" | python3 -c '
import json, sys
print(json.load(sys.stdin)["partitiontable"]["label"])'
}

# loop VAR START SIZE [losetup options]: a loop device over those sectors
# of the image, in $VAR. (Not $(loop ...): the list of devices to detach
# would stay in the subshell.)
loop() {
  local var=$1 start=$2 size=$3 dev major minor try
  shift 3
  for try in 1 2 3 4 5; do
    dev=$(LC_ALL=C losetup -f) || return 1
    # Docker snapshots /dev at startup. util-linux appends " (lost)" if
    # the kernel allocated a loop number but its node is missing here.
    dev=${dev%" (lost)"}
    if [[ ! $dev =~ ^/dev/loop[0-9]+$ ]]; then
      echo "unexpected free loop device: $dev" >&2
      return 1
    fi
    if [[ ! -b $dev ]]; then
      IFS=: read -r major minor < "/sys/class/block/${dev##*/}/dev" || return 1
      mknod "$dev" b "$major" "$minor" || [[ -b $dev ]] || return 1
    fi
    if losetup "$@" -o $((start * 512)) --sizelimit $((size * 512)) "$dev" "$IMG"; then
      loops+=("$dev")
      printf -v "$var" '%s' "$dev"
      return 0
    fi
    sleep 0.2
  done
  echo "no loop device for $IMG" >&2
  return 1
}

mnt() {  # mnt [mount options...] TARGET
  mount "$@"
  mounts+=("${!#}")
}

detach_all() {
  local i
  sync
  for ((i = ${#mounts[@]} - 1; i >= 0; i--)); do
    umount "${mounts[i]}" 2> /dev/null || umount -l "${mounts[i]}" || true
  done
  for i in "${loops[@]}"; do
    losetup -d "$i" || echo "WARNING: $i stays attached" >&2
  done
  mounts=()
  loops=()
}

# A GPT entry's number by its on-disk name.
named_part() {
  sfdisk -J "$IMG" | python3 -c '
import json, sys
for i, p in enumerate(json.load(sys.stdin)["partitiontable"]["partitions"], 1):
    if p.get("name") == sys.argv[1]:
        print(i)' "$1"
}

# Mount both filesystems of the PC installer, then expose its pristine slot A.
# Keeping mounts read-only lets the same checks also work on released USB images.
mount_live_image() {
  local start sectors payload
  read -r start sectors < <(part 1)
  loop live_esp "$start" "$sectors" -r
  read -r start sectors < <(part 2)
  loop live_root "$start" "$sectors" -r
  mkdir -p /mnt/live /mnt/card /mnt/root
  mnt -t vfat -o ro "$live_esp" /mnt/card
  mnt -t ext4 -o ro,noload "$live_root" /mnt/live
  grep -Fxq LAYOUT=live_usb /mnt/live/etc/couchmix-release
  test -f /mnt/card/EFI/BOOT/BOOTX64.EFI
  test -s /mnt/card/EFI/BOOT/grubx64.efi
  grep -Fxq 'couchmix-boot 1' /mnt/card/couchmix-boot.txt
  payload=/mnt/live/usr/share/couchmix/installer/rootfs.img.zst
  zstd -dq --sparse -f "$payload" -o /work/installed-slot.img
  test "$(stat -c %s /work/installed-slot.img)" -eq $((4096 * 1024 * 1024))
  local IMG=/work/installed-slot.img
  loop installed_slot 0 8388608 -r
  mnt -t ext4 -o ro,noload "$installed_slot" /mnt/root
}
