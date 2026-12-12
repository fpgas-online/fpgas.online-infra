"""pi_password_login_works (tests/vm/run_tests.py) against an in-process SSH server.

The emulated Pi is slow enough to drop a handshake now and then (issue #143).
That must be tried again; a refused password must fail at once.
"""

import socket
import threading
from pathlib import Path

import paramiko
import pytest

from tests.vm import run_tests

PASSWORD = "s3cret"


class _Server(paramiko.ServerInterface):
    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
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
    """Start a Pi that drops the first `dropped` connections; return the proxies opened to it."""
    listener = socket.create_server(("127.0.0.1", 0))
    host_key = paramiko.RSAKey.generate(2048)
    proxies = []
    transports = []

    def serve(dropped):
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            if dropped:
                dropped -= 1
                conn.close()
                continue
            transport = paramiko.Transport(conn)
            transport.add_server_key(host_key)
            transport.start_server(server=_Server())
            transports.append(transport)

    def open_proxied_socket(proxy_jump, key_path, host, port):
        sock = _Proxied()
        sock.connect(listener.getsockname())
        sock.proxy = _Proxy()
        proxies.append(sock.proxy)
        return sock

    def start(dropped):
        threading.Thread(target=serve, args=(dropped,), daemon=True).start()
        return proxies

    monkeypatch.setattr(run_tests, "open_proxied_socket", open_proxied_socket)
    yield start
    listener.close()
    for transport in transports:
        transport.close()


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
