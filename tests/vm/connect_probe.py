"""Open a TCP connection to each address given and say how each attempt ended.

Run on the virtual gateway by tests/vm/web_terminal_reach.py, as one user and then another, with the gateway's
own python3 (standard library only). Arguments: host:port, IPv6 hosts in brackets ([::1]:22);
`udp:<name>@host:port` sends a DNS query for the A record of <name> instead and waits for the reply. One line per
address on stdout: `<target> <outcome> <seconds>`, where the outcome is `connected` (TCP), `answered` (UDP, a
reply with at least one answer), `rcode<N>` or `no-answer` (a reply without one), `timeout` or the name of the
error (ECONNREFUSED, EPERM, ...). Always exits 0 once every address has been tried: the caller judges.
"""

import errno
import socket
import sys
import time

TIMEOUT = 5.0
QUERY_ID = 0x1234


def dns_query(name: str) -> bytes:
    """A DNS query: id QUERY_ID, recursion desired, one question: "<name> IN A"."""
    labels = b"".join(bytes([len(label)]) + label.encode() for label in name.rstrip(".").split("."))
    header = QUERY_ID.to_bytes(2, "big") + bytes.fromhex("0100" "0001" "0000" "0000" "0000")
    return header + labels + b"\x00" + bytes.fromhex("0001" "0001")


def _udp(name: str, host: str, port: int) -> str:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as s:
        s.settimeout(TIMEOUT)
        s.connect((host, port))
        s.send(dns_query(name))
        reply = s.recv(4096)
    if len(reply) < 12 or int.from_bytes(reply[:2], "big") != QUERY_ID:
        return "not-a-reply"
    rcode = reply[3] & 0x0F
    if rcode:
        return f"rcode{rcode}"
    return "answered" if int.from_bytes(reply[6:8], "big") else "no-answer"


def _tcp(host: str, port: int) -> str:
    with socket.create_connection((host, port), timeout=TIMEOUT):
        return "connected"


def attempt(target: str) -> tuple[str, float]:
    name, at, address = target.removeprefix("udp:").rpartition("@")
    host, _, port = address.rpartition(":")
    host = host.strip("[]")
    start = time.monotonic()
    try:
        outcome = _udp(name, host, int(port)) if target.startswith("udp:") else _tcp(host, int(port))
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
