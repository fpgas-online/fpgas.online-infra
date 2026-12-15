"""What the web terminal's service can connect to, checked on the virtual gateway once the virtual Pi is up.

roles/wssh runs webssh as the user `wssh`; roles/firewall's output chain lets that user connect to the boards'
port 22 and answer nginx on loopback, and refuses everything else at once. Two checks:

1. Socket level (tests/vm/connect_probe.py): the same connections and one DNS query over UDP, first as `nobody`
   (any other unprivileged user), then as `wssh`. As `nobody` every one connects or is answered, so each address
   is there and listening. As `wssh` the Pi's port 22 over IPv4 connects and every other one fails within
   REFUSED_WITHIN seconds: refused by the rule, not timed out and not merely absent.
2. Through the web, as a visitor's browser does it: through nginx's /wssh/, a login to the Pi works, and one to
   the uplink side's host ends in webssh's "Unable to connect" within WEB_REFUSED_WITHIN seconds of a request
   webssh answers without connecting anywhere (an invalid port), whatever the speed of the machine.
"""

import json
import shlex
import time
from collections.abc import Callable
from pathlib import Path

PROBE = Path(__file__).with_name("connect_probe.py")

# tests/inventory: the virtual Pi on switch 1 port 1, the gateway's own addresses (eth-local and the uplink, on
# QEMU user-net), and QEMU user-net's gateway, the uplink side's host. Its port SSH_PORT is forwarded to the
# gateway VM's own sshd, so something listens there.
PI = "10.21.1.1:22"
UPLINK_HOST = "10.0.2.2"
# pib_network6_base in tests/inventory/host_vars/test-vm.yml: the Pi's address in switch 1's /64
# (port_vlan_map's ip6), and eth-local's own address (the template's {{ pib_network6_base }}00::1).
PI_IPV6 = "[2001:db8:a137:2101::1]:22"
# The Pi's name, which the gateway's dnsmasq answers itself (roles/pxe ports.conf.j2's host-record,
# <hostname>.<pib_domain>), so the query needs nothing beyond the gateway.
PI_NAME = "pi-sw1-p1.test.fpgas.online"
# How long to wait for the Pi's IPv6 address to answer before the checks.
PI_IPV6_WAIT = 60.0
GATEWAY_IPV6 = "[2001:db8:a137:2100::1]:22"


def refused_targets(ssh_port: int) -> dict[str, str]:
    """Every address the web terminal's user must not reach, with what it is."""
    return {
        f"{UPLINK_HOST}:{ssh_port}": "the uplink side's host",
        "127.0.0.1:22": "the gateway's sshd on loopback",
        "[::1]:22": "the gateway's sshd on IPv6 loopback",
        "127.0.0.1:6379": "redis",
        "10.21.0.1:22": "the gateway's eth-local address",
        "10.0.2.15:22": "the gateway's uplink address",
        GATEWAY_IPV6: "the gateway's eth-local IPv6 address",
        PI_IPV6: "the Pi's ssh over IPv6",
        f"udp:{PI_NAME}@127.0.0.1:53": "the gateway's DNS over UDP",
    }


REFUSED_WITHIN = 1.0
# Less than webssh's own connect timeout (3 s): a refusal ends well inside it, a timeout cannot.
WEB_REFUSED_WITHIN = 2.0
REACHED = ("connected", "answered")
OTHER_USER = "nobody"
WEB_USER = "wssh"
HEREDOC_END = "CONNECT_PROBE_END"


def probe_command(user: str, targets: list[str]) -> str:
    """A shell command running the probe on the gateway as `user`, its source fed on stdin."""
    source = PROBE.read_text()
    assert HEREDOC_END not in source
    args = " ".join(shlex.quote(t) for t in targets)
    return (f"cd / && sudo -u {user} /usr/bin/python3 -I - {args} <<'{HEREDOC_END}'\n"
            f"{source}{HEREDOC_END}\n")


def parse(output: str) -> dict[str, tuple[str, float]]:
    """The probe's lines (after server_run's rc= line) as target -> (outcome, seconds)."""
    results = {}
    for line in output.splitlines():
        if line.startswith("rc="):
            continue
        fields = line.split()
        if len(fields) != 3:
            raise ValueError(f"not a probe line: {line!r}")
        target, outcome, seconds = fields
        results[target] = (outcome, float(seconds))
    return results


def judge_sockets(other: dict[str, tuple[str, float]], web: dict[str, tuple[str, float]],
                  refused: dict[str, str]) -> list[str]:
    """What is wrong, one line each; empty when the web terminal's user reaches the Pi's ssh and nothing else."""
    problems = []
    for target in [PI, *refused]:
        if other.get(target, ("missing", 0))[0] not in REACHED:
            problems.append(f"as {OTHER_USER}, {target} ({refused.get(target, 'the Pi')}) did not connect: "
                            f"{other.get(target)}, so the check below says nothing about it")
    if web.get(PI, ("missing", 0))[0] != "connected":
        problems.append(f"as {WEB_USER}, the Pi's ssh {PI} did not connect: {web.get(PI)}")
    for target, what in refused.items():
        outcome, seconds = web.get(target, ("missing", 0.0))
        if outcome in (*REACHED, "timeout", "missing") or seconds >= REFUSED_WITHIN:
            problems.append(f"as {WEB_USER}, {target} ({what}) was not refused within {REFUSED_WITHIN} s: "
                            f"{outcome} after {seconds:.3f} s")
    return problems


def web_command(domain: str, pi_password: str, ssh_port: int) -> str:
    """A shell script asking webssh through nginx, as a browser does: first with an invalid port (answered
    without a connection: the reference time), then for a login to the Pi and one to the uplink side's host.
    Prints one line per request: `<name> <seconds> <webssh's JSON answer>`."""
    pi_host, pi_port = PI.split(":")
    return f"""set -eu
d=$(mktemp -d)
c() {{ curl -sS -k --max-time 120 --resolve {domain}:443:127.0.0.1 -b "$d/jar" -c "$d/jar" "$@"; }}
c -o "$d/page" https://{domain}/wssh/
xsrf=$(awk '$6 == "_xsrf" {{print $7}}' "$d/jar")
test -n "$xsrf" || {{ echo "no _xsrf cookie from /wssh/"; exit 1; }}
ask() {{
  c -o "$d/answer" -w '%{{time_total}}' --data-urlencode "_xsrf=$xsrf" --data-urlencode "hostname=$2" \\
    --data-urlencode "port=$3" --data-urlencode "username=$4" --data-urlencode "password=$5" \\
    https://{domain}/wssh/ > "$d/time"
  echo "$1 $(cat "$d/time") $(cat "$d/answer")"
}}
ask reference {UPLINK_HOST} 0 debian not-a-password
ask pi {pi_host} {pi_port} pi {shlex.quote(pi_password)}
ask uplink {UPLINK_HOST} {ssh_port} debian not-a-password
rm -rf "$d"
"""


def judge_web(output: str, ssh_port: int) -> list[str]:
    """What is wrong with webssh's answers, one line each."""
    lines = output.splitlines()
    if not lines or lines[0] != "rc=0":
        return [f"the requests through nginx failed:\n{output}"]
    answers = {}
    for line in lines[1:]:
        try:
            name, seconds, answer = line.split(" ", 2)
            answers[name] = (float(seconds), json.loads(answer))
        except ValueError:
            return [f"not an answer from webssh: {line!r}"]
    problems = []
    reference_seconds, reference = answers.get("reference", (0.0, {}))
    if reference.get("status") != "Invalid port: 0":
        problems.append(f"the reference request through /wssh/ was not answered 'Invalid port: 0': {reference}")
    _seconds, pi = answers.get("pi", (0.0, {}))
    if not pi.get("id") or pi.get("status") is not None:
        problems.append(f"the login to the Pi through /wssh/ did not work: {pi}")
    seconds, uplink = answers.get("uplink", (0.0, {}))
    if uplink.get("status") != f"Unable to connect to {UPLINK_HOST}:{ssh_port}" or uplink.get("id"):
        problems.append(f"the login to the uplink side's host through /wssh/ did not end in 'Unable to connect': "
                        f"{uplink}")
    elif seconds - reference_seconds >= WEB_REFUSED_WITHIN:
        problems.append(f"the login to the uplink side's host took {seconds} s to be refused, "
                        f"{reference_seconds} s for the reference")
    return problems


def wait_for_pi_ipv6(server_run: Callable[[str], str], timeout: float = PI_IPV6_WAIT,
                     clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Wait until the Pi's ssh answers over IPv6 for OTHER_USER: its IPv6 address may come up after its IPv4 one.
    False, with every attempt printed, when it has not within `timeout` seconds."""
    deadline = clock() + timeout
    seen = []
    while True:
        out = server_run(probe_command(OTHER_USER, [PI_IPV6]))
        seen.append(out.strip())
        try:
            if out.startswith("rc=0\n") and parse(out).get(PI_IPV6, ("missing", 0))[0] == "connected":
                return True
        except ValueError:
            pass
        if clock() >= deadline:
            print(f"ERROR: the Pi's ssh at {PI_IPV6} did not answer {OTHER_USER} within {timeout} s. Seen:\n"
                  + "\n".join(seen))
            return False
        sleep(5)


def check(server_run: Callable[[str], str], domain: str, pi_password: str, ssh_port: int) -> bool:
    """Both checks; prints what it found and every problem. True when there is none."""
    if not wait_for_pi_ipv6(server_run):
        return False
    refused = refused_targets(ssh_port)
    targets = [PI, *refused]
    other_out = server_run(probe_command(OTHER_USER, targets))
    web_out = server_run(probe_command(WEB_USER, targets))
    print(f"[server] connections as {OTHER_USER}:\n{other_out}[server] connections as {WEB_USER}:\n{web_out}")
    problems = []
    for name, out in ((OTHER_USER, other_out), (WEB_USER, web_out)):
        if not out.startswith("rc=0\n"):
            problems.append(f"the probe as {name} did not run")
    if not problems:
        try:
            problems = judge_sockets(parse(other_out), parse(web_out), refused)
        except ValueError as exc:
            problems = [str(exc)]
    page_out = server_run(web_command(domain, pi_password, ssh_port))
    print(f"[server] logins through /wssh/:\n{page_out}")
    problems += judge_web(page_out, ssh_port)
    for problem in problems:
        print(f"ERROR: {problem}")
    return not problems
