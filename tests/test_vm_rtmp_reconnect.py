"""tests/vm/rtmp_reconnect.py: what it reads from ss, ps and systemctl, and what it decides from that."""

import pytest

from tests.vm import rtmp_reconnect as rr

SS = """0      0      [::ffff:10.21.0.1]:1935   [::ffff:10.21.1.1]:41234  users:(("nginx",pid=812,fd=11))
0      0      [::ffff:127.0.0.1]:1935   [::ffff:127.0.0.1]:50000  users:(("nginx",pid=812,fd=12))
0      0      10.21.0.1:1935            10.21.1.10:39000          users:(("nginx",pid=812,fd=13))
"""


def test_connections_only_from_the_pi_with_their_pids():
    assert rr.connections(SS, "10.21.1.1") == [(41234, {812})]
    assert rr.connections(SS, "10.21.1.10") == [(39000, {812})]
    assert rr.connections("", "10.21.1.1") == []


def test_workers_and_unit_settings():
    assert rr.workers(" 812 nginx: worker process\n 790 nginx: worker process is shutting down\n"
                      " 813 nginx: cache manager process\n") == {
        812: "nginx: worker process", 790: "nginx: worker process is shutting down"}
    assert rr.unit_settings("Restart=always\nRestartUSec=1s\n") == {"Restart": "always", "RestartUSec": "1s"}


class FakeGateway:
    """The gateway's answers, in the order the check asks; each reload or restart moves to the next state."""

    def __init__(self, states):
        self.states = list(states)
        self.state = self.states.pop(0)
        self.ran = []

    def __call__(self, cmd, timeout=180, again=True):
        self.ran.append(cmd)
        if cmd.startswith("sudo systemctl stop"):
            return "rc=0\n"
        if cmd.startswith("sudo systemctl reload nginx") or cmd.startswith("sudo systemctl restart nginx-rtmp"):
            self.state = self.states.pop(0)
            return "rc=0\n"
        if cmd.startswith("systemctl show nginx-rtmp"):
            return f"rc=0\n{self.state['main']}\n"
        if cmd.startswith("ps --ppid"):
            return "rc=0\n" + "".join(f"{pid} {args}\n" for pid, args in self.state["workers"].items())
        if "ss -Htnp state established" in cmd:
            return "rc=0\n" + "".join(f"0 0 [::ffff:10.21.0.1]:1935 [::ffff:10.21.1.1]:{port} users:((\"nginx\",pid={pid},fd=9))\n"
                                      for port, pid in self.state["conns"])
        return "rc=0\n"


class Pi:
    """The Pi's answers; stopping the stand-in empties the gateway's connections unless `lingers`."""

    def __init__(self, gateway, lingers=False):
        self.gateway, self.lingers = gateway, lingers

    def __call__(self, cmd, timeout=180, again=True):
        if cmd.startswith("sudo systemctl stop") and not self.lingers:
            self.gateway.state = {**self.gateway.state, "conns": []}
        return pi(cmd, timeout, again)


def pi(cmd, timeout=180, again=True):
    if cmd.startswith("systemctl show fpgas-cam.service"):
        return "rc=0\nRestart=always\nRestartUSec=1s\n"
    if cmd.startswith("ip -json route"):
        return "rc=0\n10.21.1.254\n"
    return "rc=0\n"


GOOD = {"main": 800, "workers": {812: "nginx: worker process", 813: "nginx: cache manager process"},
        "conns": [(41234, 812)]}
AFTER_RESTART = {"main": 900, "workers": {912: "nginx: worker process", 913: "nginx: cache manager process"},
                 "conns": [(41300, 912)]}
GONE = {"main": 900, "workers": {912: "nginx: worker process"}, "conns": []}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(rr.time, "sleep", lambda s: None)
    clock = iter(range(0, 10**6, 50))
    monkeypatch.setattr(rr.time, "monotonic", lambda: next(clock))


def test_passes_when_a_reload_keeps_the_publisher_and_a_restart_brings_it_back():
    gateway = FakeGateway([GOOD, GOOD, AFTER_RESTART])
    assert rr.check(Pi(gateway), gateway, "10.21.1.1")


def test_fails_when_the_stand_in_still_publishes_after_it_was_stopped():
    gateway = FakeGateway([GOOD, GOOD, AFTER_RESTART])
    assert not rr.check(Pi(gateway, lingers=True), gateway, "10.21.1.1")


def test_fails_on_issue_203_the_reload_leaves_the_publisher_on_a_worker_shutting_down():
    stranded = {"main": 800, "workers": {812: "nginx: worker process is shutting down", 813: "nginx: worker process"},
                "conns": [(41234, 812)]}
    assert not rr.check(Pi(g := FakeGateway([GOOD, stranded, AFTER_RESTART])), g, "10.21.1.1")


def test_fails_when_the_pi_does_not_publish_again_after_a_restart():
    assert not rr.check(Pi(g := FakeGateway([GOOD, GOOD, GONE])), g, "10.21.1.1")


def test_fails_when_fpgas_cam_would_not_restart():
    def no_restart(cmd, timeout=180, again=True):
        return "rc=0\nRestart=no\nRestartUSec=100ms\n" if cmd.startswith("systemctl show fpgas-cam") else pi(cmd)
    assert not rr.check(no_restart, FakeGateway([GOOD]), "10.21.1.1")
