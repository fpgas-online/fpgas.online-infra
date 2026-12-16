"""The verify tasks' checks of the web terminal, run by Ansible's own template engine against output shaped as nft
and ss print it.

roles/firewall/tasks/verify asserts the output chain's jump and the four rules of the chain web_terminal, in
order; roles/wssh/tasks/verify asserts the service's process user and its listening address. These tests fail if
an assert stops passing on the right output, or passes on output with a rule missing, out of order, for another
user, or on another address.
"""

from pathlib import Path

import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar, trust_as_template

REPO = Path(__file__).resolve().parent.parent
FIREWALL_VERIFY = REPO / "ansible/roles/firewall/tasks/verify/main.yml"
WSSH_VERIFY = REPO / "ansible/roles/wssh/tasks/verify/main.yml"


def _assert(path: Path, name: str, variables: dict) -> bool:
    """Every `that` of the named assert task, evaluated as Ansible does."""
    (task,) = [t for t in yaml.safe_load(path.read_text()) if t["name"] == name]
    that = task["ansible.builtin.assert"]["that"]
    templar = Templar(loader=DataLoader(), variables=variables)
    return all(templar.evaluate_conditional(trust_as_template(c)) for c in ([that] if isinstance(that, str) else that))


# As `nft list chain inet filter output` prints it: the uid by name when it resolves, a tab per level.
OUTPUT_CHAIN = """table inet filter {
\tchain output {
\t\ttype filter hook output priority filter; policy accept;
\t\tmeta skuid "wssh" jump web_terminal
\t}
}
"""

WEB_TERMINAL_RULES = [
    'oif "lo" ct state established counter packets 1520 bytes 913225 accept',
    'oif "lo" counter packets 2 bytes 120 goto web_terminal_refuse',
    "ip daddr { 10.21.1.1, 10.21.1.2, 10.21.2.48 } tcp dport 22 counter packets 41 bytes 2460 accept",
    "counter packets 3 bytes 180 goto web_terminal_refuse",
]


def _web_terminal_chain(rules: list[str]) -> str:
    body = "".join(f"\t\t{r}\n" for r in rules)
    return f"table inet filter {{\n\tchain web_terminal {{\n{body}\t}}\n}}\n"


# As `nft list chain inet filter web_terminal_refuse` prints it.
REFUSE_CHAIN = """table inet filter {
\tchain web_terminal_refuse {
\t\tmeta l4proto tcp reject with tcp reset
\t\treject
\t}
}
"""


def _firewall(output: str = OUTPUT_CHAIN, rules: list[str] = WEB_TERMINAL_RULES, uid: str = "997",
              refuse: str = REFUSE_CHAIN) -> dict:
    return {
        "firewall_nft_output": {"stdout": output},
        "firewall_nft_web_terminal": {"stdout": _web_terminal_chain(rules)},
        "firewall_nft_web_terminal_refuse": {"stdout": refuse},
        "ansible_facts": {"getent_passwd": {"wssh": ["x", uid, uid, "", "/nonexistent", "/usr/sbin/nologin"]}},
    }


JUMP = "Assert the output chain sends the web terminal's user to its chain"
CHAIN = "Assert the web terminal's chain holds its four rules in order"


@pytest.mark.parametrize("output", [OUTPUT_CHAIN, OUTPUT_CHAIN.replace('"wssh"', "997")], ids=["name", "uid"])
def test_the_jump_check_passes_on_the_user_by_name_or_uid(output):
    assert _assert(FIREWALL_VERIFY, JUMP, _firewall(output=output))


@pytest.mark.parametrize("output", [
    OUTPUT_CHAIN.replace('"wssh"', '"nobody"'),
    OUTPUT_CHAIN.replace('"wssh"', "998"),
    OUTPUT_CHAIN.replace("jump web_terminal", "accept"),
    OUTPUT_CHAIN.replace('\t\tmeta skuid "wssh" jump web_terminal\n', ""),
], ids=["other-name", "other-uid", "no-jump", "no-rule"])
def test_the_jump_check_fails_on_any_other_output_chain(output):
    assert not _assert(FIREWALL_VERIFY, JUMP, _firewall(output=output))


def test_the_chain_check_passes_on_the_four_rules_in_order():
    assert _assert(FIREWALL_VERIFY, CHAIN, _firewall())


def test_the_chain_check_takes_a_network():
    rules = list(WEB_TERMINAL_RULES)
    rules[2] = "ip daddr 10.21.0.0/24 tcp dport 22 counter packets 0 bytes 0 accept"
    assert _assert(FIREWALL_VERIFY, CHAIN, _firewall(rules=rules))


@pytest.mark.parametrize("index", range(4))
def test_the_chain_check_fails_with_a_rule_missing(index):
    rules = WEB_TERMINAL_RULES[:index] + WEB_TERMINAL_RULES[index + 1:]
    assert not _assert(FIREWALL_VERIFY, CHAIN, _firewall(rules=rules))


@pytest.mark.parametrize("a,b", [(0, 1), (1, 2), (2, 3)])
def test_the_chain_check_fails_with_two_rules_swapped(a, b):
    rules = list(WEB_TERMINAL_RULES)
    rules[a], rules[b] = rules[b], rules[a]
    assert not _assert(FIREWALL_VERIFY, CHAIN, _firewall(rules=rules))


def test_the_chain_check_fails_when_the_boards_rule_is_for_another_port():
    rules = list(WEB_TERMINAL_RULES)
    rules[2] = rules[2].replace("dport 22", "dport 80")
    assert not _assert(FIREWALL_VERIFY, CHAIN, _firewall(rules=rules))


LISTENS = "Assert the wssh service listens on loopback only"
RUNS_AS = "Assert the wssh service runs as the web terminal's user"


def _ss(lines: list[str]) -> dict:
    # As `ss -Hltn sport = :8888` prints it: no header, columns padded with spaces.
    return {"wssh_listening": {"stdout": "\n".join(lines), "stdout_lines": lines}}


def test_the_listening_check_passes_on_loopback_only():
    assert _assert(WSSH_VERIFY, LISTENS, _ss(["LISTEN 0      128        127.0.0.1:8888      0.0.0.0:*"]))


@pytest.mark.parametrize("lines", [
    ["LISTEN 0      128          0.0.0.0:8888      0.0.0.0:*", "LISTEN 0      128             [::]:8888         [::]:*"],
    ["LISTEN 0      128        127.0.0.1:8888      0.0.0.0:*", "LISTEN 0      128            [::1]:8888         [::]:*"],
    [],
], ids=["every-address", "also-ipv6", "nothing"])
def test_the_listening_check_fails_on_any_other_address_or_none(lines):
    assert not _assert(WSSH_VERIFY, LISTENS, _ss(lines))


@pytest.mark.parametrize("pid,user,ok", [("63892", "wssh", True), ("63892", "root", False), ("0", "", False)])
def test_the_process_user_check(pid, user, ok):
    variables = {"wssh_main_pid": {"stdout": pid + "\n"}, "wssh_process_user": {"stdout": user + "\n"}}
    assert _assert(WSSH_VERIFY, RUNS_AS, variables) is ok


REFUSE = "Assert the web terminal's refusal chain resets TCP and refuses the rest"


@pytest.mark.parametrize("refuse", [
    REFUSE_CHAIN,
    REFUSE_CHAIN.replace("\t\treject\n", "\t\treject with icmpx port-unreachable\n"),
], ids=["plain", "with-type"])
def test_the_refuse_check_passes_on_a_reset_for_tcp_then_a_reject(refuse):
    assert _assert(FIREWALL_VERIFY, REFUSE, _firewall(refuse=refuse))


@pytest.mark.parametrize("refuse", [
    REFUSE_CHAIN.replace("\t\tmeta l4proto tcp reject with tcp reset\n", ""),
    REFUSE_CHAIN.replace("\t\treject\n", ""),
    REFUSE_CHAIN.replace("reject with tcp reset", "drop"),
    REFUSE_CHAIN.replace("\t\treject\n", "\t\taccept\n"),
], ids=["no-reset", "no-reject", "drop", "accept"])
def test_the_refuse_check_fails_on_any_other_chain(refuse):
    assert not _assert(FIREWALL_VERIFY, REFUSE, _firewall(refuse=refuse))
