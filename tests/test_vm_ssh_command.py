"""A command on a machine that has gone silent must end (#355): the VM test's negative control cuts the Pi off on
purpose. Against a real ssh server in this process, which goes silent at each step in turn."""

import socket
import threading

import paramiko
import pytest

from tests.vm import pi_network, run_tests
from tests.vm.ssh_command import run_command

HOST_KEY = paramiko.RSAKey.generate(2048)
STEPS = ["accepting the command", "its output", "its exit status"]
BIG = 5 * 1024 * 1024  # more than the window of a channel, 2 MiB


class _Server(paramiko.ServerInterface):
    def __init__(self, silent_at, released):
        self.silent_at, self.released = silent_at, released

    def get_allowed_auths(self, username):
        return "none"

    def check_auth_none(self, username):
        return paramiko.AUTH_SUCCESSFUL

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        if self.silent_at == STEPS[0]:
            self.released.wait()
            return False
        # after this returns, and the client has been told that its command was accepted
        answer = threading.Timer(0.1, self.answer, args=(channel, command.decode()))
        answer.daemon = True
        answer.start()
        return True

    def answer(self, channel, command):
        channel.sendall(b"some ")
        if self.silent_at == STEPS[1]:
            return
        channel.sendall(b"x" * BIG if command == "big" else b"output\n")
        channel.sendall_stderr(b"a warning\n")
        channel.shutdown_write()
        if self.silent_at != STEPS[2]:
            channel.send_exit_status(3)
            channel.close()


@pytest.fixture
def connect():
    """connect(silent_at) -> a client of a new server that goes silent at that step (None: it never does)."""
    released, transports, clients = threading.Event(), [], []

    def start(silent_at=None):
        ours, theirs = socket.socketpair()
        transport = paramiko.Transport(theirs)
        transport.add_server_key(HOST_KEY)
        transport.start_server(event=threading.Event(), server=_Server(silent_at, released))
        transports.append(transport)
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect("in-process", username="pi", sock=ours, auth_strategy=_NoAuth())
        clients.append(client)
        return client

    yield start
    released.set()
    for c in [*clients, *transports]:
        c.close()


class _NoAuth(paramiko.auth_strategy.AuthStrategy):
    def __init__(self):
        super().__init__(ssh_config=paramiko.SSHConfig())

    def get_sources(self):
        yield paramiko.auth_strategy.NoneAuth(username="pi")


class Machine:
    """Hands out the given connections, then has none left."""

    def __init__(self, *connections):
        self.connections = list(connections)

    def wait_for_ssh(self, **_):
        if not self.connections:
            raise TimeoutError("SSH not ready")
        return self.connections.pop(0)


def ended(run):
    """The exception or result of run(), which must come within seconds."""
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


def test_a_command_that_ends_gives_its_status_and_output(connect):
    assert run_command(connect(), "true", 10) == (3, "some output\n", "a warning\n")


def test_a_command_with_more_output_than_the_window_ends(connect):
    rc, out, _ = ended(lambda: run_command(connect(), "big", 30))
    assert (rc, len(out)) == (3, BIG + len("some "))


@pytest.mark.parametrize("step", STEPS)
def test_silence_at_any_step_ends_the_wait(connect, step):
    ssh = connect(step)
    result = ended(lambda: run_command(ssh, "true", 0.5))
    assert isinstance(result, TimeoutError) and "`true` had not ended after 0.5 s" in str(result)


@pytest.mark.parametrize("step", STEPS)
def test_a_pi_that_stays_lost_ends_the_command(connect, tmp_path, step):
    run = run_tests.pi_shell(Machine(connect(step)), "10.21.1.1", tmp_path / "key", "proxy")
    assert isinstance(ended(lambda: run("true", timeout=0.5)), TimeoutError)


@pytest.mark.parametrize("step", STEPS)
def test_a_pi_that_comes_back_is_asked_once_more(connect, tmp_path, step):
    run = run_tests.pi_shell(Machine(connect(step), connect()), "10.21.1.1", tmp_path / "key", "proxy")
    assert ended(lambda: run("true", timeout=0.5)) == "rc=3\nsome output\na warning\n"


def test_a_command_that_must_not_run_twice_does_not(connect, tmp_path):
    pi = Machine(connect(STEPS[2]), connect())
    run = run_tests.pi_shell(pi, "10.21.1.1", tmp_path / "key", "proxy")
    assert isinstance(ended(lambda: run("true", timeout=0.5, again=False)), TimeoutError)
    assert len(pi.connections) == 1
    assert run("true") == "rc=3\nsome output\na warning\n"  # the next command has a new connection


def test_a_pi_that_stops_answering_is_a_failure_of_the_network_test_not_a_traceback(capsys):
    """phase_pi prints the server's view of the Pi and the Pi's console only when run() returns."""
    def lost(cmd, timeout, again, ssh_wait=300):
        raise TimeoutError("no answer")

    assert pi_network.run(lost, lost, lambda up: None, "10.21.1.1", lambda: "") is None
    assert "ERROR: TimeoutError: no answer" in capsys.readouterr().out


def test_a_server_that_goes_silent_ends_the_command(connect, tmp_path):
    result = ended(lambda: run_tests.server_run(Machine(connect(STEPS[0])), tmp_path / "key", "true", timeout=0.5))
    assert isinstance(result, TimeoutError)


def test_the_second_boot_tries_again_when_the_pi_goes_silent(connect, tmp_path, monkeypatch):
    class Pi(Machine):
        class monitor:
            command = staticmethod(lambda _: None)

    monkeypatch.setattr(run_tests, "run_command", lambda ssh, cmd, _: run_command(ssh, cmd, 0.5))
    monkeypatch.setattr(run_tests.time, "sleep", lambda _: None)
    pi = Pi(connect(STEPS[0]), connect())
    pi.serial_log = tmp_path / "pi-serial.log"  # second_boot reads the console for a kernel fault; none here
    # The new boot id is what the Pi answered: the fake answers every command with "some output".
    assert ended(lambda: run_tests.second_boot(pi, "first", "10.21.1.1", tmp_path / "key", "proxy")) == "some output"
