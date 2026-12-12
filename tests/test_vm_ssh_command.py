"""A command on a Pi that has gone silent must end (#355): the VM test's negative control cuts the Pi off on purpose."""

import threading

import pytest

from tests.vm import run_tests


class Channel:
    """paramiko's, as far as the harness asks it: the status is there once `status_event` is set."""

    def __init__(self, status=None):
        self.status_event = threading.Event()
        self.status = status
        if status is not None:
            self.status_event.set()

    def recv_exit_status(self):
        self.status_event.wait()
        return self.status


class Stream:
    def __init__(self, channel, data=b""):
        self.channel, self.data = channel, data

    def read(self):
        return self.data


class Ssh:
    def __init__(self, status):
        self.status, self.closed = status, False

    def exec_command(self, cmd, timeout):
        channel = Channel(self.status)
        return None, Stream(channel, b"out\n"), Stream(channel)

    def close(self):
        self.closed = True


class Machine:
    """Hands out the given connections, then has none left."""

    def __init__(self, *connections):
        self.connections = list(connections)

    def wait_for_ssh(self, **_):
        if not self.connections:
            raise TimeoutError("SSH not ready")
        return self.connections.pop(0)


def ended(run):
    """The exception (or result) of run(), which must come within seconds."""
    got = []

    def call():
        try:
            got.append(run())
        except Exception as e:  # noqa: BLE001 (handed to the test)
            got.append(e)

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    thread.join(10)
    assert got, "still waiting for a machine that will never answer"
    return got[0]


def test_a_command_on_a_pi_that_stays_lost_ends(tmp_path):
    silent = Ssh(None)
    run = run_tests.pi_shell(Machine(silent), "10.21.1.1", tmp_path / "key", "proxy")
    assert isinstance(ended(lambda: run("true", timeout=0.1)), TimeoutError)
    assert silent.closed


def test_a_pi_that_comes_back_is_asked_once_more(tmp_path):
    run = run_tests.pi_shell(Machine(Ssh(None), Ssh(0)), "10.21.1.1", tmp_path / "key", "proxy")
    assert ended(lambda: run("true", timeout=0.1)) == "rc=0\nout\n"


def test_a_command_on_a_silent_server_ends(tmp_path):
    silent = Ssh(None)
    result = ended(lambda: run_tests.server_run(Machine(silent), tmp_path / "key", "true", timeout=0.1))
    assert isinstance(result, TimeoutError)
    assert silent.closed


@pytest.mark.parametrize("status", [0, 3])
def test_the_status_of_a_command_that_ends_is_its_own(tmp_path, status):
    out = run_tests.server_run(Machine(Ssh(status)), tmp_path / "key", "true")
    assert out == f"rc={status}\nout\n"
