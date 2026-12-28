# Network and power

**You want to know which address and name a Pi gets from the switch port it is plugged into, at welland or at
ps1, and why the network is laid out that way.** To power-cycle a board, converge the switches or check
isolation, go to the pages listed under [The tasks](#the-tasks).

Every Raspberry Pi in the fleet sits behind its site's gateway on a private `10.21.x.x` network. ps1 is one
flat `/24` with every Pi on it. welland spreads a `/16` across one VLAN per switch port, so each Pi has a
segment to itself: no other Pi is on it, and it reaches the internet through the gateway, apart from a few refused
ports and addresses ([What a board can reach](https://docs.fpgas.online/en/latest/user/board-network.html)). Power is PoE from the same switches, so
"reboot the board" and "cut its port's power" are the same operation.

## The tasks

<a id="poe-power-control"></a>
- [Power-cycling a board](network/power-cycle.md), at welland or at ps1.

<a id="runnable-welland-poe-cycle"></a>
- [Power-cycling a board at welland](network/power-cycle.md#at-welland), from the gateway.

<a id="switches"></a>
- [Converging the switches](network/switches.md): the welland switches' VLANs.

<a id="verifying-isolation"></a>
- [Checking isolation](network/isolation.md): that one Pi cannot reach another.

- [The PoE scripts](network/poe-scripts.md): `poe.sh`, `allpoe.sh`, `allpoeoff.sh`, and why they do not run at welland.

<a id="sources"></a>

## Two addressing schemes

welland runs **VLAN-per-port**: a Pi's identity comes from the
switch port it is plugged into. ps1 runs the **legacy MAC table**: a Pi is recognised by its MAC and handed a
reserved address, so its identity travels with the board rather than the socket.

One inventory variable decides: a gateway whose `host_vars` define `switches:` gets the per-port scheme, one
that does not gets the MAC table. Only `fpgas.online` (welland's gateway, tweed) defines it, in
`ansible/inventory/host_vars/fpgas.online.yml`.

That one `is defined` test decides the `tftp_root` expression in `group_vars/all/srv.yml`. It picks which half of the
`firewall` role's nftables template is rendered (per-port isolation and DNAT, or the legacy one). The test also gates the
`vlan_ports` and `switch_vlans` roles in `site.yml`: without it neither runs. The QEMU CI VM defines one switch with
two access ports: one for the virtual Pi, one as the setup port. It sets `switches_manage: false`
(`tests/inventory/host_vars/test-vm.yml`), so every role runs and the addresses are derived as at welland. Only the
SNMP converge is skipped, because the VM has no real switch.

> [!NOTE]
> dnsmasq's own coupling to this is indirect: `dnsmasq-base.conf.j2` tests `dhcp_range is defined`, not `switches`,
> and emits a flat pool if the host has one and nothing if it does not. The two line up only because a per-port host's
> `host_vars` deliberately omits `dhcp_range` (with a comment saying why), so that every port gets its own range from
> `ports.conf.j2` instead.

For switch index `s` and port `p` at welland, and for port `N` at ps1:

| Item | Per-port (welland) | MAC table (ps1) |
|---|---|---|
| Chosen by | the switch port the cable is in | the Pi's MAC |
| VLAN ID | `2000 + 100*s + p` | none: one flat network |
| IPv4 | `10.21.s.p` | `10.21.0.<100+N>` |
| IPv6 | `2404:e80:a137:210s::p` | none |
| Host name | `pi-sw<s>-p<p>` | `pi<N>` |
| Gateway interface | `v<VLAN>` | `eth-local` |
| SSH port forwarded from outside | `<s><pp>22` | `<100+N>22` |
| Second forwarded port (to the Pi's 4444) | `<s><pp>44` | `<100+N>44` |
| Example | sw1 p7: VLAN 2107, 10.21.1.7, `2404:e80:a137:2101::7`, `pi-sw1-p7`, `v2107`, 10722 | port 7: `pi7`, 10.21.0.107, 10722 |

At welland the gateway forwards both ports over IPv4. Over IPv6 it forwards them at `2404:e80:a137:2100::1`, the
address of the site's name, and at no other address (`roles/firewall/templates/nftables.conf.j2`).

Read a welland VLAN ID straight: the hundreds digit is the switch number, which is also the IPv4 third octet
and the IPv6 subnet digit. The last two digits are the port, which is also the IPv4 last octet and the IPv6
interface ID. The gateway is `10.21.0.1` under both schemes.

> [!NOTE]
> The two forwarded-port formulas agree numerically for switch 1: legacy port 7 and sw1 p7 both give 10722, because
> `<100+N>` and `<s><pp>` are the same five digits when `s` is 1 (the template's own example: sw1 p7 gives
> 10722/10744, sw2 p7 gives 20722/20744). The two sites are separate hosts with separate uplink addresses, so
> nothing collides; it is arithmetic, not a design guarantee, and it stops holding at switch 2.

welland's switch 1 is the Netgear GSM7252PS (management 10.1.5.23, the head switch: tweed's `eth-local` trunks
into its port 47). Switch 2 is the Netgear S3300-52X-PoE+ (10.1.5.11, behind switch 1's port 50). The design
spec of 2026-08-14 and its prototype runbook number the two the other way round; the inventory is what runs.

The per-port formulas live in one place, the `port_vlan_map` filter (`ansible/filter_plugins/port_vlans.py`). Every
VLAN interface, dnsmasq entry, port forward and host name is derived from the `switches:` list with it. The
`fpgas-switch-setup` tool computes the same VLAN numbers on the switch side. No MAC address appears in the per-port
dnsmasq configuration, by design (`roles/pxe/templates/ports.conf.j2`): a Pi's identity is its switch port, so
swapping a Pi swaps its identity.

## Why per-port

The first goal of the [design spec](superpowers/specs/2026-08-14-vlan-per-port-network-design.md): *a device on one
switch port can exchange traffic only with the gateway;
devices on different ports cannot talk to each other directly through the switch*. A Pi-facing port is an
untagged access port in its own VLAN only, removed from every other, so VLAN 1 means "unconfigured". Every per-port
VLAN reaches tweed tagged over the trunk, where nftables' `forward` chain drops VLAN-to-VLAN traffic. IPv4
between Pis hairpins through the gateway (proxy ARP for the `/16`) and is dropped there; so is IPv6.

The second goal is that identity follows the socket: a Pi moved to another port becomes that port's host, and
no MAC table is kept. The third is containment: the per-port VLANs exist only on the local switches and on
tweed's `eth-local`. Switch management stays on the house network's VLAN 5. The converge takes board ports out
of it and keeps every other port in it as it was ([Converging the switches](network/switches.md)).

What a fault looks like:

- **Unconfigured port**: the device gets an address from the quarantine pool, 10.21.0.128 to 10.21.0.150, with no host name.
  By the gateway's rules its traffic is treated as a board's: the same route out and the same refused ports and
  addresses.

- **Trunk misconfiguration**: no DHCP at all for that switch.

- **Converge stopped half-way**: running it again finishes the job. After exit code 3, read its error message before
  you run it again ([Converging the switches](network/switches.md#exit-codes)).

- **Pi moved between ports**: it becomes the new port's host; its old port's lease is released when the link goes
  down.

- **Board swapped into a port, no address**: dnsmasq never hands a leased address to another client. The gateway
  releases the old board's lease when the port's link goes down. If that release fails, the lease runs out within 5
  minutes.

"Isolated networks" is about the network only: at welland, a person with a shell on one Pi
cannot reach another Pi. It does not give a person a board to themselves. There is no login, booking or lock on a
board, so two people can be on one Pi at the same time.

Combined with the read-only NFS root, the Pi's own files revert on the next power cycle. A board's flash, which a
user can write, does not.

## Interface naming on the Pi

Every netbooted board's own wired link, the one that carries its NFS root, is called `eth-uplink`, on every model.
Some Pis also have a USB adapter wired to the FPGA board's Ethernet for testing it (the Arty
hosts). The kernel's order between the two is not stable. With kernel names, the adapter can get `eth0` and the
onboard NIC `eth1`. The onboard NIC then holds both a DHCP lease and the adapter's static address.

Two systemd `.link` files in [fpgas.online-setup-pi](https://github.com/fpgas-online/fpgas.online-setup-pi) name
them by device path (udev's `ID_PATH`), never by order, MAC or driver (a USB adapter can use the same `lan78xx`
driver as the Pi 3B+'s own NIC):

| Model | Onboard NIC | `ID_PATH` that `11-eth-uplink.link` names `eth-uplink` |
|---|---|---|
| Pi 3B+ | LAN7515 on the onboard USB hub | `platform-3f980000.usb-usb-0:1.1.1:1.0` |
| Pi 4B, CM4 | BCM2711 GENET (`bcmgenet`) | `platform-fd580000.ethernet` |
| Pi 5, CM5 | RP1 Cadence GEM (`macb`) | `platform-1f00100000.ethernet` |
| Orange Pi PC | H3 EMAC (`dwmac-sun8i`) | `platform-1c30000.ethernet` |

`12-eth-fpga.link` names the adapter in a Pi 3B+'s USB port 1.2 (`platform-3f980000.usb-usb-0:1.2:1.0`)
`eth-fpga`. `11-eth-uplink.link` also requires `nfsroot=` on the kernel command line
(`KernelCommandLine=nfsroot`), so a host that boots its own disk and carries the package, such as the [Orange
Pis' hub host](orange-pi/hub-host.md), keeps its own names.

The rename happens in the initramfs: initramfs-tools' udev hook copies every `.link` file under
`/etc/systemd/network` and `/usr/lib/systemd/network` into it, so `configure_networking`, netconsole and
everything after see `eth-uplink`. The kernel's `ip=dhcp` has the interface up by then, and the kernel renames an
interface that is up: its log says `eth-uplink: renamed from eth0 (while UP)`.

**netconsole** is a module that initramfs-tools loads from the `netconsole=` option after the rename, so the option
names `eth-uplink` ([the kernel command line](netboot.md#the-kernel-command-line)). The VM test fails unless the
virtual Pi's kernel log arrives at the gateway (`tests/vm/run_tests.py`).

The root build rebuilds every initramfs when those files change. It fails if any kernel's initramfs does not
carry the root's `.link` files, or if they do not name each model's onboard NIC (`nfsroot-kernels check-links`,
`roles/nspawn_pi`). `fpgas-uplink-network` fails at boot when the interface that
routes to the NFS server is not `eth-uplink`, and `verify-pi.yml` checks the name on every board.

The gateway does the same for its own two NICs. The `netif` role in fpgas.online-infra writes MAC-matched
`.link` files that name them `eth-local` and `eth-uplink`, which every downstream template refers to by variable. The
`.link` match carries `Type=ether` so that the VLAN children, which inherit the parent's MAC, do not match it and get
renamed too (`roles/netif/templates/link.j2`). Renames apply only when a device is added, so the role reboots once on
a host whose NICs still carry their old names.
