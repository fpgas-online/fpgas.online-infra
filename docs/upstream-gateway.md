# What a site needs from its upstream network

**You are setting up a new site, or checking an existing one, and need to know what the network above its
gateway must provide.**

A site is one gateway host, `gw.<site>.fpgas.online`, with the fleet behind
it. The gateway is the fleet's only path to anything else. These pages list
what the network **above** the gateway must provide, so that a site can be
set up without knowing how any other site's upstream is built.

fpgas.online does not manage the upstream network, and nothing in the
fpgas.online repositories may depend on a particular upstream device or name
one. The upstream is only required to meet these pages.

A gateway can sit in either of two places:

- **Behind a NAT gateway**: The gateway's uplink has a private IPv4 address. A separately managed
  router holds the site's public IPv4 address and forwards to the gateway.
  Welland is built this way.

- **Directly on a public IPv4 address**: The gateway's uplink holds the public IPv4 address itself. Nothing is
  forwarded. PS1's inventory is built this way (see the note under
  [Inbound IPv4](upstream-gateway/ipv4.md#inbound-ipv4)).

The gateway's uplink rules are the same whether it is behind a NAT gateway
or on a public address: it accepts the same ports on its uplink. What
differs between sites is the per-board port scheme, which follows how the
fleet is wired (see [Network and power](network.md)). The difference
between the two placements is only whether something upstream has to pass
the traffic on.

Each requirement on these pages says whether it is **built** (the deployed gateway
relies on it now) or **designed** (a design needs it and no code uses it).

## The requirements

<a id="the-uplink"></a>
<a id="inbound-ipv4"></a>
<a id="clients-inside-the-site"></a>
- [The uplink and inbound IPv4](upstream-gateway/ipv4.md): the link, the gateway's fixed address, the ports the
  upstream lets through, and clients inside the site.

<a id="ipv6"></a>
<a id="dns"></a>
- [IPv6 and DNS](upstream-gateway/ipv6-dns.md): the gateway's address, the routed prefix, and the site's names.

<a id="outbound-from-the-gateway"></a>
- [Outbound, from the gateway and the Pis](upstream-gateway/outbound.md): what the gateway fetches from the internet,
  what the Pis may reach, and the one way from the gateway to the fleet switches.

- [Checking the upstream network](upstream-gateway/check.md): commands to run from outside and on the gateway, before
  the first deploy and after it.

## An example site

The pages use one made-up site, called `example`, behind a router that somebody else manages. Replace each address
with your own.

| Thing | Example |
|---|---|
| Public IPv4 address, on the router | `198.51.100.20` |
| The uplink has fixed addresses (`eth_uplink_static`) | `true` |
| Gateway's uplink IPv4 address (`eth_uplink_static_address`) | `192.0.2.10` |
| Length of that network, a small network of its own (`eth_uplink_static_netmask`) | `30` |
| Router's IPv4 address on that network (`eth_uplink_static_gateway`) | `192.0.2.9` |
| Gateway's uplink IPv6 address, **with its length** (`eth_uplink_static_address6`) | `2001:db8:0:1::2/64` |
| Router's IPv6 address on that network (`eth_uplink_static_gateway6`) | `2001:db8:0:1::1` |
| DNS server for the gateway's own lookups (`eth_uplink_dns_server`) | `192.0.2.9` |
| IPv6 prefix routed to the gateway | `2001:db8:0:2100::/56` |
| The same prefix in the inventory (`pib_network6_base`) | `2001:db8:0:21` |
| Gateway's address in that prefix, used by the site's name | `2001:db8:0:2100::1` |
| Site's name | `example.fpgas.online` |
| Gateway's own name, for operators | `gw.example.fpgas.online` |
| The fleet switches' management network, on your side of the router, IPv4 and IPv6 (`switch_management_networks`) | `203.0.113.0/24` and `2001:db8:0:5::/64` |
| One fleet switch's management addresses (`mgmt_host`, `mgmt_host6`) | `203.0.113.50` and `2001:db8:0:5::50` |

The router then does four things:

1. It forwards ports on `198.51.100.20` to `192.0.2.10` ([Inbound IPv4](upstream-gateway/ipv4.md#inbound-ipv4)).
2. It routes `2001:db8:0:2100::/56` to `2001:db8:0:1::2` ([IPv6](upstream-gateway/ipv6-dns.md#ipv6)).
3. It lets the gateway and the Pis out to the internet ([Outbound](upstream-gateway/outbound.md)).
4. It lets `192.0.2.10` reach each fleet switch's management address on udp 161, and nothing else from the gateway
   into your network ([The fleet switches](upstream-gateway/outbound.md#the-fleet-switches)).

The gateway's uplink is a network of its own, here `192.0.2.8/30`, with only the gateway and the router on it. The
router can then hold the gateway to the rules below; on a network shared with other machines it cannot.

The networks that the gateway reaches through its uplink must not use any address in `10.21.0.0/16`. The site uses that
range for its Pis, and it cannot be changed today
([infra issue 362](https://github.com/fpgas-online/fpgas.online-infra/issues/362)). The gateway accepts it only on
the Pis' side.

A gateway that is directly on the internet holds `198.51.100.20` on its own uplink. Point 1 is then not needed, but any
firewall in front of it must still let the same ports in.

<a id="the-uplink-counts-as-the-internet"></a>
## The uplink counts as the internet

The gateway's uplink is a link to one router, and the gateway treats everything beyond it as the internet. Treat the
gateway the same way: as one more host on the internet, which may not open connections into your own network. The only
exception is the gateway's SNMP to the fleet switches (point 4 above).

| Rule | State |
|---|---|
| No private address crosses the uplink in the Pis' traffic, as sender or as destination. "Private" means every block that IANA's special-purpose address registries mark as not globally reachable, IPv4 and IPv6: `10.0.0.0/8`, `192.168.0.0/16`, `fc00::/7` and the others | built ([infra PR 393](https://github.com/fpgas-online/fpgas.online-infra/pull/393)) |
| The Pis cannot reach the fleet switches in any way, and the listed mail and IRC ports are refused: the list goes by port. They can reach http, https and ssh ([Outbound](upstream-gateway/outbound.md#the-pis)) | built ([infra PR 393](https://github.com/fpgas-online/fpgas.online-infra/pull/393)) |
| The gateway's own services keep working: its web site, ssh to it, its downloads and its SNMP to the switches | built, with the two rows above |
| The uplink is a network of its own, with only the gateway and the router on it | built, with the rows above |

A machine of yours with a private address cannot reach a Pi's forwarded port over IPv4 through the gateway, unless
your router rewrites its source to a public address first ([Clients inside the site](upstream-gateway/ipv4.md#clients-inside-the-site)).
The web site and the camera are the gateway's own services and are not affected.

## What the upstream is never asked for

- The fleet's VLANs, DHCP, TFTP or NFS. They exist only between the gateway
  and the fleet switches.
- Configuring the fleet switches or their PoE. The gateway does that over SNMP. The upstream gives the switches their
  management addresses and a way to reach them, and lets the gateway's SNMP through
  ([The fleet switches](upstream-gateway/outbound.md#the-fleet-switches)).
- Running any fpgas.online software, or holding any fpgas.online
  credential.

## Deploying from outside the site

Ansible must be able to reach the gateway's ssh as the `ansible` account
from wherever the operator runs it. Ansible can do so by the gateway's public name, over IPv6,
or over IPv4 if the upstream forwards tcp 22 to the gateway ([Inbound IPv4](upstream-gateway/ipv4.md#inbound-ipv4)).
A site must not need an operator to be on the upstream network to deploy.

At welland the inventory reaches the gateway by its public name over IPv6 (`ansible_host:
gw.welland.fpgas.online` in `host_vars/fpgas.online.yml`).

<a id="checking-a-site-against-this-page"></a>
## Checking a site against these pages

[Checking the upstream network](upstream-gateway/check.md) has the commands, from outside and on the gateway, and what
each one shows.
