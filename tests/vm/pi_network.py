"""The virtual Pi's network under systemd-networkd (#230), proved on the running pair.

verify-pi has already checked the steady state: networkd manages the uplink,
the lease file is fresh, the gateway acknowledged the Pi within the lease
time, timesyncd's server came from DHCP, and the site holds a network-state
record from this boot. These steps prove what only a test can provoke.
What keeps the NFS root's address is KeepConfiguration=yes and
IgnoreCarrierLoss=yes in the .network that fpgas-uplink-network writes.

1. boot records: the states the uplink went through at boot reached the
   site as network-state records (configured and routable at least).
2. renewal: with the 5 minute per-port lease, the gateway logs a DHCPACK for
   the Pi within RENEW_WAIT_S (T1 is half the lease).
3. networkd restart: the IPv4 address (lifetime forever), the IPv6 address,
   both default routes and the NFS root survive; the gateway answers a
   global IPv6 ping. The link never goes down: the uplink's carrier_down_count
   is the same after the restart as before, and the kernel log shows no
   "Link is Down" for it and no NFS "not responding" or ESTALE since boot
   (at ps1, networkd taking the kernel-configured link down killed the
   NFS mount).
4. gateway DHCP down past the lease: dnsmasq stopped for OUTAGE_S. The Pi
   answers ssh and reads its NFS root every POLL_S and keeps its address
   with lifetime forever. Its lease does expire (networkd logs "DHCPv4
   connection considered critical") and networkd drops nothing ("DHCP lease
   lost" never appears). Once dnsmasq is back, it is acknowledged again
   within RENEW_WAIT_S.
5. carrier loss: the cable is pulled for CABLE_OUT_S (QMP set_link). The
   site receives a no-carrier record and then a routable one, and the
   no-carrier record, taken while the cable was out, still lists the port's
   IPv4 and IPv6 addresses. Without IgnoreCarrierLoss=yes networkd would have
   removed them at that point. Getting the same address back by DHCP later
   would hide that, so this is checked in the record rather than after the
   cable is back. The record is read about a second after the carrier loss,
   and networkd drops the configuration in the carrier-loss handler itself
   (IgnoreCarrierLoss= unset means no delay), so a drop shows in it. The no-carrier record waits in the Pi's spool until the
   broker can be reached.
6. the negative control: the generator's DHCP-only .network in place of ours,
   and networkd started afresh (stopped, its saved link and lease state
   under /run/systemd/netif removed, started: a first start on the link, as
   at ps1), drops the kernel's address (as at ps1: systemd/systemd #44156). The proof is
   the address: it comes
   back from plain DHCP with a finite lifetime, which every check above
   (_forever_v4) rejects, or the Pi stays lost: the gateway's ping gets no
   answer for at least LOST_S at the end of its ping, which runs LOST_S past
   the address reads, and nothing answers ARP for the address. How long the gateway loses the Pi depends on
   how fast DHCP answers (here at once: no-ping), so the gap is reported,
   not judged. The second boot
   (run_tests.second_boot) resets the Pi afterwards.

Each step prints what it read; the first failure returns None.
"""

import json
import re
import shlex
import time

import paramiko

RENEW_WAIT_S = 200      # T1 is 150 s on the 5 min lease; margin for the TCG Pi
OUTAGE_S = 360          # past the 300 s lease (and T2, 262 s)
POLL_S = 30
CABLE_OUT_S = 20
CONTROL_WINDOW_S = 120  # how long the Pi's address is read after the swap
LOST_S = 60  # silence at the end of the gateway's ping that counts as lost for good
# The gateway pings for LOST_S longer than the address is read, so a Pi lost at any time in the reads' window still
# shows LOST_S of silence at the end (#451): how soon after the swap the Pi goes quiet varies from run to run, and a
# Pi that went quiet more than CONTROL_WINDOW_S - LOST_S into a ping as long as the reads failed as "proved nothing".
PING_WINDOW_S = CONTROL_WINDOW_S + LOST_S
DJANGO_DIR = "/srv/www/pib"
SITE_USER = "admin"
# Read from the NFS root (not the tmpfs overlay), with the page cache dropped first so the bytes come from the
# server, not from memory.
NFS_READ = "sync && echo 3 | sudo tee /proc/sys/vm/drop_caches && md5sum /usr/lib/os-release /usr/bin/python3"


class Step(Exception):
    pass


def _forever_v4(pi_sh, address: str) -> str:
    out = pi_sh("ip -o -4 addr show")
    line = next((l for l in out.splitlines() if f" {address}/" in l), "")
    if "valid_lft forever" not in line:
        raise Step(f"{address} is not held with lifetime forever: {out}")
    return line


def _site_records(server_sh, serial: str, after_id: int = 0) -> list[dict]:
    """The site's network-state records for `serial` with an id above `after_id`, in arrival order, from the site's
    database. Arrival order, not the record's time: that is the Pi's clock."""
    code = (
        "import json\n"
        "from fleet.models import BootEvent\n"
        f"q = BootEvent.objects.filter(machine__serial={serial!r}, stage='network-state')\n"
        + f"q = q.filter(id__gt={int(after_id)})\n"
        + "print(json.dumps([{'id': e.id, 'boot_id': e.boot_id, 'addresses': e.detail.get('addresses'), 'ts': e.ts.isoformat(), 'trigger': e.detail.get('trigger'),"
        " 'operational_state': e.detail.get('operational_state'), 'interface': e.detail.get('interface')}"
        " for e in q.order_by('id')]))\n"
    )
    # django_dir and user_name of tests/inventory (group_vars site.yml, host_vars test-vm.yml)
    out = server_sh(f"cd {DJANGO_DIR} && sudo -u {SITE_USER} venv/bin/python manage.py shell --verbosity=0 -c {shlex.quote(code)}")
    rc, _, body = out.partition("\n")
    lines = [l for l in body.splitlines() if l.startswith("[")]
    if rc != "rc=0" or len(lines) != 1:
        raise Step(f"reading the site's records failed: {out}")
    return json.loads(lines[0])


PING_LOG = "ping-uplink.log"  # in the server user's home, not /tmp


def _ping_start(srv, address: str, seconds: int) -> float:
    """Ping the Pi from the server every 0.2 s for `seconds`, in the background, with timestamps (-D). Returns the
    server's clock at the start, the beginning of the window."""
    # The clock is read in the same command that starts the ping, so the window's start is the ping's start.
    return float(srv(f"rm -f {PING_LOG}; date +%s.%N; (nohup ping -D -n -i 0.2 -w {seconds} {address} > {PING_LOG} 2>&1 &)")
                 .strip().splitlines()[0])


def _ping_gap(srv, started: float, seconds: int) -> tuple[float, int]:
    """(the longest time the Pi went unanswered within the window, the number of answers) once the background ping
    has ended. The window runs from `started` for `seconds`: silence before the first answer and after the last
    counts, so a Pi that stops answering for good shows the whole rest of the window as its gap."""
    time.sleep(max(0.0, started + seconds + 2 - float(srv("date +%s.%N").strip())))  # the rest of the window
    stamps = [float(m) for m in re.findall(r"^\[(\d+\.\d+)\] \d+ bytes from", srv(f"cat {PING_LOG}"), re.M)]
    edges = [started, *stamps, started + seconds]
    return max(b - a for a, b in zip(edges, edges[1:])), len(stamps)


def _wait_for_ack(server_sh, address: str, mac: str, since_epoch: str, what: str) -> None:
    deadline = time.monotonic() + RENEW_WAIT_S
    pattern = f"DHCPACK(v2101) {address} {mac}"
    while True:
        out = server_sh(f"sudo journalctl -u dnsmasq --since @{since_epoch} --no-pager -o cat")
        acks = [l for l in out.splitlines() if pattern in l]
        if acks:
            print(f"[net] {what}: {acks[-1]}")
            return
        if time.monotonic() > deadline:
            raise Step(f"{what}: no '{pattern}' in the gateway's journal within {RENEW_WAIT_S} s:\n{out[-3000:]}")
        time.sleep(10)


def _negative_control(pi, pi_sh, srv, uplink: str, address: str, read_serial) -> None:
    """Step 6 of run(): prints the control's proof, or raises Step when it proved nothing. Ends when the
    gateway's ping ends: PING_WINDOW_S after it began."""
    # The negative control (lab only): what killed the NFS root at ps1. That was always networkd's first
    # start on a link it had never managed (systemd/systemd #44156; the reboot loop of the blades at ps1). So: put what
    # systemd-network-generator would write from ip=dhcp (DHCP only, no KeepConfiguration) in place of our
    # .network, stop networkd, remove the state it keeps for the link under /run/systemd/netif (links and
    # leases), and start it. A plain restart is not that: networkd then carries its own state for the link
    # it configured.
    # On this overlay root networkd's own network-root default does not apply (systemd 252 checks / with
    # statfs: the tmpfs overlay, not NFS), so it drops the kernel's address. The proof is the address
    # itself: plain DHCP puts it back with a finite lifetime, which _forever_v4, the check every step above
    # makes, rejects; or the Pi stays lost, as at ps1: the gateway's ping gets no answer for LOST_S and
    # nothing answers ARP for the address. A Pi whose address came back is judged by its lifetime alone; the
    # gap is reported, not judged. The Pi is reset afterwards (the second boot).
    serial_from = len(read_serial())
    started = _ping_start(srv, address, PING_WINDOW_S)
    swap = ("sudo systemd-run --unit=fpgas-negative-control --on-active=2 /bin/sh -c "
       + shlex.quote("rm -f /run/systemd/network/10-fpgas-uplink.network && printf '[Match]\\nName="
                     + uplink + "\\n\\n[Network]\\nDHCP=ipv4\\n' > /run/systemd/network/91-default.network"
                     " && systemctl stop systemd-networkd.socket systemd-networkd"
                     " && rm -f /run/systemd/netif/links/* /run/systemd/netif/leases/*"
                     " && systemctl start systemd-networkd"))
    # The network this is answered over goes away 2 s later: the answer may be lost with it (#355). Asked once
    # only, as the unit cannot be made twice; whether the swap happened is read from the address below.
    try:
        pi(swap, timeout=60, again=False)
    except (OSError, EOFError, paramiko.SSHException) as e:
        print(f"[net] negative control: the Pi's answer to the swap was lost: {type(e).__name__}: {e}")
    proof, lifetimes = "", []
    reads_end = time.monotonic() + CONTROL_WINDOW_S
    while not proof:
        time.sleep(5)
        # Each read is bounded by the time left: a Pi that is lost (the outcome sought) would otherwise hold one read in
        # the shell's 300 s wait for ssh, long after the window and the gateway's ping have ended (#446).
        left = int(reads_end - time.monotonic())
        if left < 1:
            break
        try:
            line = pi(f"ip -o -4 addr show dev {uplink}", timeout=min(20, left), ssh_wait=left)
        except (Step, OSError, EOFError, paramiko.SSHException):  # the Pi may be lost: decided below
            continue
        held = next((l for l in line.splitlines() if f" {address}/" in l), "")
        lifetimes.append(held.strip() or "(no such address)")
        if held and "valid_lft forever" not in held:
            proof = f"its address is now held by plain DHCP, with a finite lifetime: {held.strip()}"
    gap, answers = _ping_gap(srv, started, PING_WINDOW_S)
    if not proof:
        # The Pi stayed lost, the ps1 outcome. The gateway sees it: nothing has answered its ping for at least
        # LOST_S at the end of its ping, and nothing answers ARP for the address (neighbour FAILED or
        # INCOMPLETE). The console's NFS complaint, when the capture shows it, is quoted too.
        neigh = srv(f"ip neigh show {address}").strip()
        complaint = [l for l in read_serial()[serial_from:].splitlines() if "not responding" in l]
        if gap >= LOST_S and any(s in neigh for s in ("FAILED", "INCOMPLETE")):
            proof = (f"it stayed lost: no answer to the gateway's ping for {gap:.0f} s, and the gateway's "
                     f"neighbour entry is '{neigh}'" + (f"; its console: {complaint[0].strip()}" if complaint else ""))
        else:
            try:
                state = pi_sh("sudo systemctl status --no-pager 'fpgas-negative-control*'; ls -l /run/systemd/network; "
                              f"networkctl status --no-pager {uplink}; ip -o -4 addr show dev {uplink}; "
                              "sudo journalctl -b -u systemd-networkd --no-pager -n 80", 60)
            except (OSError, EOFError, paramiko.SSHException) as e:
                state = f"(the Pi could not be read: {type(e).__name__}: {e})"
            raise Step(f"the negative control proved nothing. Address reads after the swap: {lifetimes or 'none'}; "
                       f"longest silence {gap:.1f} s; the gateway's neighbour entry: '{neigh}'. The Pi's state:\n{state}")
    print(f"[net] negative control (the generator's DHCP-only .network, as at ps1): {proof}. The gateway's "
          f"longest wait for an answer: {gap:.2f} s ({answers} answers in {PING_WINDOW_S} s)")


def run(pi_sh, server_sh, set_link, address: str, read_serial) -> str | None:
    """pi_sh/server_sh run a shell command and return "rc=N\\n<output>"; set_link(up) pulls the cable. Returns the
    boot id the steps ran in (the Pi is unreachable after the negative control), or None on a failure. read_serial()
    returns the Pi's console log so far."""
    def pi(cmd: str, timeout: int = 180, again: bool = True, ssh_wait: int = 300) -> str:
        out = pi_sh(cmd, timeout, again, ssh_wait)
        if not out.startswith("rc=0\n"):
            raise Step(f"on the Pi, `{cmd}`: {out}")
        return out.split("\n", 1)[1]

    def srv(cmd: str) -> str:
        out = server_sh(cmd)
        if not out.startswith("rc=0\n"):
            raise Step(f"on the server, `{cmd}`: {out}")
        return out.split("\n", 1)[1]

    try:
        network = pi("cat /run/systemd/network/10-fpgas-uplink.network")
        mac = next(l.split("=", 1)[1].strip() for l in network.splitlines() if l.startswith("MACAddress="))
        uplink = pi(f"grep -l -x {mac} /sys/class/net/*/address").strip().split("/")[-2]
        serial = pi("sed -n 's/^Serial[[:space:]]*: //p' /proc/cpuinfo").strip()
        boot_id = pi("cat /proc/sys/kernel/random/boot_id").strip()
        gw6 = next((l.split("=", 1)[1] for l in network.splitlines() if l.startswith("Gateway=")), "")
        print(f"[net] uplink {uplink} {mac}, serial {serial}, boot {boot_id}, IPv6 gateway {gw6 or '-'}")

        # 1. boot records
        records = [r for r in _site_records(server_sh, serial) if r["boot_id"] == boot_id]
        print(f"[net] boot records: {[(r['trigger'], r['operational_state']) for r in records]}")
        triggers = {r["trigger"] for r in records}
        if not {"configured", "routable"} <= triggers or any(r["interface"] != uplink for r in records):
            raise Step(f"the site holds no configured and routable records of {uplink} from this boot: {records}")

        # 2. renewal
        mark = srv("date +%s").strip()
        _wait_for_ack(server_sh, address, mac, mark, "renewal")

        # 3. networkd restart. The link must not go down (at ps1, networkd taking the kernel-configured link down
        # killed the NFS mount): the carrier_down_count is the same after as before, and since the boot.
        down_before = pi(f"cat /sys/class/net/{uplink}/carrier_down_count").strip()
        started = _ping_start(srv, address, 25)
        pi("sudo systemctl restart systemd-networkd && sleep 10")
        down_after = pi(f"cat /sys/class/net/{uplink}/carrier_down_count").strip()
        gap, answers = _ping_gap(srv, started, 25)
        if gap > 1.0 or answers < 25 / 0.2 * 0.8:
            raise Step(f"the gateway's ping lost the Pi across the networkd restart: longest gap {gap:.2f} s, "
                       f"{answers} answers in 25 s")
        print(f"[net] networkd restart: the gateway's ping (every 0.2 s) saw at most {gap:.2f} s between answers")
        if down_after != down_before:
            raise Step(f"{uplink} went down during the networkd restart: carrier_down_count {down_before} -> {down_after}")
        print(f"[net] networkd restart: {uplink} carrier_down_count stayed {down_before}")
        line = _forever_v4(pi, address)
        routes = pi("ip -4 route show default; ip -6 addr show scope global; ip -6 route show default")
        print(f"[net] after a networkd restart: {line}\n{routes}")
        if f"default via 10.21.0.1 dev {uplink}" not in routes:
            raise Step(f"no IPv4 default route via the gateway after a networkd restart: {routes}")
        if gw6:
            if f"default via {gw6} dev {uplink}" not in routes or "/128 scope global" not in routes:
                raise Step(f"the IPv6 address or default route via {gw6} did not survive a networkd restart")
            print("[net] " + pi(f"ping -6 -c 2 -W 5 {gw6}"))
        print("[net] " + pi(NFS_READ))

        # No link loss and no NFS trouble in the kernel log so far (boot, networkd's start and restart, the
        # outage below adds none either; the cable pull in step 5 is the first deliberate link loss).
        kernel = pi("sudo dmesg")
        trouble = [l for l in kernel.splitlines()
                   if (uplink in l and "Link is Down" in l) or "not responding" in l or "ESTALE" in l
                   or ("nfs" in l.lower() and " EIO" in l)]
        if trouble:
            raise Step("the kernel log shows the uplink down or NFS trouble before any deliberate link loss:\n"
                       + "\n".join(trouble))
        print(f"[net] kernel log: no '{uplink}: Link is Down' and no NFS trouble since boot")

        # 4. the gateway's DHCP down past the lease
        outage_mark = pi("date +%s").strip()
        srv("sudo systemctl stop dnsmasq")
        try:
            outage_end = time.monotonic() + OUTAGE_S
            while time.monotonic() < outage_end:
                time.sleep(POLL_S)
                _forever_v4(pi, address)
                pi(NFS_READ)
            print(f"[net] dnsmasq down {OUTAGE_S} s: the Pi kept {address} (forever) and its NFS root")
            # From the outage's start only: step 3's restart logs the same notice when the client stops.
            log = pi(f"journalctl -u systemd-networkd --since @{outage_mark} --no-pager -o cat")
            if "DHCP lease lost" in log:
                raise Step(f"networkd dropped the lease during the outage:\n{log[-3000:]}")
            critical = [l for l in log.splitlines() if "considered critical" in l]
            if not critical:
                raise Step(f"the lease never expired in {OUTAGE_S} s without the gateway's DHCP, so the outage "
                           f"proved nothing:\n{log[-3000:]}")
            print(f"[net] networkd: {critical[-1]}")
        finally:
            mark = srv("date +%s").strip()
            srv("sudo systemctl start dnsmasq")
        _wait_for_ack(server_sh, address, mac, mark, "first DHCPACK after the outage")

        # still none after the outage
        kernel = pi("sudo dmesg")
        trouble = [l for l in kernel.splitlines()
                   if (uplink in l and "Link is Down" in l) or "not responding" in l or "ESTALE" in l]
        if trouble:
            raise Step("the kernel log shows the uplink down or NFS trouble after the DHCP outage:\n" + "\n".join(trouble))

        # 5. carrier loss
        before = max((r["id"] for r in _site_records(server_sh, serial)), default=0)
        set_link(False)
        time.sleep(CABLE_OUT_S)
        set_link(True)
        time.sleep(30)  # carrier back, networkd routable, the dispatcher's run delivers the spool
        _forever_v4(pi, address)
        print("[net] " + pi("journalctl -b -u networkd-dispatcher --no-pager -o cat | tail -8"))
        deadline = time.monotonic() + 120
        while True:
            records = _site_records(server_sh, serial, before)
            states = [r["operational_state"] for r in records]
            if "no-carrier" in states and "routable" in states[states.index("no-carrier"):]:
                print(f"[net] cable out and in: the site received {states}")
                held = {a["address"] for a in records[states.index("no-carrier")]["addresses"]}
                want = {address} | ({gw6.rsplit("::", 1)[0] + "::" + address.rsplit(".", 1)[1]} if gw6 else set())
                if not want <= held:
                    raise Step(f"while the cable was out the uplink held {sorted(held)}, not {sorted(want)}: "
                               "networkd removed the address on carrier loss")
                print(f"[net] while the cable was out the uplink still held {sorted(want)}")
                break
            if time.monotonic() > deadline:
                raise Step(f"after the cable was out, the site's records after id {before} are {states}; "
                           "want no-carrier then routable")
            time.sleep(10)
        # 6. The negative control (lab only): what killed the NFS root at ps1. _negative_control says how.
        _negative_control(pi, pi_sh, srv, uplink, address, read_serial)
    except (Step, OSError, EOFError, paramiko.SSHException) as e:  # a machine that stopped answering is a failure too
        print(f"ERROR: {type(e).__name__}: {e}")
        return None
    return boot_id
