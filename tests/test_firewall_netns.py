"""Real packets through the firewall's rendered per-port rules, IPv4 and IPv6, in network namespaces.

tests/firewall_netns.py builds a gateway with the interfaces the template expects (eth-uplink, eth-local, v2101),
a board behind v2101, a local side on eth-local and an uplink side standing for the router and everything beyond
it, loads the rules rendered from an inventory, and tries each case. Each case runs twice: with the rules as
rendered, and as a control with the forward chain's three jumps to the boards' chains taken out. A refusal must come
from the rules, so the control must not refuse the same way.

It needs no privilege: everything runs as root of a user, network and mount namespace of its own (`unshare -r -n
-m`). It is skipped, loudly, only where that or nft is missing; the CI job installs nft and allows it.

These tests fail if, with welland's host_vars or the test inventory's, in either family:
  - a board cannot reach tcp 22, 80 or 443 of the internet, or a forwarded port is not reached from a public source;
  - a board reaches mail or IRC ports, a fleet switch (a listed address, any other address of the management
    networks, or a switch on eth-local's side), a unique-local or 10.x address beyond the uplink, or the router's
    private link address; or such a refusal is not at once (within a second) or not counted; a refused UDP
    datagram is not answered by an ICMP error, or a board's UDP to the internet is not answered;
  - a private source beyond the uplink reaches a board's forwarded port;
  - the gateway's own connections to a private or a switch address stop working;
  - an ICMP error (IPv4 fragmentation needed, ICMPv6 packet too big) from the router's private link address about a
    board's connection does not reach the board.
"""

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

from tests.test_firewall_private_networks import DEFAULTS, NFT, REPO, ROLE, _filters, _vault

HELPER = Path(__file__).with_name("firewall_netns.py")
# Test-only stand-ins for the internet, outside every special-purpose block (the private list).
PUBLIC4, PUBLIC6 = "203.0.114.80", "2a0f:fff0:0:2::80"
STAND_IN_UPLINK6 = ("2a0f:fff0:0:1::2/64", "2a0f:fff0:0:1::1")
TEN, ULA, ROUTER_ULA, LINK_LOCAL = "10.20.30.40", "fd00::1", "fd00:99::1", "fe80::99"
SITES = {
    "welland": ("ansible/inventory", "fpgas.online.yml"),
    "test inventory": ("tests/inventory", "test-vm.yml"),
}


def _usable() -> str:
    """Why the test cannot run here, or ''."""
    if NFT is None:
        return "NFT IS NOT INSTALLED: no real packets go through the rules (apt install nftables)"
    if shutil.which("ip", path=f"{os.environ['PATH']}:/usr/sbin:/sbin") is None:
        return "IP (iproute2) IS NOT INSTALLED: no namespaces for the rules"
    probe = subprocess.run(["unshare", "-r", "-n", "-m", "true"], capture_output=True, text=True)
    if probe.returncode:
        return f"UNPRIVILEGED USER NAMESPACES ARE NOT ALLOWED HERE: {probe.stderr.strip()}"
    return ""


WHY_NOT = _usable()


def _vars(site: str) -> dict:
    inventory, host_vars = SITES[site]
    loader = type("Loader", (yaml.SafeLoader,), {})
    loader.add_constructor("!vault", _vault)
    host = yaml.load((REPO / inventory / "host_vars" / host_vars).read_text(), Loader=loader)
    group = yaml.safe_load((REPO / inventory / "group_vars/all/all.yml").read_text())
    # what the role registers at converge: the web terminal's user
    return {**DEFAULTS, "ansible_managed": "test", "firewall_web_terminal_user": {"name": "wssh", "uid": 997}, **group, **host}


def _render(variables: dict) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(ROLE / "templates"), undefined=jinja2.StrictUndefined,
                             trim_blocks=True, keep_trailing_newline=True)
    env.filters.update(_filters("port_vlans"))
    env.filters.update(_filters("firewall_networks"))
    return env.get_template("nftables.conf.j2").render(variables)


def _setup(site: str, tmp_path: Path) -> tuple[dict, dict]:
    """The namespaces' addresses and the cases, from the site's own variables; and the facts the asserts need."""
    v = _vars(site)
    assert "switches" in v, "the per-port form"
    port = _filters("port_vlans")["port_vlan_map"](v["switches"], v["pib_network"], v["pib_network6_base"])[0]
    board4, board6 = port["ip4"], port["ip6"]
    base6 = v["pib_network6_base"]
    gateway_board4 = str(ipaddress.ip_interface(f"{board4}/24").network.network_address + 254) + "/24"
    gateway_board6 = f"{base6}01::fe/64"
    uplink4 = v["eth_uplink_static_address"]
    router4 = v["eth_uplink_static_gateway"]
    uplink6, router6 = ((v["eth_uplink_static_address6"], v["eth_uplink_static_gateway6"])
                        if "eth_uplink_static_address6" in v else STAND_IN_UPLINK6)
    forwarded = f"{port['switch']}{port['port']:02d}22"
    gateway6 = f"{base6}00::1"
    forms = _filters("firewall_networks")["firewall_switch_addresses"]
    networks = v["switch_management_networks"]
    listed = [a for family in (4, 6) for a in forms(v["switches"], v.get("switch", {}), family)
              if "/" not in a and not ipaddress.ip_address(a).is_loopback]
    unlisted = [str(ipaddress.ip_network(n)[99]) for n in networks]
    beyond = [a for a in listed if a != v.get("switch", {}).get("host")]
    local_switch = v.get("switch", {}).get("host")
    with_forms = _filters("firewall_networks")["firewall_with_ipv4_forms"]

    def refused_by(address: str) -> str:
        """The counter that must rise for a board's packet to a switch address beyond the uplink: the private rule
        of boards_to_uplink when the address is in a private network (it comes first, as at welland's 10.1.5.x),
        else the switch set's rule of boards_blocked."""
        ip = ipaddress.ip_address(address)
        family = "ip6" if ip.version == 6 else "ip"
        if not any(ip in ipaddress.ip_network(n) for n in with_forms(v["firewall_private_exceptions"])):
            for n in with_forms(v["firewall_private_networks"]):
                if ip in ipaddress.ip_network(n):
                    return f"boards_to_uplink: {family} daddr {n}"
        return f"boards_blocked: {family} daddr @fleet_switches{ip.version}"

    text = _render(v)
    control = re.sub(r"\n[^\n]*jump (boards_to_uplink|uplink_to_boards|boards_blocked);", "", text)
    assert control.count("jump boards_") == 0 and text.count("jump boards_") == 2
    (tmp_path / "rules.nft").write_text(text)
    (tmp_path / "control.nft").write_text(control)

    tcp = []
    for family, public in (("4", PUBLIC4), ("6", PUBLIC6)):
        for p in (22, 80, 443):
            tcp.append((f"IPv{family}: a board to the internet, tcp {p}", "board", public, p, ""))
        for p in (25, 6667):
            tcp.append((f"IPv{family}: a board to the internet, tcp {p}", "board", public, p, ""))
    for a in beyond:
        tcp.append((f"IPv{6 if ':' in a else 4}: a board to a listed switch address {a}, counted by "
                    f"{refused_by(a)}", "board", a, 22, ""))
    for a in unlisted:
        tcp.append((f"IPv{6 if ':' in a else 4}: a board to an unlisted address {a} of the switches' management "
                    f"network, counted by {refused_by(a)}", "board", a, 443, ""))
    if local_switch:
        tcp.append((f"IPv4: a board to the switch on eth-local's side {local_switch}", "board", local_switch, 22, ""))
    tcp += [
        (f"IPv4: a board to a 10.x address beyond the uplink {TEN}", "board", TEN, 22, ""),
        (f"IPv4: a board to the router's private link address {router4}", "board", router4, 22, ""),
        (f"IPv6: a board to a unique-local address beyond the uplink {ULA}", "board", ULA, 22, ""),
        (f"IPv4: a board's UDP to a 10.x address beyond the uplink {TEN}", "board", TEN, 5353, "udp"),
        (f"IPv6: a board's UDP to a unique-local address beyond the uplink {ULA}", "board", ULA, 5353, "udp"),
        (f"IPv4: a board's UDP to the internet", "board", PUBLIC4, 5353, "udp"),
        (f"IPv6: a board's UDP to the internet", "board", PUBLIC6, 5353, "udp"),
        ("IPv6: a board to a link-local address of the uplink side", "board", f"{LINK_LOCAL}%eth0", 22, ""),
        (f"IPv4: a private source {router4} to a board's forwarded port", "uplink", uplink4, int(forwarded), router4),
        (f"IPv6: a private source {ROUTER_ULA} to a board's forwarded port", "uplink", gateway6, int(forwarded),
         ROUTER_ULA),
        ("IPv4: the internet to a board's forwarded port", "uplink", uplink4, int(forwarded), PUBLIC4),
        ("IPv6: the internet to a board's forwarded port", "uplink", gateway6, int(forwarded), PUBLIC6),
        (f"IPv4: the gateway's own connection to a private address {router4}", "gateway", router4, 22, ""),
        (f"IPv6: the gateway's own connection to a unique-local address {ULA}", "gateway", ULA, 22, ""),
    ]
    for a in beyond:
        tcp.append((f"IPv{6 if ':' in a else 4}: the gateway's own connection to a switch address {a}", "gateway", a,
                    22, ""))

    up_extra = [PUBLIC4, TEN, *[a for a in beyond + unlisted if ":" not in a]]
    up_extra6 = [PUBLIC6, ULA, ROUTER_ULA, *[a for a in beyond + unlisted if ":" in a]]
    setup = {
        "record": str(tmp_path / "peers"), "rules": str(tmp_path / "rules.nft"),
        "control": str(tmp_path / "control.nft"), "tcp": tcp,
        "gateway_uplink": [f"{uplink4}/{v['eth_uplink_static_netmask']}", uplink6],
        "gateway_local": [f"{v['eth_local_address']}/{v['eth_local_netmask']}", f"{gateway6}/64"],
        "gateway_board": [gateway_board4, gateway_board6],
        "gateway_routes": [router4, router6],
        "uplink_addresses": [f"{router4}/{v['eth_uplink_static_netmask']}", f"{router6}/{uplink6.split('/')[1]}",
                             f"{LINK_LOCAL}/64", *(f"{a}/32" for a in up_extra), *(f"{a}/128" for a in up_extra6)],
        "uplink_routes": [[f"{base6}00::/56", uplink6.split("/")[0]]],
        "board_addresses": [f"{board4}/24", f"{board6}/64"],
        "board_routes": [gateway_board4.split("/")[0], gateway_board6.split("/")[0]],
        "local_addresses": [f"{local_switch}/{v['eth_local_netmask']}"] if local_switch else [],
        "local_routes": [v["eth_local_address"]] if local_switch else [],
        "public4": PUBLIC4, "public6": PUBLIC6, "router_private4": router4, "router_private6": ROUTER_ULA,
        "uplink4": uplink4, "board4": board4, "board6": board6,
    }
    return setup, {"beyond": beyond, "unlisted": unlisted, "local_switch": local_switch, "router4": router4}


def _expected(name: str) -> tuple[str, str, str]:
    """(outcome with the rules, the counter that must rise or '', outcome of the control) for a case name."""
    if "UDP to the internet" in name:
        return "answered", "", "answered"
    if "UDP to" in name:
        # not TCP, so no reset: the ICMP error of a plain reject
        return "refused", "boards_to_uplink:", "answered"
    if "to the internet, tcp 25" in name:
        return "refused", "boards_blocked: tcp dport { 25,", "connected"
    if "to the internet, tcp 6667" in name:
        return "refused", "boards_blocked: tcp dport { 194,", "connected"
    if "to the internet, tcp" in name or "the internet to a board's forwarded port" in name or "gateway's own" in name:
        return "connected", "", "connected"
    if found := re.search(r", counted by (.+)$", name):
        return "refused", found[1], "connected"
    if "on eth-local's side" in name:
        # without the rules, the per-port form's policy drops it silently
        return "refused", "boards_blocked: ip daddr @fleet_switches4", "timeout"
    if "a link-local address" in name:
        return "not forwarded", "", "not forwarded"
    if "private source" in name:
        return "timeout", "uplink_to_boards:", "connected"
    # every other refusal: a private destination beyond the uplink
    return "refused", "boards_to_uplink:", "connected"


@pytest.mark.skipif(bool(WHY_NOT), reason=WHY_NOT or "-")
@pytest.mark.parametrize("site", SITES)
def test_real_packets_through_the_rules(tmp_path, site):
    setup, facts = _setup(site, tmp_path)
    (tmp_path / "setup.json").write_text(json.dumps(setup))
    env = dict(os.environ, PATH=f"{os.environ['PATH']}:/usr/sbin:/sbin", FIREWALL_NETNS_NFT=NFT)
    result = subprocess.run(["unshare", "-r", "-n", "-m", sys.executable, str(HELPER), "run",
                             str(tmp_path / "setup.json")], capture_output=True, text=True, env=env, cwd=REPO,
                            timeout=600)
    assert result.returncode == 0, result.stdout + result.stderr
    seen = json.loads(result.stdout.splitlines()[-1])
    problems = []
    for name, *_ in setup["tcp"]:
        want, counter, control = _expected(name)
        got, ctl = seen["rule"][name], seen["control"][name]
        outcome = "not forwarded" if got["outcome"] != "connected" and "link-local" in name else got["outcome"]
        ctl_outcome = "not forwarded" if ctl["outcome"] != "connected" and "link-local" in name else ctl["outcome"]
        if outcome != want:
            problems.append(f"{name}: {got} with the rules, wanted {want}")
        if want == "refused" and got["ms"] > 1000:
            problems.append(f"{name}: refused only after {got['ms']} ms")
        if want in ("refused", "timeout") and "link-local" not in name and not got["counted"]:
            problems.append(f"{name}: no counter of the boards' chains rose")
        if counter and not any(c.startswith(counter) for c in got["counted"]):
            problems.append(f"{name}: the counter {counter!r} did not rise: {got['counted']}")
        if ctl_outcome != control:
            problems.append(f"{name}: {ctl} without the boards' chains, wanted {control}")
    for name, got in seen["rule"].items():
        if name.startswith("ICMP"):
            if not got.get("caught"):
                problems.append(f"{name}: not caught by the board with the rules: {got}")
            if not seen["control"][name].get("caught"):
                problems.append(f"{name}: not caught by the board without the boards' chains: {seen['control'][name]}")
    assert not problems, "\n".join(problems)
    # what the cases covered, so a site whose inventory loses its switches does not pass on nothing
    assert facts["unlisted"] and facts["beyond"] and facts["local_switch"]
