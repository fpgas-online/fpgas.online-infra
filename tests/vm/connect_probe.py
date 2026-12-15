"""Open a TCP connection to each address given and say how each attempt ended.

Run on the virtual gateway by tests/vm/web_terminal_reach.py, as one user and then another, with the gateway's
own python3 (standard library only). Arguments: host:port, IPv6 hosts in brackets ([::1]:22). One line per
address on stdout: `<host:port> <outcome> <seconds>`, where the outcome is `connected`, `timeout` or the name of
the error (ECONNREFUSED, EPERM, ...). Always exits 0 once every address has been tried: the caller judges.
"""

import errno
import socket
import sys
import time

TIMEOUT = 5.0


def attempt(target: str) -> tuple[str, float]:
    host, _, port = target.rpartition(":")
    host = host.strip("[]")
    start = time.monotonic()
    try:
        with socket.create_connection((host, int(port)), timeout=TIMEOUT):
            outcome = "connected"
    except TimeoutError:
        outcome = "timeout"
    except OSError as exc:
        outcome = errno.errorcode.get(exc.errno, f"errno{exc.errno}") if exc.errno else type(exc).__name__
    return outcome, time.monotonic() - start


def main(targets: list[str]) -> None:
    for target in targets:
        outcome, seconds = attempt(target)
        print(f"{target} {outcome} {seconds:.3f}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
