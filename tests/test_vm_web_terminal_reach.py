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
import threading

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


def _question(query: bytes) -> str:
    labels, i = [], 12
    while query[i]:
        labels.append(query[i + 1:i + 1 + query[i]].decode())
        i += 1 + query[i]
    return ".".join(labels)


def test_the_probe_asks_for_the_name_given():
    from tests.vm import connect_probe
    query = connect_probe.dns_query(reach.PI_NAME)
    assert _question(query) == reach.PI_NAME
    assert query[-4:] == bytes.fromhex("00010001")  # A, IN


def _dns_server(sock, names: dict[str, int], replies: int):
    """Answer `replies` queries: rcode 0 with names[name] answers, or NXDOMAIN for a name not in it."""
    def serve():
        for _ in range(replies):
            query, peer = sock.recvfrom(4096)
            name = _question(query)
            flags, answers = (b"\x81\x80", names[name]) if name in names else (b"\x81\x83", 0)
            sock.sendto(query[:2] + flags + query[4:6] + answers.to_bytes(2, "big") + query[8:], peer)
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return thread


def test_the_probe_tells_an_answered_udp_query_from_an_empty_or_refused_one():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as closed:
        server.bind(("127.0.0.1", 0))
        closed.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        answered = f"udp:{reach.PI_NAME}@127.0.0.1:{port}"
        empty = f"udp:empty.example@127.0.0.1:{port}"
        unknown = f"udp:unknown.example@127.0.0.1:{port}"
        refused = f"udp:{reach.PI_NAME}@127.0.0.1:{closed.getsockname()[1]}"
        closed.close()
        thread = _dns_server(server, {reach.PI_NAME: 1, "empty.example": 0}, 3)
        results = _run_probe([answered, empty, unknown, refused])
        thread.join(5)
    assert results[answered][0] == "answered"
    assert results[empty][0] == "no-answer"
    assert results[unknown][0] == "rcode3"
    assert results[refused][0] == "ECONNREFUSED"
    assert results[refused][1] < reach.REFUSED_WITHIN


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


def test_the_targets_cover_udp_and_ipv6_beyond_loopback():
    # The DNS query is for a name the gateway answers itself (the Pi's host-record), not one it forwards.
    assert f"udp:{reach.PI_NAME}@127.0.0.1:53" in REFUSED
    assert reach.PI_NAME.startswith("pi-sw1-p1.")
    assert reach.PI_IPV6 in REFUSED and reach.GATEWAY_IPV6 in REFUSED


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
    assert script.index(f"ask reference {reach.UPLINK_HOST} 0 ") < script.index("ask pi ")


REFERENCE = {"id": None, "status": "Invalid port: 0", "encoding": None}


def _web(pi: dict, uplink: dict, uplink_seconds: float = 0.05, reference_seconds: float = 0.04,
         reference: dict = REFERENCE) -> str:
    return (f"rc=0\nreference {reference_seconds} {json.dumps(reference)}\npi 3.2 {json.dumps(pi)}\n"
            f"uplink {uplink_seconds} {json.dumps(uplink)}\n")


PI_OK = {"id": "140234", "status": None, "encoding": "utf-8"}
UPLINK_REFUSED = {"id": None, "status": f"Unable to connect to {reach.UPLINK_HOST}:{SSH_PORT}", "encoding": None}


def test_the_web_check_passes_when_the_pi_logs_in_and_the_uplink_host_is_refused():
    assert reach.judge_web(_web(PI_OK, UPLINK_REFUSED), SSH_PORT) == []


@pytest.mark.parametrize("uplink", [
    {"id": None, "status": "Bad authentication type.", "encoding": None},
    {"id": None, "status": "Authentication failed.", "encoding": None},
    {"id": "1", "status": None, "encoding": "utf-8"},
])
def test_the_web_check_fails_unless_the_uplink_login_ends_in_unable_to_connect(uplink):
    (problem,) = reach.judge_web(_web(PI_OK, uplink), SSH_PORT)
    assert "uplink" in problem


def test_the_web_check_fails_when_the_refusal_takes_as_long_as_webssh_s_connect_timeout():
    (problem,) = reach.judge_web(_web(PI_OK, UPLINK_REFUSED, uplink_seconds=3.1), SSH_PORT)
    assert "took" in problem


def test_the_web_check_measures_from_the_reference_on_a_slow_machine():
    assert reach.judge_web(_web(PI_OK, UPLINK_REFUSED, uplink_seconds=4.5, reference_seconds=4.0), SSH_PORT) == []
    (problem,) = reach.judge_web(_web(PI_OK, UPLINK_REFUSED, uplink_seconds=7.5, reference_seconds=4.0), SSH_PORT)
    assert "took" in problem


def test_the_web_check_fails_without_its_reference():
    (problem,) = reach.judge_web(_web(PI_OK, UPLINK_REFUSED, reference={"id": None, "status": None}), SSH_PORT)
    assert "reference" in problem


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


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _ipv6_answers(outcomes: list[str]):
    calls = []

    def server_run(cmd: str) -> str:
        assert f"sudo -u {reach.OTHER_USER} " in cmd and reach.PI_IPV6 in cmd
        outcome = outcomes[min(len(calls), len(outcomes) - 1)]
        calls.append(cmd)
        return f"rc=0\n{reach.PI_IPV6} {outcome} 0.010\n"
    return server_run, calls


def test_the_check_waits_for_the_pi_s_ipv6_address():
    server_run, calls = _ipv6_answers(["ENETUNREACH", "EHOSTUNREACH", "connected"])
    clock = _Clock()
    assert reach.wait_for_pi_ipv6(server_run, clock=clock, sleep=clock.sleep)
    assert len(calls) == 3


def test_the_wait_for_the_pi_s_ipv6_address_ends_and_says_what_it_saw(capsys):
    server_run, calls = _ipv6_answers(["EHOSTUNREACH"])
    clock = _Clock()
    assert not reach.wait_for_pi_ipv6(server_run, timeout=60, clock=clock, sleep=clock.sleep)
    assert clock.now <= 65 and len(calls) > 1
    assert "EHOSTUNREACH" in capsys.readouterr().out


def test_the_check_runs_nothing_more_when_the_pi_s_ipv6_address_never_answers(monkeypatch):
    monkeypatch.setattr(reach, "wait_for_pi_ipv6", lambda server_run: False)
    ran = []
    assert not reach.check(ran.append, "test.fpgas.online", "pw", SSH_PORT)
    assert ran == []
