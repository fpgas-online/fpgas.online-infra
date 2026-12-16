"""The VM job's check of the uplink rule (tests/vm/uplink_rule.py), against stand-ins for the gateway and the Pi.

These tests fail if the check passes when the Pi reaches the private address,
when the refusal is slow, when a counter does not move, when the Pi's sshd
answers a private source, or when the gateway's own connection fails; or, for
the block list, when mail, IRC or a switch is reached or refused slowly, or
ssh out, NTP or apt through the gateway's cache does not work.
"""

import re
import socket
import threading

import pytest

from tests.vm import uplink_rule


def _port_that(answer: bytes) -> int:
    """A runner-side port standing in for QEMU's forward: it sends `answer` (maybe nothing) and closes."""
    sock = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = sock.accept()
        conn.sendall(answer)
        conn.close()
        sock.close()

    threading.Thread(target=serve, daemon=True).start()
    return sock.getsockname()[1]


class Gateway:
    """The server's shell: connects for real (10.0.2.2 is the runner), and lists counters that move by `step`."""

    def __init__(self, step: int = 1, connects: bool = True):
        self.counts = {}
        self.step, self.connects = step, connects

    def __call__(self, cmd: str) -> str:
        if chain := re.match(r"sudo nft list chain inet filter (\w+)$", cmd):
            matches = {"boards_to_uplink": ["ip daddr 10.0.0.0/8"], "uplink_to_boards": ["ip saddr 10.0.0.0/8"],
                       "boards_blocked": [uplink_rule.MAIL, uplink_rule.IRC, "ip daddr @fleet_switches4"]}[chain[1]]
            lines = []
            for match in matches:
                self.counts[match] = self.counts.get(match, 0) + self.step
                lines.append(f"\t\t{match} counter packets {self.counts[match]} bytes 0 reject")
            return f"rc=0\nchain {chain[1]} {{\n" + "\n".join(lines) + "\n"
        port = int(re.search(r"/dev/tcp/10\.0\.2\.2/(\d+)", cmd)[1])
        if self.connects:
            socket.create_connection(("127.0.0.1", port)).close()
            return "rc=0\nrc=0 took_ms=3\n"
        return "rc=0\nrc=1 took_ms=3\n"


NEEDS = "dns 151.101.2.132\nntp 10.21.1.254 48\napt http://10.21.0.1:3142/raspberrypi/ True"


def _pi(private: str = "rc=1 took_ms=40", public: str = "rc=0 took_ms=300", blocked: str = "rc=1 took_ms=30",
        ssh: str = "SSH-", needs: str = NEEDS):
    def run(cmd: str, timeout: int = 180, again: bool = True) -> str:
        if cmd.startswith("getent ahostsv4"):
            return "rc=0\n151.101.2.132   STREAM deb.debian.org\n"
        if cmd.startswith("python3 - <<'PY'"):
            assert again is False
            return f"rc=0\n{needs}\n"
        assert again is False, "a connection test must not run twice"
        if "/dev/tcp/github.com/22" in cmd:
            return f"rc=0\n{ssh}\n"
        if re.search(r"/dev/tcp/(151\.101\.2\.132/(25|6667)|10\.21\.0\.200/22)'", cmd):
            return f"rc=0\n{blocked}\n"
        return f"rc=0\n{public if 'deb.debian.org' in cmd else private}\n"
    return run


def test_the_rule_as_it_should_be_passes():
    assert uplink_rule.run(_pi(), Gateway(), _port_that(b"")) is True


@pytest.mark.parametrize("case", ["the Pi connects", "slow refusal", "no counter", "sshd answers", "no internet",
                                  "the gateway cannot connect", "mail or IRC or a switch passes",
                                  "slow block", "no ssh out", "no NTP", "apt not through the cache"])
def test_each_failure_is_seen(case):
    pi, gateway, port = _pi(), Gateway(), _port_that(b"")
    if case == "the Pi connects":
        pi = _pi(private="rc=0 took_ms=40")
    elif case == "slow refusal":
        pi = _pi(private="rc=124 took_ms=20000")
    elif case == "no counter":
        gateway = Gateway(step=0)
    elif case == "sshd answers":
        port = _port_that(b"SSH-2.0-OpenSSH_9.2\r\n")
    elif case == "no internet":
        pi = _pi(public="rc=124 took_ms=20000")
    elif case == "the gateway cannot connect":
        gateway = Gateway(connects=False)
    elif case == "mail or IRC or a switch passes":
        pi = _pi(blocked="rc=0 took_ms=40")
    elif case == "slow block":
        pi = _pi(blocked="rc=124 took_ms=20000")
    elif case == "no ssh out":
        pi = _pi(ssh="")
    elif case == "no NTP":
        pi = _pi(needs=NEEDS.replace(" 48", ""))
    elif case == "apt not through the cache":
        pi = _pi(needs=NEEDS.replace("10.21.0.1:3142", "archive.raspberrypi.com/debian"))
    assert uplink_rule.run(pi, gateway, port) is False
