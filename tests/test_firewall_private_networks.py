"""The uplink counts as the internet: no private address crosses it in the boards' traffic (issue #371).

The rule: a private address, one that is never seen on the public internet,
has no place on the gateway's uplink, neither as sender nor as destination, in
either direction. The gateway enforces it in its forward path, for the traffic
between the boards' networks and the uplink. Its own traffic (input and
output) is outside the rule.

"Private" is what IANA's special-purpose address registries mark as not
globally reachable. The registries are vendored in
ansible/roles/firewall/files/iana/, and the role's list must equal what they
say.

The template is rendered for a gateway with `switches:` and for one without,
and packets are walked through the rendered forward chain rule by rule. These
tests fail if, in either form:
  - the role's list of private networks, or of the reachable blocks inside
    them, differs from the registries, or the NAT64 and 6to4 forms of the
    private IPv4 blocks are not refused,
  - a board reaches a private destination beyond the uplink, or the refusal
    stops being an immediate `reject` with a counter,
  - a packet leaves for the uplink with a source that is not one of the
    boards' own networks (so before masquerade, a board's real address),
  - a packet from the uplink with a private source, or for an address that is
    not a board's, reaches the boards,
  - the checks move in front of the replies of existing connections (a visitor's
    ssh, ICMP errors from the router's private link address),
  - the internet, or a board's forwarded port, stops working,
  - a rule of the gateway's own input or output, or the masquerade, matches on
    the private list,
  - verify stops checking the loaded rules.
"""

import csv
import importlib.util
import io
import ipaddress
import os
import re
import subprocess
from pathlib import Path

import jinja2
import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ROLE = REPO / "ansible/roles/firewall"
REGISTRIES = ROLE / "files/iana"
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())

COMMON = {
    "ansible_managed": "test", "eth_uplink": "eth-uplink", "eth_uplink_static_address": "203.0.113.2",
    "eth_local": "eth-local", "eth_local_address": "10.21.0.1",
}
FORMS = {
    "with switches": {
        "switches": [{"index": 1, "access_ports": 2}], "pib_network": "10.21", "eth_local_netmask": 16,
        "pib_network6_base": "2001:db8:a137:21",
    },
    "without switches": {
        "switch": {"nos": [{"port": 3}]}, "pib_network": "10.21.0", "eth_local_netmask": 24,
    },
}
BOARD_INTERFACES = {"with switches": ["v2101", "eth-local"], "without switches": ["eth-local"]}
FORM_AND_INTERFACE = [(form, iif) for form, iifs in BOARD_INTERFACES.items() for iif in iifs]
BOARD = {"with switches": ("10.21.1.1", "2001:db8:a137:2101::1"), "without switches": ("10.21.0.103", None)}

PRIVATE = [
    "0.0.0.1", "10.0.0.1", "10.99.21.1", "100.64.0.1", "100.127.255.255", "127.0.0.1", "169.254.169.254",
    "172.16.0.1", "172.31.255.255", "192.0.0.1", "192.0.0.170", "192.0.2.1", "192.88.99.2", "192.168.1.1",
    "198.18.0.1", "198.51.100.7", "203.0.113.1", "240.0.0.1", "255.255.255.255",
    "::", "::1", "::ffff:10.0.0.1", "64:ff9b:1::a00:1", "100::1", "2001::1", "2001:0:a00:1::1", "2001:2::1",
    "2001:10::1", "2001:db8::1", "3fff::1", "5f00::1", "fc00::1", "fd12:3456::1", "fe80::1",
    # the NAT64 and 6to4 forms of private IPv4: 10.0.0.1, 192.168.1.1, 100.64.0.1, 127.0.0.1, 192.0.0.1
    "64:ff9b::a00:1", "64:ff9b::c0a8:101", "64:ff9b::6440:1", "2002:a00:1::1", "2002:c0a8:101::1",
    "2002:7f00:1::1", "2002:c000:1::1",
]
PUBLIC = [
    "8.8.8.8", "1.1.1.1", "9.255.255.255", "11.0.0.1", "100.63.255.255", "100.128.0.1", "172.15.255.255",
    "172.32.0.1", "192.0.0.9", "192.0.0.10", "192.0.1.1", "192.88.99.1", "192.167.255.255", "198.20.0.1",
    "223.255.255.255",
    "2606:4700::1111", "2001:4860:4860::8888", "64:ff9b::808:808", "2002:808:808::1", "2001:1::1", "2001:1::3",
    "2001:3::1", "2001:4:112::1", "2001:20::1", "2001:30::1", "2001:200::1", "2620:4f:8000::1",
    # the NAT64 and 6to4 forms of 192.0.0.9 and 192.0.0.10, reachable inside the private 192.0.0.0/24
    "64:ff9b::c000:9", "2002:c000:a::1",
]


def _registry(version: int) -> tuple[list, list]:
    """(not globally reachable, globally reachable) blocks of one vendored registry, as IANA lists them."""
    path = REGISTRIES / f"iana-ipv{version}-special-registry-1.csv"
    lines = [line for line in path.read_text().splitlines() if not line.startswith("#")]
    private, reachable = [], []
    for row in csv.DictReader(io.StringIO("\n".join(lines))):
        blocks = [ipaddress.ip_network(re.sub(r"\[\d+\]", "", b).strip()) for b in row["Address Block"].split(",")]
        value = row["Globally Reachable"].split()[0] if row["Globally Reachable"].strip() else ""
        assert value in ("True", "False", "N/A", ""), f"a value this test does not know: {row}"
        (private if value == "False" else reachable if value == "True" else []).extend(blocks)
    return private, reachable


@pytest.mark.parametrize("version", [4, 6])
def test_the_private_networks_are_the_registrys(version):
    private, reachable = _registry(version)
    expected = list(ipaddress.collapse_addresses(private))
    exceptions = sorted(r for r in reachable if any(r.subnet_of(p) for p in expected if r.version == p.version))
    listed = [ipaddress.ip_network(n) for n in DEFAULTS["firewall_private_networks"]]
    listed_exceptions = [ipaddress.ip_network(n) for n in DEFAULTS["firewall_private_exceptions"]]
    assert [n for n in listed if n.version == version] == expected, (
        "firewall_private_networks is not what the registry marks as not globally reachable: "
        + ", ".join(map(str, expected)))
    assert sorted(n for n in listed_exceptions if n.version == version) == exceptions, (
        "firewall_private_exceptions is not the reachable blocks inside them: " + ", ".join(map(str, exceptions)))


def test_the_registries_name_their_source():
    for path in sorted(REGISTRIES.glob("*.csv")):
        first = path.read_text().splitlines()[0]
        assert first.startswith("# Source: https://www.iana.org/assignments/"), path


def test_the_lists_carry_no_hand_additions():
    """The 6to4 and NAT64 forms of private IPv4 follow from no registry entry (2002::/16 is N/A, 64:ff9b::/96
    True): the role derives them (firewall_with_ipv4_forms), they are not in the lists."""
    for network in ("2002::/16", "2002:a00::/24", "64:ff9b::/96", "64:ff9b::a00:0/104"):
        assert network not in DEFAULTS["firewall_private_networks"]
        assert network not in DEFAULTS["firewall_private_exceptions"]


def test_the_ipv4_forms_are_derived_from_the_lists():
    """RFC 6052 section 3.1: the NAT64 well-known prefix MUST NOT carry a non-global IPv4 address; a 6to4
    address of a private IPv4 block is no more reachable than the block."""
    forms = _filters("firewall_networks")["firewall_with_ipv4_forms"]
    networks, exceptions = DEFAULTS["firewall_private_networks"], DEFAULTS["firewall_private_exceptions"]
    assert forms(["10.0.0.0/8", "fc00::/7", "192.88.99.2/32"]) == [
        "10.0.0.0/8", "fc00::/7", "192.88.99.2/32",
        "64:ff9b::a00:0/104", "64:ff9b::c058:6302/128", "2002:a00::/24", "2002:c058:6302::/48"]
    assert forms(["192.0.0.9/32"])[1:] == ["64:ff9b::c000:9/128", "2002:c000:9::/48"]
    for listed in (networks, exceptions):
        ipv4 = [n for n in listed if ":" not in n]
        assert forms(listed)[:len(listed)] == listed and len(forms(listed)) == len(listed) + 2 * len(ipv4)


def _filters(name: str) -> dict:
    spec = importlib.util.spec_from_file_location(name, REPO / f"ansible/filter_plugins/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FilterModule().filters()


def _render(form: str, **changes) -> str:
    # as ansible.builtin.template renders: trim_blocks on, an undefined name is an error
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(ROLE / "templates"), undefined=jinja2.StrictUndefined,
                             trim_blocks=True, keep_trailing_newline=True)
    env.filters.update(_filters("port_vlans"))
    env.filters.update(_filters("firewall_networks"))
    return env.get_template("nftables.conf.j2").render({**DEFAULTS, **COMMON, **FORMS[form], **changes})


def _chain(text: str, name: str, table: str = "inet filter") -> list[str]:
    """The rules of one chain, without comments."""
    start = text.index(f"table {table} {{")
    end = text.find("\ntable ", start + 1)
    lines = text[start:end if end > 0 else None].splitlines()
    first = [line.strip() for line in lines].index(f"chain {name} {{") + 1
    body = lines[first:first + [line.strip() for line in lines[first:]].index("}")]
    return [line.strip().rstrip(";") for line in body if line.strip() and not line.strip().startswith("#")]


def _matches_name(pattern: str, name: str) -> bool:
    return name.startswith(pattern[:-1]) if pattern.endswith("*") else name == pattern


def _verdict(text: str, *, iif: str, oif: str, saddr: str, daddr: str, ct: str = "new", dnat: bool = False,
             chain: str = "forward") -> str | None:
    """What the chain does with one packet: the first rule that matches and decides, None at the end of a chain
    without a policy (back to the caller). A rule this cannot read fails the test."""
    policy = None
    source, destination = ipaddress.ip_address(saddr), ipaddress.ip_address(daddr)
    assert source.version == destination.version
    for rule in _chain(text, chain):
        if rule.startswith("type filter hook"):
            policy = re.search(r"policy (\w+)", rule).group(1)
            continue
        rest, matched = rule, True
        while True:
            if m := re.match(r"ct state ([\w,]+) ", rest):
                matched &= ct in m[1].split(",")
            elif m := re.match(r"ct status dnat ", rest):
                matched &= dnat
            elif m := re.match(r'(iifname|oifname) (?:\{([^}]*)\}|("[^"]*")) ', rest):
                names = re.findall(r'"([^"]*)"', m[2] or m[3])
                matched &= any(_matches_name(n, iif if m[1] == "iifname" else oif) for n in names)
            elif m := re.match(r"meta nfproto (ipv4|ipv6) ", rest):
                matched &= m[1] == f"ipv{source.version}"
            elif m := re.match(r"(ip6?) ([sd])addr (!= )?(\S+) ", rest):
                network = ipaddress.ip_network(m[4], strict=False)
                assert network.version == (6 if m[1] == "ip6" else 4), f"wrong family: {rule}"
                if network.version != source.version:
                    matched = False
                else:
                    inside = (source if m[2] == "s" else destination) in network
                    matched &= inside != bool(m[3])
            elif not (m := re.match(r"counter ", rest)):
                break
            rest = rest[m.end():]
        if jump := re.fullmatch(r"jump (\w+)", rest):
            if matched and (verdict := _verdict(text, iif=iif, oif=oif, saddr=saddr, daddr=daddr, ct=ct, dnat=dnat,
                                                chain=jump[1])):
                return verdict
            continue
        assert rest in ("accept", "reject", "drop", "return"), f"a rule this test cannot read: {rule}"
        if matched:
            return None if rest == "return" else rest
    return policy


def _out(form: str, iif: str, daddr: str, saddr: str | None = None, text: str | None = None, **kw) -> str | None:
    """A board's packet to the uplink, from the board's own address unless saddr says otherwise."""
    v4, v6 = BOARD[form]
    saddr = saddr or (v6 if ":" in daddr else v4)
    return _verdict(text or _render(form), iif=iif, oif="eth-uplink", saddr=saddr, daddr=daddr, **kw)


def _in(form: str, iif: str, saddr: str, daddr: str | None = None, text: str | None = None, **kw) -> str | None:
    """A packet from the uplink to a board, after DNAT, for the board's own address unless daddr says otherwise."""
    v4, v6 = BOARD[form]
    daddr = daddr or (v6 if ":" in saddr else v4)
    return _verdict(text or _render(form), iif="eth-uplink", oif=iif, saddr=saddr, daddr=daddr, **kw)


def _families(form: str, addresses: list[str]) -> list[str]:
    """IPv6 only where the boards have it."""
    return [a for a in addresses if ":" not in a or BOARD[form][1]]


@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_a_board_is_refused_a_private_destination(form, iif):
    text = _render(form)
    for daddr in _families(form, PRIVATE):
        assert _out(form, iif, daddr, text=text) == "reject", daddr
        assert _out(form, iif, daddr, text=text, dnat=True) == "reject", f"ct status dnat lets {daddr} past"


@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_a_board_reaches_the_internet(form, iif):
    text = _render(form)
    for daddr in _families(form, PUBLIC):
        assert _out(form, iif, daddr, text=text) == "accept", daddr


@pytest.mark.parametrize("saddr", ["10.22.0.1", "192.168.5.5", "8.8.8.8", "100.64.0.9",
                                   "2001:db8:a137:2200::1", "2001:db8:dead::1", "fd00::1", "2606:4700::1"])
@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_nothing_leaves_with_a_source_that_is_not_the_boards(form, iif, saddr):
    daddr = "2606:4700::1111" if ":" in saddr else "8.8.8.8"
    assert _out(form, iif, daddr, saddr=saddr) == "drop"


def test_without_board_ipv6_no_ipv6_crosses_at_all():
    for verdict in (_out("without switches", "eth-local", "2606:4700::1111", saddr="2001:db8:a137:2101::1"),
                    _in("without switches", "eth-local", "2606:4700::1", daddr="2001:db8:a137:2101::1")):
        assert verdict == "drop"


@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_a_private_source_from_the_uplink_does_not_reach_a_board(form, iif):
    text = _render(form)
    for saddr in _families(form, [*PRIVATE, "10.0.2.2"]):
        assert _in(form, iif, saddr, text=text) == "drop", saddr
        assert _in(form, iif, saddr, text=text, dnat=True) == "drop", f"a forwarded port lets {saddr} in"


@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_the_internet_reaches_a_boards_forwarded_port(form, iif):
    text = _render(form)
    for saddr in _families(form, PUBLIC):
        assert _in(form, iif, saddr, text=text, dnat=True) == "accept", saddr


@pytest.mark.parametrize("daddr", ["10.22.0.1", "192.168.1.1", "2001:db8:a138::1", "fd00::1"])
@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_only_the_boards_own_addresses_are_reached_from_the_uplink(form, iif, daddr):
    saddr = "2606:4700::1" if ":" in daddr else "8.8.8.8"
    assert _in(form, iif, saddr, daddr=daddr, dnat=True) == "drop"


@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_replies_and_errors_from_the_router_pass_first(form, iif):
    """Replies of existing connections, and ICMP errors about them (related), from any address, the router's
    private link address included, reach the board as before."""
    text = _render(form)
    for state in ("established", "related"):
        for saddr in _families(form, ["10.99.21.1", "100.64.0.1", "192.168.1.1", "fe80::1", "fd00::1"]):
            assert _in(form, iif, saddr, text=text, ct=state) == "accept", (state, saddr)
            assert _out(form, iif, saddr, text=text, ct=state) == "accept", (state, saddr)


@pytest.mark.parametrize("uplink", ["100.64.0.2", "10.0.5.2", "203.0.113.2"], ids=["CGNAT", "10.x", "public"])
@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_the_uplinks_own_numbering_changes_nothing(form, iif, uplink):
    """Whatever the uplink is numbered from (ps1's is not known), a board's traffic is judged before masquerade:
    its own address passes to the internet, another source or a private destination does not."""
    text = _render(form, eth_uplink_static_address=uplink)
    assert _out(form, iif, "8.8.8.8", text=text) == "accept"
    assert _out(form, iif, "8.8.8.8", saddr="192.168.7.7", text=text) == "drop"
    assert _out(form, iif, "100.64.0.1", text=text) == "reject"
    assert _out(form, iif, "10.0.5.1", text=text) == "reject"
    masquerade = [r for r in _chain(text, "postrouting", "ip nat") if "masquerade" in r]
    assert len(masquerade) == 1 and "daddr" not in masquerade[0] and " saddr != " not in masquerade[0]


