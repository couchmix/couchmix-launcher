# RK3588 target chroot. All vendor bytes were verified before entering it.
# Only the installed kernel, DTBs and board U-Boot may come from Armbian APT.
install_rk3588_kernel() {
    local vendor_board=${1:?U-Boot target} dtb=${2:?DTB without suffix}
    local bsp=/tmp/couchmix-bsp cli=/tmp/rk3588-cli
    local kernel=linux-image-vendor-rk35xx dtbs=linux-dtb-vendor-rk35xx
    local uboot=linux-u-boot-$vendor_board-vendor board_cli=armbian-bsp-cli-$vendor_board-vendor
    local pkg version abi
    apt-get update -qq
    apt-get install -y --no-install-recommends initramfs-tools busybox u-boot-tools firmware-misc-nonfree \
        "$(realpath "$bsp/$kernel")" "$(realpath "$bsp/$dtbs")" "$(realpath "$bsp/$uboot")"
    # Defer enabling the vendor source until all apt operations are complete.
    # Pruning the remote package or index must not strand verified local builds.
    install -D -m 644 "$CM_REPO/image/keys/armbian.gpg" /usr/share/keyrings/couchmix-armbian.gpg
    echo 'deb [signed-by=/usr/share/keyrings/couchmix-armbian.gpg] https://apt.armbian.com trixie main' \
        >/etc/apt/sources.list.d/armbian.list
    {
        for pkg in "$kernel" "$dtbs" "$uboot"; do
            version=$(dpkg-deb -f "$bsp/$pkg" Version)
            printf 'Package: %s\nPin: version %s\nPin-Priority: 990\n\n' "$pkg" "$version"
        done
        printf 'Package: *\nPin: origin apt.armbian.com\nPin-Priority: -1\n'
    } >/etc/apt/preferences.d/60-couchmix-armbian
    # The CLI package depends on Armbian base-files, branding and services.
    # Extract only the boot script and the hardware glue used by this board.
    dpkg-deb -x "$bsp/$board_cli" "$cli"
    install -m 644 "$cli/usr/share/armbian/boot.cmd" /boot/boot.cmd
    install -D -m 644 "$CM_REPO/image/boards/rk3588/boot-script.copyright" \
        "/usr/share/doc/$board_cli/copyright"
    install -m 644 /usr/lib/u-boot/LICENSE "/usr/share/doc/$uboot/copyright"
    install -m 644 "$CM_REPO/image/boards/rk3588/LICENSE.rkbin" "/usr/share/doc/$uboot/"
    install -D -m 644 "$CM_REPO/image/boards/rk3588/sources" /usr/share/doc/couchmix-bsp/sources
    abi=$(basename "$(readlink -f /boot/Image)")
    abi=${abi#vmlinuz-}
    test -s "/boot/vmlinuz-$abi"
    test -s "/boot/initrd.img-$abi"
    test -s "/boot/dtb/rockchip/$dtb.dtb"
    test -s /boot/dtb/rockchip/overlay/rockchip-rk3588-panthor-gpu.dtbo
    test -s /usr/lib/firmware/arm/mali/arch10.8/mali_csffw.bin
    mkimage -A arm64 -O linux -T ramdisk -C none -n uInitrd -d "/boot/initrd.img-$abi" "/boot/uInitrd-$abi"
    ln -sfn "uInitrd-$abi" /boot/uInitrd
    install -D -m 644 "$CM_REPO/console/pi/boot/couchmix-no-hdmi-cec.dtbo" /boot/overlay-user/couchmix-no-hdmi-cec.dtbo
    cat >/boot/armbianEnv.txt <<BOOT
verbosity=1
console=serial
serialcon=ttyFIQ0
bootlogo=false
rootdev=PARTLABEL=ROOT_A
rootfstype=ext4
fdtfile=rockchip/$dtb.dtb
overlay_prefix=rockchip-rk3588
overlays=panthor-gpu
user_overlays=couchmix-no-hdmi-cec
extraargs=cma=256M cgroup_enable=memory video=HDMI-A-1:1920x1080@60 quiet
BOOT
}
