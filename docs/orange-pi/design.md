# Why the Orange Pis boot the way they do

**You operate the welland fleet and want the reasons behind the Orange Pi boot: why they share the Pi root, how
the FEL boot works, and where the U-Boot image comes from.** For how it works step by step see [Orange Pi H3
hosts](../orange-pi.md#how-it-works). The decision and what it was weighed against are in the [design
spec](../superpowers/specs/2026-08-28-orange-pi-netboot-design.md).

## A shared root plus a second kernel

The boards use a **shared NFS root plus a second kernel**, not a root of their own. That is possible because the
Raspbian bookworm armhf userland runs unchanged on an ARMv7 H3: only the kernel, initrd and DTB are board-specific.
It is preferred because the boards then get every fleet change from one image, one set of packages and one
`verify-pi.yml`.

The cost is one extra kernel package in the root (about 250 MB of modules), a `sunxi/` TFTP directory and one PXE
file. A dedicated root would have meant a second image build and a fork of every Pi role. An Armbian root was rejected
for the same reason. A per-MAC `pxelinux.cfg` file is the way to add a different sunxi board.

## The FEL mechanism

The FEL mechanism is what makes SD-less boards bootable at all: the H3 BROM
falls into USB FEL mode on every power-up and enumerates as `1f3a:efe8`, so the
hub host's udev rule (`60-fpgas-felboot.rules`, matching that VID/PID and adding
`SYSTEMD_WANTS`) starts `fpgas-felboot@%k.service`, and `fpgas-felboot.sh` reads
`busnum`/`devnum` out of sysfs and runs `sunxi-fel --dev <bus>:<dev> uboot
u-boot-sunxi-with-spl.bin`, retrying three times. About 3 s after a PoE cycle
the board is back in FEL and is re-booted with no operator action. The unit uses
`%i` rather than `%I` deliberately: systemd unescapes `%I` and turns the USB
name `1-1.2.2` into `1/1.2.2`.

## The vendored U-Boot

Raspbian ships no `u-boot-sunxi`, so the image is vendored in
`fpgas.online-setup-pi` under `felboot/u-boot/orangepi_pc_plus/`, copied
unmodified from Debian's `u-boot-sunxi_2025.01-3+deb13u1_armhf.deb`
(GPL-2.0-or-later). The README pins both hashes: sha256
`9f10a3532457b71006053028b013e7c73f86f55788872c8fba40ba1aa45f53cb` for the
559488-byte `.bin` and
`c34a1e756612a10ba3fa2abe4bdc6c0dd685cc472628879b0fe153251073c36a` for the
`.deb`, with a refresh procedure of download, `dpkg-deb -x`, copy, update the
hashes. The inventory names the boards `orangepi-pc`, and nobody has confirmed the
model on them. The `orangepi_pc_plus` build suits the PC and the PC Plus, because they share
the H3 and the 1 GB DRAM. The extra eMMC and wifi nodes are harmless, and the build
only has to reach distro-boot.

## Where the design changed before it shipped

The spec proposed a separate `fpgas-online-felboot` package and a `felboot@<bus:dev>.service`. What exists is
`fpgas-online-setup-pi` shipping `fpgas-felboot@<usb kernel device>.service`, so any Pi with FEL devices on its USB is
a boot host. The spec counts four boards; there are seven.
