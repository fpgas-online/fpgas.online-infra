"""The VM test's check of what the web terminal's service connects to (tests/vm/web_terminal_reach.py).

Only the VM job runs the check itself, on the virtual gateway. These tests run its parts here: the probe against
a port that listens and one that does not, the shell it sends being valid, the judging of every way an answer
can be wrong, and phase_pi calling the check.
"""

import inspect
import json
import socket
import subprocess
import sys

import pytest

from tests.vm import run_tests, web_terminal_reach as reach

SSH_PORT = 2222
REFUSED = reach.refused_targets(SSH_PORT)
ALL = [reach.PI, *REFUSED]


def _run_probe(targets: list[str]) -> dict[str, tuple[str, float]]:
    # As on the gateway: isolated python3, the source on stdin.
    out = subprocess.run([sys.executable, "-I", "-", *targets], input=reach.PROBE.read_text(),
                         capture_output=True, text=True, check=True, timeout=30)
    return reach.parse("rc=0\n" + out.stdout)


def test_the_probe_tells_a_connection_from_a_refusal():
    with socket.socket() as listening, socket.socket() as closed:
        listening.bind(("127.0.0.1", 0))
        listening.listen()
        closed.bind(("127.0.0.1", 0))
        targets = [f"127.0.0.1:{listening.getsockname()[1]}", f"127.0.0.1:{closed.getsockname()[1]}"]
        results = _run_probe(targets)
    assert results[targets[0]][0] == "connected"
    assert results[targets[1]][0] == "ECONNREFUSED"
    assert results[targets[1]][1] < reach.REFUSED_WITHIN


def test_the_probe_takes_ipv6_addresses_in_brackets():
    with socket.socket(socket.AF_INET6) as listening:
        listening.bind(("::1", 0))
        listening.listen()
        target = f"[::1]:{listening.getsockname()[1]}"
        assert _run_probe([target])[target][0] == "connected"


def test_the_probe_command_is_valid_shell_and_runs_as_the_user_given():
    command = reach.probe_command(reach.WEB_USER, ALL)
    subprocess.run(["bash", "-n", "-c", command], check=True)
    assert f"sudo -u {reach.WEB_USER} /usr/bin/python3 -I - " in command
    assert reach.PROBE.read_text() in command


def _all(outcome: str, seconds: float = 0.001) -> dict[str, tuple[str, float]]:
    return {t: (outcome, seconds) for t in ALL}


def _web_user_as_wanted() -> dict[str, tuple[str, float]]:
    return _all("ECONNREFUSED") | {reach.PI: ("connected", 0.2)}


def test_the_socket_check_passes_when_only_the_pi_connects():
    assert reach.judge_sockets(_all("connected"), _web_user_as_wanted(), REFUSED) == []


@pytest.mark.parametrize("target", list(REFUSED))
@pytest.mark.parametrize("outcome,seconds", [("connected", 0.01), ("timeout", 5.0), ("ECONNREFUSED", 2.5)])
def test_the_socket_check_fails_on_any_address_not_refused_at_once(target, outcome, seconds):
    web = _web_user_as_wanted() | {target: (outcome, seconds)}
    (problem,) = reach.judge_sockets(_all("connected"), web, REFUSED)
    assert target in problem


def test_the_socket_check_fails_when_the_pi_does_not_connect():
    web = _web_user_as_wanted() | {reach.PI: ("ECONNREFUSED", 0.001)}
    (problem,) = reach.judge_sockets(_all("connected"), web, REFUSED)
    assert reach.PI in problem


@pytest.mark.parametrize("target", ALL)
def test_the_socket_check_fails_when_the_other_user_cannot_connect_either(target):
    # The refusal proves nothing when nothing listens there for anybody.
    other = _all("connected") | {target: ("ECONNREFUSED", 0.001)}
    problems = reach.judge_sockets(other, _web_user_as_wanted(), REFUSED)
    assert any(target in p and reach.OTHER_USER in p for p in problems)


def test_a_line_that_is_not_the_probe_s_is_an_error():
    with pytest.raises(ValueError):
        reach.parse("rc=0\nsudo: something went wrong here\n")


def test_the_web_requests_are_valid_shell_and_quote_the_password():
    script = reach.web_command("test.fpgas.online", "it's a password", SSH_PORT)
    subprocess.run(["bash", "-n", "-c", script], check=True)
    assert "'it'\"'\"'s a password'" in script
    assert "https://test.fpgas.online/wssh/" in script
    assert f"ask uplink {reach.UPLINK_HOST} {SSH_PORT} " in script


def _web(pi: dict, uplink: dict, uplink_seconds: float = 0.05) -> str:
    return f"rc=0\npi 3.2 {json.dumps(pi)}\nuplink {uplink_seconds} {json.dumps(uplink)}\n"


PI_OK = {"id": "140234", "status": None, "encoding": "utf-8"}
UPLINK_REFUSED = {"id": None, "status": f"Unable to connect to {reach.UPLINK_HOST}:{SSH_PORT}", "encoding": None}


def test_the_web_check_passes_when_the_pi_logs_in_and_the_uplink_host_is_refused():
    assert reach.judge_web(_web(PI_OK, UPLINK_REFUSED), SSH_PORT) == []


@pytest.mark.parametrize("uplink", [
    {"id": None, "status": "Bad authentication type.", "encoding": None},
    {"id": None, "status": "Authentication failed.", "encoding": None},
    {"id": "1", "status": None, "encoding": "utf-8"},
])
def test_the_web_check_fails_when_the_uplink_host_is_reached(uplink):
    (problem,) = reach.judge_web(_web(PI_OK, uplink), SSH_PORT)
    assert "uplink" in problem


def test_the_web_check_fails_when_the_refusal_is_slow():
    (problem,) = reach.judge_web(_web(PI_OK, UPLINK_REFUSED, uplink_seconds=3.1), SSH_PORT)
    assert "took" in problem


def test_the_web_check_fails_when_the_pi_does_not_log_in():
    (problem,) = reach.judge_web(_web({"id": None, "status": "Unable to connect to 10.21.1.1:22"}, UPLINK_REFUSED),
                                 SSH_PORT)
    assert "Pi" in problem


@pytest.mark.parametrize("output", ["rc=1\nno _xsrf cookie from /wssh/\n", "rc=0\ncurl: (7) failed\n"])
def test_the_web_check_fails_when_the_requests_fail(output):
    assert reach.judge_web(output, SSH_PORT)


def test_the_vm_test_runs_the_check_once_the_pi_is_up():
    source = inspect.getsource(run_tests.phase_pi)
    call = source.index("web_terminal_reach.check(")
    assert source.index("pi.wait_for_ssh(") < call
    assert "SSH_PORT" in source[call:call + 300]
