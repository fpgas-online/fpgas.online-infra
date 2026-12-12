# Converging the switches

**You want welland's two switches to carry the VLANs the inventory says (after adding a switch, changing a
port range, or replacing a switch), and to know the converge did what it should.** ps1 has no per-port
VLANs and nothing on this page applies to it: its switch, a Netgear FS728TPv2, is a Plus-series unit
that the per-port design put out of scope ([`docs/superpowers/specs/2026-08-14-vlan-per-port-network-design.md`](../superpowers/specs/2026-08-14-vlan-per-port-network-design.md),
lines 6 and 25).

## What the converge does

`fpgas-switch-setup`, the command-line tool in [fpgas.online-poe](https://github.com/fpgas-online/fpgas.online-poe),
reads the `switches:` list from `/etc/fpgas/switches.yml` on the gateway, reads the switch's state over SNMP,
and writes only the difference: it creates the VLANs, sets the trunk ports' memberships, sets each access
port's VLAN, takes the access ports out of every other VLAN, and deletes per-port VLANs that are no longer wanted.
Four rules bound what it can break (fpgas.online-poe `README.md`):

- It creates and deletes only VLANs **2101 to 2348**. In any other VLAN it only takes access ports out.
- Taking a port out rewrites that VLAN's whole port list, trunk and uplink ports included, so it compares those
  ports after every such write. If one changed, it tries to put it back, says whether
  that worked, and stops.
- VLAN 5, which carries the switches' own addresses (`management_vlan`), comes after every other membership change.
- It writes the trunks before the access ports, so a Pi's port is never put in a VLAN that cannot yet reach
  the gateway.

| Switch | Model | Management address | Access ports | Gateway side |
|---|---|---|---|---|
| 1 | Netgear GSM7252PS | 10.1.5.23 | 1 to 40 | port 47 to tweed's `eth-local`; port 50 to switch 2 |
| 2 | Netgear S3300-52X-PoE+ | 10.1.5.11 | 1 to 48 | port 51 (`1/xg51`) to switch 1 |

(`ansible/inventory/host_vars/fpgas.online.yml` in fpgas.online-infra, main, read 2026-10-07; cabling
confirmed from the switches' own LLDP on 2026-08-22.)

Both are 52-port units. Both are managed over the house network's VLAN 5. On 9 October 2026 switch 2
got it tagged over the trunk from switch 1 (its port 51) and its house uplink, port 52, had no link; while that is so,
a fault on the trunk also cuts off switch 2's management. Which
board is on which port is on the [Welland page](https://docs.fpgas.online/en/latest/sites/welland.html).

The trunk ports differ from the design spec of 2026-08-14, which reserves ports 49-52 for trunks and sketches
`gateway_trunk_port: 49`. The real cabling, confirmed from the switches' own LLDP on 2026-08-22, is tweed's `eth-local`
into GSM 1/0/47 and GSM 1/0/50 into S3300 1/xg51. The spec's `access_ports: 48` on both switches is also not what
shipped: switch 1 carries 40 access ports, switch 2 carries 48 (`host_vars/fpgas.online.yml`, main, read 2026-10-07).

## The normal way: the whole playbook

The `switch_vlans` role of fpgas.online-infra installs the tool into `/opt/fpgas-switch/venv`, renders
`/etc/fpgas/switches.yml` and runs the converge once per switch, with each switch's write community from the
vault. It runs as part of a deploy of the welland gateway, which is always the whole playbook, scoped only
with `--limit` (fpgas.online-infra issue #157 removed the tags on 2 October 2026):

```console
$ uv run ansible-playbook ansible/site.yml --limit fpgas.online
```

[Deploying to a gateway](https://docs.fpgas.online/en/latest/setup/gateway.html#deploying) has the whole procedure (vault password, pinned root, what
to check after).

## By hand, on the gateway

To see what the converge would do without the playbook, run the tool on the gateway as root. Check mode is
the default and writes nothing; `--apply` writes.

```console
$ # the write community of THIS switch, typed in, never in a file or a commit
$ export FPGAS_SWITCH_COMMUNITY='<switch-write-community>'
$ # check mode: prints the pending actions, writes nothing
$ /opt/fpgas-switch/venv/bin/fpgas-switch-setup --config /etc/fpgas/switches.yml --switch 1
$ /opt/fpgas-switch/venv/bin/fpgas-switch-setup --config /etc/fpgas/switches.yml --switch 1 --apply
$ # check again: expect no output and exit 0
$ /opt/fpgas-switch/venv/bin/fpgas-switch-setup --config /etc/fpgas/switches.yml --switch 1
```

The two switches have different write communities.

Nothing the tool writes is saved to the switch's startup configuration: after a power cut the switch may come
back without it ([fpgas.online-poe issue 27](https://github.com/fpgas-online/fpgas.online-poe/issues/27)). Run the converge again then.

### Exit codes

| Code | Meaning | What to do |
|---|---|---|
| `0` | In step, or applied | Nothing |
| `2` | Check mode found differences; nothing was written | Read them, then `--apply` |
| `1` | An error; the actions printed before it are done | Fix what it names, run again. If it says the config has no `management_vlan`, nothing was written: `/etc/fpgas/switches.yml` comes from a fpgas.online-infra checkout older than that key, so deploy from a current one |
| `3` | The switch is not as planned | Read the message before running again, see below |

The message of exit code 3 is on stderr; in a deploy it is in the output of the failed task "Converge switch VLAN config".
Its first line says which of four things happened:

| The message starts with | It also lists | What to do |
|---|---|---|
| `trunk or uplink ports changed during:` | each changed port, what it was and what it became, then `put back` or `NOT put back` | `put back`: find out why before running again. `NOT put back`: set the listed ports back to what they were, first. A second run does not do that for a VLAN outside 2101 to 2348 |
| `the switch cannot be read after:` | after a membership write, the trunk and uplink ports of that VLAN as they were before | Check that the switch answers, then that those ports are still as listed, and only then run again |
| `every action is done, but the switch cannot be read` | why the read failed | Check that the switch answers, then run check mode. No output and exit code 0 means it is as planned |
| `switch not converged` | `pending:` lines, the actions still to do; `board port` lines, the ports still in another VLAN | With `pending:` lines, run it again; if the same ones come back, the switch does not take them: stop and look at the switch. With only `board port` lines, the switch is configured right but still forwards the old VLAN: run it again after a few minutes, and if it stays, the board on that port is not isolated |

If switch 2 stops answering on 10.1.5.11 during a converge, suspect first that VLAN 5 no longer reaches it over the
trunk. The boards are in other VLANs on the same trunk, so they can keep working. Setting it right then needs a way into
the switch that does not use VLAN 5 on that trunk.

Two things look like faults and are not (the prototype runbook in fpgas.online-infra,
`docs/superpowers/specs/2026-08-14-vlan-per-port-prototype-runbook.md`): the switches sometimes answer a VLAN
write with `Error in packet` or `commitFailed` although it applied (the tool reads the switch and goes on when the
write took effect), and a first converge is slow: each SNMP operation takes about two seconds, and the tool reads all VLANs again after
every membership write. It prints each action once it is done.

## Afterwards

Check isolation: [Checking isolation](isolation.md).
