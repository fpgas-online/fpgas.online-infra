# Units shipped by fpgas-online-setup-pi

**You operate the fleet and want to know which systemd units the fpgas-online-setup-pi package ships to every welland Pi, which of them run, and why the pistat and Arty units do not.** The units the root enables are on [Services on a Pi host](services.md).

The package is built from [fpgas.online-setup-pi](https://github.com/fpgas-online/fpgas.online-setup-pi), and its
`nfpm.yaml` lists every file it installs. No task in `onpi` enables these units; udev starts the first four.

| Unit | What it does | Started by |
|---|---|---|
| `fpgas-usb-console.service` | `dmesg --follow --color=never` onto `/dev/ttyGS0`. `dmesg` prints the whole ring buffer (the command line sets `log_buf_len=1M`) and then follows `/dev/kmsg`, so a laptop on the USB-C port gets the kernel log from the start of boot. With no host attached the gadget buffers 8 KiB and then blocks this writer only; on detach the port hangs up and the restart replays the log for the next host. The kernels lack `CONFIG_U_SERIAL_CONSOLE`, so `console=ttyGS0` would be inert. | `70-fpgas-usb-console.rules`, when `ttyGS0` appears |
| `serial-getty@ttyGS1.service` | The login console on the second gadget port. Separate from `ttyGS0` because `agetty` flushes its tty on start, which would drop queued log data. | the same rule, when `ttyGS1` appears |
| `fpgas-usb-console-log@.service` | Host side only: captures an attached board's log port to `/var/log/fpgas-usb-console/` from the first byte, because the ring buffer is limited, and a late reader would miss the start of the boot. | `71-fpgas-usb-console-host.rules`, one instance per matching `ttyACM*` (vendor `fpgas.online`, model `usb-console`, interface 00) |
| `fpgas-felboot@.service` | Host side only: `sunxi-fel uboot` into an Allwinner board that enumerated in BROM FEL mode (`1f3a:efe8`) on this Pi's USB, so a PoE-cycled Orange Pi netboots without an operator. `StopWhenUnneeded=yes`; the instance name uses `%i`, not `%I`. | `60-fpgas-felboot.rules` |
| `fpgas-pistat-ssh.service` | One-shot `curl` to `https://${pistat_host}/pistat/stat/%l/ssh/`, bound to `ssh.service`. | nothing |
| `fpgas-pistat-cam.service` | The same for `/cam/`, but ordered after `cam.target` and bound to `cam.service`, which does not exist (the unit is `fpgas-cam.service`), so it would stay inert. | nothing |
| `fpgas-pistat-info.service` | Reports the device-tree model string (`/sys/firmware/devicetree/base/model`), as `/pistat/stat/%l/<model>/` with its spaces made `_`. | nothing |
| `fpgas-pistat-shutdown.service` | `RemainAfterExit` unit whose `ExecStop` reports `/shutdown/` on the way down. | nothing |
| `fpgas-arty-here.service` | Meant to report whether an Arty is attached. `ExecStart` is `/usr/local/bin/arty_here.sh`, but the deb installs `fpgas-arty-here.sh`, which in turn calls `/usr/local/bin/arty_here.exp`, installed as `fpgas-arty-here.exp`. | nothing; would not run if it were |
| `fpgas-arty-wire.service` | Meant to check the Pi-to-Arty wiring. `ExecStart` is `/usr/local/bin/arty_wire.sh` (installed as `fpgas-arty-wire.sh`) and it is ordered `After=arty_here.target`, which does not exist. | nothing; would not run if it were |
| `fpgas-arty-blink.service` | Meant to run the Arty counter demo from `/home/pi/Demos/counter_test`. `ExecStart` is `/usr/local/bin/arty_blink.sh` (installed as `fpgas-arty-blink.sh`), ordered `After=arty_wire.target`, also nonexistent. | nothing; would not run if it were |

## The pistat and Arty units

Nothing enables these seven units. If they ran, nothing would take their reports: the site no longer serves
`/pistat/stat/` (fpgas.online-site f5cd66c, 12 Dec 2026; `pistat/urls.py` has only `ping/`).
The fleet agent (`fpgas-fleet-agent`, `fpgas-fleet-event@…`) reports the Pi and its boot stages instead: see the table
on [Services on a Pi host](services.md#the-units-the-root-enables).

> [!NOTE]
> Enabling an Arty unit is not enough to run it. Each `ExecStart` names a script path without the `fpgas-` prefix
> that the package gives its files, so the unit would fail with 203/EXEC.

The Python files that the package installs as `/usr/local/bin/fpgas-pistat-*.py` do not run on a Pi. They are
server-side code: `send_stat.py` and `send_ncc.py` name `/srv/www/pib/venv/bin/python3`, which a Pi does not have.

The `.link` files that name the board's own link `eth-uplink` on every model, and a Pi 3B+'s FPGA test adapter
`eth-fpga`, come from this package too: [interface naming](../network.md#interface-naming-on-the-pi).

