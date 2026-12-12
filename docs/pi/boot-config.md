# Boot-time configuration

**You operate the fleet and want to know what the boot files every welland Pi reads set, to understand or change one.** This is the root fpgas.online-infra builds; the systemd units are on [Services on a Pi host](services.md).

The firmware reads `config.txt` and `cmdline.txt` from the read-only TFTP root at every boot, so a root user
can change the running Pi for one session but never across a reboot. `roles/fixpi/tasks/tweeks.yml` adds to the
served `config.txt`:

```text
dtoverlay=disable-wifi
dtoverlay=disable-bt
eeprom_write_protect=1
[pi5]
dtoverlay=uart0-pi5
cmdline=cmdline-pi5.txt
[all]
[pi5]
usb_max_current_enable=1
[all]
[pi4]
dtoverlay=dwc2,dr_mode=peripheral
[pi5]
dtoverlay=dwc2,dr_mode=peripheral
[all]
```

It also removes `enable_uart=1` and `uart_2ndstage=1` if a root still has them: the firmware's UART logging
went to the header pins (GPIO 14/15), which must carry no boot output (#261). The header UART does not need
them: `disable-bt` keeps the Pi 3B+/4's PL011 there, and `uart0-pi5` the Pi 5's.

What each line does, the two command lines (`console=tty1`; `console=ttyAMA10,115200` on a Pi 5) and the
EEPROM lock: [Netboot and the NFS root](../netboot.md#the-kernel-command-line).

**Radios.** `dtoverlay=disable-wifi` and `dtoverlay=disable-bt` switch the onboard radios off on both Pi 4 and
Pi 5: on a Pi 5 the firmware maps `disable-wifi` to `disable-wifi-pi5` and `disable-bt` to `disable-bt-pi5`
through `overlay_map.dtb`, so the same two lines disable both radios on both models (`disable-wifi`: a Pi 4
disables `&mmc`/`&mmcnr`, a Pi 5 `&sdio2`; `disable-bt`: a Pi 4 `&bt`, a Pi 5 `&bluetooth`). `config.txt` is
served from the read-only TFTP root, so the lines are applied at every boot: a user with root can bring a radio
up for the life of a session, but never across a reboot.

**Full power.** On a Pi 5 `usb_max_current_enable=1` lets the USB ports draw 1.6 A between them. Without it the limit
is 600 mA, unless the power supply says it can give 5 A
([Raspberry Pi's power supply documentation](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#power-supply)).
The other way to set it, `PSU_MAX_CURRENT` in the bootloader EEPROM, is closed: the fleet's EEPROMs are locked.
A Pi 3B+ or a Pi 4 gives its USB ports 1.2 A with no setting, so nothing is set for them.

The setting raises the ports' limit, not what the PoE HAT can supply. A USB load near 1.6 A can pull the Pi's supply
down. On the Pi, these say which limit is set and whether the supply dropped:

| Command | What it says |
| --- | --- |
| `vcgencmd get_config usb_max_current_enable` | `1`: the 1.6 A limit was set at this boot |
| `vcgencmd get_throttled` | bit 0 is set during an under-voltage; bit 16 is set if one happened since the boot |

`verify-server.yml` checks the line in the served `config.txt`.

**USB-C gadget mode.** `dtoverlay=dwc2,dr_mode=peripheral` is applied on the Pi 4 and Pi 5 only. Their USB-C
port is a dwc2 OTG controller that the firmware leaves in host mode; in peripheral mode a laptop on that port
gets the kernel log and a login. It is safe on exactly these two models because their USB-A ports hang off
separate controllers (the VL805 on a Pi 4, the RP1 on a Pi 5), so nothing is lost, whereas on a Pi 3 or a Zero
dwc2 is the only USB there is, and on a 3B+ that includes the Ethernet. The fleet Pis take their power over PoE,
so the USB-C port is free. Orange Pi H3 boards need nothing here: `musb` autoloads (`tweeks.yml`).

**`core_freq`** is not set. `config.txt.j2` carries it commented out, as `# core_freq=250`. The infra
technical-debt notes (`TECHDEBT.md`, items 2 and 3) say why the value is contested. Dropping the core clock to
250 was an attempt at the intermittent (roughly 1 in 50) stuck-boot problem, on the theory that PoE power was
marginal, and it may have helped a little. But one Pi with a camera fails with a camera error at 250 or at
anything below 500, and `core_freq=500` fixed that. The note ends undecided: 500 might bring the PoE boot
problem back, or the PoE problem might never have been real. The decision whether to set `core_freq=500` is
therefore still open, and one of the two failure modes stays possible either way (`TECHDEBT.md`).

**Edits to the root itself.** `tweeks.yml` also edits the root, mostly to stop units failing where nobody can
see them. It deletes `console-setup.service` from `multi-user.target.wants` (a failed console-setup on every
boot) and `profile.d/wifi-check.sh` (a "Wi-Fi is blocked by rfkill" warning on every login), and deletes
`/etc/hostname` so the DHCP-supplied name wins. It removes the masks it used to put on `networking.service`
and `ifupdown-pre.service`, and the never-applied `eth1`/`eth-fpga` stanza. `ifupdown` is no longer in the root,
because systemd-networkd manages the network ([The network after boot](../netboot.md#the-network-after-boot)).
The masks were there because `ifupdown-pre.service` sat through its full two-minute `udevadm settle` on an
Orange Pi H3 before anything else could start (spike of 2026-08-28: userspace 2 m 16 s, of which
`ifupdown-pre` 2 m 02 s). It writes `pistat_host` into `/etc/environment`, where the [units shipped by `fpgas-online-setup-pi`](setup-pi-units.md) read the server
name. The `fpgas-hostname-hosts.service` unit and the `timesyncd` drop-in that names the gateway as the
fallback time server are `fixpi`'s too, from `netboot.yml`.
