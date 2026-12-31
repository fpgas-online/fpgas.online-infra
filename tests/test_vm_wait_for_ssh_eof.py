"""An sshd that closes the connection during the handshake is "not ready yet" until the wait's deadline (issue 507).

Run 52921518664's server VM did this 30 s after boot, and the EOFError paramiko raised escaped
VMManager.wait_for_ssh as a traceback. Here a local socket sends an SSH banner and closes, every time.
"""

import socket
import threading
import time

import pytest

from tests.vm.vm_manager import VMManager


@pytest.fixture
def closes_during_handshake():
    """A port whose every connection gets an SSH banner and is then closed; yields (port, connections seen)."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    seen = []

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:  # the listening socket was closed: the test is over
                return
            seen.append(1)
            conn.sendall(b"SSH-2.0-OpenSSH_test\r\n")
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1], seen
    server.close()


def test_a_peer_that_keeps_closing_fails_at_the_deadline_naming_the_error(tmp_path, closes_during_handshake):
    port, seen = closes_during_handshake
    start = time.monotonic()
    with pytest.raises(TimeoutError) as raised:
        VMManager("server", tmp_path).wait_for_ssh(port=port, timeout=5)
    assert time.monotonic() - start >= 5  # not one attempt and out: tried again until the deadline
    assert len(seen) >= 2
    assert str(raised.value).startswith("[server] SSH not ready after 5s (last error: ")
    assert "(last error: EOFError" in str(raised.value)
