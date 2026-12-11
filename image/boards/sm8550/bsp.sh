# SM8550 target chroot. All vendor bytes were verified before entering it.
# Only the installed kernel and DTBs may come from Armbian APT.
install_sm8550_kernel() {
    local dtb=${1:?DTB relative to /boot/dtb, e.g. qcom/qcs8550-ayn-odin2portal.dtb}
    local bsp=/tmp/couchmix-bsp
    local kernel=linux-image-current-sm8550 dtbs=linux-dtb-current-sm8550
    local pkg version abi
    apt-get update -qq
    apt-get install -y --no-install-recommends \
        initramfs-tools busybox grub-efi-arm64-bin grub-common qrtr-tools alsa-ucm-conf \
        "$(realpath "$bsp/$kernel")" "$(realpath "$bsp/$dtbs")"
    # Install from the verified files before adding the vendor index. APT can
    # retain a locked version even after the vendor prunes it from that index.
    install -D -m 644 "$CM_REPO/image/keys/armbian.gpg" /usr/share/keyrings/couchmix-armbian.gpg
    echo 'deb [signed-by=/usr/share/keyrings/couchmix-armbian.gpg] https://apt.armbian.com trixie main' \
        >/etc/apt/sources.list.d/armbian.list
    {
        for pkg in "$kernel" "$dtbs"; do
            version=$(dpkg-deb -f "$bsp/$pkg" Version)
            printf 'Package: %s\nPin: version %s\nPin-Priority: 990\n\n' "$pkg" "$version"
        done
        printf 'Package: *\nPin: origin apt.armbian.com\nPin-Priority: -1\n'
    } >/etc/apt/preferences.d/60-couchmix-armbian
    install -D -m 644 "$CM_REPO/image/boards/sm8550/sources" /usr/share/doc/couchmix-bsp/sources
    install -d /etc/couchmix
    printf '%s\n' "$dtb" >/etc/couchmix/sm8550-dtb
    abi=$(basename "$(readlink -f /boot/Image)")
    abi=${abi#vmlinuz-}
    test -s "/boot/vmlinuz-$abi"
    test -s "/boot/dtb-$abi/$dtb"
    # Use Debian's monolithic ARM64 UEFI GRUB binary from grub-efi-arm64-bin.
    # It ships all required modules (part_gpt, fat, ext2, linux, fdt, loadenv,
    # regexp, probe, EFI_DT_FIXUP_PROTOCOL) and reads /EFI/debian/grub.cfg
    # relative to the loaded ESP at any GPT partition number (e.g. gpt18 on UFS).
    install -D -o root -g root -m 0644 \
        /usr/lib/grub/arm64-efi/monolithic/grubaa64.efi \
        /usr/local/lib/couchmix-updater/BOOTAA64.EFI
    install -D -o root -g root -m 0644 "$CM_REPO/image/boards/sm8550/grub.cfg.in" \
        /usr/local/lib/couchmix-updater/grub.cfg.in
    # Load Qualcomm ADSP, battery manager, PWM fan, and nvmem reboot-mode so
    # "systemctl reboot bootloader" lands back in OpenABL Fastboot hands-free.
    cat >/etc/modules-load.d/couchmix-sm8550.conf <<'MODS'
nvmem-reboot-mode
qcom_q6v5_pas
qcom_battmgr
pwm-fan
MODS
    # Suspend is unsupported by current mainline SM8550 drivers on Armbian 6.18.
    ln -sf /dev/null /etc/systemd/system/suspend.target
}
