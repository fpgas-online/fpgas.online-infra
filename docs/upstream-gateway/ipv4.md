# The uplink and inbound IPv4

**You are setting up a site's upstream and need the uplink it must give the gateway, and the IPv4 ports it must let through to it.** Each requirement says whether it is **built** (the deployed gateway relies on it now) or **designed** (a design needs it and no code uses it), as on [the landing page](../upstream-gateway.md). The addresses are those of [the example site](../upstream-gateway.md#an-example-site).

## The uplink

| Requirement | State | Notes |
|---|---|---|
| One Ethernet link from the gateway's uplink interface to the upstream network, a standard 1500-byte link (nothing of ours sets the uplink's MTU: it is the default) | built | The fleet's VLANs never appear on this link. |
| A fixed IPv4 address, a default route and a DNS resolver for the gateway, given in the inventory | built | `eth_uplink_static_*` and `eth_uplink_dns_server`. The inventory has no working DHCP uplink: the firewall and the web application use `eth_uplink_static_address` unconditionally. |
| Outbound IPv4 from that address to the internet | built | The gateway masquerades the whole fleet behind its uplink address, so the upstream sees one source address. Behind a NAT gateway, the upstream NATs it once more. |
| The address must not change | built | The gateway's firewall forwards per-board ports addressed to `eth_uplink_static_address`, and the web application lists it among its allowed host names. |
| ICMP and ICMPv6 are not filtered | built | Path MTU discovery needs them. |
| No address in `10.21.0.0/16` on the networks beyond the uplink, and no packet from outside with such a source passed on to the gateway | built | The site uses that range for its Pis, it cannot be changed today ([infra issue 362](https://github.com/fpgas-online/fpgas.online-infra/issues/362)), and the gateway accepts it only on the Pis' side. |

## Inbound IPv4

"Reaches the gateway" means: on a public address, the port is simply open to the internet. Behind a NAT gateway, it means the
upstream forwards the port on the public IPv4 address to the same port number on the gateway's uplink address. Forward
nothing else. The gateway answers DHCP, TFTP, NFS and MQTT on the Pis' side only. Its package cache is served on the
Pis' side, and by its own name over 80 and 443 ([DNS](ipv6-dns.md#dns)).

| Public port | What it is for | Needed | State |
|---|---|---|---|
| tcp 80 | Let's Encrypt's `http-01` check (`/.well-known/acme-challenge/`) of every public name of the site; sends visitors on to https | yes | built |
| tcp 443 | The web pages, the web terminal and the camera picture. **TLS ends on the gateway**: an upstream that proxies must pass TLS through untouched (route on the SNI name), not terminate it | yes | built |
| tcp and udp `webrtc_media_port` (8189) | A camera picture with less delay. Without it the picture still comes over 443, later (HLS under `/live`, fpgas.online-cam `docs/camera.md:28-31` and `:46-47`). The media cannot go through an HTTP or TLS proxy | optional | built at Welland |
| tcp `<s><pp>22`, one for each Pi | Anybody's own `ssh` to that Pi, with the public login. What they do there leaves from the site's public address | optional | built |
| tcp `<s><pp>44`, one for each Pi | A second port, to port 4444 of the Pi. Nothing on a Pi uses it yet | leave closed | built |
| tcp 22 | ssh to the gateway itself, for its operators. Needed only if they deploy from outside over IPv4 | optional | built |

Notes on the table:

- The WebRTC media port is built at Welland only. The firewall opens it only on a host that defines
  `webrtc_media_port`, and the web tier runs the WebRTC role only on a host that defines `webrtc_additional_hosts`.
  Set both, and list the public IPv4 and IPv6 addresses in the second. PS1 defines neither, so PS1 does not run WebRTC.
- The gateway forwards the per-board ports to the boards (built, in its firewall). Whether a site's upstream forwards
  them on to the gateway is the upstream's part. Welland's upstream forwards the ssh ports and not the auxiliary ports
  (as seen in October 2026). The per-board port scheme differs between sites: Welland uses `<s><pp>22` and
  `<s><pp>44`, and PS1's legacy scheme uses `<100+N>22` and `<100+N>44` ([Network and power](../network.md)).
- If the upstream is an HTTP reverse proxy for port 80 rather than a plain port forward, it must pass the `Host` header
  on: the gateway's virtual hosts are selected by it.
- A design of 3 October 2026 adds logins by board name through an ssh proxy that "listens on its own port" on the
  gateway, to which "the site router forwards public IPv4 port 22". Its status: "proposed. Nothing here is
  implemented or deployed". A site needs none of it
  ([`docs/superpowers/specs/2026-10-03-ssh-username-proxy-design.md`](../superpowers/specs/2026-10-03-ssh-username-proxy-design.md)).

### Keep ssh closed until the first deploy

> [!WARNING]
> Until the first deploy the gateway has no firewall of ours and may accept passwords over ssh. Keep tcp 22 closed on
> the router, for IPv4 **and** IPv6, or open it only to your own address. Set `sshd_pubkey_only: true` for the gateway:
> the default leaves password logins on. Before you deploy, log in with your key in a second window, and have a console
> to the gateway. The deploy refuses to turn passwords off if an account that needs a key has none.

### The per-Pi ports, worked through

This holds for the layout with a VLAN for each switch port. `<s>` is the number of the switch, and `<pp>` is the switch
port with two digits. For the Pi on switch 2, port 7:

| Public port | Goes to the gateway at | The gateway sends it to |
|---|---|---|
| tcp 20722 | `192.0.2.10:20722` | port 22 of the Pi |

Forward only the ports of Pis that visitors may use, one rule for each. **Never forward a setup port**: port
`setup_port` of **every** switch (port 1 at Welland) is a setup port, where a Pi has its restrictions lifted
([The setup port](../pi/setup-port.md)). The gateway forwards it like any other port. With `setup_port` 1 these are
`<s>0122` and `<s>0144` for each switch: 10122 and 10144 on switch 1, 20122 and 20144 on switch 2. If your router takes
only ranges, use one range for each switch and start it after the setup port. The range 10222 to 14822 covers ports 2 to 48 of
switch 1, and 20222 to 24822 those of switch 2. Such a range also opens the second port (`44`) of those Pis. Over IPv6 the same port numbers apply, at `2001:db8:0:2100::1`
([IPv6](ipv6-dns.md#ipv6)).

Over IPv4 the gateway forwards a per-Pi port only if it arrives at `eth_uplink_static_address`. A router that sends it
to another address of the gateway gets no answer.

### The source address

Keep the visitor's source address if the router can: rewrite the destination and not the source. The gateway's logs
then show each visitor in place of the router. Two rules hold in any case:

| Rule | State |
|---|---|
| **The router that forwards is the gateway's default route** (`eth_uplink_static_gateway`). The answers leave that way. Through another router they do not reach the visitor | built |
| **A connection to a per-Pi port whose source is a private address is dropped** by the gateway ([The uplink counts as the internet](../upstream-gateway.md#the-uplink-counts-as-the-internet)). A router that rewrites the source of outside visitors to its own private address breaks every per-Pi port. Rewriting to a public address works | built ([infra PR 393](https://github.com/fpgas-online/fpgas.online-infra/pull/393)) |

### Clients inside the site

A computer inside your network that opens `example.fpgas.online` gets the public address `198.51.100.20`. Many routers
do not send that connection back in ("hairpin"). A gateway directly on the internet does not have this problem.
Otherwise choose one:

- **Inside, the name gives the uplink address.** Your local DNS server answers `192.0.2.10` for
  `example.fpgas.online`, and for `apt.example.fpgas.online` and the Tiny Tapeout name if you use them
  ([DNS](ipv6-dns.md#dns)). Web pages and the camera then work without the router. For the low-delay camera, list
  `192.0.2.10` in `webrtc_additional_hosts` too, beside the public addresses. At Welland the gateway offers its uplink
  address as a WebRTC candidate for this reason.
- **The router does hairpin.** With the gateway on a network of its own, rewriting the destination is enough: the
  answers go back through the router, which is the gateway's default route. Do not rewrite the source to a private
  address of the router: the gateway's logs then show the router, and the per-Pi ports do not work.

Either way the computer reaches the gateway from a private address, so
**a Pi's per-Pi port does not work over IPv4 from inside** unless the router rewrites the source to its public address. Over IPv6 it works: the computer has a
global address, and the per-Pi ports are at `2001:db8:0:2100::1` (`ssh -6 -p 20722 …`).
