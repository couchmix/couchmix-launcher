#!/bin/bash
# Run inside the target root, after assembling the common Debian userspace.
set -euo pipefail
board_dir=$CM_REPO/image/boards/odin2portal
# shellcheck source=image/boards/sm8550/bsp.sh
source "$CM_REPO/image/boards/sm8550/bsp.sh"
install_sm8550_kernel qcom/qcs8550-ayn-odin2portal.dtb

# Extract only the Qualcomm SM8550 / AYN Odin 2 Portal firmware files from the
# locked Armbian firmware archive.
firmware=/usr/lib/firmware
install -d "$firmware"
dpkg-deb --fsys-tarfile /tmp/couchmix-bsp/armbian-firmware | tar -x --strip-components=3 -C "$firmware" -- \
    ./lib/firmware/qcom/a740_sqe.fw \
    ./lib/firmware/qcom/gmu_gen70200.bin \
    ./lib/firmware/qcom/vpu/vpu30_p4.mbn \
    ./lib/firmware/qcom/sm8550/AYN-Odin2-tplg.bin \
    ./lib/firmware/qcom/sm8550/QCS8550-AYN-ODIN2-tplg.bin \
    ./lib/firmware/qcom/sm8550/ayn \
    ./lib/firmware/ath12k/WCN7850/hw2.0 \
    ./lib/firmware/qca/hmtbtfw20.tlv \
    ./lib/firmware/qca/hmtnv20.b10f \
    ./lib/firmware/qca/hmtnv20.b112 \
    ./lib/firmware/qca/hmtnv20.b201 \
    ./lib/firmware/qca/hmtnv20.b202 \
    ./lib/firmware/qca/hmtnv20.bin
# armbian-firmware 26.11.6 dropped WCN7850 subsystem-device=1107 qmi-board-id=255
# from board-2.bin; install the Odin 2 validated board-2.bin from armbian/firmware.
install -m 0644 /tmp/couchmix-bsp/armbian-wcn7850-board2 \
    "$firmware/ath12k/WCN7850/hw2.0/board-2.bin"
find "$firmware/qcom" "$firmware/ath12k" "$firmware/qca" -type f -exec chmod 0644 {} +

# Install AYN Odin 2 ALSA UCM2 definitions (speakers, headphone jack, USB-C DP audio).
ucm_tmp=/tmp/ayn-ucm
mkdir -p "$ucm_tmp"
tar -xzf /tmp/couchmix-bsp/ayn-alsa-ucm-conf --strip-components=1 -C "$ucm_tmp"
install -d /usr/share/alsa/ucm2/AYN/Odin2 /usr/share/alsa/ucm2/conf.d/sm8550
install -m 0644 "$ucm_tmp/ucm2/AYN/Odin2/AYN-Odin2.conf" "$ucm_tmp/ucm2/AYN/Odin2/HiFi.conf" \
    /usr/share/alsa/ucm2/AYN/Odin2/
ln -sfn ../../AYN/Odin2/AYN-Odin2.conf /usr/share/alsa/ucm2/conf.d/sm8550/AYN-Odin2.conf
ln -sfn ../../AYN/Odin2/AYN-Odin2.conf /usr/share/alsa/ucm2/conf.d/sm8550/ayn-AYNOdin2-.conf
ln -sfn ../../AYN/Odin2/AYN-Odin2.conf /usr/share/alsa/ucm2/conf.d/sm8550/ayn-AYNOdin2Portal-.conf
install -D -m 0644 "$ucm_tmp/LICENSE" /usr/share/doc/couchmix-alsa-ucm-ayn/copyright
rm -rf "$ucm_tmp"

doc=/usr/share/doc/couchmix-firmware-odin2portal
install -D -m 0644 "$board_dir/provenance" "$doc/provenance"

# Built-in AYN Odin2 serial gamepad (rsinput): tag as joystick for SDL/udev,
# suppress libinput mouse classification (which would draw a cursor in labwc),
# and supply its SDL2 GameController mapping to couchmix-input and jailed games.
cat >/etc/udev/rules.d/65-couchmix-odin2-gamepad.rules <<'RULES'
SUBSYSTEM=="input", ATTRS{name}=="AYN Odin2 Gamepad", ENV{ID_INPUT_JOYSTICK}="1", ENV{ID_INPUT_MOUSE}="", ENV{LIBINPUT_IGNORE_DEVICE}="1"
RULES
# Install a 1x1 transparent default Xcursor theme so labwc/wlroots never falls
# back to its built-in 16x16 white arrow when a touch or pointer device attaches
# on the handheld (without changing the shared /etc/xdg/labwc config).
python3 - <<'PY'
import os, pathlib, struct
cursors = pathlib.Path("/usr/share/icons/couchmix-blank/cursors")
cursors.mkdir(parents=True, exist_ok=True)
blank = cursors / "blank"
# Xcursor 1.0: 16B header + 12B TOC + 36B 1x1 image header + 4B transparent ARGB.
blank.write_bytes(
    struct.pack("<4sIII", b"Xcur", 16, 0x00010000, 1)
    + struct.pack("<III", 0xfffd0002, 1, 28)
    + struct.pack("<9II", 36, 0xfffd0002, 1, 1, 1, 1, 0, 0, 0, 0x00000000)
)
blank.chmod(0o644)
for name in ("default", "left_ptr", "grab", "grabbing", "text",
             "e-resize", "n-resize", "ne-resize", "nw-resize",
             "s-resize", "se-resize", "sw-resize", "w-resize"):
    link = cursors / name
    if link.exists() or link.is_symlink():
        link.unlink()
    os.symlink("blank", link)
default_theme = pathlib.Path("/usr/share/icons/default")
default_theme.mkdir(parents=True, exist_ok=True)
(default_theme / "index.theme").write_text("[Icon Theme]\nInherits=couchmix-blank\n", encoding="ascii")
(default_theme / "index.theme").chmod(0o644)
PY
install -d /etc/environment.d
cat >/etc/environment.d/99-couchmix-odin2-gamepad.conf <<'ENV'
SDL_GAMECONTROLLERCONFIG="03000000202000000130000001000000,AYN Odin2 Gamepad,platform:Linux,crc:05b6,a:b0,b:b1,x:b3,y:b2,back:b6,guide:b8,start:b7,leftstick:b9,rightstick:b10,leftshoulder:b4,rightshoulder:b5,dpup:b11,dpdown:b12,dpleft:b13,dpright:b14,misc1:b15,leftx:a0,lefty:a1,rightx:a3,righty:a4,lefttrigger:a2,righttrigger:a5,"
ENV

# Armbian's panel-chipone-icna35xx initializes brightness=4096 (0x1000), which
# overflows the ICNA3512 12-bit DBV register (0x000..0xFFF) to 0x000 (pitch
# black). Clamp brightness below the vendor 3413 ceiling at udev add and after
# systemd-backlight restore.
cat >/etc/udev/rules.d/65-couchmix-odin2portal-backlight.rules <<'RULES'
ACTION=="add", SUBSYSTEM=="backlight", KERNEL=="ae96000.dsi.0", RUN+="/bin/chgrp video /sys%p/brightness", RUN+="/bin/chmod 0664 /sys%p/brightness", ATTR{brightness}="2400"
RULES

# Allow couchmix-system (in group input) to control the thumbstick RGB rings.
cat >/etc/udev/rules.d/65-couchmix-odin2portal-leds.rules <<'RULES'
ACTION=="add|change", SUBSYSTEM=="leds", KERNEL=="rgb:[lr][1-4]", RUN+="/bin/chgrp -- input '/sys%p/brightness' '/sys%p/multi_intensity'", RUN+="/bin/chmod -- 0664 '/sys%p/brightness' '/sys%p/multi_intensity'"
RULES

# Allow couchmix-system (in group video) to arm /sys/class/rtc/rtc0/wakealarm
# for periodic silent battery checks during suspend, and disable Vol+ (gpio-keys)
# wakeup so bumping volume in a bag only leaves Power and RTC as wake sources.
cat >/etc/udev/rules.d/65-couchmix-odin2portal-rtc.rules <<'RULES'
ACTION=="add|change", SUBSYSTEM=="rtc", KERNEL=="rtc0", RUN+="/bin/chgrp video /sys%p/wakealarm", RUN+="/bin/chmod 0664 /sys%p/wakealarm"
ACTION=="add|change", SUBSYSTEM=="platform", KERNEL=="gpio-keys", ATTR{power/wakeup}="disabled"
RULES
cat >/etc/systemd/system/couchmix-odin2portal-backlight.service <<'UNIT'
[Unit]
Description=Clamp Odin 2 Portal ICNA3512 OLED backlight below 12-bit ceiling
After=systemd-backlight@backlight:ae96000.dsi.0.service
Before=getty@tty1.service

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'f=/sys/class/backlight/ae96000.dsi.0/brightness; [ -e "$f" ] || exit 0; chgrp video "$f" 2>/dev/null || true; chmod 0664 "$f" 2>/dev/null || true; cur=$(cat "$f" 2>/dev/null || echo 4096); if [ "$cur" -gt 3413 ] || [ "$cur" -lt 64 ]; then echo 2400 > "$f"; fi'

[Install]
WantedBy=multi-user.target
UNIT
systemctl enable couchmix-odin2portal-backlight.service

# Bundle early-probed GPU/ADSP/Wi-Fi/BT firmware into the initramfs so msm_dpu
# and adreno never fail direct firmware load before rootfs mounts.
cat >/etc/initramfs-tools/hooks/couchmix-sm8550-firmware <<'HOOK'
#!/bin/bash
set -e
[ "$1" = "prereqs" ] && exit 0
. /usr/share/initramfs-tools/hook-functions
for path in \
    qcom/a740_sqe.fw \
    qcom/gmu_gen70200.bin \
    qcom/vpu/vpu30_p4.mbn \
    qcom/sm8550/AYN-Odin2-tplg.bin \
    qcom/sm8550/QCS8550-AYN-ODIN2-tplg.bin \
    qcom/sm8550/ayn/a740_zap.mbn \
    qcom/sm8550/ayn/cdsp.mbn \
    qcom/sm8550/ayn/cdsp_dtb.mbn; do
    add_firmware "$path"
done
for f in /lib/firmware/qcom/sm8550/ayn/odin2portal/* /lib/firmware/ath12k/WCN7850/hw2.0/*; do
    [ -f "$f" ] || continue
    case "$(basename "$f")" in
        cdsp.mbn|cdsp_dtb.mbn|a740_zap.mbn) continue ;;
    esac
    add_firmware "${f#/lib/firmware/}"
done
for f in /lib/firmware/qca/hmtbtfw20.tlv /lib/firmware/qca/hmtnv20.*; do
    [ -e "$f" ] && add_firmware "${f#/lib/firmware/}"
done
HOOK
chmod 0755 /etc/initramfs-tools/hooks/couchmix-sm8550-firmware

# Rebuild initramfs with the board firmware hook and generate slot A's GRUB snippet.
abi=$(basename "$(readlink -f /boot/Image)")
abi=${abi#vmlinuz-}

# Install out-of-tree Visionox VTDR6130 OLED panel module (newer Odin 2 Portal
# units) alongside both ICNA3512 and VTDR6130 DTBs.
modules=/usr/lib/modules/$abi/updates/dkms
install -d "$modules"
install -m 0644 /tmp/couchmix-bsp/modules/panel-visionox-vtdr6130-o2p.ko "$modules/"
[[ $(modinfo -F vermagic "$modules/panel-visionox-vtdr6130-o2p.ko") = "$abi "* ]]
install -D -m 0644 /tmp/couchmix-bsp/modules/copyright \
    /usr/share/doc/couchmix-panel-vtdr6130-o2p/copyright
depmod "$abi"
modprobe --set-version "$abi" --show-depends panel-visionox-vtdr6130-o2p
echo panel-visionox-vtdr6130-o2p >>/etc/initramfs-tools/modules
echo panel-visionox-vtdr6130-o2p >>/etc/modules-load.d/couchmix-sm8550.conf

dtb_dir=/boot/dtb-$abi/qcom
cp -a "$dtb_dir/qcs8550-ayn-odin2portal.dtb" "$dtb_dir/qcs8550-ayn-odin2portal-icna3512.dtb"
install -m 0644 /tmp/couchmix-bsp/modules/qcs8550-ayn-odin2portal-vtdr6130.dtb \
    "$dtb_dir/qcs8550-ayn-odin2portal-vtdr6130.dtb"
install -m 0644 /tmp/couchmix-bsp/modules/qcs8550-ayn-odin2portal-vtdr6130.dtb \
    "$dtb_dir/qcs8550-ayn-odin2portal.dtb"

update-initramfs -u -k all
test -s "/boot/initrd.img-$abi"
python3 /usr/local/lib/couchmix-updater/board_slot.py configure-boot /boot A
