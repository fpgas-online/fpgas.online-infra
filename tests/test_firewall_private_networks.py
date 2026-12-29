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
  - a rendered form is not one nft accepts (`nft -c`, in a namespace of its
    own, so no privilege is needed),
  - a board reaches a private destination beyond the uplink, or the refusal
    stops being refused at once (TCP with a reset) with a counter,
  - a packet leaves for the uplink with a source that is not one of the
    boards' own networks (so before masquerade, a board's real address),
  - a packet from the uplink with a private source, or for an address that is
    not a board's, reaches the boards,
  - the checks move in front of the replies of existing connections (a visitor's
    ssh, ICMP errors from the router's private link address),
  - the internet, or a board's forwarded port, stops working,
  - a rule of the gateway's own input or output, or the masquerade, matches on
    the private list,
  - verify stops checking the loaded rules, as nft lists them, rule by rule.

And for Tim's block list (boards_blocked), if a board, whatever the output
interface and in either family, reaches a fleet switch (an address the
inventory names, or any address of the switches' management networks), or a
mail or IRC port, or can no longer reach ssh, http or https.
"""

import csv
import importlib.util
import io
import ipaddress
import os
import re
import shutil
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
    # what the role registers at converge: the web terminal's user
    "firewall_web_terminal_user": {"name": "wssh", "uid": 997},
}
# Switch addresses no private-network rule covers: the set alone must refuse them.
SWITCH4, SWITCH6, MANAGEMENT6 = "100.128.5.23", "2620:4f:8000::5:23", "2620:4f:8000:105::/64"
FORMS = {
    "with switches": {
        "switches": [{"index": 1, "access_ports": 2, "mgmt_host": "10.1.5.23"},
                     {"index": 2, "access_ports": 2, "mgmt_host": SWITCH6}],
        "switch": {"host": "10.21.0.200"}, "switch_management_networks": ["10.1.5.0/24", MANAGEMENT6],
        "pib_network": "10.21", "eth_local_netmask": 16, "pib_network6_base": "2001:db8:a137:21",
    },
    "without switches": {
        "switch": {"nos": [{"port": 3}], "host": SWITCH4}, "pib_network": "10.21.0", "eth_local_netmask": 24,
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


def _set(text: str, name: str) -> list:
    """The elements of a named set of table inet filter, each an address or a network, as networks."""
    start = text.index(f"set {name} {{", text.index("table inet filter {"))
    body = text[start:text.index("}", text.index("{", start) + 1) + 1]
    found = re.search(r"elements = \{([^}]*)\}", body)
    return [ipaddress.ip_network(e.strip()) for e in found[1].split(",")] if found else []


def _ports(text: str) -> list[range]:
    return [range(int(a), int(b or a) + 1) for a, b in re.findall(r"(\d+)(?:-(\d+))?", text)]


def _verdict(text: str, *, iif: str, oif: str, saddr: str, daddr: str, ct: str = "new", dnat: bool = False,
             proto: str = "tcp", dport: int = 443, chain: str = "forward") -> str | None:
    """What the chain does with one packet: the first rule that matches and decides, None at the end of a chain
    without a policy (back to the caller). A rule that only logs decides nothing; a rate limit is taken as not
    reached. A rule this cannot read fails the test."""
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
            elif m := re.match(r"meta l4proto (\w+) ", rest):
                matched &= proto == m[1]
            elif m := re.match(r"meta nfproto (ipv4|ipv6) ", rest):
                matched &= m[1] == f"ipv{source.version}"
            elif m := re.match(r"(tcp|udp) dport (?:\{([^}]*)\}|(\S+)) ", rest):
                matched &= proto == m[1] and any(dport in r for r in _ports(m[2] or m[3]))
            elif m := re.match(r"(ip6?) ([sd])addr @(\w+) ", rest):
                members = _set(text, m[3])
                assert all(n.version == (6 if m[1] == "ip6" else 4) for n in members), f"wrong family: {rule}"
                matched &= (6 if m[1] == "ip6" else 4) == source.version and any(
                    (source if m[2] == "s" else destination) in n for n in members)
            elif m := re.match(r"(ip6?) ([sd])addr (!= )?(\S+) ", rest):
                network = ipaddress.ip_network(m[4], strict=False)
                assert network.version == (6 if m[1] == "ip6" else 4), f"wrong family: {rule}"
                if network.version != source.version:
                    matched = False
                else:
                    inside = (source if m[2] == "s" else destination) in network
                    matched &= inside != bool(m[3])
            elif not (m := re.match(r"counter |limit rate \S+ (?:burst \d+ packets )?", rest)):
                break
            rest = rest[m.end():]
        if re.fullmatch(r'log prefix "[^"]*"', rest):
            continue
        if jump := re.fullmatch(r"(jump|goto) (\w+)", rest):
            if not matched:
                continue
            verdict = _verdict(text, iif=iif, oif=oif, saddr=saddr, daddr=daddr, ct=ct, dnat=dnat, proto=proto,
                               dport=dport, chain=jump[2])
            if verdict or jump[1] == "goto":  # a goto does not come back to this chain
                return verdict
            continue
        rest = re.sub(r"^reject with tcp reset$", "reject", rest)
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


# The cases by name, one per line, for both forms unless a form is given: (name, form or None, iif, oif, saddr,
# daddr, ct state, DNATed, wanted verdict). "board" stands for the interface and address of the board on that form.
# A new case is one more line here.
CASES = [
    ("a board to the internet", None, "board", "eth-uplink", "board", "8.8.8.8", "new", False, "accept"),
    ("a board to the router's private link address", None, "board", "eth-uplink", "board", "10.99.21.1", "new",
     False, "reject"),
    ("a board to another private network", None, "board", "eth-uplink", "board", "10.1.5.11", "new", False, "reject"),
    ("a board to a CGNAT address", None, "board", "eth-uplink", "board", "100.64.0.1", "new", False, "reject"),
    ("a board's IPv6 to the internet", "with switches", "board", "eth-uplink", "board", "2606:4700::1111", "new",
     False, "accept"),
    ("a board's IPv6 to a unique-local address", "with switches", "board", "eth-uplink", "board", "fd00::1", "new",
     False, "reject"),
    ("a board to private IPv4 through NAT64", "with switches", "board", "eth-uplink", "board", "64:ff9b::a00:1",
     "new", False, "reject"),
    ("a board to private IPv4 through 6to4", "with switches", "board", "eth-uplink", "board", "2002:c0a8:101::1",
     "new", False, "reject"),
    ("a board to public IPv4 through NAT64", "with switches", "board", "eth-uplink", "board", "64:ff9b::808:808",
     "new", False, "accept"),
    ("a NAT64 source of private IPv4 to a board's forwarded port", "with switches", "eth-uplink", "board",
     "64:ff9b::a00:1", "board", "new", True, "drop"),
    ("a spoofed source out", None, "board", "eth-uplink", "192.168.7.7", "8.8.8.8", "new", False, "drop"),
    ("the internet to a board's forwarded port", None, "eth-uplink", "board", "8.8.8.8", "board", "new", True,
     "accept"),
    ("a private source to a board's forwarded port", None, "eth-uplink", "board", "10.1.10.1", "board", "new", True,
     "drop"),
    ("a CGNAT source to a board's forwarded port", None, "eth-uplink", "board", "100.64.0.1", "board", "new", True,
     "drop"),
    ("the router's ICMP error about a board's connection", None, "eth-uplink", "board", "10.99.21.1", "board",
     "related", False, "accept"),
    ("an ICMPv6 error from a link-local source", "with switches", "eth-uplink", "board", "fe80::1", "board", "related",
     False, "accept"),
    ("a reply to a board from the internet", None, "eth-uplink", "board", "8.8.8.8", "board", "established", False,
     "accept"),
    ("a new IPv6 packet from a link-local source to a board", "with switches", "eth-uplink", "board", "fe80::1",
     "board", "new", False, "drop"),
]


@pytest.mark.parametrize("form, name, only, iif, oif, saddr, daddr, ct, dnat, want",
                         [(form, *case) for case in CASES for form in FORMS if case[1] in (None, form)],
                         ids=[f"{form}: {case[0]}" for case in CASES for form in FORMS if case[1] in (None, form)])
def test_the_case_table(form, name, only, iif, oif, saddr, daddr, ct, dnat, want):
    v4, v6 = BOARD[form]
    board_interface = BOARD_INTERFACES[form][0]
    other = daddr if saddr == "board" else saddr
    board = v6 if ":" in other else v4
    iif, oif = (board_interface if x == "board" else x for x in (iif, oif))
    saddr, daddr = (board if x == "board" else x for x in (saddr, daddr))
    assert _verdict(_render(form), iif=iif, oif=oif, saddr=saddr, daddr=daddr, ct=ct, dnat=dnat) == want


@pytest.mark.parametrize("form", FORMS)
def test_a_refusal_answers_at_once_tcp_with_a_reset(form):
    """Every refusal of a private destination or a switch goes to boards_refuse: TCP gets a reset, which nothing
    holds back, anything else the ICMP error of a plain reject."""
    text = _render(form)
    assert _chain(text, "boards_refuse") == ["meta l4proto tcp reject with tcp reset", "reject"]
    for name in ("boards_to_uplink", "boards_blocked"):
        refusals = [r for r in _chain(text, name) if " daddr " in r and "!=" not in r and not r.endswith("return")
                    and "log prefix" not in r]
        assert refusals and all(r.endswith("counter goto boards_refuse") for r in refusals), name
    for proto in ("tcp", "udp", "icmp"):
        assert _out(form, BOARD_INTERFACES[form][0], "10.1.2.3", text=text, proto=proto, dport=53) == "reject", proto


@pytest.mark.parametrize("form", FORMS)
def test_the_gateways_own_traffic_is_outside_the_rule(form):
    text = _render(form)
    # the output chain holds only the web terminal's own jump (roles/wssh), nothing of these rules
    assert _chain(text, "output") == ["type filter hook output priority 0", "meta skuid 997 jump web_terminal"]
    for name in ("input", "internal_networks", "custom_rules", "output"):
        assert not any("boards_to_uplink" in r or "uplink_to_boards" in r for r in _chain(text, name)), name
    for network in DEFAULTS["firewall_private_networks"]:
        assert all(network not in r for r in _chain(text, "input")), network


@pytest.mark.parametrize("form", FORMS)
def test_the_rules_are_in_order_and_every_refusal_counts(form):
    text = _render(form)
    rules = _chain(text, "forward")
    assert rules[1] == "ct state established,related counter accept"
    assert re.fullmatch(r'iifname (\{[^}]*\}|"[^"]*") oifname "eth-uplink" jump boards_to_uplink', rules[2])
    assert re.fullmatch(r'iifname "eth-uplink" oifname (\{[^}]*\}|"[^"]*") jump uplink_to_boards', rules[3])
    # the block list for every output interface, before any other accept (ct status dnat included)
    assert re.fullmatch(r'iifname (\{[^}]*\}|"[^"]*") jump boards_blocked', rules[4])
    assert not any(" accept" in r for r in rules[2:5])
    private = _filters("firewall_networks")["firewall_with_ipv4_forms"](DEFAULTS["firewall_private_networks"])
    for name, kind, verdict in (("boards_to_uplink", "daddr", "goto boards_refuse"),
                                ("uplink_to_boards", "saddr", "drop")):
        found = [r for r in _chain(text, name) if re.fullmatch(rf"ip6? {kind} [^!\s]\S* counter {verdict}", r)]
        assert len(found) == len(private), name


NFT = shutil.which("nft", path=f"{os.environ['PATH']}:/usr/sbin:/sbin")
needs_nft = pytest.mark.skipif(
    NFT is None, reason="NFT IS NOT INSTALLED: the rendered rules are not checked by nft (apt install nftables)")


def _in_namespace(script: str, tmp_path: Path) -> subprocess.CompletedProcess:
    """Run a shell script as root of a user and network namespace of its own: nft works there without privilege,
    and nothing it loads reaches this machine's own rules."""
    return subprocess.run(["unshare", "--user", "--map-root-user", "--net", "sh", "-euc", script, "sh", NFT],
                          cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True)


@pytest.mark.parametrize("form", FORMS)
def test_flush_ruleset_is_a_line_of_its_own(form):
    assert "flush ruleset" in _render(form).splitlines()


@needs_nft
@pytest.mark.parametrize("form", FORMS)
def test_nft_accepts_the_rendered_rules(tmp_path, form):
    (tmp_path / "rules.nft").write_text(_render(form))
    result = _in_namespace('"$1" -c -f rules.nft', tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def _loaded(tmp_path: Path, text: str) -> None:
    """Load the rules into nft in a namespace and write each chain and set verify reads as nft lists it."""
    (tmp_path / "rules.nft").write_text(text)
    chains = ("forward", "boards_to_uplink", "uplink_to_boards", "boards_blocked", "boards_refuse")
    sets = ("fleet_switches4", "fleet_switches6")
    script = '"$1" -f rules.nft\n' + "".join(
        [f'"$1" list chain inet filter {n} > {n}\n' for n in chains] + [f'"$1" list set inet filter {n} > {n}\n' for n in sets])
    result = _in_namespace(script, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def _run_verify(tmp_path: Path, form: str, text: str | None = None, loaded: bool = True,
                variables: dict | None = None) -> tuple[int, str]:
    """Run verify's tasks from "Get the loaded forward chain" on, with a stand-in for nft that prints the chains
    as the real nft listed them after loading these rules (the role's own unless text says otherwise). A chain
    nft did not list is missing, as on a gateway that was not converged."""
    tasks = yaml.safe_load((ROLE / "tasks/verify/main.yml").read_text())
    names = [t["name"] for t in tasks]
    first = names.index("Get the loaded forward chain")
    # these checks end where the web terminal's begin (tests/test_web_terminal_verify.py runs those)
    last = names.index("Get the output chain")
    if loaded:
        _loaded(tmp_path, _render(form) if text is None else text)
    nft = tmp_path / "nft"
    nft.write_text(f'#!/bin/sh\n[ "$1 $3 $4" = "list inet filter" ] && [ -s "{tmp_path}/$5" ] && '
                   f'exec cat "{tmp_path}/$5"\necho "Error: No such file or directory" >&2\nexit 1\n')
    nft.chmod(0o755)
    playbook = tmp_path / "play.yml"
    playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False,
                                         "vars": {**DEFAULTS, **COMMON, **(variables or FORMS[form])},
                                         "tasks": tasks[first:last]}]))
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", ANSIBLE_CONFIG=str(tmp_path / "ansible.cfg"),
               ANSIBLE_NOCOLOR="1", ANSIBLE_FILTER_PLUGINS=str(REPO / "ansible/filter_plugins"),
               ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default", ANSIBLE_LOCALHOST_WARNING="False",
               ANSIBLE_INVENTORY_UNPARSED_WARNING="False")
    result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(playbook)], env=env, cwd=tmp_path,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def _edit(form: str, chain: str, old: str, new: str) -> str:
    """The role's rules with one line of one chain changed (removed when new is empty)."""
    text = _render(form)
    start = text.index(f"chain {chain} {{")
    end = text.index("\n  }\n", start)
    body = text[start:end]
    assert body.count(old) == 1, (chain, old)
    return text[:start] + body.replace(old, new) + text[end:]


@needs_nft
@pytest.mark.parametrize("form", FORMS)
def test_verify_accepts_the_rules_the_role_writes(tmp_path, form):
    rc, output = _run_verify(tmp_path, form)
    assert rc == 0, output


@needs_nft
@pytest.mark.parametrize("form", FORMS)
def test_verify_refuses_a_misplaced_jump(tmp_path, form):
    text = _render(form)
    rules = _chain(text, "forward")
    to_uplink, from_uplink, blocked = (next(f"    {r};\n" for r in rules if r.endswith(f"jump {n}"))
                                       for n in ("boards_to_uplink", "uplink_to_boards", "boards_blocked"))
    established = "    ct state established,related counter accept;\n"
    assert text.count(established) == 1 and text.count(to_uplink + from_uplink) == 1
    for wrong in (text.replace(established, established + "    ct status dnat counter accept;\n"),
                  text.replace(to_uplink, ""), text.replace(from_uplink, ""), text.replace(blocked, ""),
                  text.replace(from_uplink + blocked, blocked + from_uplink),
                  text.replace(to_uplink + from_uplink, from_uplink + to_uplink)):
        assert wrong != text
        rc, output = _run_verify(tmp_path, form, wrong)
        assert rc != 0 and "directly after its `ct state established,related` accept" in output, output


LAST4, LAST6 = (next(n for n in reversed(DEFAULTS["firewall_private_networks"]) if (":" in n) == v6)
                for v6 in (False, True))
# What a change to one rule of a loaded chain must make verify say. (form or None for both, chain, the rule as
# the template writes it, what replaces it, what verify reports.)
VERIFY_CASES = [
    (None, "boards_to_uplink", f"ip daddr {LAST4} counter goto boards_refuse;", "", f"missing: ip daddr {LAST4} counter goto boards_refuse"),
    (None, "uplink_to_boards", f"ip saddr {LAST4} counter drop;", "", f"missing: ip saddr {LAST4} counter drop"),
    ("with switches", "boards_to_uplink", f"ip6 daddr {LAST6} counter goto boards_refuse;", "",
     f"missing: ip6 daddr {LAST6} counter goto boards_refuse"),
    # the direction
    (None, "boards_to_uplink", "ip daddr 10.0.0.0/8 counter goto boards_refuse;", "ip saddr 10.0.0.0/8 counter goto boards_refuse;",
     "not expected: ip saddr 10.0.0.0/8 counter goto boards_refuse"),
    (None, "uplink_to_boards", "ip saddr 10.0.0.0/8 counter drop;", "ip daddr 10.0.0.0/8 counter drop;",
     "not expected: ip daddr 10.0.0.0/8 counter drop"),
    # the verdict and the counter
    (None, "boards_to_uplink", "ip daddr 10.0.0.0/8 counter goto boards_refuse;", "ip daddr 10.0.0.0/8 counter accept;",
     "not expected: ip daddr 10.0.0.0/8 counter accept"),
    (None, "uplink_to_boards", "ip saddr 10.0.0.0/8 counter drop;", "ip saddr 10.0.0.0/8 counter accept;",
     "not expected: ip saddr 10.0.0.0/8 counter accept"),
    (None, "boards_to_uplink", "ip daddr 10.0.0.0/8 counter goto boards_refuse;", "ip daddr 10.0.0.0/8 reject;",
     "not expected: ip daddr 10.0.0.0/8 reject"),
    # the source and destination checks
    ("with switches", "boards_to_uplink", "ip saddr != 10.21.0.0/16 counter drop;", "",
     "missing: ip saddr != 10.21.0.0/16 counter drop"),
    ("with switches", "uplink_to_boards", "ip6 daddr != 2001:db8:a137:2100::/56 counter drop;", "",
     "missing: ip6 daddr != 2001:db8:a137:2100::/56 counter drop"),
    ("with switches", "boards_to_uplink", "ip saddr != 10.21.0.0/16 counter drop;",
     "ip saddr != 10.0.0.0/8 counter drop;", "not expected: ip saddr != 10.0.0.0/8 counter drop"),
    ("without switches", "boards_to_uplink", "ip saddr != 10.21.0.1/24 counter drop;", "",
     "missing: ip saddr != 10.21.0.0/24 counter drop"),
    # the legacy form's IPv6 drop
    ("without switches", "boards_to_uplink", "meta nfproto ipv6 counter drop;", "",
     "missing: meta nfproto ipv6 counter drop"),
    ("without switches", "uplink_to_boards", "meta nfproto ipv6 counter drop;", "",
     "missing: meta nfproto ipv6 counter drop"),
    # the returns of the reachable blocks
    (None, "boards_to_uplink", "ip daddr 192.0.0.9/32 return;", "", "missing: ip daddr 192.0.0.9/32 return"),
    (None, "uplink_to_boards", "ip saddr 192.0.0.10/32 return;", "ip saddr 192.0.0.10/32 counter drop;",
     "missing: ip saddr 192.0.0.10/32 return"),
    # a derived NAT64 form
    (None, "boards_to_uplink", "ip6 daddr 64:ff9b::a00:0/104 counter goto boards_refuse;", "",
     "missing: ip6 daddr 64:ff9b::a00:0/104 counter goto boards_refuse"),
    # the block list: the switches, each kind of port, the log of each, the reset
    (None, "boards_blocked", "ip daddr @fleet_switches4 counter goto boards_refuse;", "",
     "missing: ip daddr @fleet_switches4 counter goto boards_refuse"),
    (None, "boards_blocked", "ip6 daddr @fleet_switches6 counter goto boards_refuse;", "ip6 daddr @fleet_switches6 counter accept;",
     "missing: ip6 daddr @fleet_switches6 counter goto boards_refuse"),
    # the refusal itself: TCP with a reset, anything else with an ICMP error
    (None, "boards_refuse", "meta l4proto tcp reject with tcp reset;", "", "it has ['reject']"),
    (None, "boards_refuse", "meta l4proto tcp reject with tcp reset;", "meta l4proto tcp reject;",
     "it has ['meta l4proto tcp reject', 'reject']"),
    (None, "boards_blocked", "tcp dport { 25, 465, 587, 2525 } counter reject with tcp reset;",
     "tcp dport { 25, 465, 587 } counter reject with tcp reset;",
     "missing: tcp dport { 25, 465, 587, 2525 } counter reject with tcp reset"),
    (None, "boards_blocked", 'tcp dport { 194, 994, 6660-6669, 6697, 7000, 7070, 9999 } limit rate 10/minute log prefix "fpgas-board-irc ";',
     "", 'missing: tcp dport { 194, 994, 6660-6669, 6697, 7000, 7070, 9999 } limit rate 10/minute log prefix "fpgas-board-irc "'),
    (None, "boards_blocked", "tcp dport { 194, 994, 6660-6669, 6697, 7000, 7070, 9999 } counter reject with tcp reset;",
     "tcp dport { 194, 994, 6660-6669, 6697, 7000, 7070, 9999 } counter drop;",
     "not expected: tcp dport { 194, 994, 6660-6669, 6697, 7000, 7070, 9999 } counter drop"),
]


@needs_nft
@pytest.mark.parametrize("form", FORMS)
def test_verify_says_which_switch_address_is_not_loaded(tmp_path, form):
    """The set the role loaded lacks an address the inventory names (a switch added since the converge)."""
    switch = {**FORMS[form]["switch"], "host": "100.128.9.9"}
    changed = dict(FORMS[form], switch=switch)
    _loaded(tmp_path, _render(form))
    rc, output = _run_verify(tmp_path, form, loaded=False, variables=changed)
    assert rc != 0 and "The loaded set fleet_switches4" in output and "missing: 100.128.9.9" in output, output


@needs_nft
@pytest.mark.parametrize("form, chain, old, new, said",
                         [(form, *case[1:]) for case in VERIFY_CASES for form in FORMS if case[0] in (None, form)],
                         ids=[f"{form}: {case[1]}: {case[2]} -> {case[3] or 'removed'}"
                              for case in VERIFY_CASES for form in FORMS if case[0] in (None, form)])
def test_verify_says_what_differs(tmp_path, form, chain, old, new, said):
    rc, output = _run_verify(tmp_path, form, _edit(form, chain, old, new))
    assert rc != 0 and f"The loaded chain {chain} differs from the rules the role writes" in output, output
    assert said in output, output


@needs_nft
@pytest.mark.parametrize("form", FORMS)
def test_verify_refuses_rules_out_of_order(tmp_path, form):
    """A return after the refusal that covers it no longer returns."""
    text = _edit(form, "boards_to_uplink", "ip daddr 192.0.0.9/32 return;\n", "").replace(
        "    ip daddr 192.0.0.0/24 counter goto boards_refuse;\n",
        "    ip daddr 192.0.0.0/24 counter goto boards_refuse;\n    ip daddr 192.0.0.9/32 return;\n", 1)
    rc, output = _run_verify(tmp_path, form, text)
    assert rc != 0 and "the rules are out of order" in output, output


@pytest.mark.parametrize("form", FORMS)
def test_verify_on_a_gateway_not_converged_says_so(tmp_path, form):
    """No chain loaded at all: verify names the cause instead of failing on nft's own error."""
    rc, output = _run_verify(tmp_path, form, loaded=False)
    assert rc != 0 and "Converge this gateway with the firewall role first" in output, output
    assert "Error: No such file or directory" in output, output


def test_verify_reads_addresses_as_nft_lists_them():
    """nft leaves /32 (IPv4) and /128 off and writes the IPv4 of ::ffff:0:0/96 in dotted form; a /32 written in
    full is the same network."""
    problems = _filters("firewall_networks")["firewall_chain_problems"]
    listed = ["table inet filter {", "\tchain boards_to_uplink {",
              "\t\tip saddr != 10.21.0.0/16 counter packets 0 bytes 0 drop",
              "\t\tmeta nfproto ipv6 counter packets 5 bytes 400 drop",
              "\t\tip daddr 192.0.0.9 return",
              "\t\tip6 daddr 2001:1::1 return",
              "\t\tip daddr 192.88.99.2 counter packets 0 bytes 0 goto boards_refuse",
              "\t\tip6 daddr ::ffff:0.0.0.0/96 counter packets 0 bytes 0 goto boards_refuse",
              "\t}", "}"]
    assert problems(listed, "boards_to_uplink", "10.21.0.7/16", "", ["192.88.99.2/32", "::ffff:0:0/96"],
                    ["192.0.0.9/32", "2001:1::1/128"]) == []
    assert problems(listed + ["\t\tip daddr 8.8.8.8 counter packets 0 bytes 0 log"], "boards_to_uplink",
                    "10.21.0.0/16", "", ["192.88.99.2/32", "::ffff:0:0/96"], ["192.0.0.9/32", "2001:1::1/128"]) == [
        "a rule verify cannot read: ip daddr 8.8.8.8 counter packets 0 bytes 0 log"]


def _vault(loader, node):
    return "a stand-in for a vaulted value"


def _site(host_vars: str, **missing) -> tuple[dict, str]:
    """A site's own variables (host_vars, vaulted values stood in for, `missing` for what its host_vars do not
    name) and the rules rendered from them."""
    loader = type("Loader", (yaml.SafeLoader,), {})
    loader.add_constructor("!vault", _vault)
    host = yaml.load((REPO / "ansible/inventory/host_vars" / host_vars).read_text(), Loader=loader)
    group = yaml.safe_load((REPO / "ansible/inventory/group_vars/all/all.yml").read_text())
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(ROLE / "templates"), undefined=jinja2.StrictUndefined,
                             trim_blocks=True, keep_trailing_newline=True)
    env.filters.update(_filters("port_vlans"))
    env.filters.update(_filters("firewall_networks"))
    site = {**DEFAULTS, "ansible_managed": "test", "firewall_web_terminal_user": COMMON["firewall_web_terminal_user"],
            **missing, **group, **host}
    return site, env.get_template("nftables.conf.j2").render(site)


def test_welland_as_its_host_vars_say():
    """The per-port form with welland's own numbering: its uplink is numbered from a private network, and the
    router's private link address is the next one."""
    host, text = _site("fpgas.online.yml")
    assert "switches" in host
    assert ipaddress.ip_address(host["eth_uplink_static_address"]) in ipaddress.ip_network("10.0.0.0/8")
    ports = _filters("port_vlans")["port_vlan_map"](host["switches"], host["pib_network"], host["pib_network6_base"])
    router = host["eth_uplink_static_gateway"]
    uplink = host["eth_uplink"]
    assert ports
    for port in (ports[0], ports[-1]):
        for iif in (port["iface"], host["eth_local"]):
            for board, public, private in ((port["ip4"], "8.8.8.8", router), (port["ip6"], "2606:4700::1111", "fd00::1")):
                assert _verdict(text, iif=iif, oif=uplink, saddr=board, daddr=public) == "accept"
                assert _verdict(text, iif=iif, oif=uplink, saddr=board, daddr=private) == "reject"
                assert _verdict(text, iif=iif, oif=uplink, saddr=board, daddr=private, ct="related") == "accept"
                assert _verdict(text, iif=uplink, oif=iif, saddr=private, daddr=board, ct="related") == "accept"
                assert _verdict(text, iif=uplink, oif=iif, saddr=public, daddr=board, dnat=True) == "accept"
                assert _verdict(text, iif=uplink, oif=iif, saddr=private, daddr=board, dnat=True) == "drop"
                for dport in (25, 6667):
                    assert _verdict(text, iif=iif, oif=uplink, saddr=board, daddr=public, dport=dport) == "reject"


# The switches' own addresses at welland are inside the management networks, so the sets hold the networks only.
WELLAND4 = ["10.1.5.0/24", "10.21.0.200"]
WELLAND6 = ["2404:e80:a137:105::/64"]


@pytest.mark.parametrize("host_vars, form, switches4, switches6", [
    ("fpgas.online.yml", "with switches", WELLAND4, WELLAND6),
    ("ps1.fpgas.online.yml", "without switches", ["10.21.0.200"], []),
], ids=["welland", "ps1"])
def test_the_switch_set_is_every_address_the_site_names(host_vars, form, switches4, switches6):
    """welland: the management network in each family, each switch's address in each family, and the older
    switch block's address on eth-local; ps1: its switch on the boards' own flat network, no management network
    (optional there). Every one, and an address of the network no switch has yet, is refused to a board's ssh,
    http, https, telnet and SNMP, whatever the output interface."""
    # ps1's host_vars do not name eth_local; the interface is eth-local there too
    host, text = _site(host_vars, eth_local="eth-local")
    assert ("switches" in host) == (form == "with switches")
    assert _set(text, "fleet_switches4") == [ipaddress.ip_network(a) for a in switches4]
    assert _set(text, "fleet_switches6") == [ipaddress.ip_network(a) for a in switches6]
    # each listed address, and for a network one of its addresses that no switch has
    switches = [str(n[-2] if n.num_addresses > 2 else n[0]) for n in map(ipaddress.ip_network, switches4 + switches6)]
    if form == "with switches":
        board, interfaces = f"{host['pib_network']}.1.1", ["v2101", host["eth_local"]]
    else:
        board, interfaces = f"{host['pib_network']}.103", [host["eth_local"]]
    for address in switches:
        boards = board if ":" not in address else f"{host['pib_network6_base']}01::1"
        for iif in interfaces:
            for oif in (host["eth_uplink"], host["eth_local"], "v2102"):
                for proto, dport in (("tcp", 22), ("tcp", 80), ("tcp", 443), ("tcp", 23), ("udp", 161)):
                    assert _verdict(text, iif=iif, oif=oif, saddr=boards, daddr=address, proto=proto,
                                    dport=dport) == "reject", (address, iif, oif, dport)


SMTP = [25, 465, 587, 2525]
IRC = [194, 994, *range(6660, 6670), 6697, 7000, 7070, 9999]
OPEN = [22, 80, 443, 24, 26, 193, 195, 993, 995, 2524, 2526, 6659, 6670, 6696, 6698, 6999, 7001, 7069, 7071,
        8000, 8001, 8002, 9998, 10000]


def test_the_ports_are_tims_list():
    blocks = {b["kind"]: [n for p in b["ports"] for r in _ports(str(p)) for n in r]
              for b in DEFAULTS["firewall_board_blocked_ports"]}
    assert blocks == {"smtp": SMTP, "irc": IRC}


@pytest.mark.parametrize("form, iif, daddr", [(form, iif, daddr) for form, iif in FORM_AND_INTERFACE
                                                for daddr in _families(form, ["8.8.8.8", "2606:4700::1111"])])
def test_mail_and_irc_are_refused_and_the_rest_passes(form, iif, daddr):
    """Every blocked TCP port, to a public address in each family the boards have (the form without board IPv6
    lets none cross at all); the ports beside them, ssh, http and https pass, and so does UDP on a blocked number."""
    text = _render(form)
    for dport in SMTP + IRC:
        assert _out(form, iif, daddr, text=text, dport=dport) == "reject", dport
    for dport in OPEN:
        assert _out(form, iif, daddr, text=text, dport=dport) == "accept", dport
    assert _out(form, iif, daddr, text=text, proto="udp", dport=25) == "accept"


@pytest.mark.parametrize("form, iif", FORM_AND_INTERFACE)
def test_the_switches_are_refused_whatever_the_output_interface(form, iif):
    """The test's switches sit at addresses no private-network rule covers (SWITCH4, SWITCH6), and on eth-local's
    side (10.21.0.200): the set alone refuses them, on every port, ssh, http and https included."""
    text = _render(form)
    v4, v6 = BOARD[form]
    # and an address of the management networks that no switch has yet
    targets = ([(v4, "10.1.5.23"), (v6, SWITCH6), (v4, "10.21.0.200"), (v4, "10.1.5.99"),
                (v6, "2620:4f:8000:105::99")] if v6 else [(v4, SWITCH4)])
    for board, switch in targets:
        for oif in ("eth-uplink", "eth-local", "v2102"):
            for proto, dport in (("tcp", 22), ("tcp", 80), ("tcp", 443), ("tcp", 23), ("udp", 161)):
                assert _verdict(text, iif=iif, oif=oif, saddr=board, daddr=switch, proto=proto,
                                dport=dport) == "reject", (switch, oif, dport)
    # the next address: no switch, so the internet's
    assert _out(form, iif, "2620:4f:8000::5:24" if v6 else "100.128.5.24", text=text) == "accept"


def test_the_per_port_form_needs_the_management_networks():
    form = dict(FORMS["with switches"])
    del form["switch_management_networks"]
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(ROLE / "templates"), undefined=jinja2.StrictUndefined,
                             trim_blocks=True, keep_trailing_newline=True)
    env.filters.update(_filters("port_vlans"))
    env.filters.update(_filters("firewall_networks"))
    with pytest.raises(jinja2.exceptions.UndefinedError, match="switch_management_networks"):
        env.get_template("nftables.conf.j2").render({**DEFAULTS, **COMMON, **form})
    tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
    assert any("switch_management_networks is defined" in str(t.get("ansible.builtin.assert", {}).get("that"))
               and t.get("when") == "switches is defined" for t in tasks)


def test_the_legacy_form_takes_management_networks_when_named():
    text = _render("without switches", switch_management_networks=["100.128.7.0/24"])
    assert _set(text, "fleet_switches4") == [ipaddress.ip_network("100.128.7.0/24"), ipaddress.ip_network(SWITCH4)]
    assert _out("without switches", "eth-local", "100.128.7.9", text=text, dport=80) == "reject"


def test_a_switch_named_by_a_hostname_fails_the_render():
    with pytest.raises(ValueError, match="not an IP one: 'switch.example'"):
        _render("with switches", switch={"host": "switch.example"})
