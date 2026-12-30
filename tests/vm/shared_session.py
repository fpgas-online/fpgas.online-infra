"""Do interactive logins to the Pi join the shared tmux session (#310)?"""

import threading
import time

import paramiko

from tests.vm.ssh_command import run_command

REPLY = "/tmp/shared-session-check"
# One line per terminal attached to tmux: the group of the session it shows.
CLIENTS = "tmux list-clients -F '#{session_group}'"


def shared_session_fault(ssh: paramiko.SSHClient, timeout: float, poll: float = 2) -> str | None:
    """Log in twice on a terminal, as two visitors do. What is wrong, or None.

    Both logins must show the session group `default`, and what is typed into one must reach a bash that finds
    the commands in /sbin. `timeout` is for each step: the emulated Pi is slow.
    """
    def wait_for(what, command, right):
        until = time.monotonic() + timeout
        while True:
            rc, out, err = run_command(ssh, command, timeout)
            if right(out):
                return None
            if time.monotonic() > until:
                return f"{what}: `{command}` gave rc={rc} {(out + err).strip()!r}"
            time.sleep(poll)

    terminals = []  # paramiko hangs up a terminal nobody refers to
    for login in (1, 2):
        # Opening a terminal has no limit of its own in paramiko; closing the connection ends the wait.
        limit = threading.Timer(timeout, ssh.close)
        limit.daemon = True
        limit.start()
        try:
            terminals.append(ssh.invoke_shell(term="xterm-256color", width=132, height=43))
        finally:
            limit.cancel()
        fault = wait_for(f"login {login} did not join the shared tmux session", CLIENTS,
                         lambda out: out.split().count("default") >= login)
        if fault:
            return fault
    # A file left by an earlier check on the same Pi would answer for this one (#405).
    rc, out, err = run_command(ssh, f"rm -f {REPLY}", timeout)
    if rc:
        return f"`rm -f {REPLY}` gave rc={rc} {(out + err).strip()!r}"
    terminals[-1].send(f'echo "$BASH_VERSION $PATH" > {REPLY}\r')
    return wait_for("the login's window has no bash with /sbin on its PATH", f"cat {REPLY}",
                    lambda out: bool(out.split()) and out.split()[0][0].isdigit() and "/sbin" in out.split()[-1].split(":"))
