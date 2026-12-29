"""The uplink counts as the internet for the boards' traffic (issue #371), and Tim's block list, proved on the
running pair.

The server VM's uplink is QEMU's user network: 10.0.2.15 on 10.0.2.0/24, with
QEMU at 10.0.2.2. That address is private, and it is also the runner: a
connection to 10.0.2.2:<port> reaches the runner's 127.0.0.1:<port>, and a
connection to the runner's forwarded port arrives at the gateway from
10.0.2.2. So the runner stands in for a private machine beyond the uplink:

a. the gateway's own connection to it works: the gateway's own traffic is
   outside the rule (its name server, package proxy and the switches'
   management are reached the same way, as output);
b. the Pi's connection to it is refused at once, and the gateway's counter for
   10.0.0.0/8 in boards_to_uplink goes up; the runner sees no connection;
c. the Pi's connection to a public address passes (deb.debian.org, which the
   run reaches anyway);
d. a connection from it to the Pi's forwarded ssh port (10122, switch 1 port 1)
   never reaches the Pi's sshd, and the counter for 10.0.0.0/8 in
   uplink_to_boards goes up.

Tim's block list (boards_blocked), from the Pi's VLAN:

e. tcp 25 and tcp 6667 of a public address (deb.debian.org's) are refused at
   once, and the counters of the mail and IRC rules go up;
f. the switch the test inventory names on eth-local's side (10.21.0.200) is
   refused at once on tcp 22, and the counter of the switch rule goes up: a
   packet the gateway routes between its own interfaces, not to the uplink;
g. what must still work: tcp 80 and 443 to deb.debian.org and tcp 22 to
   github.com (its ssh banner), the gateway's DNS and NTP, and apt's source
   through the gateway's cache.

Not here, because QEMU's user network cannot produce them: an ICMP error from
the router's private address back to a board (the template accepts it as
related, before the checks; tests/test_firewall_private_networks.py), and
anything over IPv6 beyond the uplink (the uplink has none in the VM:
vm_manager.py), the block list's IPv6 rules and the switches' management
networks included: the walker covers those. An ICMPv6
error from a link-local source cannot reach a board through any router: Linux
does not forward a packet whose source is link-local.

Runs before pi_network: its last step leaves the Pi unreachable.
"""

import re
import socket
import threading
import time

PUBLIC = ("deb.debian.org", 80)
OPEN = [("deb.debian.org", 443), ("github.com", 22)]
SWITCH = "10.21.0.200"  # tests/inventory/host_vars/test-vm.yml, switch.host
MAIL = "tcp dport { 25, 465, 587, 2525 }"
IRC = "tcp dport { 194, 994, 6660-6669, 6697, 7000, 7070, 9999 }"

# Run on the Pi: what a board needs from the gateway itself and through it. Prints one line per check.
NEEDS = r"""
import socket, struct, urllib.request
gateway = open("/proc/net/route").read().split("\n")[1:]
gateway = next(socket.inet_ntoa(struct.pack("<L", int(f[2], 16))) for f in (l.split() for l in gateway) if f and f[1] == "00000000")
print("dns", socket.getaddrinfo("deb.debian.org", 80, socket.AF_INET)[0][4][0])
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.settimeout(10)
s.sendto(b"\x1b" + 47 * b"\0", (gateway, 123))
print("ntp", gateway, len(s.recv(512)))
line = next(l for l in open("/etc/apt/sources.list.d/raspi.list") if l.startswith("deb "))
uri, dist = line.split()[1:3]
release = urllib.request.urlopen(f"{uri.rstrip('/')}/dists/{dist}/Release", timeout=60).read()
print("apt", uri, b"Suite:" in release)
"""
BOARD_SSH_PORT = 10122  # switch 1 port 1: <switch><port, two digits>22


class Listener:
    """A TCP listener on the runner's loopback that counts the connections it accepts."""

    def __init__(self):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.accepted += 1
            conn.close()

    def seen(self, count: int, wait: float = 3) -> bool:
        """Whether exactly `count` connections were accepted, waiting up to `wait` s for the accepting thread."""
        deadline = time.monotonic() + wait
        while self.accepted < count and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.accepted == count

    def close(self):
        self.sock.close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _counter(server_sh, chain: str, match: str) -> int:
    out = server_sh(f"sudo nft list chain inet filter {chain}")
    found = re.search(rf"{re.escape(match)} counter packets (\d+)", out)
    if not out.startswith("rc=0\n") or not found:
        raise AssertionError(f"no `{match} counter` in {chain}: {out}")
    return int(found[1])


def _tcp(host: str, port: int) -> str:
    """A shell command that opens a TCP connection and says how it ended, with the time it took."""
    return (f"start=$(date +%s%N); timeout 20 bash -c 'exec 3<>/dev/tcp/{host}/{port}'; rc=$?; "
            f"echo \"rc=$rc took_ms=$(( ($(date +%s%N) - start) / 1000000 ))\"")


def _banner(port: int, wait: float = 20) -> bytes:
    """What the runner reads from its forwarded port within `wait` seconds (b"" if the connection ends first)."""
    data = b""
    with socket.create_connection(("127.0.0.1", port), timeout=wait) as s:
        s.settimeout(wait)
        try:
            while chunk := s.recv(256):
                data += chunk
        except (TimeoutError, ConnectionResetError):
            pass
    return data


def run(pi_sh, server_sh, board_fwd_port: int) -> bool:
    """pi_sh/server_sh run a shell command and return "rc=N\\n<output>"; board_fwd_port is the runner's port that
    QEMU forwards to the gateway's 10122. Prints what it saw; False on the first failure."""
    listener = Listener()
    try:
        out = server_sh(_tcp("10.0.2.2", listener.port))
        print(f"[uplink rule] a. the gateway to 10.0.2.2:{listener.port}: {out.strip()}")
        if "rc=0 took_ms" not in out or not listener.seen(1):
            print("ERROR: the gateway's own connection to a private address beyond the uplink did not work")
            return False

        before = _counter(server_sh, "boards_to_uplink", "ip daddr 10.0.0.0/8")
        out = pi_sh(_tcp("10.0.2.2", listener.port), 60, False)
        after = _counter(server_sh, "boards_to_uplink", "ip daddr 10.0.0.0/8")
        print(f"[uplink rule] b. the Pi to 10.0.2.2:{listener.port}: {out.strip()}; counter {before} -> {after}")
        took = re.search(r"rc=(\d+) took_ms=(\d+)", out)
        if not took or took[1] == "0" or int(took[2]) > 5000 or after <= before or not listener.seen(1):
            print("ERROR: the Pi's connection to a private address beyond the uplink was not refused at once")
            return False

        out = pi_sh(_tcp(*PUBLIC), 60, False)
        print(f"[uplink rule] c. the Pi to {PUBLIC[0]}:{PUBLIC[1]}: {out.strip()}")
        if "rc=0 took_ms" not in out:
            print("ERROR: the Pi did not reach a public address")
            return False

        before = _counter(server_sh, "uplink_to_boards", "ip saddr 10.0.0.0/8")
        banner = _banner(board_fwd_port)
        time.sleep(2)
        after = _counter(server_sh, "uplink_to_boards", "ip saddr 10.0.0.0/8")
        print(f"[uplink rule] d. 10.0.2.2 to the Pi's forwarded ssh port: read {banner[:40]!r}; "
              f"counter {before} -> {after}")
        if banner.startswith(b"SSH-") or after <= before:
            print("ERROR: a connection from a private source beyond the uplink reached the Pi")
            return False
        return _blocked(pi_sh, server_sh)
    finally:
        listener.close()


def _refused(pi_sh, server_sh, host: str, port: int, match: str, what: str) -> bool:
    before = _counter(server_sh, "boards_blocked", match)
    out = pi_sh(_tcp(host, port), 60, False)
    after = _counter(server_sh, "boards_blocked", match)
    print(f"[block list] the Pi to {host}:{port} ({what}): {out.strip()}; counter {before} -> {after}")
    took = re.search(r"rc=(\d+) took_ms=(\d+)", out)
    if not took or took[1] == "0" or int(took[2]) > 5000 or after <= before:
        print(f"ERROR: the Pi's connection to {what} was not refused at once by the block list")
        return False
    return True


def _blocked(pi_sh, server_sh) -> bool:
    out = pi_sh(f"getent ahostsv4 {PUBLIC[0]}")
    public = out.split("\n")[1].split()[0] if out.startswith("rc=0\n") else ""
    if not re.fullmatch(r"[\d.]+", public):
        print(f"ERROR: no IPv4 address for {PUBLIC[0]}: {out}")
        return False
    for port, match, what in ((25, MAIL, "mail"), (6667, IRC, "IRC")):
        if not _refused(pi_sh, server_sh, public, port, match, f"{what} at {PUBLIC[0]}"):
            return False
    if not _refused(pi_sh, server_sh, SWITCH, 22, "ip daddr @fleet_switches4", "a switch on eth-local's side"):
        return False
    for host, port in OPEN:
        out = pi_sh(_tcp(host, port) if port != 22 else f"timeout 20 bash -c 'exec 3<>/dev/tcp/{host}/22; head -c 4 <&3'",
                    60, False)
        print(f"[block list] the Pi to {host}:{port}: {out.strip()}")
        if (port == 22 and not (out.startswith("rc=0\n") and "SSH-" in out)) or (port != 22 and "rc=0 took_ms" not in out):
            print(f"ERROR: the Pi did not reach {host}:{port}")
            return False
    out = pi_sh(f"python3 - <<'PY'\n{NEEDS}\nPY", 180, False)
    print(f"[block list] what a board needs from the gateway: {out.strip()}")
    lines = dict(line.split(" ", 1) for line in out.splitlines()[1:] if " " in line)
    if (not out.startswith("rc=0\n") or not re.fullmatch(r"[\d.]+", lines.get("dns", ""))
            or not lines.get("ntp", "").endswith(" 48") or not lines.get("apt", "").endswith(" True")
            or "raspberrypi.com" in lines.get("apt", "")):
        print("ERROR: the Pi's DNS, NTP or apt through the gateway's cache did not work")
        return False
    return True

