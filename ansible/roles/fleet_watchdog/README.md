# `fleet_watchdog`

Installs `fleet-watchdog.service` on a gateway with a VLAN per port. The service runs in its default mode, `link`: it
power-cycles a port only when, for two sweeps in a row, the port draws power, the switch reports its link down, nothing
answers a ping at its address, and nobody switched its power or link off. A Pi that never came up after a restart is
such a port. No visitor can be on a board whose link is down, so it needs no knowledge of sessions; it logs in nowhere
and ignores the camera. This role does not set the wider `ssh` mode, which can cut a board that somebody is using.
What it does and when it holds back is in
[fpgas.online-poe's README](https://github.com/fpgas-online/fpgas.online-poe#fpgas-fleet-watchdog).

Putting devices back to their default state at regular times is not its job.

## Turn it on

It is off by default (`fleet_watchdog_enabled: false`).

1. Converge with the site's poe pin at a version that has the `link` mode
   ([fpgas.online-poe PR 42](https://github.com/fpgas-online/fpgas.online-poe/pull/42)). The service stays off.
2. On the gateway, let it look once. It changes nothing. `systemd-run` gives it the switches' communities, which only
   root can read:

   ```bash
   sudo systemd-run --pipe --wait -p User=<the server account> -p EnvironmentFile=/etc/fpgas/poe.env -p NoNewPrivileges=true \
     /opt/fpgas-switch/venv/bin/fpgas-fleet-watchdog --config /etc/fpgas/watchdog.yml --once --dry-run --verbose
   ```

   One sweep never cuts. Each port it would cut after a second sweep is named as "draws power, has no link and
   answers no ping". Each must be a port with something on it that never came up; no port with its link up is ever
   named or pinged. A line "the ping could not be sent" means ping cannot run under the unit, and then nothing is
   cut. `NoNewPrivileges=true` is the unit's own, so the ping is tried as the service will try it. This mode cuts any
   such port, whether or not a board of ours ever answered there.
3. Set `fleet_watchdog_enabled: true` in the gateway's `host_vars`, and converge.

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
