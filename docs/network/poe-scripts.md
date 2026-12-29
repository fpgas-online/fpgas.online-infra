# The PoE scripts in fpgas.online-poe

**You operate the fleet and found `poe.sh`, `allpoe.sh` or `allpoeoff.sh` and want to know what each does and where
it works.** They drive one switch, with its settings in the environment: the ps1 pattern, a legacy MAC-table gateway.
At welland they do not run: use [Power-cycling a board](power-cycle.md).

## What ships

The scripts are in [fpgas.online-poe's `scripts/`](https://github.com/fpgas-online/fpgas.online-poe/tree/main/scripts).
They run **on the gateway**, where the SNMP credentials are and which has a route to the switch:

```console
$ # read the PoE state of port 20
$ poe.sh 20
$ # 1 is on, 2 is off
$ poe.sh 20 2
$ poe.sh 20 1
$ # every port in pi_ports, one second apart
$ allpoe.sh 1 1
```

The three scripts do not share a mechanism, and the differences matter:

- **`poe.sh <port> [1|2]`** reads the port, or sets it when given a value: `1` on, `2` off. It sources
  `/etc/environment.export`, then runs `snmp_switch/utils.py` from the Django venv, `/srv/www/pib/venv`. That program
  reads `SNMP_SWITCH_*` from the environment. Everything below the script's `exit` is dead code.
- **`allpoe.sh <1|2> [sleep]`** sources the same file for `pi_ports`, then runs `poe.sh` for each port, with a sleep
  between calls that defaults to one second.
- **`allpoeoff.sh`** sources nothing. It hardcodes ports 1 to 48 and switches every one of them off. It reads no
  argument: fpgas.online-poe 85ddf29 removed the sleep, and an argument given is ignored.

## Why they do not run at welland

The `site` role's `snmp.yml` writes `SNMP_SWITCH_*` and `pi_ports`, only where `switch.mpi_port` is defined. A
per-port gateway does not define it, so the role writes nothing there, by design (`roles/site/tasks/snmp.yml`).

> [!NOTE]
> The role and the scripts disagree about a filename. `snmp.yml` writes `/etc/environment` and
> `/etc/environment.exports` (plural); `poe.sh` and `allpoe.sh` source `/etc/environment.export`, singular. No role
> creates the singular name, so a gateway deployed from this repository needs that file put in place by hand.

## The replacement

At welland the site itself controls the ports: the Reset button on a board's page and the [switch ports
page](https://welland.fpgas.online/management/switches/). [Power-cycling a board](power-cycle.md#at-welland) describes
both.
