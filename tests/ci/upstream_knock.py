#!/usr/bin/env python3
"""Knock on a site from outside, once, for docs/upstream-gateway/check.md.

Run by .github/workflows/upstream-knock.yml on a GitHub runner, which is
outside every site's network. It sends only the IPv4 lines of the check page
(nc, curl, dig and ssh-keyscan) and prints, for each,
the UTC time, the command, its exit code and its output. Whoever holds the
gateway captures the uplink at the same time and compares.

The capture has to be filtered to this runner's address, which is not known
before the job starts, and a running job's log cannot be read. So the job
first prints its address and then, for --marker-seconds, sends one UDP packet
every five seconds to the site's port 8189 with the payload MARKER. A tcpdump
that matches only that payload shows the runner's address (or the router's,
if the router rewrites sources: that is itself a finding) without seeing
anybody else's traffic. Then the knocks follow.

A knock that fails is an answer, not an error: the job fails only if a tool is
missing, an input is wrong or the site's name does not resolve.
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import time

MARKER = b"fo-knock"  # tcpdump: udp[8:4] = 0x666f2d6b ("fo-k")
MARKER_PORT = 8189
TOOLS = ("nc", "curl", "dig", "ssh-keyscan")
KNOCK_TIMEOUT = 60  # seconds; a knock that takes longer is recorded as timed out
LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def board_ssh_port(text: str) -> int:
    """A per-board ssh port: <switch><two-digit port>22, e.g. 20722."""
    if not text.isdigit() or not text.endswith("22") or len(text) != 5:
        raise argparse.ArgumentTypeError(f"not a per-board ssh port (<switch><pp>22): {text!r}")
    switch, port = int(text[0]), int(text[1:3])
    if switch < 1 or not 1 <= port <= 52:
        raise argparse.ArgumentTypeError(f"switch {switch} port {port} is not a board port: {text!r}")
    return int(text)


def host_name(text: str) -> str:
    labels = text.split(".")
    if len(labels) < 3 or not all(LABEL.match(label) for label in labels) or not labels[-1].isalpha():
        raise argparse.ArgumentTypeError(f"not a site name like welland.fpgas.online: {text!r}")
    return text


def check_tools() -> None:
    missing = [tool for tool in TOOLS if shutil.which(tool) is None]
    if missing:
        sys.exit(f"missing tools: {', '.join(missing)}")
    help_text = subprocess.run(["nc", "-h"], capture_output=True, text=True, check=False)
    if "OpenBSD" not in help_text.stdout + help_text.stderr:
        sys.exit("nc is not netcat-openbsd: its -z and -w would not mean what check.md says")


def public_ipv4() -> str:
    out = subprocess.run(["curl", "-4", "-sS", "--max-time", "10", "https://checkip.amazonaws.com/"],
                         capture_output=True, text=True, check=True).stdout.strip()
    address = ipaddress.IPv4Address(out)
    if not address.is_global:
        sys.exit(f"the runner's address is not a public one: {address}")
    return str(address)


def resolve_a(host: str) -> str:
    out = subprocess.run(["dig", "+short", "A", host], capture_output=True, text=True, check=True).stdout.split()
    addresses = [a for a in out if a.count(".") == 3 and not a.endswith(".")]
    if len(addresses) != 1:
        sys.exit(f"{host} must have exactly one A record, dig printed: {out}")
    return str(ipaddress.IPv4Address(addresses[0]))


def setup_ports(text: str) -> tuple[int, ...]:
    """The setup port's ssh port on each switch, comma separated, e.g. 10122,20122."""
    ports = tuple(board_ssh_port(part) for part in text.split(","))
    if len(set(ports)) != len(ports):
        raise argparse.ArgumentTypeError(f"a port is named twice: {text!r}")
    return ports


def knocks(host: str, address: str, board_port: int,
           closed_setup_ports: tuple[int, ...]) -> list[tuple[str, list[str], bytes | None]]:
    """The check page's IPv4 lines, in its order. (label, argv, stdin).

    The gateway's own ssh (tcp 22) is only knocked as "closed?": over IPv4 it
    is not passed on at Welland, so a password or host-key line there could
    only repeat that refusal. Those lines belong to the IPv6 check (infra
    issue 387).
    """
    nc = ["nc", "-4", "-vz", "-w", "3", address]
    rows: list[tuple[str, list[str], bytes | None]] = [
        ("name, A", ["dig", "+short", "A", host], None),
        ("name, AAAA", ["dig", "+short", "AAAA", host], None),
        ("tcp 80 forwarded", nc + ["80"], None),
        ("tcp 443 forwarded", nc + ["443"], None),
        ("tcp 8189 forwarded", nc + ["8189"], None),
        ("udp 8189 sent (see the capture)", ["nc", "-4", "-u", "-w", "1", address, "8189"], b"x\n"),
        (f"per-board port {board_port} forwarded", nc + [str(board_port)], None),
    ]
    for port in (22, 111, 2049, *closed_setup_ports):
        rows.append((f"closed? tcp {port}", nc + [str(port)], None))
    rows += [
        ("port 80 answers 301", ["curl", "-4", "-sSI", "--max-time", "10", f"http://{host}/"], None),
        ("port 443 and the certificate", ["curl", "-4", "-sSL", "--proto-redir", "=https", "--max-redirs", "3", "--max-time", "20", "-o", "/dev/null",
                                          "-w", "%{http_code}\\n", f"https://{host}/"], None),
        (f"a board's ssh on {board_port}", ["ssh-keyscan", "-4", "-T", "5", "-p", str(board_port), host], None),
    ]
    return rows


def send_markers(address: str, seconds: int) -> None:
    print(f"{now()}  marker: one UDP packet every 5 s to {address}:{MARKER_PORT}, payload {MARKER!r}, "
          f"for {seconds} s", flush=True)
    end = time.monotonic() + seconds
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        while time.monotonic() < end:
            sock.sendto(MARKER, (address, MARKER_PORT))
            time.sleep(5)
    print(f"{now()}  marker: done", flush=True)


def run(rows: list[tuple[str, list[str], bytes | None]]) -> list[tuple[str, str, str, int, str]]:
    results = []
    for label, argv, stdin in rows:
        stamp = now()
        shown = " ".join(argv)
        try:
            proc = subprocess.run(argv, input=stdin, capture_output=True, check=False, timeout=KNOCK_TIMEOUT)
            code, raw = proc.returncode, proc.stdout + proc.stderr
        except subprocess.TimeoutExpired as expired:
            # A knock that hangs is an answer too: record it and go on.
            code = -1
            raw = (expired.stdout or b"") + (expired.stderr or b"") + f"\n(timed out after {KNOCK_TIMEOUT} s)".encode()
        output = raw.decode(errors="replace").strip()
        print(f"\n{stamp}  {label}\n$ {shown}\nexit {code}\n{output}", flush=True)
        results.append((stamp, label, shown, code, output))
        time.sleep(2)  # one knock at a time, so each capture line matches one row
    return results


def summary(runner: str, host: str, address: str, results: list[tuple[str, str, str, int, str]]) -> str:
    lines = [f"# Knocks on {host} ({address}) from {runner}", "",
             "| UTC | Check | Command | Exit | Output (first line) |", "|---|---|---|---|---|"]
    for stamp, label, shown, code, output in results:
        first = output.splitlines()[0] if output else ""
        cell = first.replace("|", "\\|")
        lines.append(f"| {stamp[11:19]} | {label} | `{shown}` | {code} | {cell} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", type=host_name, required=True)
    parser.add_argument("--board-port", type=board_ssh_port, required=True,
                        help="ssh port of one idle board, <switch><pp>22")
    parser.add_argument("--setup-ports", type=setup_ports, default=(10122, 20122),
                        help="ssh ports of the setup port on each switch, which must be closed (default 10122,20122)")
    parser.add_argument("--marker-seconds", type=int, default=300)
    args = parser.parse_args(argv)
    if not 0 <= args.marker_seconds <= 600:
        # with the knocks after it, a 15-minute capture must still cover the whole run
        parser.error("--marker-seconds must be 0 to 600")

    check_tools()
    runner = public_ipv4()
    print(f"{now()}  runner's public IPv4: {runner}", flush=True)
    address = resolve_a(args.host)
    print(f"{now()}  {args.host} A {address}", flush=True)
    if args.marker_seconds:
        send_markers(address, args.marker_seconds)
    results = run(knocks(args.host, address, args.board_port, args.setup_ports))
    text = summary(runner, args.host, address, results)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)
    print("\n" + text, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
