# When a Pi does not boot

**A fleet Pi does not come back after a power cycle or an update, and you want to find where its boot
stops.** You need a login on the site's gateway. A netbooted Pi has no disk to look at; these are the ways to
watch one boot, in the order to try them. The Orange Pis boot the same root by another route: [Orange Pi H3
hosts](https://docs.fpgas.online/en/latest/setup/orange-pi.html). They take the same DHCP, TFTP root and NFS
root, so the lease check (1) applies to them unchanged. The netconsole and gateway-serial methods (3, 7) do not apply,
because their command line carries no `netconsole=` and no UART of theirs is wired to the gateway. Their console is
the USB gadget log captured on their hub host.

## 1. Did it get an address?

dnsmasq logs every DHCP exchange (`log-dhcp`) to the gateway's journal, and its lease file is
`/var/lib/misc/dnsmasq.leases` (`roles/pxe/templates/dnsmasq-base.conf.j2`). On the
gateway, for the Pi on welland's switch 2, port 46:

```console
$ # by the Pi's MAC (on its page under welland.fpgas.online/fleet/): a Pi with no address has only its MAC
$ sudo journalctl -u dnsmasq --since -15min | grep -i dhcp | grep -i 88:a2:9e:45:85:77
$ # or every DHCP line on the port's own interface (switch 2, port 46 is VLAN 2246, v2246)
$ sudo journalctl -u dnsmasq --since -15min | grep -i dhcp | grep v2246
```

A per-port lease lasts 5 minutes. A Pi that hangs stops renewing it, and the lease simply expires, with no
`fpgas-lease-release` line. A lease that the site or the switch poller released has one, which says why: `sudo journalctl -t fpgas-lease-release`
(`released v4 10.21.2.46 88:a2:9e:45:85:77 on v2246 (cause: link-down)`; the causes are `link-down`,
`power-cycle`, `power-off` and `down-port`).

No DHCP at all from the port: the Pi has no power or no link (read the port's PoE state, [Power-cycling a
board](../network/power-cycle.md)), or the port is not in its VLAN ([Converging the switches](../network/switches.md)).

## 2. Did it fetch its files?

The TFTP log is in the same journal: each file sent, and each file not found.

```console
$ sudo journalctl -u dnsmasq --since -15min | grep -i tftp | grep 10.21.2.46
```

A Pi 4 or 5 asks for `<serial>/start4.elf` and then, finding nothing, the same names without the prefix
([Where TFTP serves from](../netboot.md#where-tftp-serves-from)). Those "not found" lines are normal. A Pi 5 (and a CM5)
also asks for `kernel_2712.img` and, not finding it, fetches `kernel8.img`. The same files fetched again every two
minutes or so means the Pi is rebooting in a loop: the kernel starts and something later fails.

## 3. The kernel's own log, over the network

The kernel sends its log to the gateway over UDP while it boots ([The kernel command
line](../netboot.md#the-kernel-command-line)). The gateway stores it, one file for each address:
`/var/log/netconsole/<Pi address>.log`. The Pi on switch 2, port 46 is `10.21.2.46`. On the gateway, follow its file
while you power-cycle it (`-F` waits for the file if the Pi has none yet):

```console
$ tail -F /var/log/netconsole/10.21.2.46.log
```

Each line starts with the gateway's time, to the microsecond and with the offset from UTC, and then has the kernel's
own text. The Pi's clock is not set that early, so the time is when the gateway received the line.

The file holds that day's earlier boots on the port too. To read one boot, print the lines from the time you powered the
Pi, by the gateway's clock. Here that is 09:30 on 18 October 2026:

```console
$ awk '$1 >= "2026-10-18T09:30"' /var/log/netconsole/10.21.2.46.log
```

- **An earlier day:** the file is put aside once a day. Seven older ones are kept beside it: the newest as
  `10.21.2.46.log.1`, the others compressed.
- **No file, or no new lines:** the kernel did not start, or its network did not come up. Go back to
  [step 2](#2-did-it-fetch-its-files), or read the [USB-C console](#4-a-console-on-the-pis-usb-c-port-pi-4-and-pi-5).
- **No new lines from any Pi:** the receiver stopped. It listens on `10.21.0.1`, UDP port 6666. `sudo systemctl status netconsole-recv` says whether it runs,
  and `sudo journalctl -u netconsole-recv` says why not. A Pi that floods the log until its file is 100 MB is named
  there too.

## 4. A console on the Pi's USB-C port (Pi 4 and Pi 5)

The served `config.txt` puts a Pi 4's or Pi 5's USB-C port in gadget mode (`dtoverlay=dwc2,dr_mode=peripheral`,
`roles/fixpi/tasks/tweeks.yml`). fpgas-online-setup-pi's USB console then offers two serial ports on that
cable: the kernel log on the Pi's `ttyGS0` and a login on `ttyGS1` (`verify-pi.yml` checks
`serial-getty@ttyGS1`). A laptop plugged into the port sees them as USB serial devices (on Linux, `/dev/ttyACM*`).
The fleet Pis take their power over PoE, so the port is
free. Not on a Pi 3 or a Zero: there the gadget controller is the only USB controller.

Nothing waits for a host: the gadget enumerates only when a host is plugged in, and boot proceeds identically
either way. udev loads `g_serial` when a USB device controller appears, so a board without one (a Pi 3, the CI
VM) never loads the gadget stack (`usb-console/70-fpgas-usb-console.rules` in fpgas.online-setup-pi). The units behind the two ports are in [Units shipped by
fpgas-online-setup-pi](../pi/setup-pi-units.md).

## 5. Stale files after an update

A Pi that is up but fails new logins or commands with `Stale file handle` booted the root before it was
replaced ([The NFS root is shared and read-only](../netboot.md#the-nfs-root-is-shared-and-read-only)). Its
watchdog reboots it on its own; power-cycle it to have it back sooner.

## 6. It gets an address and its files, and still does not come up

Then the kernel or the root fails after TFTP. The kernel's own log (3) or the USB console (4) shows where it
stops. A Pi that fetches its files again every couple of minutes is in a boot loop. Leaving its port switched off
needs the site owner's word; report it with what the journal shows.

## 7. Serial from the gateway

`roles/fixpi/tasks/tweeks.yml` sets the gateway up as the watching station. It installs `tio` and adds the server's
own account (`user_name`, `roles/server_user`) to the `dialout` group, so `tio` can open the tty. It masks
`serial-getty@ttyAMA0` so a getty does not eat the boot messages. It also removes `brltty`, which grabs serial ports
greedily and makes `ftdi_sio` lose the connection ([Debian #667616](https://bugs.debian.org/667616)). When the gateway is itself a Pi, it also adds
`dtoverlay=disable-bt` to the gateway's own `/boot/firmware/config.txt` to free `/dev/serial0`. An operator logged in with their own account is not in `dialout` and runs `sudo tio`.
The header UART of a Pi carries no console and no boot messages (`tweeks.yml`, infra PR 261). Boot output
comes over a UART only from a Pi 5's debug connector, `ttyAMA10` (`cmdline-pi5.txt.j2`). The Orange Pis have none.
