# `fleet_watchdog`

Installs `fleet-watchdog.service` on a gateway with a VLAN per port. The service runs in its default mode, `link`: it
power-cycles a port only when, for two sweeps in a row, the port draws power, the switch reports its link down, nothing
answers a ping at its address, nobody switched its power or link off, and the service saw its link up within the
last 24 hours: a board that was up and did not come back, such as a Pi that hangs at a restart. No visitor can be on a board whose link is down, so it needs no knowledge of sessions; it logs in nowhere
and ignores the camera. This role does not set the wider `ssh` mode, which can cut a board that somebody is using.
What it does and when it holds back is in
[fpgas.online-poe's README](https://github.com/fpgas-online/fpgas.online-poe#fpgas-fleet-watchdog).

Putting devices back to their default state at regular times is not its job.

## Turn it on

It is off by default (`fleet_watchdog_enabled: false`).

1. Converge with the site's poe pin at a version that has the `link` mode and its 24-hour rule
   ([fpgas.online-poe PR 42](https://github.com/fpgas-online/fpgas.online-poe/pull/42) and
   [PR 43](https://github.com/fpgas-online/fpgas.online-poe/pull/43)). The service stays off.
2. Check that ping works as the service's account under the unit's `NoNewPrivileges=true`, at the address of a board
   whose link is up (`10.21.<switch>.<port>`; the site's switch page shows which links are up). It must print
   `1 received`:

   ```bash
   sudo systemd-run --pipe --wait -p User=<the server account> -p NoNewPrivileges=true ping -n -q -c 1 -W 2 <address>
   ```

3. Let it look once. It changes nothing. `systemd-run` gives it the switches' communities, which only root can read:

   ```bash
   sudo systemd-run --pipe --wait -p User=<the server account> -p EnvironmentFile=/etc/fpgas/poe.env -p NoNewPrivileges=true \
     /opt/fpgas-switch/venv/bin/fpgas-fleet-watchdog --config /etc/fpgas/watchdog.yml --once --dry-run --verbose
   ```

   A service that has never run has no memory of a link seen up, and a dry run writes none, so it names no candidate
   and pings nothing. It names each port that draws power with no link (and whose link nobody switched off) as "last
   seen up never ... left to a person". No port with its link up is named. One sweep never cycles, so a dry run
   never prints "would cycle". A port named as "answers no ping", or one "was left off by this service", means a memory
   exists that you did not expect; an ERROR line (a switch that cannot be read, whose ports go unwatched) is a fault.
   Stop and look at either.
4. Set `fleet_watchdog_enabled: true` in the gateway's `host_vars`, and converge. From its first sweep it records which
   links are up; a board whose link then drops and stays down is a candidate for 24 hours. A line "the ping could not
   be sent" in its journal means ping cannot run under the unit, and then nothing is cut.

## Turn it off

- **For good:** set `fleet_watchdog_enabled: false` in the gateway's `host_vars` (a pull request, as for any change), and
  converge. The converge stops the service and disables it.
- **At once, until the next converge:**

  ```bash
  sudo systemctl stop fleet-watchdog
  ```

  It finishes a power cycle it is in, up to the "on", and starts no other. A converge with `fleet_watchdog_enabled: true`
  starts it again.

What it remembers (`/var/lib/fleet-watchdog/ports.json`: when each link was last seen up, the cycles used) stays.

## Its settings

`fleet_watchdog_max_recovery_attempts` (5) is how many power cycles a port gets before the service gives it up and
only reports it, until its link comes up. Every other setting is the service's own default.

## Look at it

- `journalctl -u fleet-watchdog` has one summary line for each sweep, and a line for each board that does not work.
- `systemctl is-failed fleet-watchdog` says `failed` when it has given up. Remove the cause, then
  `sudo systemctl reset-failed fleet-watchdog` and `sudo systemctl start fleet-watchdog`.

## Where its parts come from

| Part | From |
|---|---|
| the program | `switch_vlans`, which installs fpgas.online-poe |
| the switches and their SNMP communities | `/etc/fpgas/poe.env`, written by `site` |
| the login to the Pis | the server account's key, which `fixpi` puts in the root |
| the Pis' host key | read from the root; every netbooted Pi has the same one |

So the role writes nothing into the Pi root, and turning it on restarts no Pi.

The service reads these at its start. A converge of `site.yml` restarts it when one of them changed; `web.yml` alone does
not run this role.

## When the Pis' root is updated

A root update can break the login on every Pi at once, until each has rebooted in its own time slot
([`nfsroot_generation`](../nfsroot_generation/README.md)). The service therefore restarts nothing while the update lock
is there, nor for an hour after the new root is published.

A Pi that answers and refuses the login is running, so it is only reported, at any time. When too many do, the service
counts that as a fault of its own.

## The setup port

`setup_port`, where people flash EEPROMs, is passed as `exclude`: the service never cuts its power.
