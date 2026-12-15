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


_RULE = re.compile(r"(?:(?P<family>ip6?) (?P<field>[sd])addr (?P<not>!= )?(?P<network>\S+)|meta nfproto (?P<proto>ipv[46]))"
                   r" (?P<counter>counter packets \d+ bytes \d+ )?(?P<verdict>accept|drop|return|reject)"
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
    return the reachable blocks inside the private ones, reject a private destination with a counter.
    uplink_to_boards: the same with source and destination exchanged, and drop for reject."""
    own, field, refusal = {"boards_to_uplink": ("s", "d", "reject"), "uplink_to_boards": ("d", "s", "drop")}[chain]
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


class FilterModule:
    def filters(self):
        return {"firewall_with_ipv4_forms": firewall_with_ipv4_forms, "firewall_chain_problems": firewall_chain_problems}
