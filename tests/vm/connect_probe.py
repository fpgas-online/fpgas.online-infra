"""Open a TCP connection to each address given and say how each attempt ended.

Run on the virtual gateway by tests/vm/web_terminal_reach.py, as one user and then another, with the gateway's
own python3 (standard library only). Arguments: host:port, IPv6 hosts in brackets ([::1]:22); `udp:host:port`
sends a DNS query for the root's NS records instead and waits for an answer. One line per address on stdout:
`<target> <outcome> <seconds>`, where the outcome is `connected` (TCP), `answered` (UDP), `timeout` or the name of
the error (ECONNREFUSED, EPERM, ...). Always exits 0 once every address has been tried: the caller judges.
"""

import errno
import socket
import sys
import time

TIMEOUT = 5.0
# A DNS query: id 0x1234, recursion desired, one question: ". IN NS".
DNS_QUERY = bytes.fromhex("123401000001000000000000" "00" "0002" "0001")


def _udp(host: str, port: int) -> str:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as s:
        s.settimeout(TIMEOUT)
        s.connect((host, port))
        s.send(DNS_QUERY)
        s.recv(4096)
    return "answered"


def _tcp(host: str, port: int) -> str:
    with socket.create_connection((host, port), timeout=TIMEOUT):
        return "connected"


def attempt(target: str) -> tuple[str, float]:
    udp = target.startswith("udp:")
    host, _, port = target.removeprefix("udp:").rpartition(":")
    host = host.strip("[]")
    start = time.monotonic()
    try:
        outcome = (_udp if udp else _tcp)(host, int(port))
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
