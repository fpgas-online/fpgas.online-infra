"""The Pis' source addresses are trusted only on the Pis' interfaces (issue #377).

Chain `internal_networks` accepts everything from the Pis' addresses on input.
Without an interface match a machine above the gateway could send packets with
a Pi's source address and reach every port of the gateway. These tests fail if:
  - an accept in either form of internal_networks lacks an `iifname` match,
  - the per-port form trusts anything but eth_local and the per-port VLANs,
    or the legacy form anything but eth_local,
  - either form names the uplink,
  - the DNS rule for `firewall_dns_query_sources` stops being its own rule in
    chain input (it must not depend on internal_networks),
  - verify-server stops checking the loaded chain.
"""

from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TEMPLATE = REPO / "ansible/roles/firewall/templates/nftables.conf.j2"
VERIFY_SERVER = REPO / "ansible/verify-server.yml"


def _halves() -> tuple[str, str]:
    text = TEMPLATE.read_text()
    start = text.index("{% if switches is defined %}")
    middle = text.index("{% else %}", start)
    return text[start:middle], text[middle:]


def _chain(half: str, name: str) -> str:
    body = half.split(f"chain {name} {{")[1]
    return body.split("chain ")[0]


def _rules(chain: str) -> list[str]:
    return [line.strip() for line in chain.splitlines() if line.strip() and not line.strip().startswith(("#", "}"))]


def test_every_internal_networks_accept_matches_an_interface():
    for half in _halves():
        rules = _rules(_chain(half, "internal_networks"))
        assert rules, "internal_networks has no rules: has the template moved?"
        for rule in rules:
            assert rule.startswith("iifname "), f"internal_networks rule without an interface match: {rule}"
            assert "eth_uplink" not in rule, f"internal_networks trusts the uplink: {rule}"


def test_the_per_port_form_trusts_eth_local_and_the_vlans_only():
    per_port, _ = _halves()
    assert _rules(_chain(per_port, "internal_networks")) == [
        'iifname { "{{ eth_local }}", "v*" } ip saddr {{ pib_network }}.0.0/16 counter accept;'
    ]


def test_the_legacy_form_trusts_eth_local_only():
    _, legacy = _halves()
    assert _rules(_chain(legacy, "internal_networks")) == [
        'iifname "{{ eth_local }}" ip saddr {{ eth_local_address }}/{{ eth_local_netmask }} counter accept;'
    ]


def test_off_net_dns_sources_keep_their_own_rule_in_input():
    per_port, _ = _halves()
    chain = per_port.split("chain input {")[1].split("chain internal_networks")[0]
    assert "{% for src in firewall_dns_query_sources %}" in chain
    assert "ip saddr {{ src }} udp dport 53 counter accept;" in chain
    assert "ip saddr {{ src }} tcp dport 53 counter accept;" in chain
    assert chain.index("udp dport 53") < chain.index("jump internal_networks")


def test_verify_server_checks_the_loaded_chain():
    text = VERIFY_SERVER.read_text()
    assert "nft list chain inet filter internal_networks" in text
    assert "Assert every internal_networks accept is limited to the Pis' interfaces" in text



# The rendered rules, walked packet by packet with the walker of the board firewall's tests
# (tests/test_firewall_private_networks.py). Chain input accepts a few named services, jumps to
# internal_networks and custom_rules, and drops anything new that is left: so a packet with a Pi's source
# address reaches the gateway's other ports exactly when internal_networks accepts it.
import pytest  # noqa: E402

from tests import test_firewall_private_networks as walker  # noqa: E402

GATEWAY = "10.21.0.1"


@pytest.mark.parametrize("form", walker.FORMS)
def test_chain_input_drops_what_internal_networks_does_not_accept(form):
    rules = walker._chain(walker._render(form), "input")
    assert rules[-3:] == ["jump internal_networks", "jump custom_rules", "ct state invalid,new,untracked counter drop"]
    assert walker._chain(walker._render(form), "custom_rules") == []


@pytest.mark.parametrize("form", walker.FORMS)
@pytest.mark.parametrize("dport", [111, 2049, 8888])
def test_a_pis_source_address_from_the_uplink_is_not_accepted(form, dport):
    pi, _ = walker.BOARD[form]
    verdict = walker._verdict(walker._render(form), iif="eth-uplink", oif="", saddr=pi, daddr=GATEWAY, dport=dport,
                              chain="internal_networks")
    assert verdict is None, f"{pi} on the uplink to port {dport}: {verdict}"


@pytest.mark.parametrize("form, iif", walker.FORM_AND_INTERFACE)
@pytest.mark.parametrize("dport", [111, 2049, 8888])
def test_a_pi_on_its_own_interface_is_accepted(form, iif, dport):
    pi, _ = walker.BOARD[form]
    verdict = walker._verdict(walker._render(form), iif=iif, oif="", saddr=pi, daddr=GATEWAY, dport=dport,
                              chain="internal_networks")
    assert verdict == "accept", f"{pi} on {iif} to port {dport}: {verdict}"
