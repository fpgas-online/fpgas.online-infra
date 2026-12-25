"""The VM test's negative control (tests/vm/pi_network.py, #451): a Pi lost late in the address reads' window is
still seen as lost, because the gateway's ping runs LOST_S past them."""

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
    """The worst of 22-24 Dec: quiet 64 s after the ping began (run 51464039102), which 120 s of ping gave 56 s."""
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
