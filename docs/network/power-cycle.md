# Power-cycling a board

**You want to power-cycle one board's Pi, at welland or at ps1: it has hung, or it must boot a new NFS root.**
Cutting the Pi's PoE on its switch port is the only remote reset; there is no other power control. The Pi
loses everything it held: its root is read-only with a tmpfs on top ([Netboot and the NFS root](../netboot.md)).
Anyone using the board loses their session. Visitors use the boards at any time; that is expected, so cut
a port only when it is needed.

## At welland

**First, check who is on the port.** The port is in the Pi's name: `pi-sw2-p46` is switch 2, port 46, at
`10.21.2.46`. [The switch ports page](https://welland.fpgas.online/management/switches/) lists the Pi on each
port, and a Pi's own page there gives its MAC. On the gateway, the same MAC must answer at the address:

```console
$ ip -4 neigh show 10.21.2.46
$ grep ' 10.21.2.46 ' /var/lib/misc/dnsmasq.leases
```

The neighbour entry names the MAC that last answered. It can stay after the Pi has gone, so it identifies the
board but does not prove it is up. If another MAC answers, stop: something was moved.

A lease line means a device on that port took or renewed the address within the lease time, 5 minutes. A Pi that
is up renews about every 150 s, so its line stays ([The network after
boot](../netboot.md#the-network-after-boot)). The gateway releases a port's leases in these cases:

- its link goes down or bounces;
- the site power-cycles it or switches it off;
- the switch poller finds a lease on a port that has read down twice (`switch-poller.service`).

Each release is a `fpgas-lease-release` line in the gateway's journal.

**From the site.** The Reset button on a board's page power-cycles its port: off, a pause, on. At welland the off
lasts 10 s, and the site answers once the off is confirmed (`site_snmp_switch_owed_on_finisher: true` in
`ansible/inventory/host_vars/fpgas.online.yml`). Where that setting is off, its default, the off lasts half a second. The [switch
ports page](https://welland.fpgas.online/management/switches/) switches any access port on or off, whether a
board is registered on it or not. Neither needs a login. The site refuses trunks, uplinks and ports outside a
switch's access range.

After each switch the site holds the port: 60 s after it was switched on or cycled, 10 s after it was switched
off. A request inside that time is refused, and the answer says how many seconds are left.

**By the site itself.** When the check that runs as a Pi starts says that its Acorn's FPGA did not restart with it,
the site power-cycles that Pi's port once (`fleet-consumer.service`, `fleet/recovery.py` in fpgas.online-site). The
host's page says when and why.

It does not do it again until that test has passed. If the next check fails for the same reason, the board stays
failed: look for a second supply feeding the card. Only when the switch did not confirm the power cycle does the next
failed check bring another, three in all. A gateway without per-port VLANs (ps1) does not do this.

To stop the site from doing it, on the gateway:

```console
$ sudo touch /etc/fpgas/no-site-power-cycle
```

It works at once, and a converge leaves the file alone. A port that an unfinished power cycle of the site may have left
off is still switched on, for one day after that cycle began; after that, switch it on yourself. Remove the file to let
the site do it again. It does not go back to a Pi it passed over meanwhile: that Pi waits for its next failed check.

**By the gateway's watchdog.** `fleet-watchdog.service` power-cycles a port (off, 30 s, on) when, at two checks
five minutes apart, the port draws power, its link is down, nothing answers a ping at its address, and its link was up
within the last 24 hours. This is a board that was up and did not come back, such as a Pi that hangs at a restart.
Nobody can be using it: a visitor reaches a board only over its link. A port gets at most 5 cycles, until its link is up
again; after that the journal only names it. It never cuts:

- a port whose link is up;
- a port that a person switched off, or whose link a person switched off;
- the setup port;
- any port while the Pis' root is being updated, or in the hour after.

`journalctl -u fleet-watchdog` has one summary line for each check, and a line for each board that does not work. It is on at
welland; [the role's README](../../ansible/roles/fleet_watchdog/README.md#turn-it-off) says how to turn it off.

**While the site is down** there is no tested way to cycle a port.

**Reading a port from the gateway.** The switch itself says whether a port is on and delivers power. Reading it needs
the switch's SNMP community. Both welland switches answer the standard PoE MIB over SNMP v2c. The `site` role renders each switch's write
community, root-only, into `/etc/fpgas/poe.env` as `FPGAS_SWITCH_COMMUNITY_<switch>`
(`roles/site/templates/poe.env.j2`). Never copy one into a file, a commit or a page.

| Switch | Management address |
|---|---|
| 1, Netgear GSM7252PS | 10.1.5.23 |
| 2, Netgear S3300-52X-PoE+ | 10.1.5.11 |

The two switches have different communities. The gateway reaches both addresses over its default route.

```console
$ # the switch, its community (read it from /etc/fpgas/poe.env as root), and the port
$ export SW=10.1.5.23 COMMUNITY='<switch-write-community>' PORT=14
$ # admin state (1 on, 2 off), then delivery (3 = delivering power)
$ snmpget -v2c -c "$COMMUNITY" -Ovq $SW 1.3.6.1.2.1.105.1.1.1.3.1.$PORT 1.3.6.1.2.1.105.1.1.1.6.1.$PORT
```

The port number is the switch port (`p` in the Pi's name), not a VLAN or an address. The Pi is back when its SSH
port answers: from the gateway, `nc -z -w 3 10.21.<switch>.<port> 22` (`10.21.1.14` for switch 1, port 14).

`poe.sh` and `allpoe.sh` from fpgas.online-poe do not work at welland: [The PoE scripts](poe-scripts.md).

## At ps1

At ps1 the gateway, its switch and its power-cycling tool belong to the ps1 site operator, not to fpgas.online.
The procedure, with the checks to make first, is on [The ps1 gateway and switch: power
control](https://docs.fpgas.online/en/latest/sites/ps1-gateway.html#power-control).

## How long the board is gone

The Pi netboots again: a kernel and a root over the network, not a resume from disk. Allow about two minutes from
power-on to SSH, as the [hardware
harness](https://github.com/fpgas-online/fpgas.online-test-designs/blob/main/docs/verify-hardware.md) does. A Pi 5
with an Acorn takes more than 90 s. A hung one draws about 0.4 W on its port instead of about 8 W ([Acorn wiring
faults on a Raspberry Pi 5](https://docs.fpgas.online/en/latest/boards/acorn/troubleshooting/rpi-5-wiring.html)).

**Cycle a port before believing a small load.** A switch can report power on a port with nothing connected: on
2026-08-28 one read `delivering`, 1.1 to 1.4 W. Switching PoE off and on cleared it to `searching` and 0 mW
([the Orange Pi hardware record](../hardware/2026-08-28-orange-pi-h3-boards.md)).

## After an NFS root update

A Pi that booted before the root was replaced fails to open the new files (`ESTALE`); [The NFS root is shared
and read-only](../netboot.md#the-nfs-root-is-shared-and-read-only) says why. Each Pi's watchdog reboots it on its own once it sees a newer root. The
reboots are 20 s apart by switch port, and a two-switch site is done within about 40 minutes
([`nfsroot_generation`](../../ansible/roles/nfsroot_generation/README.md)). To have a board back sooner,
power-cycle its port as above.
