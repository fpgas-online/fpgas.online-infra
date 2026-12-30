"""pi_password_login_works (tests/vm/run_tests.py): an error after the login is a failure it prints (#405)."""

import paramiko
import pytest

from tests.vm import run_tests


class Client:
    def __init__(self):
        self.closed = False

    def set_missing_host_key_policy(self, _policy):
        pass

    def connect(self, *_args, **_kwargs):
        pass

    def exec_command(self, _command, timeout=None):
        class Out:
            def read(self):
                return b"pi\n"
        return None, Out(), None

    def close(self):
        self.closed = True


@pytest.mark.parametrize("error", [
    TimeoutError("`tmux list-clients` had not ended after 240 s"),  # run_command's limit
    paramiko.SSHException("Channel closed."),  # invoke_shell once the limit closed the connection
    EOFError(),
])
def test_an_error_in_the_shared_session_check_is_a_printed_failure(monkeypatch, capsys, error):
    client = Client()
    monkeypatch.setattr(run_tests, "open_proxied_socket", lambda *args: None)
    monkeypatch.setattr(run_tests.paramiko, "SSHClient", lambda: client)

    def shared_session_fault(_client, _timeout):
        raise error

    monkeypatch.setattr(run_tests, "shared_session_fault", shared_session_fault)
    assert run_tests.pi_password_login_works("10.21.1.1", "pw", None, "jump") is False
    out = capsys.readouterr().out
    assert "[pi] password login as pi FAILED" in out and type(error).__name__ in out
    assert client.closed


def test_a_working_check_is_still_ok(monkeypatch, capsys):
    client = Client()
    monkeypatch.setattr(run_tests, "open_proxied_socket", lambda *args: None)
    monkeypatch.setattr(run_tests.paramiko, "SSHClient", lambda: client)
    monkeypatch.setattr(run_tests, "shared_session_fault", lambda _client, _timeout: None)
    assert run_tests.pi_password_login_works("10.21.1.1", "pw", None, "jump") is True
    assert "share one tmux session" in capsys.readouterr().out
