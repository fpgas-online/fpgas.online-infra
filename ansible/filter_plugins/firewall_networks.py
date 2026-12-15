"""The networks of the firewall's boards' chains (roles/firewall)."""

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


class FilterModule:
    def filters(self):
        return {"firewall_with_ipv4_forms": firewall_with_ipv4_forms}
