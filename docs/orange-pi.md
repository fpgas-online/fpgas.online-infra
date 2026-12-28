# Orange Pi H3 hosts

**You operate the welland fleet and want to know how its Orange Pi boards boot and which board is on which
port.** To read a board's console, recover one or add one, use the pages under [The tasks](#the-tasks). These
hosts are meant to carry FPGA boards and have none. Until one is found on a host, [the site's Pi
list](https://welland.fpgas.online/fleet/) shows the host as needing attention.

## The tasks

<a id="reading-a-console"></a>
- [Reading a console, checking and recovering a board](orange-pi/recover.md).

<a id="verifying"></a>
- [Checking a board](orange-pi/recover.md#check-a-board).

<a id="recovery"></a>
- [Recovering a board](orange-pi/recover.md#recover-a-board).

<a id="known-issues"></a>
<a id="no-usb-host-attached-does-not-block-or-delay-the-boot"></a>
- [Known issues](orange-pi/recover.md#known-issues).

<a id="adding-a-board"></a>
- [Adding or moving a board, and deploying](orange-pi/add.md).

<a id="deploying-and-reconverging"></a>
- [Deploying](orange-pi/add.md#deploying).

<a id="udev-symlinks-on-the-hub-host"></a>
- [The hub host](orange-pi/hub-host.md): how it boots, what was configured on it by hand, its device links.

<a id="design"></a>
- [How they boot](#how-it-works), below, and [why they boot that way](orange-pi/design.md): the shared root,
  the FEL mechanism, the vendored U-Boot.


## How it works

An Orange Pi PC (Allwinner H3) has no SD card or eMMC here, so at power-on its boot ROM waits in USB FEL
mode. Its OTG cable goes to the hub host, `pi-sw2-p30`, where `fpgas-felboot@.service` (from
fpgas-online-setup-pi) sees it appear and loads U-Boot into it over USB, leaving a marker in
`/run/fpgas-felboot/<usb path>`. U-Boot then netboots from the gateway: it fetches `pxelinux.cfg/default-arm-sunxi`
by TFTP, which loads Debian's armmp kernel, its initrd and the board's device tree from `sunxi/`. The board mounts
the same NFS root as the Raspberry Pis, read-only with a tmpfs over it.

- The root side is two files in the `fixpi` role. `tasks/sunxi-image.yml`, run by the CI image build only,
  adds a Debian bookworm armhf apt source to the root (with Debian's own keyring). The source is pinned so that
  only `linux-image-*-armmp` and `linux-base` may come from it. The task installs `linux-image-armmp` into the
  root, and blacklists the H3's audio codec modules. `tasks/sunxi.yml`, run on the gateway only where
  `sunxi_boards` is defined, copies `vmlinuz-*-armmp` and `initrd.img-*-armmp` into `<tftp_root>/sunxi/`. The task
  copies the three `sun8i-h3-orangepi-{pc,pc-plus,one}.dtb` files into `<tftp_root>/sunxi/dtbs/` (where the `fdt`
  line below looks). The task enables the header's I²C controllers and its serial port (UART3, pins 8 and 10) in
  those copies, and writes the PXE file. The install is safe for the Pi fleet: Raspbian's `z50-raspi-firmware` kernel hook skips an
  armmp kernel and leaves `/boot/firmware` untouched.
- A board's name and address follow its switch port, as for every welland Pi: `pi-sw2-p19` at `10.21.2.19`.
- After boot, the same OTG cable carries a USB serial console back to the hub host (below).

The ROM waits in FEL mode with the USB id `1f3a:efe8`. The hub host's `fpgas-felboot@<usb-device>.service` loads
U-Boot (the `orangepi_pc_plus` build, vendored in fpgas-online-setup-pi) with `sunxi-fel`, and U-Boot's
distro-boot takes over. Distro-boot asks DHCP, which hands it `pi-sw2-p<port>` and `10.21.2.<port>` by the per-port
scheme exactly as for a Pi. U-Boot then fetches the PXE file and `sunxi/{vmlinuz,initrd.img,dtbs/...}` from the
gateway's TFTP root. U-Boot looks for `pxelinux.cfg/01-<mac>` first, then the IP-hex names, then
`default-arm-sunxi`, `default-arm` and `default`, so a different sunxi board model can be given its own file
without disturbing these boards. The one `fixpi` templates (`templates/boot/default-arm-sunxi.j2`) is short:

```jinja
default sunxi
timeout 10

label sunxi
  kernel sunxi/vmlinuz
  initrd sunxi/initrd.img
  fdt sunxi/dtbs/{{ sunxi_default_dtb }}
  append root=/dev/nfs nfsroot={{ eth_local_address }}:{{ nfsroot_mount_dir }}/root,nfsvers=3,tcp ro ip=dhcp rootwait consoleblank=0 overlayroot=tmpfs console=ttyS0,115200 systemd.log_level=info systemd.log_target=kmsg log_buf_len=1M printk.devkmsg=on
```

`sunxi_default_dtb` is `sun8i-h3-orangepi-pc.dtb`. There is no `netconsole=` on that line, unlike the Pi [kernel
command line](netboot.md#the-kernel-command-line), so these boards send no kernel log over the network.
`console=ttyS0` is the H3's UART0 3-pin debug header, which is not wired on the rack. `console=ttyGS0` would do
nothing, because `CONFIG_U_SERIAL_CONSOLE` is unset in the kernels used. The usable console is therefore fed from
userspace, over USB.

<a id="board-mapping"></a>
## Which board is where

Each board is identified by its Digilent Pmod HAT's UUID (`hat_uuid`, read from the HAT's ID EEPROM) and its
MAC. Its port and USB path change if it is recabled. All are on switch 2 and FEL-booted from
`pi-sw2-p30`. The inventory builds for the Orange Pi PC (`orangepi-pc`), and nobody has confirmed the model on the
boards. The table is `sunxi_boards` in `ansible/inventory/host_vars/fpgas.online.yml`:

| HAT UUID | MAC | Port | Name | USB path on the hub host |
|---|---|---|---|---|
| 66196f35-58f5-4b03-b479-d9eb1f696204 | 02:81:0b:12:20:44 | 18 | pi-sw2-p18 | 1-1.3.4 |
| 547291f7-1440-4be9-a49a-c3081fa92984 | 02:81:e1:ce:7d:46 | 19 | pi-sw2-p19 | 1-1.3.3 |
| 0d05d999-1d10-49e7-b94a-8c2252816633 | 02:81:bf:f6:b7:99 | 20 | pi-sw2-p20 | 1-1.2.2 |
| 02b54c27-053b-463d-a74a-e6614129ed88 | 02:81:31:f4:6e:48 | 21 | pi-sw2-p21 | 1-1.3.1 |
| 6c12f955-093c-4272-a94d-8824363bffaa | 02:81:2e:b7:a3:4e | 22 | pi-sw2-p22 | 1-1.3.2 |
| 55fc28c9-257a-4d0d-8888-117834bd52ab | 02:81:1f:e1:45:1d | 23 | pi-sw2-p23 | 1-1.2.3 |
| 2577845e-7668-460a-a9d1-2c97373b1da9 | 02:81:f5:c0:a6:10 | 24 | pi-sw2-p24 | 1-1.2.4 |

Which of them are up: [the site's Pi list](https://welland.fpgas.online/fleet/).

## The hub host

`pi-sw2-p30` is a Raspberry Pi with the seven OTG cables on its USB hub; it boots its own SD card, not the NFS
root ([The hub host](orange-pi/hub-host.md)). fpgas-online-setup-pi gives it two
jobs: FEL-booting each Orange Pi PC that appears (`fpgas-felboot@.service`; another model needs its own U-Boot build,
[Adding an Orange Pi](orange-pi/add.md)), and capturing each board's
kernel log from the USB serial console into `/var/log/fpgas-usb-console/<usb path>.log` from the first byte
(`fpgas-usb-console-log@.service`). If it is down, no Orange Pi can boot.

<a id="sources"></a>
The measurements behind these pages are in the [hardware record of
2026-08-28](hardware/2026-08-28-orange-pi-h3-boards.md), and the reasons in the [design
spec](superpowers/specs/2026-08-28-orange-pi-netboot-design.md).
