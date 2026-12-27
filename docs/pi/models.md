# Pi models and serial consoles

**You operate the fleet and want to know how the Raspberry Pi models in it differ where it matters (the
serial port on the 40-pin header, the console, the USB-C port), and how to free that serial port for a board,
before you wire a board to one or debug its UART.** Which model is on which port: [the site's Pi
list](https://welland.fpgas.online/fleet/).

## The models

| | Pi 3B+ | Pi 4 | Pi 5 | Compute Module 4 | Compute Module 5 |
|---|---|---|---|---|---|
| Header UART (GPIO14/15) | `ttyAMA0` once `disable-bt` frees it | `ttyAMA0` once `disable-bt` frees it | `ttyAMA0` (RP1), enabled by `dtoverlay=uart0-pi5` | `ttyAMA0`, GPIO14/15 at alt0 | `ttyAMA0`, GPIO14/15 at alt4 |
| Kernel console in welland's root | `tty1` | `tty1` | `ttyAMA10`, the Pi 5's debug UART | no module at welland | no module at welland |
| USB-C console (gadget mode) in welland's root | no: its only USB controller is the gadget one | yes (`[pi4]`) | yes (`[pi5]`) | no module at welland | no module at welland |

The first three columns are what `roles/fixpi/tasks/tweeks.yml` and the two command-line templates set. The Compute
Modules are in ps1's Compute Blades, which boot ps1's own root. As seen in October 2026, that root puts the
kernel console and a login on `ttyAMA0`, so JTAG and the FPGA's UART cannot be used on a blade as it boots.

**Compute Module 4.** GPIO14 is `TXD0` and GPIO15 is `RXD0`, so an FPGA's transmitter goes to GPIO15.

**Compute Module 5.** Its `ttyAMA0` uses the same two pins the same way. Its RP1 also offers several UART instances
and PIO, so software can assign the pins otherwise.

To give the pins back to the serial port after JTAG, run `pinctrl set 14,15 a0` on a CM4 and
`pinctrl set 14,15 a4` on a CM5 ([JTAG by hand on an Acorn on a Compute
Blade](https://docs.fpgas.online/en/latest/boards/acorn/checks/compute-blade-jtag-by-hand.html)).

Why the Pi 5 differs: `dtoverlay=disable-bt` frees the header UART on a Pi 0 to 4 as a side effect, because
`disable-bt.dtbo` is `compatible="brcm,bcm2835"` and one of its fragments turns `uart0` on. On a Pi 5 the
firmware resolves the same line to `disable-bt-pi5.dtbo` (`compatible="brcm,bcm2712"`), whose only fragment
targets `bluetooth`, and the Pi 5 device tree ships the RP1 header UART disabled; so it stays off until
`uart0-pi5` turns it on. Turning it on would put a `console=serial0` console onto
the FPGA's UART; the Pi 5's command line therefore names `ttyAMA10`. `verify-pi.yml` fails on a Pi whose kernel
console is on the header UART.

Which GPIO chip carries the header, for `libgpiod` tools such as openFPGALoader's `libgpiod` cable, depends on
the model and the kernel: [A Raspberry Pi 5's settings for an
Acorn](https://docs.fpgas.online/en/latest/boards/acorn/setup/rpi-5/pi-settings.html).

## Freeing the header UART for a board

When an FPGA board will drive the header UART, nothing else may hold it. In welland's root the kernel console is
not on it, and `verify-pi.yml` checks that (lines 1589-1601). Nor is a login: systemd starts its serial login on
the console's port (the comment at lines 1574-1577). So check that the Pi has the port and that nothing has it
open. `fuser` is in the `psmisc` package; if the root lacks it, `sudo apt install psmisc` puts it in this boot's
tmpfs.

The header UART is the tty whose device-tree node is the one the `serial0` alias names, which is how
`verify-pi.yml` finds it (lines 292-309). It is not always `/dev/serial0`. Where the device tree has a `console`
alias, udev points that link there. On a Pi 5 that is `ttyAMA10`, the debug UART (`verify-pi.yml:292-295`).

```console
$ NODE=$(tr -d '\0' < /proc/device-tree/aliases/serial0); UART=
$ for t in /sys/class/tty/*; do [ "$(readlink -f "$t/device/of_node")" = "/sys/firmware/devicetree/base$NODE" ] && UART=/dev/${t##*/}; done
$ if [ -n "$NODE" ] && [ -n "$UART" ]; then echo "$UART"; sudo fuser -v "$UART"; else echo "no header UART on this Pi"; fi
```

It prints the header UART's device (`/dev/ttyAMA0` on a welland Pi 5 and a Pi 3B+, read on 28 Dec 2026). If
nothing follows the device, nothing has the port open and it is free. The snippet then exits with status 1,
because `fuser` found nothing. If it printed "no header UART on this Pi", stop here: there is nothing to free.

If a login is on it (a Pi booted from another root, such as a ps1 blade), stop it for this boot. No root of ours
puts one there, and nothing of ours runs these steps: they are systemd's usual way. `stop` alone is not enough,
because systemd starts it again; mask it, then stop it:

```console
$ GETTY="serial-getty@${UART#/dev/}.service"
$ sudo systemctl mask "$GETTY"
$ sudo systemctl stop "$GETTY"
$ sudo fuser -v "$UART"   # expect nothing
```

The mask lives in the tmpfs layer, so it is gone at the next reboot. A kernel console on that UART cannot be
moved without a reboot.

> [!WARNING]
> A design that transmits on the UART while the kernel console is on it does more than print noise. The kernel can
> read the design's bytes as SysRq commands, and one of them reboots the Pi ([the kernel
> console](https://docs.fpgas.online/en/latest/boards/acorn/setup/rpi-5/serial-and-console.html#the-kernel-console)).
> welland's root sets `kernel.sysrq = 0` as well as keeping the console off that UART.

## Other serial ports on a Pi

- **A Tiny Tapeout board's own USB serial** is `/dev/ttboard`. A udev rule in `fpgas-online-tt`
  (`debian/60-fpgas-tt.rules`) gives the demo board's RP2040/RP2350 CDC port that
  symlink, matching `2e8a:0005` and `2e8a:000f`, `GROUP="dialout"`, mode 0660. The `fpgas-tt` daemon holds the
  port open permanently and fans it out over WebSocket. It opens the port without a lock, so `mpremote` or
  another script can open it too, and the two then share the bytes. Stop the daemon first and start it again
  afterwards, or go through the daemon's `/serial` socket ([The Tiny Tapeout stack](https://docs.fpgas.online/en/latest/setup/tinytapeout.html);
  the consequences are under [Serial port
  ownership](https://docs.fpgas.online/en/latest/boards/tt-fpga/overview/serial-port.html)).
- **The USB-C console** on a Pi 4 or Pi 5, and **the kernel log over the network** (`netconsole` to the
  gateway, 10.21.0.1): [When a Pi does not boot](../netboot/not-booting.md).
