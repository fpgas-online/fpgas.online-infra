"""The VM test's negative control (tests/vm/pi_network.py, #451): a Pi lost late in the address reads' window is
still seen as lost, because the gateway's ping runs LOST_S past them."""

import pytest

from tests.vm import pi_network


def gateway(started, answers_until):
    """The server's side: its clock at the window's end, and a ping log with an answer every 0.2 s until
    `answers_until` seconds into the window."""
    stamps = [started + i * 0.2 for i in range(int(answers_until / 0.2))]
    log = "".join(f"[{s:.6f}] 64 bytes from 10.21.1.1: icmp_seq={i} ttl=64 time=1 ms\n" for i, s in enumerate(stamps))

    def srv(cmd):
        if cmd.startswith("date"):
            return f"{started + pi_network.PING_WINDOW_S + 5:.6f}\n"
        assert cmd == f"cat {pi_network.PING_LOG}"
        return log
    return srv


def test_the_ping_runs_lost_s_past_the_address_reads():
    assert pi_network.PING_WINDOW_S >= pi_network.CONTROL_WINDOW_S + pi_network.LOST_S


def test_a_pi_lost_64_s_in_shows_lost_s_of_silence():
    """Quiet 64 s after the ping began, as in run 51464039102, where a ping as long as the reads saw 56 s."""
    started = 1_800_000_000.0
    gap, answers = pi_network._ping_gap(gateway(started, 64), started, pi_network.PING_WINDOW_S)
    assert gap >= pi_network.LOST_S and answers == 320


def test_a_pi_lost_at_the_end_of_the_address_reads_still_shows_lost_s():
    started = 1_800_000_000.0
    gap, _ = pi_network._ping_gap(gateway(started, pi_network.CONTROL_WINDOW_S), started, pi_network.PING_WINDOW_S)
    assert gap >= pi_network.LOST_S


def test_a_pi_that_answers_throughout_shows_no_silence():
    started = 1_800_000_000.0
    gap, _ = pi_network._ping_gap(gateway(started, pi_network.PING_WINDOW_S), started, pi_network.PING_WINDOW_S)
    assert gap < 1


# The whole control (_negative_control) on a fake clock and a fake Pi and gateway (#446).

# When the Pi went quiet, in seconds after the gateway's ping began, read from the control's log line (120 s minus
# the silence it reports) in the VM-test runs of 22-24 Dec 2026: the 41 that passed and the three that failed
# (51502668768, 51464039102, and the first attempt of 51492367681).
RECORDED_QUIET_AT = [53, 35, 35, 9, 23, 18, 22, 9, 9, 11, 14, 5, 23, 12, 8, 12, 9, 31, 6, 7, 28, 10, 10, 19, 31, 13,
                     9, 29, 20, 34, 36, 25, 19, 12, 9, 46, 17, 13, 6, 20, 13]
RECORDED_FAILED_QUIET_AT = [60.6, 63.7, 64.6]


class Clock:
    """time.sleep and time.monotonic for pi_network, without waiting. A control that has run for LIMIT_S of fake time
    will never end (its loop has lost its exit): it fails at once instead of hanging the test run."""

    LIMIT_S = 3600  # far past any control: the shell's whole 300 s ssh wait and the ping fit many times over

    def __init__(self):
        self.now = self.begun = 1_800_000_000.0

    def sleep(self, seconds):
        self.now += max(0.0, seconds)
        if self.now - self.begun > self.LIMIT_S:
            raise AssertionError(f"the control was still running after {self.LIMIT_S} s of fake time")

    def monotonic(self):
        return self.now


class Lab:
    """A Pi that stops answering `quiet_at` s after the gateway's ping began (None: never), and whose address comes
    back from plain DHCP with a finite lifetime at `back_at` (None: never). A read of a lost Pi takes what the
    shell would: the command's timeout on the dead connection, then the wait for ssh, which ends when the Pi
    answers again or after `ssh_wait`."""

    def __init__(self, clock, quiet_at=None, back_at=None):
        self.clock, self.quiet_at, self.back_at = clock, quiet_at, back_at
        self.started = None
        self.reads = []

    def t(self):
        return self.clock.now - self.started

    def lost(self):
        return (self.quiet_at is not None and self.t() >= self.quiet_at
                and not (self.back_at is not None and self.t() >= self.back_at))

    def pi(self, cmd, timeout=180, again=True, ssh_wait=300):
        if cmd.startswith("sudo systemd-run --unit=fpgas-negative-control"):
            return ""
        assert cmd == "ip -o -4 addr show dev eth-uplink", cmd
        self.reads.append((self.t(), timeout, ssh_wait))
        if self.lost():
            self.clock.sleep(timeout)  # the command on the dead connection
            if self.back_at is None or self.started + self.back_at > self.clock.now + ssh_wait:
                self.clock.sleep(ssh_wait)
                raise TimeoutError("SSH not ready")
            self.clock.now = max(self.clock.now, self.started + self.back_at)  # ssh answers again
        life = "valid_lft 300sec preferred_lft 300sec" if self.back_at is not None and self.t() >= self.back_at \
            else "valid_lft forever preferred_lft forever"
        return f"2: eth-uplink    inet 10.21.1.1/16 brd 10.21.255.255 scope global eth-uplink\\       {life}\n"

    def pi_sh(self, cmd, timeout=180, again=True, ssh_wait=300):
        return "rc=0\n(the Pi's state)\n"

    def srv(self, cmd):
        if cmd.startswith(f"rm -f {pi_network.PING_LOG}; date"):
            self.started = self.clock.now
            return f"{self.clock.now:.6f}\n"
        if cmd == "date +%s.%N":
            return f"{self.clock.now:.6f}\n"
        if cmd == f"cat {pi_network.PING_LOG}":
            end = min(self.clock.now, self.started + pi_network.PING_WINDOW_S)
            out, i = [], 0
            while self.started + i * 0.2 < end:
                s = self.started + i * 0.2
                quiet = self.quiet_at is not None and i * 0.2 >= self.quiet_at
                back = self.back_at is not None and i * 0.2 >= self.back_at
                if not quiet or back:
                    out.append(f"[{s:.6f}] 64 bytes from 10.21.1.1: icmp_seq={i} ttl=64 time=1 ms\n")
                i += 1
            return "".join(out)
        if cmd == "ip neigh show 10.21.1.1":
            return "10.21.1.1 dev v2101 FAILED" if self.lost() else "10.21.1.1 dev v2101 REACHABLE"
        raise AssertionError(cmd)

    def control(self):
        begun = self.clock.now
        pi_network._negative_control(self.pi, self.pi_sh, self.srv, "eth-uplink", "10.21.1.1", lambda: "")
        return self.clock.now - begun


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(pi_network, "time", c)
    return c


@pytest.mark.parametrize("quiet_at", RECORDED_QUIET_AT + RECORDED_FAILED_QUIET_AT)
def test_every_recorded_loss_is_proved_lost_and_the_control_ends_with_its_ping(clock, capsys, quiet_at):
    took = Lab(clock, quiet_at=quiet_at).control()
    assert "it stayed lost: no answer to the gateway's ping" in capsys.readouterr().out
    # the gateway's ping, its 2 s of slack in _ping_gap, and the 5 s step between reads: not the shell's 300 s
    assert took <= pi_network.PING_WINDOW_S + 2 + 5


def test_no_read_waits_past_the_address_reads(clock):
    lab = Lab(clock, quiet_at=30)
    lab.control()
    assert lab.reads and all(t + ssh_wait <= pi_network.CONTROL_WINDOW_S + 5 for t, _, ssh_wait in lab.reads)


def test_a_pi_that_is_not_lost_still_fails_the_control(clock):
    with pytest.raises(pi_network.Step, match="the negative control proved nothing"):
        Lab(clock).control()


def test_a_pi_lost_only_briefly_still_fails_the_control(clock):
    """Silent for longer than LOST_S in the middle, then answering again with its forever address: not lost."""
    lab = Lab(clock, quiet_at=10, back_at=10 + pi_network.LOST_S + 10)
    lab.pi = lambda cmd, timeout=180, again=True, ssh_wait=300, _pi=lab.pi: (
        _pi(cmd, timeout, again, ssh_wait).replace("valid_lft 300sec preferred_lft 300sec",
                                                   "valid_lft forever preferred_lft forever"))
    with pytest.raises(pi_network.Step, match="the negative control proved nothing"):
        lab.control()


def test_an_address_back_from_plain_dhcp_is_the_proof(clock, capsys):
    Lab(clock, quiet_at=10, back_at=40).control()
    assert "its address is now held by plain DHCP, with a finite lifetime" in capsys.readouterr().out


def test_a_pi_lost_only_after_the_reads_fails_the_control(clock):
    """Its neighbour entry has failed by the end, but its silence is shorter than LOST_S: not proved lost."""
    with pytest.raises(pi_network.Step, match="the negative control proved nothing"):
        Lab(clock, quiet_at=pi_network.PING_WINDOW_S - pi_network.LOST_S / 2).control()


def test_a_control_that_never_ends_fails_instead_of_hanging(clock):
    """The fake clock's limit, checked on its own: a loop that only sleeps ends in an AssertionError."""
    with pytest.raises(AssertionError, match="still running"):
        while True:
            pi_network.time.sleep(5)
