"""The versioned Pi NFS root in the VM test (the spec's "In the VM CI", steps 2 to 4).

site.yml's converge deployed and published version A, which the Pi booted; tests/vm/nfsroot_version_b.yml built
version B and left it unpublished. Here, with the Pi still up on A:

- B is published, and one command on the Pi reads through the NFS root and runs the watchdog's check. Nothing may
  answer ESTALE, and the watchdog must have a reboot scheduled: its marker now names B.
- The Pi is reset (run_tests.second_boot). The serial log after the reset must show the kernel mounting B's root.
- On the server, current, every published marker and the boot file TFTP serves name B.
- After verify-pi has passed on B, the harness rolls back to A and checks the server names A again. The Pi is not
  rebooted again.

The functions take the harness's command runners (`server`, `pi`: a shell command in, "rc=N\\n" and the output
back), so their logic is tested without a VM (tests/test_nfsroot_versions_vm.py).
"""

import json
import re
import shlex
from collections.abc import Callable

BASE = "/srv/nfs/rpi"
# What the kernel and the C library say for ESTALE.
STALE = "Stale file handle"
# The NFS root's boot file the Pi's firmware fetches first from the per-port TFTP root (current/boot).
TFTP_CMDLINE = "cmdline.txt"

Run = Callable[[str], str]


def rc_of(out: str) -> int:
    first = out.split("\n", 1)[0]
    if not first.startswith("rc="):
        raise ValueError(f"not a harness command result: {first!r}")
    return int(first[3:])


def body(out: str) -> str:
    return out.split("\n", 1)[1] if "\n" in out else ""


def listing(server: Run) -> dict:
    """`nfsroot-generation list` (JSON): current, and each entry of versions/ with published, marker, version."""
    out = server(f"sudo nfsroot-generation list {BASE}")
    if rc_of(out) != 0:
        raise AssertionError(f"nfsroot-generation list failed:\n{out}")
    return json.loads(body(out))


def a_and_b(listed: dict) -> tuple[str, str]:
    """(A, B): the current version, and the one version never published (the harness's B)."""
    orphans = [v["name"] for v in listed["versions"] if not v["published"]]
    if listed.get("current") is None or len(orphans) != 1:
        raise AssertionError(f"expected current to name version A and exactly one unpublished version B: {listed}")
    if orphans[0] == listed["current"]:
        raise AssertionError(f"the unpublished version is current: {listed}")
    return listed["current"], orphans[0]


def publish(server: Run, name: str, rollback: bool = False) -> str:
    """Publish `name`, or roll back to it; the command's output. Fails loudly."""
    cmd = "rollback" if rollback else "publish"
    out = server(f"sudo nfsroot-generation {cmd} {BASE} {shlex.quote(name)}")
    print(f"[nfsroot] {cmd} {name}:\n{out}")
    if rc_of(out) != 0:
        raise AssertionError(f"nfsroot-generation {cmd} {name} failed")
    return out


# One command on the Pi, through the NFS root after B's publish: the file whose ESTALE broke ssh in September, a file
# that differs in B, a binary from the lower layer, the watchdog's check (the timer runs only every 60 s) and its
# status. The marker /etc/nfsroot-watchdog/generation is not read through the overlay: publish replaced A's, so that
# one file may answer ESTALE there, as expected.
PI_AFTER_PUBLISH = (
    "set -x; cat /home/pi/.ssh/authorized_keys > /dev/null && cat /etc/fstab && /usr/bin/uname -a"
    " && sudo nfsroot-watchdog check && nfsroot-watchdog status"
)


def pi_after_publish(pi: Run, a: str, b: str) -> bool:
    """The Pi, still on A, reads through its root without ESTALE, and its watchdog has a reboot scheduled."""
    out = pi(PI_AFTER_PUBLISH)
    print(f"[pi] after publishing {b}:\n{out}")
    problems = []
    if rc_of(out) != 0:
        problems.append("the command failed")
    if STALE in out:
        problems.append(f"a read answered ESTALE ({STALE})")
    if f"/versions/{a}/root" not in out:
        problems.append(f"/etc/fstab does not name A's root ({BASE}/versions/{a}/root)")
    if not re.search(r"^reboot at:\s+\S", out, re.M):
        problems.append("nfsroot-watchdog status shows no scheduled reboot")
    if not re.search(rf"^version:\s+{re.escape(a)}$", out, re.M):
        problems.append(f"nfsroot-watchdog status does not say the Pi booted version {a}")
    for p in problems:
        print(f"ERROR: after publishing {b}: {p}")
    return not problems


# The command each new login runs: the file whose ESTALE broke ssh in September, then who it is.
LOGIN_COMMAND = "cat /home/pi/.ssh/authorized_keys > /dev/null && id -un"


def gateway_key_login_command(host: str) -> str:
    """A new key login from the gateway, as verify-pi's "The gateway jump account reaches this Pi with its own key"
    makes it: the jump account (roles/jump, `pi` on the gateway) runs ssh with its own key; BatchMode, so a refused
    key fails instead of asking for the password."""
    inner = f"ssh -o BatchMode=yes -o ConnectTimeout=60 pi@{host} {shlex.quote(LOGIN_COMMAND)}"
    return f"sudo su - pi -c {shlex.quote(inner)}"


def new_logins(by_password: Run, gateway: Run, host: str, b: str) -> bool:
    """The spec's promise (amendment, 23 Dec 2026): after publishing B, two NEW logins to the Pi, still on A, work:
    one by the pi password, the way a visitor logs in, and one by the gateway's key. Each must print `pi` and nothing
    may answer ESTALE. by_password(cmd) opens a fresh password login and runs cmd; gateway(cmd) runs cmd on the gateway."""
    ok = True
    for how, out in (("by the pi password", by_password(LOGIN_COMMAND)),
                     ("by the gateway's key", gateway(gateway_key_login_command(host)))):
        print(f"[pi] new login {how} after publishing {b}:\n{out}")
        problems = []
        if rc_of(out) != 0:
            problems.append("the command failed")
        if STALE in out:
            problems.append(f"a read answered ESTALE ({STALE})")
        if not re.search(r"^pi$", body(out), re.M):
            problems.append("it did not log in as pi")
        for problem in problems:
            print(f"ERROR: a new login {how} after publishing {b}: {problem}")
        ok = ok and not problems
    return ok


# What the Pi's kernel was booted with, and where its root came from: the kernel's own record, read after the
# reset (the serial console does not carry the command line; U-Boot's log does, but that is what was handed over,
# not what booted).
PI_BOOTED = "cat /proc/cmdline; findmnt -n -o SOURCE /media/root-ro"


def kernel_nfsroot(out: str) -> str | None:
    """The path of nfsroot= in `out` (PI_BOOTED's output: /proc/cmdline first), without server and options. None
    when there is no nfsroot=."""
    m = re.search(r"(?:^|\s)nfsroot=(\S+)", out)
    return m.group(1).split(",", 1)[0].split(":", 1)[-1] if m else None


def booted_version(pi: Run, name: str) -> bool:
    """The Pi, after the reset, was booted with `name`'s root (nfsroot=<server>:<BASE>/versions/<name>/root) and has
    it mounted as the overlay's lower layer."""
    out = pi(PI_BOOTED)
    print(f"[pi] after the reset:\n{out}")
    want = f"{BASE}/versions/{name}/root"
    problems = []
    if rc_of(out) != 0:
        problems.append("the command failed")
    if kernel_nfsroot(out) != want:
        problems.append(f"/proc/cmdline's nfsroot= is {kernel_nfsroot(out)}, not {want}")
    if not re.search(rf"^\S+:{re.escape(want)}$", out, re.M):
        problems.append(f"the overlay's lower layer (/media/root-ro) is not mounted from {want}")
    for problem in problems:
        print(f"ERROR: the Pi did not boot version {name}: {problem}")
    return not problems


def tftp_cmdline_command(vlan: int) -> str:
    """Fetch cmdline.txt from dnsmasq's TFTP as a board on that VLAN does: from the gateway's address there."""
    return (f"addr=$(ip -4 -o addr show v{vlan} | awk '{{print $4}}' | cut -d/ -f1 | head -n 1);"
            f" test -n \"$addr\" && curl -sS --max-time 20 tftp://$addr/{TFTP_CMDLINE}")


def server_names(server: Run, name: str, vlan: int) -> bool:
    """current names `name`, every published entry's marker names it, and TFTP serves `name`'s cmdline."""
    listed = listing(server)
    problems = []
    if listed.get("current") != name:
        problems.append(f"current names {listed.get('current')}")
    for v in listed["versions"]:
        if v["published"]:
            fields = (v.get("marker") or "").split()
            if len(fields) < 3 or fields[2] != name:
                problems.append(f"{v['name']}'s marker reads {v.get('marker')!r}")
    out = server(tftp_cmdline_command(vlan))
    if rc_of(out) != 0 or f"{BASE}/versions/{name}/root" not in body(out):
        problems.append(f"TFTP's {TFTP_CMDLINE} does not name {BASE}/versions/{name}/root:\n{out}")
    for p in problems:
        print(f"ERROR: the server should name version {name}: {p}")
    if not problems:
        print(f"[server] current, every marker and TFTP's {TFTP_CMDLINE} name version {name}")
    return not problems
