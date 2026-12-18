# `fleet_watchdog`

Installs `fleet-watchdog.service` on a gateway with a VLAN per port. The service looks at every board port, and
restarts a board that does not answer or whose camera sends no video, by a power cycle at the switch port. What it does
and when it holds back is in [fpgas.online-poe's README](https://github.com/fpgas-online/fpgas.online-poe#fpgas-fleet-watchdog).

Putting devices back to their default state at regular times is not its job.

## Turn it on

It is off by default (`fleet_watchdog_enabled: false`).

1. Make sure that the Pis' root has the camera unit of
   [fpgas.online-cam PR 29](https://github.com/fpgas-online/fpgas.online-cam/pull/29). Without it, a camera that sends
   nothing can look healthy.
2. On the gateway, let it look once. It names the boards that do not work and changes nothing. `systemd-run` gives it
   the switches' communities, which only root can read:

   ```bash
   sudo systemd-run --pipe --wait -p User=<the server account> -p EnvironmentFile=/etc/fpgas/poe.env \
     /opt/fpgas-switch/venv/bin/fpgas-fleet-watchdog --config /etc/fpgas/watchdog.yml --once --dry-run --verbose
   ```

   Each board it names must be one that does not work. If it names most of them, the fault is in the login or the
   network, not in the boards.
   Restart a dead board of ours by hand once, from the site: the service restarts only a port on which it has logged in
   before, so it never restarts somebody else's device that was always silent.
3. Set `fleet_watchdog_enabled: true` in the gateway's `host_vars`, and converge.

`fleet_watchdog_max_recovery_attempts` (5) is how many power cycles a board that does not answer gets before the
service gives it up and only reports it. Every other setting is the service's own default.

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
