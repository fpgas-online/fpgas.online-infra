"""tests/ci/upstream_knock.py: inputs are checked, and it sends only the check page's lines.

Nothing here touches the network: the knocks themselves run only from
.github/workflows/upstream-knock.yml, started by hand.
"""

import argparse
import importlib.util
import subprocess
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


@pytest.mark.parametrize("text", ["fpgas.online", "welland..online", "a.b.c;id", "$(id).fpgas.online", "-x.fpgas.online",
                                  "wélland.fpgas.online", "x-.fpgas.online", "1.2.3.4", "Welland.fpgas.online"])
def test_odd_names_are_refused(text):
    with pytest.raises(argparse.ArgumentTypeError):
        knock.host_name(text)


def test_marker_matches_the_tcpdump_filter_given_in_the_docstring():
    assert knock.MARKER[:4] == bytes.fromhex("666f2d6b")
    assert knock.MARKER_PORT == 8189


SITE = {"198.51.100.20", "example.fpgas.online", "http://example.fpgas.online/", "https://example.fpgas.online/"}


def _rows():
    return knock.knocks("example.fpgas.online", "198.51.100.20", 20722, (10122, 20122))


def test_the_knocks_are_ipv4_and_go_only_to_the_site():
    labels = [label for label, _, _ in _rows()]
    assert len(labels) == len(set(labels))
    for label, argv, _ in _rows():
        assert argv[0] in knock.TOOLS, label
        named = {arg for arg in argv[1:] if "." in arg and arg != "/dev/null"}
        assert named, f"{label} names no target: {argv}"
        assert named <= SITE, f"{label} names something besides the site: {named - SITE}"
        if argv[0] != "dig":
            assert "-4" in argv, f"{label} is not limited to IPv4: {argv}"
    closed = [argv[-1] for label, argv, _ in _rows() if label.startswith("closed? ")]
    assert closed == ["22", "111", "2049", "10122", "20122"]


def test_no_ssh_login_is_knocked():
    for label, argv, _ in _rows():
        assert argv[0] != "ssh", f"{label}: an ssh login is no longer knocked over IPv4"


def test_a_knock_that_hangs_is_recorded_and_the_rest_go_on(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        assert kwargs["timeout"] == knock.KNOCK_TIMEOUT
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output=b"partial", stderr=None)
        return subprocess.CompletedProcess(argv, 0, stdout=b"fine", stderr=b"")

    monkeypatch.setattr(knock.subprocess, "run", fake_run)
    monkeypatch.setattr(knock.time, "sleep", lambda seconds: None)
    results = knock.run([("first", ["nc", "a"], None), ("second", ["nc", "b"], None)])
    assert [r[1] for r in results] == ["first", "second"]
    assert results[0][3] == -1 and "partial" in results[0][4] and "timed out" in results[0][4]
    assert results[1][3] == 0 and results[1][4] == "fine"


def test_the_https_row_follows_redirects_only_a_few_times_and_only_over_https():
    argv = {label: argv for label, argv, _ in _rows()}["port 443 and the certificate"]
    assert argv[argv.index("--proto-redir") + 1] == "=https"
    assert argv[argv.index("--max-redirs") + 1] == "3"


def test_setup_ports_are_a_list_of_board_ssh_ports():
    assert knock.setup_ports("10122,20122") == (10122, 20122)
    assert knock.setup_ports("10122") == (10122,)
    for bad in ("10122,10122", "10122,", "10122;20122", "10144"):
        with pytest.raises(argparse.ArgumentTypeError):
            knock.setup_ports(bad)


def test_marker_seconds_are_bounded():
    with pytest.raises(SystemExit):
        knock.main(["--host", "example.fpgas.online", "--board-port", "20722", "--marker-seconds", "601"])


def test_the_workflow_is_started_by_hand_only_and_reads_nothing_it_can_write():
    flow = yaml.safe_load(WORKFLOW.read_text())
    triggers = flow[True] if True in flow else flow["on"]  # YAML 1.1 reads `on` as True
    assert set(triggers) == {"workflow_dispatch"}
    assert flow["permissions"] == {"contents": "read"}
    step = next(s for s in flow["jobs"]["knock"]["steps"] if s.get("name") == "Knock")
    assert "${{" not in step["run"], "inputs reach the shell through env only"
