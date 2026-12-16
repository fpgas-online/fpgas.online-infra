# Outbound, from the gateway and the Pis

**You are setting up a site's upstream and need to know what the gateway and the Pis must be able to reach, and the one way from the gateway into your network.** The addresses are those of [the example site](../upstream-gateway.md#an-example-site).

| From | To | For |
|---|---|---|
| gateway | tcp 80 and 443, any host | packages, the Pis' system, certificates, ssh keys (list below) |
| gateway | `eth_uplink_dns_server`, udp and tcp 53 | its own lookups |
| gateway | `8.8.8.8`, udp and tcp 53 | the Pis' lookups ([DNS](ipv6-dns.md#dns)) |
| gateway | udp 123, any host | its clock. The Pis take the time from the gateway |
| gateway, from its uplink address only | each fleet switch's management address, udp 161 | the switches' VLANs and the Pis' power ([The fleet switches](#the-fleet-switches)) |
| Pis, over IPv4 | the internet, any port except those the gateway refuses ([The Pis](#the-pis)) | visitors' programs. They leave with the gateway's uplink address |
| Pis, over IPv6 | the internet, any port except those the gateway refuses ([The Pis](#the-pis)) | visitors' programs. They leave with each Pi's own address |

## The gateway

The gateway must be able to reach the internet generally: outbound https, and http for the Debian and Raspberry Pi
package hosts. Do not limit it to a list of hosts: downloads are redirected to servers that are not in the table below.
The hosts below are examples of what it fetches, and why.

| The gateway fetches | For |
|---|---|
| `deb.debian.org`, `archive.raspbian.org`, `archive.raspberrypi.com` (http), and `apt.fpgas.online`, `fpgas.online` and `mith.ro` (https) | Its own packages and the package cache it runs for the fleet |
| `ghcr.io` | The prebuilt fleet root file system |
| `github.com`: public ssh keys, release assets, `git+https` clones | Operators' ssh keys; the mediamtx tarball and the Tiny Tapeout commander releases; the site and PoE control packages |
| A Python package index | The site's `pip` installs |
| Let's Encrypt | Certificates |
| NTP servers, outbound udp 123 (the gateway runs chrony; `roles/pxe` adds only the Pi network's access to it) | Its clock, which the fleet takes from it |

An upstream package cache is **not** required. A site may point the gateway at one (`apt_client_proxy`), as an
optimisation only.

<a id="the-pis"></a>
## The Pis

Anybody can run programs on a Pi: that is what the site is for. The gateway limits what they reach:

| From a Pi to | Result | State |
|---|---|---|
| the internet over http (tcp 80), https (tcp 443) and ssh (tcp 22) | allowed | built |
| the internet on any other port not in this table | allowed, not limited | built |
| any fleet switch, in any way: its management addresses and the whole network they are on, IPv4 and IPv6 | refused | designed ([infra issue 371](https://github.com/fpgas-online/fpgas.online-infra/issues/371)) |
| email: tcp 25, 465, 587 and 2525 | refused | designed ([infra issue 371](https://github.com/fpgas-online/fpgas.online-infra/issues/371)) |
| public IRC servers: tcp 194, 994, 6660 to 6669, 6697, 7000, 7070 and 9999 | refused | designed ([infra issue 371](https://github.com/fpgas-online/fpgas.online-infra/issues/371)) |
| any private address beyond the uplink, the router's own included ([The uplink counts as the internet](../upstream-gateway.md#the-uplink-counts-as-the-internet)) | refused | designed ([infra issue 371](https://github.com/fpgas-online/fpgas.online-infra/issues/371)) |

The gateway refuses private addresses only. Your own machines with public addresses, IPv4 or IPv6, are reachable from
the Pis like any host on the internet, unless your router refuses connections from the gateway's uplink to them.

Email through a web page over https stays possible, because https is allowed. Ports 2525, 7000, 7070 and 9999 are used
by other programs too, and are refused on purpose.

> [!WARNING]
> Until the rule of infra issue 371 is deployed, the Pis can reach your network beyond the uplink. Give the gateway a
> network of its own, from which **no connection can be opened** to your own machines, except the one below. Your
> machines may open connections to the gateway.

## The fleet switches

The fleet switches' management addresses stay on your network above the gateway for now. Give the switches a
management network of their own (`203.0.113.0/24` and `2001:db8:0:5::/64` in the example), an address each in it, and
a cable or VLAN from that network to the switches, apart from the Pis' ports. The inventory lists each switch's
addresses (`mgmt_host`, `mgmt_host6`) and the whole network (`switch_management_networks`); once the rule of infra
issue 371 is deployed, the gateway refuses the Pis' traffic to all of them (designed,
[infra issue 371](https://github.com/fpgas-online/fpgas.online-infra/issues/371)). The gateway sets the
switches' VLANs and turns the Pis' power on and off over SNMP, so the router needs one exception to the rule that the
uplink counts as the internet:

- Allow the gateway's uplink address (`192.0.2.10`) to reach each fleet switch's management address (`203.0.113.50`) on
  **udp 161**, and nothing else from the gateway into your network.
- Visitors' programs on the Pis are not to use this way: once the rule of infra issue 371 is deployed, the gateway
  refuses their traffic to the switches and to every private address ([The Pis](#the-pis)).

Later the switches' management is to move to an address on the gateway's own side, and this exception then goes. There
is no date for it yet.
