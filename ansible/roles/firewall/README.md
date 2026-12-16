# firewall

The gateway's nftables rules, `/etc/nftables.conf`, and the kernel's packet forwarding. With `switches:` defined the
per-port form of the template is rendered, without it the legacy form.

Two sets of rules stand between the boards and the rest of the world, IPv4 and IPv6, both in the forward path only.
The gateway's own traffic (input and output chains) is not changed by them.

## The uplink counts as the internet

Anybody on the internet can use a board's Pi. The rule for the boards' traffic (issue #371): the gateway's uplink is a
link to one router and counts as the internet, and a private address has no place on it, neither as the sender nor as
the destination, in either direction.

"Private" means every address that is never seen on the public internet: what IANA's special-purpose address
registries mark as not globally reachable, IPv4 and IPv6 (`firewall_private_networks`). A few blocks inside those are
globally reachable, such as anycast services; they are passed over (`firewall_private_exceptions`). The role adds the
NAT64 (`64:ff9b::/96`) and 6to4 (`2002::/16`) forms of every private IPv4 block and of every exception: RFC 6052
section 3.1 says the NAT64 well-known prefix MUST NOT be used to represent non-global IPv4 addresses, and a 6to4
address of a private block is no more reachable than the block. Every other global IPv6 address beyond the uplink is
the internet.

| Traffic between the boards and the uplink | Now | Before, per-port form | Before, legacy form |
|---|---|---|---|
| a board to the internet | accepted, and masqueraded (IPv4) | accepted | accepted |
| a board to a private address beyond the uplink, the router's private link address included | refused at once (TCP with a reset, anything else with ICMP port unreachable), and counted | accepted | accepted |
| out to the uplink with a source that is not the boards' own networks | dropped, and counted | accepted | accepted |
| from the internet to a board's forwarded port | accepted | accepted (`ct status dnat`) | accepted |
| from the uplink with a private source to a board's forwarded port (an operator's VPN client or a machine on the site's LAN included) | dropped, and counted | accepted (`ct status dnat`) | accepted |
| from the uplink with a private source, not to a forwarded port | dropped, and counted | dropped (policy) | accepted |
| from the uplink to an address that is not a board's | dropped, and counted | dropped (policy) | accepted |
| replies of existing connections, and the ICMP errors about them | accepted, whatever their address | accepted | accepted |

The forward chain does it with two chains, `boards_to_uplink` and `uplink_to_boards`. They come right after
`ct state established,related accept` and before every other accept, `ct status dnat` included. Replies and errors
pass first on purpose: an ICMP error from the router's private link address still reaches the board it is for. The
boards' traffic is judged before masquerade, on the boards' own addresses, so the rule does not depend on how the
uplink itself is numbered. IPv6 is routed, not masqueraded: the same chains judge it on the same forward path.

The boards' own networks: `<pib_network>.0.0/16` and the IPv6 prefix `<pib_network6_base>00::/56` in the per-port form;
`eth_local_address/eth_local_netmask` in the legacy form, which has no board IPv6, so no IPv6 crosses there.

A connection that was open when the rules were loaded counts as existing, and stays until it ends.

## Tim's block list

Tim's rule (16 Dec 2026): the boards may not reach the switches in any way, may not send mail, and may not reach
public IRC servers; http, https and ssh stay open. It is a block list: what is not on it passes as before. The chain
`boards_blocked` takes every packet the boards send through the gateway, whatever its output interface, IPv4 and IPv6,
right after the two chains above: after the replies of existing connections, before every other accept. Each kind
is logged at most `firewall_board_log_rate`, with the prefix `fpgas-board-switch `, `fpgas-board-smtp ` or
`fpgas-board-irc `, and refused at once with a counter: TCP with a reset, anything else (to a switch) with ICMP port
unreachable. A connection already open when the rules are loaded, to a switch or a mail or IRC server, carries on
until it ends; an operator who wants such connections cut at once may clear them with `conntrack -D` (for example
`conntrack -D -d 10.1.5.0/24`, and the same for the IPv6 network).

Every refusal of a private destination or a switch goes to the chain `boards_refuse` (`goto`, after its own counter):
TCP gets a reset, anything else a plain `reject`. A TCP connection refused by an ICMPv6 error ended only at its second
SYN, a second later; a reset ends it at once.

| Refused | What |
|---|---|
| the fleet's switches, any protocol, any port | every address the inventory names for one, in both families (`switches[].mgmt_host` and `mgmt_host6`, `switch.host`), and the whole of their management networks (`switch_management_networks`): the sets `fleet_switches4` and `fleet_switches6`, which leave out an address a listed network already covers |
| mail, tcp 25, 465, 587, 2525 | SMTP relay (RFC 5321), submission over TLS (RFC 8314), submission (RFC 6409), a common alternative submission port |
| IRC, tcp 194, 994, 6660-6669, 6697, 7000 | irc and ircs (IANA), ircu 6665-6669 (IANA; 6667 the usual plain-text port, RFC 7194), ircs-u 6697 (RFC 7194, IRC over TLS), 6660-6664 and 7000 (common, not registered for IRC) |

TCP 2525 and 7000 carry other things too; they are refused on purpose. Mail sent through a web page over https is
not stopped: https stays open.

`switch_management_networks` is the one network above the gateway that the rules name, on Tim's explicit word for the
switches. It sits beside the principle that the gateway does not list the site's networks; do not remove it. It is
there because a switch may take a new address on its management network at any time, such as an IPv6 one by SLAAC. A
site with `switches:` must set it (the role refuses to run without it); a legacy site may.

What the gateway cannot stop: a board on the same link as a switch reaches it without passing the gateway. That is the
legacy form's flat network (at ps1 the switch takes an address by DHCP on eth-local, the boards' own network: no rule
of the gateway separates them, only the switch's own access settings or a VLAN can) and any site that leaves boards on
a flat link. In the per-port form every board port is a VLAN of its own, so a board's way to a switch always passes
the gateway. Mail sent through a web service's HTTPS API cannot be told apart from other web traffic, and is not
refused.

## Variables

| Variable | Meaning |
|---|---|
| `firewall_private_networks` | The private networks, from the registries. Not for an inventory to set. |
| `firewall_private_exceptions` | The globally reachable blocks inside them, from the registries. |
| `switch_management_networks` | The switches' management networks, IPv4 and IPv6 (host_vars). Required with `switches:`. |
| `switches[].mgmt_host`, `mgmt_host6` | Each switch's addresses, written out in both families. |
| `firewall_board_blocked_ports` | The TCP ports of the block list, by kind (the kind names the log prefix). |
| `firewall_board_log_rate` | How often each kind of refusal is logged, at most. |

`files/iana/` holds the two registries as IANA publishes them, with their source and the date they were fetched.
`tests/test_firewall_private_networks.py` fails when the lists and the registries differ. To update: replace the
copies, run the test, and copy the lists it prints into `defaults/main.yml`, with a reason beside any entry whose value
is not a plain True or False.

## Checks

`tests/test_firewall_private_networks.py` walks packets through the rendered rules (both forms, and welland's and
ps1's own host_vars), checks both forms with `nft -c`, and runs verify against the chains as nft lists them.
`tests/test_firewall_netns.py` sends real packets, IPv4 and IPv6, through the per-port rules rendered from welland's
and the test inventory's host_vars, in network namespaces of a user namespace (no privilege needed), each case also
without the boards' chains to show that the rules are what refuses.
`tasks/verify/main.yml` checks the loaded rules: the order of the jumps, and each of the three chains and both switch
sets rule by rule, direction and verdict included. On a gateway the role has not converged it says so.

On the gateway, `nft list chain inet filter boards_to_uplink`, `uplink_to_boards` and `boards_blocked` show the
counters; `journalctl -k --grep fpgas-board-` shows the logged refusals.
