"""pi_password_login_works (tests/vm/run_tests.py) against an in-process SSH server.

The emulated Pi is slow enough to drop a handshake now and then (issue #143).
That must be tried again; a refused password must fail at once.
"""

import socket
import threading
import time
from pathlib import Path

import paramiko
import pytest

from tests.vm import run_tests

PASSWORD = "s3cret"


class _Server(paramiko.ServerInterface):
    def __init__(self, transport, dies_at_login):
        self.transport = transport
        self.dies_at_login = dies_at_login

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        if self.transport.stalls_at_login:
            time.sleep(3)
        if self.dies_at_login:
            self.transport.sock.close()
        return paramiko.AUTH_SUCCESSFUL if (username, password) == ("pi", PASSWORD) else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        def answer():
            channel.sendall(b"pi\n")
            channel.send_exit_status(0)
            channel.close()
        threading.Timer(0.1, answer).start()
        return True


class _Proxied(socket.socket):
    """What open_proxied_socket returns: a stream whose get_transport() is the proxy connection."""

    def get_transport(self):
        return self.proxy


class _Proxy:
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def pi(monkeypatch):
    """Start a Pi; return the proxies opened to it.

    Of the first connections, `dropped` are closed at once, then `silent` get a banner and nothing
    more, then `dies_at_login` break and `stalls_at_login` hang while the password is checked.
    """
    listener = socket.create_server(("127.0.0.1", 0))
    host_key = paramiko.RSAKey.generate(2048)
    proxies = []
    transports = []
    open_connections = []

    def serve(dropped, silent, dies_at_login, stalls_at_login):
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            if dropped:
                dropped -= 1
                conn.close()
                continue
            if silent:
                silent -= 1
                conn.sendall(b"SSH-2.0-silent\r\n")
                open_connections.append(conn)
                continue
            transport = paramiko.Transport(conn)
            transport.add_server_key(host_key)
            transport.stalls_at_login = dies_at_login <= 0 and stalls_at_login > 0
            if transport.stalls_at_login:
                stalls_at_login -= 1
            transport.start_server(server=_Server(transport, dies_at_login > 0))
            dies_at_login -= 1
            transports.append(transport)

    def open_proxied_socket(proxy_jump, key_path, host, port):
        sock = _Proxied()
        sock.connect(listener.getsockname())
        sock.proxy = _Proxy()
        proxies.append(sock.proxy)
        return sock

    def start(dropped=0, silent=0, dies_at_login=0, stalls_at_login=0):
        threading.Thread(target=serve, args=(dropped, silent, dies_at_login, stalls_at_login), daemon=True).start()
        return proxies

    monkeypatch.setattr(run_tests, "open_proxied_socket", open_proxied_socket)
    yield start
    listener.close()
    for connection in [*transports, *open_connections]:
        connection.close()


def login(password):
    return run_tests.pi_password_login_works("10.21.1.1", password, Path("unused"), "unused")


def test_the_right_password_logs_in(pi):
    proxies = pi(dropped=0)
    assert login(PASSWORD) is True
    assert [p.closed for p in proxies] == [True]


def test_a_dropped_handshake_is_tried_again(pi):
    proxies = pi(dropped=2)
    assert login(PASSWORD) is True
    assert [p.closed for p in proxies] == [True] * 3


def test_a_connection_lost_during_the_login_is_tried_again(pi):
    """paramiko reports it as AuthenticationException, the same as a refused password."""
    proxies = pi(dropped=0, dies_at_login=1)
    assert login(PASSWORD) is True
    assert [p.closed for p in proxies] == [True] * 2


@pytest.mark.parametrize("stall", ["silent", "stalls_at_login"])
def test_a_stalled_connection_is_given_up_and_tried_again(pi, monkeypatch, stall):
    """After the banner (key exchange has its own limit) and while the password is checked."""
    monkeypatch.setattr(run_tests, "PASSWORD_LOGIN_STEP_TIMEOUT", 1)
    proxies = pi(**{stall: 1})
    started = time.monotonic()
    assert login(PASSWORD) is True
    assert [p.closed for p in proxies] == [True] * 2
    assert time.monotonic() - started < 10


def test_a_refused_password_fails_at_once(pi, capsys):
    proxies = pi(dropped=0)
    assert login("wrong") is False
    assert [p.closed for p in proxies] == [True]
    assert "password login as pi FAILED" in capsys.readouterr().out


def test_a_pi_that_never_answers_fails(pi, capsys):
    proxies = pi(dropped=99)
    assert login(PASSWORD) is False
    assert [p.closed for p in proxies] == [True] * run_tests.PASSWORD_LOGIN_ATTEMPTS
    assert "no answer" in capsys.readouterr().out
