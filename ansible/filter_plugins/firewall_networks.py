"""The networks of the firewall's boards' chains, and what verify reads from them as loaded (roles/firewall)."""

import ipaddress
import re

# Prefixes that carry an IPv4 address inside an IPv6 one: NAT64's well-known prefix (RFC 6052, the IPv4
# address in the last 32 bits) and 6to4 (RFC 3056, the IPv4 address in the 32 bits after 2002::/16).
NAT64 = ipaddress.ip_network("64:ff9b::/96")
SIX_TO_FOUR = ipaddress.ip_network("2002::/16")


def firewall_with_ipv4_forms(networks):
    """The networks, followed by the NAT64 (64:ff9b::/96) and 6to4 (2002::/16) forms of the IPv4 ones.

    The registries mark 64:ff9b::/96 as reachable and 2002::/16 as N/A, so these forms of a private IPv4 block
    follow from no registry entry. RFC 6052 section 3.1: the well-known prefix MUST NOT be used to represent
    non-global IPv4 addresses. A 6to4 address of a private IPv4 block is no more reachable than the block."""
    derived = []
    for prefix, shift in ((NAT64, 0), (SIX_TO_FOUR, 80)):
        for text in networks:
            network = ipaddress.ip_network(text)
            if network.version == 4:
                address = int(prefix.network_address) | (int(network.network_address) << shift)
                derived.append(str(ipaddress.ip_network((address, prefix.prefixlen + network.prefixlen))))
    return list(networks) + derived


def firewall_switch_addresses(switches, switch, family, networks=()):
    """Every address and network of one family (4 or 6) that the inventory names for the fleet's switches: the
    management networks, then `mgmt_host` and `mgmt_host6` of each entry of `switches` and `host` of the older
    `switch` block, in order, once each, leaving out what another of them already covers (the set does not rely on
    nft's auto-merge of overlapping elements). A name that is not an address fails: the set must hold addresses,
    and a name would be resolved once, at load."""
    found = []
    for text in list(networks) + [e.get(k) for e in switches for k in ("mgmt_host", "mgmt_host6")] + [switch.get("host")]:
        if text is None:
            continue
        try:
            network = ipaddress.ip_network(str(text))
        except ValueError as error:
            raise ValueError(f"a switch's address or network in the inventory is not an IP one: {text!r}") from error
        shown = str(network.network_address) if network.num_addresses == 1 else str(network)
        if network.version == int(family) and shown not in found:
            found.append(shown)
    networks = [ipaddress.ip_network(text) for text in found]
    return [text for text, network in zip(found, networks)
            if not any(other != network and network.subnet_of(other) for other in networks)]


_RULE = re.compile(r"(?:(?P<family>ip6?) (?P<field>[sd])addr (?P<not>!= )?(?P<network>\S+)|meta nfproto (?P<proto>ipv[46]))"
                   r" (?P<counter>counter packets \d+ bytes \d+ )?(?P<verdict>accept|drop|return|reject|goto boards_refuse)"
                   r"(?: with icmpv?6? port-unreachable)?")


def _text(rule):
    match, counter, verdict = rule
    return f"{match} {'counter ' if counter else ''}{verdict}"


def _network(family, text):
    network = ipaddress.ip_network(text, strict=False)
    if network.version != (6 if family == "ip6" else 4):
        raise ValueError(f"{text} is not an {family} network")
    return f"{family} {network}"


def firewall_chain_problems(listed, chain, boards4, boards6, networks, exceptions):
    """What differs between a loaded boards' chain, as `nft list chain` prints it line by line, and the rules it
    must have, in order; an empty list when they agree.

    boards_to_uplink: drop a source that is not the boards' (IPv6 dropped whole when the boards have none),
    return the reachable blocks inside the private ones, send a private destination to boards_refuse with a
    counter.
    uplink_to_boards: the same with source and destination exchanged, and drop for reject."""
    own, field, refusal = {"boards_to_uplink": ("s", "d", "goto boards_refuse"),
                           "uplink_to_boards": ("d", "s", "drop")}[chain]
    expected = [(f"{_network('ip', boards4).replace(' ', f' {own}addr != ')}", True, "drop")]
    if boards6:
        expected.append((f"{_network('ip6', boards6).replace(' ', f' {own}addr != ')}", True, "drop"))
    else:
        expected.append(("meta nfproto ipv6", True, "drop"))
    for names, counter, verdict in ((exceptions, False, "return"), (networks, True, refusal)):
        for name in names:
            family = "ip6" if ":" in name else "ip"
            expected.append((_network(family, name).replace(" ", f" {field}addr "), counter, verdict))

    loaded, problems = [], []
    for line in (line.strip() for line in listed):
        if not line or line == "}" or re.fullmatch(r"(table|chain) .* \{", line):
            continue
        match = _RULE.fullmatch(line)
        if not match:
            problems.append(f"a rule verify cannot read: {line}")
            continue
        if match["proto"]:
            matched = f"meta nfproto {match['proto']}"
        else:
            family, network = _network(match["family"], match["network"]).split(" ")
            matched = f"{family} {match['field']}addr {match['not'] or ''}{network}"
        loaded.append((matched, bool(match["counter"]), match["verdict"]))

    problems += [f"missing: {_text(rule)}" for rule in expected if rule not in loaded]
    problems += [f"not expected: {_text(rule)}" for rule in loaded if rule not in expected]
    if not problems and loaded != expected:
        problems.append("the rules are out of order: " + "; ".join(map(_text, loaded)))
    return problems


def _rule_lines(listed):
    """The rules of a chain as `nft list chain` prints them, with the counts, a default burst and the ICMP type of
    a reject left out."""
    rules = []
    for line in (line.strip() for line in listed):
        if not line or line == "}" or re.fullmatch(r"(table|chain) .* \{", line):
            continue
        line = re.sub(r"counter packets \d+ bytes \d+", "counter", line)
        line = re.sub(r" burst 5 packets", "", line)
        rules.append(re.sub(r"reject with icmpv?6? port-unreachable$", "reject", line))
    return rules


def firewall_blocked_problems(listed, ports, rate):
    """What differs between the loaded chain boards_blocked and Tim's block list, in order: every address of the
    fleet's switches (the sets fleet_switches4 and fleet_switches6), then each kind of TCP port, each logged at
    most at `rate` under the prefix "fpgas-board-<kind> " and then refused with a counter."""
    expected = []
    for family, name in (("ip", "fleet_switches4"), ("ip6", "fleet_switches6")):
        expected += [f'{family} daddr @{name} limit rate {rate} log prefix "fpgas-board-switch "',
                     f"{family} daddr @{name} counter goto boards_refuse"]
    for block in ports:
        match = "tcp dport { " + ", ".join(map(str, block["ports"])) + " }"
        expected += [f'{match} limit rate {rate} log prefix "fpgas-board-{block["kind"]} "',
                     f"{match} counter reject with tcp reset"]
    loaded = _rule_lines(listed)
    problems = [f"missing: {rule}" for rule in expected if rule not in loaded]
    problems += [f"not expected: {rule}" for rule in loaded if rule not in expected]
    if not problems and loaded != expected:
        problems.append("the rules are out of order: " + "; ".join(loaded))
    return problems


def _covered(elements):
    """The networks a set's elements cover, merged: an address, a prefix or a range `a-b` each."""
    networks = []
    for element in elements:
        first, _, last = element.partition("-")
        if last:
            networks += ipaddress.summarize_address_range(ipaddress.ip_address(first), ipaddress.ip_address(last))
        else:
            networks.append(ipaddress.ip_network(first))
    return {n for version in (4, 6) for n in ipaddress.collapse_addresses(x for x in networks if x.version == version)}


REFUSE = ["meta l4proto tcp reject with tcp reset", "reject"]


def firewall_refuse_problems(listed):
    """What differs between the loaded chain boards_refuse and its two rules: TCP refused with a reset, anything
    else with the reject's ICMP error."""
    loaded = _rule_lines(listed)
    return [] if loaded == REFUSE else [f"it has {loaded}, not {REFUSE}"]


def firewall_set_problems(listed, addresses):
    """What differs between a loaded interval set, as `nft list set` prints it (its elements possibly over several
    lines, merged where they touch), and the addresses and networks it must hold: compared by what they cover."""
    text = " ".join(line.strip() for line in listed)
    found = re.search(r"elements = \{([^}]*)\}", text)
    loaded = _covered(e.strip() for e in found[1].split(",")) if found else set()
    wanted = _covered(addresses)
    return ([f"missing: {n}" for n in sorted(wanted - loaded, key=str)] +
            [f"not expected: {n}" for n in sorted(loaded - wanted, key=str)])


class FilterModule:
    def filters(self):
        return {"firewall_with_ipv4_forms": firewall_with_ipv4_forms, "firewall_chain_problems": firewall_chain_problems,
                "firewall_switch_addresses": firewall_switch_addresses,
                "firewall_blocked_problems": firewall_blocked_problems, "firewall_set_problems": firewall_set_problems,
                "firewall_refuse_problems": firewall_refuse_problems}
