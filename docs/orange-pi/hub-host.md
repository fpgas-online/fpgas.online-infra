# The Orange Pi hub host

**You operate the welland fleet and want to know what the Orange Pis' hub host is, how it boots, what was
configured on it by hand, and which device links it carries.** If it is down, no Orange Pi can boot ([Recover a
board](recover.md#recover-a-board)).

## The hub host

No playbook in fpgas.online-infra sets up or checks this host. The facts on this page are as seen in August 2026,
except where a line names another month.

`pi-sw2-p30` is a Raspberry Pi 5 Rev 1.1, 1 GB, serial `3c1fc2b41d68ae81`, eth0 `98:fe:54:13:f5:9c`, on switch 2
port 30. Its USB tree is one Realtek RTS5411 hub at `1-1` with four RTS5411 sub-hubs `1-1.1`
to `1-1.4`, giving 16 downstream ports. The USB-3 twin at `2-1` (0bda:0411) has nothing attached.

- **It boots its own microSD**, not the NFS root. The card carries Raspberry Pi OS trixie with the host name
  `rpi5-new-13f59c` and the accounts `tim` and `ansible`. Its EEPROM holds `BOOT_ORDER=0xf21`: SD first, netboot only
  if the card fails. The gateway still hands it `10.21.2.30` and the name `pi-sw2-p30`.
- **It refuses the fleet's `pi` login** (as seen in October 2026). That is this page's own note of 12 December
  2026, with no record of it cited here. An update of the NFS root does not reach it, and it is not part of a reboot
  of the fleet.

Three things were configured on that OS by hand, outside this repository:

- **The apt source** `https://fpgas.online/apt trixie main` (key in `/usr/share/keyrings/fpgas-online.gpg`),
  with `fpgas-online-setup-pi` and `sunxi-tools` installed. This is what FEL-boots the Orange Pis.
- **The NetworkManager profile** `netplan-eth0` with `ipv4.never-default yes` and `ipv6.never-default yes`,
  set up on 28 August 2026 so that `wlan0` carries the default route.
- **The device links** [below](#udev-symlinks-on-the-hub-host).

`verify-pi.yml` is written for hosts that boot the NFS root and does not apply to this host ([Check a
board](recover.md#check-a-board)).

Check the host's packages with a plain `dpkg -l fpgas-online-setup-pi sunxi-tools`, run over ssh on the host itself.
The package check in [Deploying](add.md#deploying) looks at the shared NFS root, which the boards run, not at
this host.

## udev symlinks on the hub host

`/etc/udev/rules.d/70-fpgas-opi-ports.rules` on the hub host names each FEL
device by everything known about it. The links exist only while a board sits in
FEL — that is, from power-on until `fpgas-felboot@` loads U-Boot — so they are
the handle for anything that has to talk to a board *before* it boots.

| Hub port | `/dev/fpgas/opi/…` symlinks (all → `/dev/bus/usb/001/NNN`) |
| --- | --- |
| 1-1.2.2 | `sw2-p20`, `usb-1-1.2.2`, `sid-02c00181-34304620-79058814-541b0614`, `mac-02-81-bf-f6-b7-99` |
| 1-1.3.1 | `sw2-p21`, `usb-1-1.3.1`, `sid-02c00081-35b04620-79058814-502c0194`, `mac-02-81-31-f4-6e-48` |
| 1-1.3.2 | `sw2-p22`, `usb-1-1.3.2`, `sid-02c00081-35d04620-79058814-401c0a94`, `mac-02-81-2e-b7-a3-4e` |
| 1-1.2.3 | `sw2-p23`, `usb-1-1.2.3`, `sid-02c00181-34504620-79058814-40260714`, `mac-02-81-1f-e1-45-1d` |
| 1-1.2.4 | `sw2-p24`, `usb-1-1.2.4`, `sid-02c00081-35e04620-79058814-48230714`, `mac-02-81-f5-c0-a6-10` |
| any other | `usb-<port>` (`FPGAS_SWITCH_PORT=unknown`) |
| 1-1.1.4 (PL2303) | `/dev/fpgas/serial/hub-1-1.1.4` → `ttyUSB0` |

`udevadm info` on the device also carries `FPGAS_SWITCH_PORT=sw2-pNN`. Boards without a row of their own, such as
`pi-sw2-p18` and `pi-sw2-p19`, get the `usb-<port>` link.
