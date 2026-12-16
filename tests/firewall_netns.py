"""Real packets through the firewall's rendered rules, in network namespaces (tests/test_firewall_netns.py).

Run as root of a user, network and mount namespace of its own (`unshare -r -n -m`), so it needs no privilege and
touches nothing outside: `firewall_netns.py run SETUP.json` builds four namespaces and prints one JSON line with
what each case saw. The other modes run inside one namespace, started by `run` through `ip netns exec`.

    uplink  -- eth-uplink  gateway  v2101 -- board
                           eth-local -- local

The gateway's interfaces carry the names the template expects. The uplink side stands for the router and
everything beyond it: the internet (test-only stand-ins: 203.0.114.0/24 and 2a0f:fff0::/32, outside every
special-purpose block), private networks, and the switches' management addresses, all as addresses of its own, with
listeners on tcp 22, 25, 80, 443 and 6667 and a UDP echo on port 5353. The local side holds a switch address on
eth-local's side.
"""

import json
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

PORTS = [22, 25, 80, 443, 6667]
UDP_PORT = 5353
NFT = os.environ.get("FIREWALL_NETNS_NFT", "nft")


def sh(*args: str, ns: str | None = None, check: bool = True) -> str:
    cmd = (["ip", "netns", "exec", ns] if ns else []) + list(args)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f"{' '.join(cmd)} failed ({r.returncode}): {r.stdout}{r.stderr}")
    return r.stdout


def me(ns: str, *args: str) -> list[str]:
    return ["ip", "netns", "exec", ns, sys.executable, __file__, *args]


def sysctl(ns: str, key: str, value: str) -> None:
    sh("sh", "-c", f"echo {value} > /proc/sys/{key.replace('.', '/')}", ns=ns)


def veth(a: str, a_name: str, b: str, b_name: str) -> None:
    sh("ip", "link", "add", "tmpa", "type", "veth", "peer", "name", "tmpb")
    for name, ns, final in (("tmpa", a, a_name), ("tmpb", b, b_name)):
        sh("ip", "link", "set", name, "netns", ns)
        sh("ip", "link", "set", name, "name", final, ns=ns)
        sh("ip", "link", "set", final, "up", ns=ns)


def address(ns: str, dev: str, cidr: str) -> None:
    sh("ip", "addr", "add", cidr, "dev", dev, *(["nodad"] if ":" in cidr else []), ns=ns)


def build(s: dict) -> None:
    sh("mount", "-t", "tmpfs", "tmpfs", "/run")
    os.makedirs("/run/netns")
    for ns in ("gateway", "uplink", "board", "local"):
        sh("ip", "netns", "add", ns)
        sh("ip", "link", "set", "lo", "up", ns=ns)
    veth("gateway", "eth-uplink", "uplink", "eth0")
    veth("gateway", "eth-local", "local", "eth0")
    veth("gateway", "v2101", "board", "eth0")
    sysctl("gateway", "net.ipv4.ip_forward", "1")
    sysctl("gateway", "net.ipv6.conf.all.forwarding", "1")
    for cidr in s["gateway_uplink"]:
        address("gateway", "eth-uplink", cidr)
    for cidr in s["gateway_local"]:
        address("gateway", "eth-local", cidr)
    for cidr in s["gateway_board"]:
        address("gateway", "v2101", cidr)
    for via in s["gateway_routes"]:
        sh("ip", "-6" if ":" in via else "-4", "route", "add", "default", "via", via, ns="gateway")
    for cidr in s["uplink_addresses"]:
        address("uplink", "eth0", cidr)
    for net, via in s["uplink_routes"]:
        sh("ip", "route", "add", net, "via", via, ns="uplink")
    for cidr in s["board_addresses"]:
        address("board", "eth0", cidr)
    for via in s["board_routes"]:
        sh("ip", "-6" if ":" in via else "-4", "route", "add", "default", "via", via, ns="board")
    for cidr in s["local_addresses"]:
        address("local", "eth0", cidr)
    for via in s["local_routes"]:
        sh("ip", "route", "add", "default", "via", via, ns="local")


def counters(ns: str = "gateway") -> dict[str, int]:
    """Every counter of the boards' chains, by chain and rule."""
    found = {}
    for chain in ("boards_to_uplink", "uplink_to_boards", "boards_blocked"):
        out = sh(NFT, "list", "chain", "inet", "filter", chain, ns=ns, check=False)
        for line in out.splitlines():
            if " counter packets " in line:
                rule = line.strip()
                match, count = rule.split(" counter packets ")
                found[f"{chain}: {match}"] = int(count.split()[0])
    return found


def raised(before: dict, after: dict) -> list[str]:
    return sorted(k for k in after if after[k] > before.get(k, 0))


# ---- the modes that run inside one namespace


def listen(ports: list[int], record: str) -> None:
    """Accept on every address, both families; keep each connection open and write its peer to `record`."""
    socks = []
    for port in ports:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        s.bind(("::", port))
        s.listen(64)
        s.setblocking(False)
        socks.append(s)
    # UDP echoes, one per family, answering from the address each datagram came to (pktinfo): a connected client
    # takes no answer from another of the uplink side's addresses
    echo4 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    echo4.setsockopt(socket.IPPROTO_IP, socket.IP_PKTINFO, 1)
    echo4.bind(("0.0.0.0", UDP_PORT))
    echo6 = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    echo6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    echo6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_RECVPKTINFO, 1)
    echo6.bind(("::", UDP_PORT))
    for echo in (echo4, echo6):
        echo.setblocking(False)
    print("ready", flush=True)
    held = []
    while True:
        for s in socks:
            try:
                conn, peer = s.accept()
            except BlockingIOError:
                continue
            held.append(conn)
            with open(record, "a") as f:
                f.write(json.dumps([s.getsockname()[1], peer[0].removeprefix("::ffff:"), peer[1]]) + "\n")
        for echo, level, kind in ((echo4, socket.IPPROTO_IP, socket.IP_PKTINFO),
                                  (echo6, socket.IPPROTO_IPV6, socket.IPV6_PKTINFO)):
            try:
                data, ancillary, _, peer = echo.recvmsg(512, 256)
            except BlockingIOError:
                continue
            echo.sendmsg([data], [(level, kind, info) for lvl, typ, info in ancillary if (lvl, typ) == (level, kind)],
                         0, peer)
        time.sleep(0.01)


def udp(host: str, port: int) -> None:
    """Send a datagram and wait 3 s for the echo: answered, refused (an ICMP port unreachable came back) or timeout."""
    family, _, _, _, target = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
    s = socket.socket(family, socket.SOCK_DGRAM)
    s.settimeout(3)
    s.connect(target)
    start = time.monotonic()
    try:
        s.send(b"ping")
        s.recv(512)
        outcome = "answered"
    except ConnectionRefusedError:
        outcome = "refused"
    except (TimeoutError, socket.timeout):
        outcome = "timeout"
    print(json.dumps({"outcome": outcome, "ms": round((time.monotonic() - start) * 1000)}), flush=True)


def connect(host: str, port: int, source: str, hold: float) -> None:
    """How a TCP connection ends within 3 s: connected, refused, timeout or unreachable, and how long it took."""
    family, _, _, _, target = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]  # fe80::1%eth0 too
    s = socket.socket(family, socket.SOCK_STREAM)
    s.settimeout(3)
    if source:
        s.bind((source, 0))
    start = time.monotonic()
    try:
        s.connect(target)
        outcome = "connected"
    except ConnectionRefusedError:
        outcome = "refused"
    except (TimeoutError, socket.timeout):
        outcome = "timeout"
    except OSError as error:
        outcome = f"unreachable ({error.strerror})"
    took = round((time.monotonic() - start) * 1000)
    print(json.dumps({"outcome": outcome, "ms": took, "local": list(s.getsockname()[:2])}), flush=True)
    if outcome == "connected" and hold:
        time.sleep(hold)


def _checksum(data: bytes) -> int:
    data += b"\0" * (len(data) % 2)
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


def icmp4(source: str, dest: str, inner_src: str, inner_dst: str, sport: int, dport: int) -> None:
    """Send `fragmentation needed` (type 3 code 4, MTU 1280) from `source` about a TCP packet inner_src -> inner_dst."""
    inner_ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 40, 0, 0x4000, 64, 6, 0,
                           socket.inet_aton(inner_src), socket.inet_aton(inner_dst))
    inner_ip = inner_ip[:10] + struct.pack("!H", _checksum(inner_ip)) + inner_ip[12:]
    inner = inner_ip + struct.pack("!HHI", sport, dport, 0)
    icmp = struct.pack("!BBHHH", 3, 4, 0, 0, 1280) + inner
    icmp = icmp[:2] + struct.pack("!H", _checksum(icmp)) + icmp[4:]
    outer = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(icmp), 0, 0, 64, 1, 0,
                        socket.inet_aton(source), socket.inet_aton(dest))
    s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_RAW)
    s.sendto(outer + icmp, (dest, 0))


def icmp6(source: str, dest: str, inner_src: str, inner_dst: str, sport: int, dport: int) -> None:
    """Send `packet too big` (type 2, MTU 1280) from `source` about a TCP packet inner_src -> inner_dst."""
    inner = (struct.pack("!IHBB", 6 << 28, 20, 6, 64) + socket.inet_pton(socket.AF_INET6, inner_src)
             + socket.inet_pton(socket.AF_INET6, inner_dst) + struct.pack("!HHI", sport, dport, 0))
    s = socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6)
    s.bind((source, 0))
    s.sendto(struct.pack("!BBHI", 2, 0, 0, 1280) + inner, (dest, 0, 0, 0))  # the kernel fills the checksum


def catch(family: str, source: str, seconds: float) -> None:
    """Wait for an ICMP (fragmentation needed) or ICMPv6 (packet too big) error from `source`; print what came."""
    if family == "4":
        s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    else:
        s = socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6)
    s.settimeout(0.2)
    print("ready", flush=True)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            data, peer = s.recvfrom(2048)
        except (TimeoutError, socket.timeout):
            continue
        kind = (data[20], data[21]) if family == "4" else (data[0], data[1])
        if peer[0] == source and kind == ((3, 4) if family == "4" else (2, 0)):
            print(json.dumps({"caught": True}), flush=True)
            return
    print(json.dumps({"caught": False}), flush=True)


# ---- the cases


def try_tcp(ns: str, host: str, port: int, source: str = "") -> dict:
    """A TCP connection, or with source "udp" a UDP datagram, from `ns`; what came of it and which counters rose."""
    before = counters()
    mode = ["udp", host, str(port)] if source == "udp" else ["connect", host, str(port), source, "0"]
    out = subprocess.run(me(ns, *mode), capture_output=True, text=True)
    if out.returncode:
        raise SystemExit(f"connect in {ns} failed: {out.stdout}{out.stderr}")
    result = json.loads(out.stdout.splitlines()[-1])
    result["counted"] = raised(before, counters())
    return result


def related(s: dict, family: str) -> dict:
    """The board holds a connection to the internet; the router's private link address sends an ICMP error about
    it. Does the board get it?"""
    public, router_private, uplink_address, board = (s["public4"], s["router_private4"], s["uplink4"], s["board4"]) \
        if family == "4" else (s["public6"], s["router_private6"], None, s["board6"])
    record = Path(s["record"])
    record.write_text("")
    holder = subprocess.Popen(me("board", "connect", public, "443", "", "6"), stdout=subprocess.PIPE, text=True)
    first = json.loads(holder.stdout.readline())
    if first["outcome"] != "connected":
        holder.kill()
        return {"caught": False, "why": f"the board's connection to {public}:443: {first}"}
    deadline = time.monotonic() + 3
    peers = []
    while time.monotonic() < deadline and not peers:
        peers = [json.loads(line) for line in record.read_text().splitlines() if json.loads(line)[0] == 443]
        time.sleep(0.05)
    if not peers:
        holder.kill()
        return {"caught": False, "why": "the uplink side saw no connection"}
    _, seen_src, seen_port = peers[-1]
    catcher = subprocess.Popen(me("board", "catch", family, router_private, "3"), stdout=subprocess.PIPE, text=True)
    assert catcher.stdout.readline().strip() == "ready"
    sender = "icmp4" if family == "4" else "icmp6"
    dest = uplink_address if family == "4" else board
    sh(sys.executable, __file__, sender, router_private, dest, seen_src, public, str(seen_port), "443", ns="uplink")
    result = json.loads(catcher.stdout.readline())
    catcher.wait()
    holder.kill()
    result["seen_from"] = seen_src
    return result


def run(setup: str) -> None:
    s = json.loads(Path(setup).read_text())
    build(s)
    listeners = []
    for ns, ports in (("uplink", PORTS), ("board", [22]), ("local", [22])):
        p = subprocess.Popen(me(ns, "listen", s["record"] if ns == "uplink" else os.devnull, *map(str, ports)),
                             stdout=subprocess.PIPE, text=True)
        assert p.stdout.readline().strip() == "ready", ns
        listeners.append(p)
    results = {}
    try:
        for variant, rules in (("rule", s["rules"]), ("control", s["control"])):
            sh(NFT, "-f", rules, ns="gateway")
            got = {}
            for name, ns, host, port, source in s["tcp"]:
                got[name] = try_tcp(ns, host, port, source)
            for family in ("4", "6"):
                got[f"ICMP{'v6 packet too big' if family == '6' else ' fragmentation needed'} from the router's "
                    "private link address about a board's connection"] = related(s, family)
            results[variant] = got
    finally:
        for p in listeners:
            p.kill()
    print(json.dumps(results))


if __name__ == "__main__":
    mode, args = sys.argv[1], sys.argv[2:]
    if mode == "run":
        run(args[0])
    elif mode == "listen":
        listen([int(p) for p in args[1:]], args[0])
    elif mode == "udp":
        udp(args[0], int(args[1]))
    elif mode == "connect":
        connect(args[0], int(args[1]), args[2], float(args[3]))
    elif mode in ("icmp4", "icmp6"):
        (icmp4 if mode == "icmp4" else icmp6)(*args[:4], int(args[4]), int(args[5]))
    elif mode == "catch":
        catch(args[0], args[1], float(args[2]))
    else:
        raise SystemExit(f"unknown mode {mode}")
