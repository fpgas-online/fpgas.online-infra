"""tests/ci/upstream_knock.py: inputs are checked, and it sends only the check page's lines.

Nothing here touches the network: the knocks themselves run only from
.github/workflows/upstream-knock.yml, started by hand.
"""

import argparse
import importlib.util
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tests/ci/upstream_knock.py"
WORKFLOW = REPO / ".github/workflows/upstream-knock.yml"

spec = importlib.util.spec_from_file_location("upstream_knock", SCRIPT)
knock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(knock)


@pytest.mark.parametrize("text", ["20722", "10122", "95222", "15222"])
def test_per_board_ssh_ports_are_accepted(text):
    assert knock.board_ssh_port(text) == int(text)


@pytest.mark.parametrize("text", ["20744", "00722", "15322", "20022", "2072", "207222", "22", "x0722", "-0722"])
def test_anything_else_is_refused(text):
    with pytest.raises(argparse.ArgumentTypeError):
        knock.board_ssh_port(text)


@pytest.mark.parametrize("text", ["welland.fpgas.online", "example.fpgas.online"])
def test_site_names_are_accepted(text):
    assert knock.host_name(text) == text


@pytest.mark.parametrize("text", ["fpgas.online", "welland..online", "a.b.c;id", "$(id).fpgas.online", "-x.fpgas.online", "wélland.fpgas.online"])
def test_odd_names_are_refused(text):
    with pytest.raises(argparse.ArgumentTypeError):
        knock.host_name(text)


def test_marker_matches_the_tcpdump_filter_given_in_the_docstring():
    assert knock.MARKER[:4] == bytes.fromhex("666f2d6b")
    assert knock.MARKER_PORT == 8189


def test_the_knocks_are_ipv4_and_go_only_to_the_site():
    rows = knock.knocks("example.fpgas.online", "198.51.100.20", 20722, 10122)
    labels = [label for label, _, _ in rows]
    assert len(labels) == len(set(labels))
    for label, argv, _ in rows:
        assert argv[0] in knock.TOOLS, label
        targets = {"198.51.100.20", "example.fpgas.online", "http://example.fpgas.online/",
                   "https://example.fpgas.online/", "nobody@example.fpgas.online"}
        assert targets & set(argv), f"{label} names no target of the site: {argv}"
        if argv[0] != "dig":
            assert "-4" in argv, f"{label} is not limited to IPv4: {argv}"
    closed = [argv[-1] for label, argv, _ in rows if label.startswith("closed? ")]
    assert closed == ["22", "111", "2049", "10122"]


def test_the_ssh_line_never_offers_a_key_or_waits_for_a_password():
    rows = {label: argv for label, argv, _ in knock.knocks("example.fpgas.online", "198.51.100.20", 20722, 10122)}
    argv = rows["no password login on the gateway"]
    assert "PubkeyAuthentication=no" in argv
    assert "BatchMode=yes" in argv


def test_marker_seconds_are_bounded():
    with pytest.raises(SystemExit):
        knock.main(["--host", "example.fpgas.online", "--board-port", "20722", "--marker-seconds", "901"])


def test_the_workflow_is_started_by_hand_only_and_reads_nothing_it_can_write():
    flow = yaml.safe_load(WORKFLOW.read_text())
    triggers = flow[True] if True in flow else flow["on"]  # YAML 1.1 reads `on` as True
    assert set(triggers) == {"workflow_dispatch"}
    assert flow["permissions"] == {"contents": "read"}
    step = next(s for s in flow["jobs"]["knock"]["steps"] if s.get("name") == "Knock")
    assert "${{" not in step["run"], "inputs reach the shell through env only"
