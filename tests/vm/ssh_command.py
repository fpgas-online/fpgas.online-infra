"""The end of a command run over ssh, waited for with a limit."""

import paramiko


def exit_status(channel: paramiko.Channel, timeout: float) -> int:
    """The command's exit status; TimeoutError when the far side has not sent it within `timeout` seconds.

    paramiko's recv_exit_status() waits with no limit at all: the timeout given to exec_command covers reading and
    writing only. A Pi that has lost its network never sends the status, and the job hung until its own limit of
    three hours (#355).
    """
    if not channel.status_event.wait(timeout):
        raise TimeoutError(f"no exit status within {timeout} s")
    return channel.recv_exit_status()
