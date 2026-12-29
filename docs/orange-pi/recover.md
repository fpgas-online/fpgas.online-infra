# Reading, checking and recovering an Orange Pi

**An Orange Pi at welland is misbehaving or did not come back, and you want its console, a check of its
health, and the way to get it back.** You need logins on the gateway and on the hub host, `pi-sw2-p30`.
Which board is on which port, with its HAT UUID and MAC: [Orange Pi H3 hosts](../orange-pi.md#which-board-is-where).

## Read its console

There is no early console you can reach: the H3's debug UART is not wired, and these boards send no kernel log over
the network. Once Linux is up, each board's OTG cable presents a `0525:a4a7 Linux-USB Serial Gadget`
(`fpgas.online usb-console`) to the hub host with two CDC-ACM ports.
`/dev/serial/by-path/platform-xhci-hcd.0-usb-0:<hub port>:2.0` is the kernel log (`fpgas-usb-console.service` on
the board, running `dmesg --follow`) and `...:2.2` is a login getty. The hub host's
`fpgas-usb-console-log@ttyACM*.service` appends the log port to `/var/log/fpgas-usb-console/<hub port>.log`
from the moment the gadget enumerates, so these are the only console the boards have (units:
[Units shipped by fpgas-online-setup-pi](../pi/setup-pi-units.md)). Every path
is keyed by the board's USB path, not its hostname or its switch port: port 21 is `1-1.3.1`
([the table](../orange-pi.md#which-board-is-where)).

```console
$ ssh <you>@10.21.2.30                    # the hub host
$ ls -l /dev/serial/by-path/ | grep ':2.0'   # :2.0 is the kernel log, :2.2 the getty
$ tail -f /var/log/fpgas-usb-console/1-1.3.1.log   # captured from the first byte
$ picocom /dev/serial/by-path/platform-xhci-hcd.0-usb-0:1.3.1:2.2   # the login getty
$ ls /run/fpgas-felboot/                  # one marker per board U-Boot was loaded into this boot
$ journalctl -u 'fpgas-felboot@*'         # the FEL-boot attempts
```

Trust the marker, not the journal. The journal is volatile and its size is limited, so it shows recent attempts
only.

- **A healthy boot, on the clock.** The gadget enumerates on the hub host about 55 s after power-on, and the log
  file starts then. `sshd` answers within about 100 s. Anything much past that is the flake under [Known
  issues](#known-issues), not a slow boot.
- The board replays its whole ring buffer to every *USB attach*. A second reader
  on an already-attached port sees only new lines; to replay again, restart
  `fpgas-usb-console` on the board.
- Open the port once, in raw mode — `picocom`, `tio` or the logger. An `stty -F`
  before a `cat` opens and closes the port in cooked mode and drops the start of
  the stream.
- Read the early boot from the hub host's log file, not from the board. The board's kernel ring buffer holds 1 MB;
  while the kernel command line carried `systemd.log_level=debug` it wrapped within minutes. The level is `info`
  since December 2026.

### No USB host attached does not block or delay the boot

With the OTG link dead for the whole boot, a board boots fully, both console units are active, and `sshd` answers 96 s
after power-on. When the link comes back, the gadget enumerates at once and the log resumes ([the hardware
record](../hardware/2026-08-28-orange-pi-h3-boards.md)).

## Check a board

`verify-pi.yml` checks an Orange Pi as it checks a Raspberry Pi, and adds: that it runs the armmp kernel from
the shared root and is an `armv7l` system; that the audio codec modules are not loaded; that the header's serial port
exists; and that the board on the port carries the HAT UUID of its row in `sunxi_boards`. Run it on the board's
address ([Deploying to a gateway](../gateway/deploy.md#4-check) gives the command).

`verify-pi.yml` does not check the FEL-boot markers. Its check runs only on a host named `pi-sw2-p30`, and the hub
host calls itself `rpi5-new-13f59c`. To check the markers, read them on the hub
host as above.

## Recover a board

1. **After a root update, wait first.** Each board's watchdog reboots it into the new root on its own, within about
   40 minutes of the update ([Updating the NFS root](../netboot/update-root.md)). After the update of 6 October
   2026 the Orange Pis were back 36 minutes after the new root was put in place.
2. **Check the port is the board you mean.** On the gateway, for port 21:

   ```console
   $ ip -4 neigh show 10.21.2.21
   $ grep ' 10.21.2.21 ' /var/lib/misc/dnsmasq.leases
   ```

   The MAC must be the board's from [the table](../orange-pi.md#which-board-is-where). If another MAC answers,
   stop. A board that is up renews its 5-minute lease about every 150 s, so its lease line stays.
3. **Power-cycle its port** on switch 2, from the site ([Power-cycling a
   board](../network/power-cycle.md#at-welland)). While the site is down there is no tested way to do it. Visitors
   may be using it; a cycle ends their session. The board comes back in FEL mode on the hub host, which loads
   U-Boot into it, within about 3 s. `journalctl -u 'fpgas-felboot@*'` on the hub host shows the attempts: three
   tries, two seconds apart. The earliest output you can see is the USB console, which starts once Linux is up. To
   see U-Boot or the early kernel, wire a serial adapter to the H3's UART0 3-pin header, at 115200 8N1.
4. **Not back after 5 minutes**: read its console log (above). About one cold FEL boot in four crawls and never
   reaches `sshd`, and a second cycle brings the board back in about 90 s. Cycle once more before calling it a fault.
5. **The hub host is down** (no board can boot): power-cycle port 30. Every board on its hub is FEL-booted
   again when it comes back.

## Known issues

- **Slow first boot after a cold FEL boot**: the board mounts the root but reads it so slowly that `sshd` never
  starts. A second power cycle fixes it.
- **A board hangs or drops off while it is up**: no cause is known. The console logs on the hub host show its
  last messages. Power-cycle its port.
- **The audio codec's modules are blacklisted** in the root (`fixpi`, `sunxi-image.yml`), because their probe crashed
  the kernel at boot.
- **Ports 18, 20 and 23 did not answer on 6 October 2026** after the root update. Nobody has looked into why.

The measurements are in the [hardware record](../hardware/2026-08-28-orange-pi-h3-boards.md).
