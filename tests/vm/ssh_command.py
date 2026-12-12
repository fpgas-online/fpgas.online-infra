"""Run a command over ssh with a limit on the whole of it."""

import threading

import paramiko


def run_command(ssh: paramiko.SSHClient, cmd: str, timeout: float) -> tuple[int, str, str]:
    """(exit status, stdout, stderr) of `cmd`. TimeoutError when it has not ended after `timeout` seconds; the
    connection is closed then.

    paramiko waits with no limit for the far side to accept a command, and again for its exit status: the timeout
    of its exec_command covers opening the channel, reading and writing only. A Pi that has lost its network
    answers neither, and the job hung until its own limit of three hours (#355). Closing the connection ends
    every one of those waits.
    """
    gave_up = threading.Event()

    def give_up():
        gave_up.set()
        ssh.close()

    timer = threading.Timer(timeout, give_up)
    timer.daemon = True
    timer.start()
    late = f"`{cmd}` had not ended after {timeout} s"
    try:
        _in, out, err = ssh.exec_command(cmd)
        # Read first: a command with much output ends only once somebody reads it.
        stdout, stderr = (s.read().decode(errors="replace") for s in (out, err))
        rc = out.channel.recv_exit_status()
    except (paramiko.SSHException, OSError, EOFError) as e:
        if gave_up.is_set():
            raise TimeoutError(late) from e
        raise
    finally:
        timer.cancel()
    if gave_up.is_set():  # the closed connection ended the reading: what came is not the whole
        raise TimeoutError(late)
    return rc, stdout, stderr
