# IPv6 and DNS

**You are setting up a site's upstream and need what it must provide for IPv6 and for the site's names.** Each requirement says whether it is **built** (the deployed gateway relies on it now) or **designed** (a design needs it and no code uses it), as on [the landing page](../upstream-gateway.md). The addresses are those of [the example site](../upstream-gateway.md#an-example-site).

## IPv6

Over IPv6 there is no port forward to leave out: the gateway accepts tcp 22 on every address it has. Keep tcp 22
closed until the first deploy: [why](ipv4.md#keep-ssh-closed-until-the-first-deploy).

| Requirement | Example | State | Notes |
|---|---|---|---|
| A fixed global IPv6 address on the gateway's uplink, and the router's address as its default route | `2001:db8:0:1::2`, default route `2001:db8:0:1::1` | built at Welland | The prefix below is routed to this address. The gateway does not take a default route from router advertisements. Visitors do not use this address. ps1's gateway had no global IPv6 address in October 2026, so none of the IPv6 rows holds there. |
| A fixed /56, **routed** to that address by a static route | `2001:db8:0:2100::/56` via `2001:db8:0:1::2` | built | The gateway uses the first /64 for itself and one /64 for each switch: `…:2101::/64` for switch 1, `…:2102::/64` for switch 2. The Pi on switch 2, port 7 has `2001:db8:0:2102::7` ([The network after boot](../netboot.md#the-network-after-boot)). |
| From outside to `2001:db8:0:2100::1`: tcp 80 and 443, the optional ports of the [IPv4 table](ipv4.md#inbound-ipv4) that you use, and tcp 22 if operators deploy from outside | | built | This is the address in the site's `AAAA` record, and `gw.example.fpgas.online` leads to it too. Without the routed prefix the web site cannot be reached over IPv6 at all. The per-Pi ports work on this address only, and not on the uplink's address. If you do not pass them on, **refuse** them, do not drop them: if you drop them, `ssh` waits a long time before it tries IPv4. At Welland the address is `2404:e80:a137:2100::1`; on 2026-10-07, from outside, tcp 22, 80 and 443 reached it. |
| ICMPv6 in both directions, for the gateway and the whole /56 | | built | Path MTU discovery needs it. |
| Everything outgoing from the whole /56 | | built | The Pis use their own IPv6 addresses. The gateway does not rewrite them. What the Pis may reach is limited by the gateway ([Outbound](outbound.md#the-pis)). |
| tcp 22, 80 and 443 to the whole /56, for direct access to a Pi's own address | | designed | No rule on the gateway lets these in today. When it is built, an upstream filter in front of the gateway must let the same ports through. Both filters have to agree, and both have to be checked. |
| Reverse DNS for the routed prefix | | designed | Needed for per-board names to have matching reverse records. |

New connections from outside to the Pis' own addresses need no rule: the gateway's firewall drops them.

**The first deploy goes to the uplink address.** The gateway gets `2001:db8:0:2100::1` from that deploy. Until then set
`ansible_host` to `2001:db8:0:1::2`, or to `192.0.2.10` from inside. If you deploy from outside, let tcp 22 in to
`2001:db8:0:1::2` from your own address only, and take that rule away afterwards. Then set `ansible_host` to
`gw.example.fpgas.online`.

Points that go wrong easily:

- **Size.** The gateway puts a /56 on its own interface, so a smaller prefix does not work. If you have a larger one,
  route one /56 of it to the gateway.
- **Routed, not on-link.** A prefix that the router treats as its own LAN does not reach the Pis.
- **No prefix delegation over DHCPv6.** The gateway does not ask for a prefix. Both addresses and prefix go into the
  inventory, and must not change.
- **`pib_network6_base`** is the prefix without the last two digits of its fourth group. Write all four digits of that
  group first: `2001:db8:0:2100::/56` becomes `2001:db8:0:21`.

### A site without IPv6

| Layout | Without an IPv6 prefix |
|---|---|
| A VLAN for each switch port (`switches:` in the inventory), which a new site uses | **Cannot be deployed today.** Ansible stops with an undefined variable ([infra issue 360](https://github.com/fpgas-online/fpgas.online-infra/issues/360)). |
| One flat network with a table of MAC addresses, the older layout | Works over IPv4. Visitors who have only IPv6 cannot reach the site. |

Publish no `AAAA` record for a site without IPv6.

## DNS

| Name | `A` | `AAAA` | Needed |
|---|---|---|---|
| `example.fpgas.online` (`domain_name`) | `198.51.100.20` | `2001:db8:0:2100::1` | yes |
| `apt.example.fpgas.online`, the package cache | the same | the same | optional; `apt_cache_enabled` is true unless the inventory sets it false. Without the name the Pis use the cache over plain http |
| The name of the Tiny Tapeout pages (`ttsite_domain`, one name for all sites) | `CNAME` to `example.fpgas.online` | | only where `tt_boards` is set, which turns those pages on |
| `gw.example.fpgas.online`, for operators | `CNAME` to `example.fpgas.online` | | optional |

The names live in the public `fpgas.online` zone, which is not served by the site. Do not use a wildcard record. It
makes `apt.example.fpgas.online` exist. The first run then asks for a certificate for that name, and stops if it
cannot get one.

| Requirement | State | Notes |
|---|---|---|
| A resolver for the gateway's own lookups | built | `eth_uplink_dns_server`. It reaches only the gateway's own `resolv.conf` and its uplink settings. |
| A way out to `8.8.8.8`, udp and tcp 53 | built | The gateway answers the Pis' lookups and forwards them to `8.8.8.8`, whatever `eth_uplink_dns_server` says ([infra issue 362](https://github.com/fpgas-online/fpgas.online-infra/issues/362)). If the upstream blocks it, the gateway still resolves internet names and the Pis do not. |
| Optional: an internal zone for the fleet delegated to the gateway | built, optional | The upstream's resolver delegates a zone (`dnsmasq_auth_zone`) to the gateway with an `NS` record and glue. The glue address must be reachable from the upstream resolver. Its queries arrive on the gateway's uplink, so their source address must be listed in `firewall_dns_query_sources`. A site that does not want this leaves the `dnsmasq_auth_*` variables (zone, glue, subnet, interface) unset. |
| A public zone for per-board names, `<site>.fpgas.online`, with `SSHFP` records | designed | Nothing in fpgas.online-infra makes such a zone. |

## Certificates

The gateway gets one certificate from Let's Encrypt for each public name, and renews it, with the `http-01` check:
Let's Encrypt asks for a file at `http://<name>/.well-known/acme-challenge/…`.

- tcp 80 must reach the gateway, for every public name, on each address that the name has. It must stay open, because
  each renewal uses it. Do not limit it by source address or country: Let's Encrypt asks from several places.
- An http proxy in place of a port forward must pass on this path and the `Host` header unchanged.
- Names and port 80 must work **before** the first deploy. A certificate that cannot be issued stops that run before any
  Pi can start ([infra issue 361](https://github.com/fpgas-online/fpgas.online-infra/issues/361)).
