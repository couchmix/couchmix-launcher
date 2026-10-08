# Image hooks

`image/customize.sh` runs every `image/hooks/*.sh` here, in name order, in
the image's chroot as root. They run after Couchmix is installed and the
image's defaults are set (SSH off, no sudo for the console's user, the
first-boot unit, the first-time setup's marker), and before the build's
packages are removed and the image is cleaned. A hook that fails stops the
build.

This is where developer mode (milestone 020) puts its part of the image:
its root helper and polkit rule, whatever turns SSH and sudo on and off on
demand, and the boot-partition key that turns it on at boot. The image
itself gives the console's user no sudo and no SSH keys, and
`image/check-rootfs.sh` checks that it still doesn't: developer mode turns
them on at runtime only.

A hook has:

| Variable | What |
|---|---|
| `CM_USER` | the console's user (`couchmix`) |
| `CM_HOME` | its home (`/home/couchmix`) |
| `CM_REPO` | the checkout, read-only |
| `CM_REVISION` | `git describe` of the checkout |

and apt, with its lists up to date. Packages it installs stay. Anything a
root helper runs must be root's (`/usr/local/libexec`, `/usr/local/lib`),
never from the user's code in `~/couchmix-*`, which the user can change.
