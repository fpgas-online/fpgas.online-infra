#!/usr/bin/env python3
"""QEMU VM integration test harness for fpgas.online Ansible infrastructure.

Usage:
    uv run tests/vm/run_tests.py [options]

Boots a Debian server VM, applies Ansible roles, optionally PXE-boots
a diskless aarch64 Pi VM from the server, and verifies everything works.
"""

import argparse
import concurrent.futures
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import paramiko
import yaml

from tests.vm.cloud_init import create_seed_iso
from tests.vm import apt_cache_check, kernel_faults, nfsroot_versions_vm, pi_network, rtmp_reconnect, uplink_rule, web_terminal_reach
from tests.vm.network import proxy_jump_string
from tests.vm.shared_session import shared_session_fault
from tests.vm.ssh_auth import openssh_password_attempt, probe
from tests.vm.ssh_command import run_command
from tests.vm.vswitch import AccessPortSwitch
from tests.vm.vm_manager import (
    DEBIAN_CLOUD_URL,
    DEBIAN_RELEASES,
    IMAGES_DIR,
    VMManager,
    create_overlay,
    download_image,
    download_qemu_rpi,
    find_pxeboot_firmware,
    find_qemu_rpi_binary,
    generate_ssh_keypair,
    open_proxied_socket,
)

REPO_ROOT = Path(__file__).parent.parent.parent
ANSIBLE_DIR = REPO_ROOT / "ansible"
TEST_INVENTORY = REPO_ROOT / "tests" / "inventory" / "test-hosts"
# The dry run of roles/server_user ahead of site.yml (see the playbook).
SERVER_USER_CHECK = Path(__file__).parent / "server_user_check.yml"
# The second version of the versioned Pi NFS root, built and not published (see the playbook).
NFSROOT_VERSION_B = Path(__file__).parent / "nfsroot_version_b.yml"

SSH_PORT = 2222
# The runner's port QEMU forwards to the gateway's per-board ssh port of switch 1 port 1 (tests/vm/uplink_rule.py).
BOARD_SSH_FWD_PORT = uplink_rule.free_port()
# Switch 1, port 1: 2000 + 100*1 + 1 (see ansible/filter_plugins/port_vlans.py).
# Must match tests/inventory/host_vars/test-vm.yml's `switches:` entry.
VLAN = 2101
# The address the per-port DHCP range gives the Pi on that port: test-pi's
# ansible_host in tests/inventory/test-hosts.
PI_ADDRESS = "10.21.1.1"
# The server VM's debian user also gets this password, and cloud-init turns
# sshd password login on for it: the state roles/sshd must take the server
# out of (tests/inventory/host_vars/test-vm.yml sets sshd_pubkey_only).
SERVER_PASSWORD = "fpgas-test-server"


def ensure_ansible_collections() -> None:
    """Install required Ansible collections if not already present."""
    # Pinned versions (requirements.yml): a no-op when they are already
    # installed (CI caches them), no --upgrade re-download on every run.
    subprocess.run(
        ["uv", "run", "ansible-galaxy", "collection", "install",
         "-r", str(Path(__file__).resolve().parents[2] / "requirements.yml")],
        check=True,
        stdin=subprocess.DEVNULL,
    )


def pi_password_from_inventory() -> str:
    """The pi user's password the test inventory provisions (pi_pw)."""
    host_vars = TEST_INVENTORY.parent / "host_vars" / "test-vm.yml"
    with open(host_vars) as f:
        return yaml.safe_load(f)["pi_pw"]


# Accounts an earlier converge gave the static ssh_public_keys: the jump
# account (roles/jump) and an operator (roles/operators). The seed ISO
# creates them already trusting ssh_public_keys_revoked; the converge must
# delete those keys.
REVOKED_KEY_USERS = ("pi", "tim")


def revoked_keys_from_inventory() -> list[str]:
    """The key lines the inventory revokes (ssh_public_keys_revoked)."""
    with open(TEST_INVENTORY.parent / "group_vars" / "all" / "ssh_keys.yml") as f:
        return yaml.safe_load(f).get("ssh_public_keys_revoked") or []


def revoked_keys_check(server: VMManager, key_path: Path, keys: list[str], present: bool) -> bool:
    """Check every REVOKED_KEY_USERS account still holds (present) or no longer holds each revoked key."""
    script = "set -e\n" + "".join(
        f"sudo grep -qF {key.split()[1]} /home/{user}/.ssh/authorized_keys"
        f" && echo '{user}: {key.split()[2]} present' || echo '{user}: {key.split()[2]} absent'\n"
        for user in REVOKED_KEY_USERS for key in keys
    )
    out = server_run(server, key_path, script)
    when = "before" if present else "after"
    print(f"[server] revoked static keys {when} converge:\n{out}")
    want, bad = ("present", "absent") if present else ("absent", "present")
    ok = out.startswith("rc=0\n") and f" {bad}" not in out and out.count(f" {want}") == len(REVOKED_KEY_USERS) * len(keys)
    if not ok:
        print(f"ERROR: the revoked static keys are not all {want} {when} the converge")
    return ok


# tweed's leftover piroot account from the removed roles/nspawn-pi (seeded by
# cloud_init.py's legacy_piroot): roles/operators (operators_retired_accounts)
# must delete the account, its group, home, sudoers file and login shell.
PIROOT_PRESENT_CHECK = """set -ex
getent passwd piroot | grep -qx 'piroot:.*:/home/piroot:/usr/local/bin/chroot-shell'
getent group piroot
sudo test -s /home/piroot/.ssh/authorized_keys
sudo visudo -cf /etc/sudoers.d/piroot
test -x /usr/local/bin/chroot-shell
"""
PIROOT_ABSENT_CHECK = """set -x
rc=0
if getent passwd piroot; then rc=1; fi
if getent group piroot; then rc=1; fi
for f in /home/piroot /etc/sudoers.d/piroot /usr/local/bin/chroot-shell; do
  if sudo test -e "$f"; then echo "$f left"; rc=1; fi
done
exit $rc
"""


def piroot_check(server: VMManager, key_path: Path, present: bool) -> bool:
    """Check the legacy piroot account is all there (present) or all gone."""
    out = server_run(server, key_path, PIROOT_PRESENT_CHECK if present else PIROOT_ABSENT_CHECK)
    when = "before" if present else "after"
    print(f"[server] legacy piroot account {when} converge:\n{out}")
    if not out.startswith("rc=0\n"):
        print(f"ERROR: the legacy piroot account is not {'all there' if present else 'gone'} {when} the converge")
        return False
    return True


# Each login starts bash, zsh and some ten tmux commands on an emulated Pi that verify-pi loads as well.
SHARED_SESSION_STEP_TIMEOUT = 240  # seconds


def pi_password_login_works(host: str, password: str, key_path: Path, proxy_jump: str) -> bool:
    """Log in to the Pi as `pi` with the shared password, as the web terminal does.

    webssh (roles/wssh) has no key for the Pi: the board page's iframe URL
    carries the password and paramiko authenticates with it. The key login
    above says nothing about that path -- useradd creates the account with
    its password locked, and only fixpi/userconf.yml writing the hash into
    the NFS root makes it usable.

    Logged in as pi, it also checks that two logins on a terminal join the
    shared tmux session (tests/vm/shared_session.py, #310).
    """
    sock = open_proxied_socket(proxy_jump, key_path, host, 22)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            host, port=22, username="pi", password=password,
            look_for_keys=False, allow_agent=False,
            timeout=5, auth_timeout=10, sock=sock,
        )
    except paramiko.ssh_exception.AuthenticationException as exc:
        print(f"[pi] password login as pi FAILED: {exc}")
        return False
    try:
        _in, out, _err = client.exec_command("id -un", timeout=30)
        who = out.read().decode(errors="replace").strip()
        fault = shared_session_fault(client, SHARED_SESSION_STEP_TIMEOUT) if who == "pi" else None
    except (paramiko.SSHException, OSError, EOFError) as exc:  # TimeoutError (run_command) is an OSError (#405)
        print(f"[pi] password login as pi FAILED after the login: {type(exc).__name__}: {exc}")
        return False
    finally:
        client.close()
    print(f"[pi] password login as pi OK (id -un: {who}); interactive logins "
          + (f"FAILED: {fault}" if fault else "share one tmux session"))
    return who == "pi" and fault is None


def pi_password_run(host: str, password: str, key_path: Path, proxy_jump: str, cmd: str) -> str:
    """Open a NEW login to the Pi as `pi` with the shared password (as pi_password_login_works does, through the
    server) and run cmd; return "rc=N\n" + stdout + stderr. A refused password is rc=255 with paramiko's error."""
    sock = open_proxied_socket(proxy_jump, key_path, host, 22)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(host, port=22, username="pi", password=password, look_for_keys=False, allow_agent=False,
                       timeout=5, auth_timeout=10, sock=sock)
    except (paramiko.SSHException, OSError) as exc:  # AuthenticationException is an SSHException
        client.close()
        return f"rc=255\npassword login failed: {type(exc).__name__}: {exc}\n"
    try:
        rc, out, err = run_command(client, cmd, 120)
        return f"rc={rc}\n{out}{err}"
    finally:
        client.close()


def run_ansible(playbook: str | Path, inventory: Path, limit: str, extra_args: list[str] | None = None,
                log_path: Path | None = None) -> int:
    """Run an ansible-playbook command and return exit code.

    playbook is a name under ansible/, or a path to a harness playbook
    elsewhere (its roles come from ansible/roles, via ANSIBLE_ROLES_PATH).
    With log_path the output goes to that file instead of stdout: used for a
    playbook that runs alongside another one, printed once it has finished.
    """
    cmd = [
        "uv", "run", "ansible-playbook",
        str(ANSIBLE_DIR / playbook),
        "-i", str(inventory),
        "--limit", limit,
        # Generous connect patience: the TCG-emulated Pi runs the full
        # image service set (fpgas-cam gstreamer, fpgas-tt, pistat) at
        # ~1/20th speed right after boot, and default SSH timeouts caught
        # it mid-thrash ("banner exchange" timeouts in verify-pi).
        "--ssh-extra-args",
        "-o StrictHostKeyChecking=accept-new -o ConnectTimeout=120 -o ServerAliveInterval=15",
        "-e", "ansible_timeout=120",
    ]
    if extra_args:
        cmd.extend(extra_args)
    print(f"\n{'='*60}")
    print(f"Running: {' '.join(cmd)}")
    print(f"{'='*60}\n")
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(ANSIBLE_DIR / "roles")}
    # Open /dev/null for stdin to avoid Ansible's non-blocking IO detection issue
    if log_path is None:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, env=env).returncode
    with open(log_path, "w") as log:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=log,
                              stderr=subprocess.STDOUT, env=env).returncode


def wait_for_pi_boot(pi: VMManager, timeout: int = 300) -> tuple[bool, str | None]:
    """Monitor Pi serial log until the firmware hands off to the kernel.

    Returns (success, pi_ip) where pi_ip is extracted from DHCP output.

    Success is the kernel handoff, not a getty "login:" prompt: the netbooted
    image never prints one on the captured console, so waiting for it burned
    the whole timeout on every run (60 min per VM test) before the SSH wait --
    which is the real userland-readiness check -- answered at once.
    """
    import re

    milestones = [
        ("DHCP", "Firmware got network"),
        ("Loading", "TFTP loading files"),
        ("Booting Linux", "Kernel handoff"),
    ]
    seen = set()
    pi_ip = None
    deadline = time.time() + timeout

    uboot_log = Path(str(pi.serial_log) + ".uboot")

    while time.time() < deadline:
        # Read both serial ports — kernel on serial0, U-Boot on serial1
        content = ""
        if pi.serial_log.exists():
            content += pi.serial_log.read_text(errors="replace")
        if uboot_log.exists():
            content += uboot_log.read_text(errors="replace")
        if content:
            for marker, desc in milestones:
                if marker in content and marker not in seen:
                    seen.add(marker)
                    print(f"[pi] Boot milestone: {desc} ({marker})")
            # Extract Pi's IP from DHCP output
            if pi_ip is None:
                ip_match = re.search(r"our IP address is (\d+\.\d+\.\d+\.\d+)", content)
                if ip_match:
                    pi_ip = ip_match.group(1)
                    print(f"[pi] Pi IP from DHCP: {pi_ip}")
            if "Booting Linux" in content:
                return True, pi_ip
            # The firmware resets and retries forever when TFTP has no
            # kernel for it: fail now instead of at the timeout.
            if content.count("No kernel image found") >= 2:
                print("[pi] ERROR: the firmware found no kernel over TFTP (twice)")
                break
        # Check if QEMU process died
        if not pi.is_alive():
            print("[pi] ERROR: QEMU process exited unexpectedly")
            break
        time.sleep(5)

    # Timeout or process died — print BOTH serial logs' tails for debugging.
    # serial0 (pi.serial_log) is the kernel console; serial1 (.uboot) is the
    # U-Boot/firmware console. On a stall after TFTP the kernel log is where
    # the NFS-root/boot failure shows up, so dump both (the kernel one is
    # frequently the empty/interesting one).
    # NOTE: the "milestones seen" above are substring matches and can false-
    # positive (e.g. "Loading" matches U-Boot's "Loading Environment from
    # FAT", not a TFTP kernel load), so treat them as hints only -- the full
    # dumps below are authoritative.
    print(f"[pi] Boot milestones seen: {[m for m, _ in milestones if m in seen]}")
    dump_pi_serial_logs(pi)
    return False, pi_ip


def dump_pi_serial_logs(pi: VMManager) -> None:
    """Print both Pi serial logs in full (kernel serial0, U-Boot serial1)."""
    for label, path in (
        ("kernel serial0", pi.serial_log),
        ("u-boot serial1", Path(str(pi.serial_log) + ".uboot")),
    ):
        if path.exists():
            text = path.read_text(errors="replace")
            print(f"[pi] ===== FULL {label} ({path.name}), {len(text)} bytes =====")
            for line in text.splitlines():
                print(f"  {line}")
            print(f"[pi] ===== end {label} =====")
        else:
            print(f"[pi] {label} log {path.name} does not exist")


def server_password_login_accepted(key_path: Path) -> bool:
    """Before the converge: the password works, so the check after it means something.

    cloud-init's ssh_pwauth (50-cloud-init.conf, PasswordAuthentication yes)
    and the debian user's password are in force, as a password-enabled
    install of tweed would be.
    """
    result = probe("127.0.0.1", SSH_PORT, "debian", password=SERVER_PASSWORD, key_path=key_path)
    print(f"[server] before converge: sshd offers {result.allowed}, "
          f"password login {'OK' if result.password_ok else 'REFUSED'}, "
          f"key login {'OK' if result.key_ok else 'REFUSED'}")
    return "password" in result.allowed and bool(result.password_ok) and bool(result.key_ok)


def server_pubkey_only(key_path: Path) -> bool:
    """After the converge: sshd offers only publickey; the password is refused, the key is not."""
    result = probe("127.0.0.1", SSH_PORT, "debian", password=SERVER_PASSWORD, key_path=key_path)
    openssh = openssh_password_attempt("127.0.0.1", SSH_PORT, "debian")
    print(f"[server] after converge: sshd offers {result.allowed}, "
          f"password login {'OK' if result.password_ok else 'REFUSED'}, "
          f"key login {'OK' if result.key_ok else 'REFUSED'}")
    print(f"[server] ssh with only a password: {openssh}")
    ok = (result.allowed == ["publickey"] and result.password_ok is False
          and result.key_ok is True and "Permission denied (publickey)." in openssh)
    if not ok:
        print("ERROR: the server must accept only public-key logins (roles/sshd)")
    return ok


# The NFS root's keys on a versioned site (roles/nfsroot_versions/vars/main.yml, the spec's "Keys"): production keeps
# them in its vault; the test inventory, which turns the layout on, gets throwaway ones made for each run, so no
# private key is kept in the repo. ssh-keygen type and the variables of its private and public halves.
NFSROOT_KEYS = [
    ("rsa", "vault_nfsroot_ssh_host_rsa_key", "nfsroot_ssh_host_rsa_key_pub"),
    ("ecdsa", "vault_nfsroot_ssh_host_ecdsa_key", "nfsroot_ssh_host_ecdsa_key_pub"),
    ("ed25519", "vault_nfsroot_ssh_host_ed25519_key", "nfsroot_ssh_host_ed25519_key_pub"),
    ("rsa", "vault_nfsroot_root_id_ssh_rsa", "nfsroot_root_id_ssh_rsa_pub"),
    ("rsa", "vault_nfsroot_pi_id_ssh_rsa", "nfsroot_pi_id_ssh_rsa_pub"),
]


def nfsroot_keys(directory: Path) -> Path:
    """Make NFSROOT_KEYS afresh in `directory` and write them as an Ansible extra-vars file (0600); its path."""
    directory.mkdir(parents=True, exist_ok=True)
    found = {}
    for kind, private, public in NFSROOT_KEYS:
        key = directory / private
        for old in (key, key.with_suffix(".pub")):
            old.unlink(missing_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", kind, "-N", "", "-C", f"{public} vm-test", "-f", str(key)],
                       check=True, stdin=subprocess.DEVNULL)
        found[private] = key.read_text()
        found[public] = key.with_suffix(".pub").read_text().strip()
    out = directory / "vars.yml"
    out.touch(mode=0o600)
    out.chmod(0o600)
    out.write_text(yaml.safe_dump(found, default_style="|"))
    return out


def phase_server(args, workdir: Path, switch: AccessPortSwitch) -> VMManager | None:
    """Run the server phase: boot VM, apply roles, verify."""
    dist = args.distro
    num = DEBIAN_RELEASES[dist]
    image_url = DEBIAN_CLOUD_URL.format(dist=dist, num=num)
    image_path = IMAGES_DIR / f"debian-{num}-genericcloud-amd64.qcow2"

    # Ensure Ansible collections are installed
    ensure_ansible_collections()

    # Download and prepare
    download_image(image_url, image_path)
    key_path, pubkey = generate_ssh_keypair(workdir / "test_key")
    revoked_keys = revoked_keys_from_inventory()
    seed_iso = create_seed_iso(workdir / "seed.iso", pubkey, password=SERVER_PASSWORD,
                               revoked_key_users=REVOKED_KEY_USERS, revoked_keys=revoked_keys,
                               legacy_piroot=True)
    overlay = create_overlay(image_path, workdir / "server-overlay.qcow2")

    # Boot server
    server = VMManager("server", workdir)
    server.boot_server(overlay, seed_iso, ssh_port=SSH_PORT, trunk_port=switch.trunk_port,
                       board_ssh_fwd=(BOARD_SSH_FWD_PORT, uplink_rule.BOARD_SSH_PORT))

    # SSH, then cloud-init's first boot finished (its runcmd sets up DNS and
    # the trunk NIC) before any role runs.
    try:
        ssh = server.wait_for_ssh(port=SSH_PORT, key_path=key_path, timeout=300)
        rc, status, _err = run_command(ssh, "cloud-init status --wait", 600)
        ssh.close()
    except TimeoutError as e:
        print(f"ERROR: Server VM SSH did not become available, or its first boot did not end: {e}")
        print(f"Serial log: {server.serial_log}")
        server.shutdown()
        return None
    print(f"[server] cloud-init: {status.strip()} (rc={rc})")
    if rc != 0:
        print(f"ERROR: cloud-init did not finish cleanly. Serial log: {server.serial_log}")
        server.shutdown()
        return None

    if not server_password_login_accepted(key_path):
        print("ERROR: the fresh server VM does not accept its password, so the "
              "public-key-only check after the converge would prove nothing.")
        server.shutdown()
        return None

    if revoked_keys and not revoked_keys_check(server, key_path, revoked_keys, present=True):
        server.shutdown()
        return None

    if not piroot_check(server, key_path, present=True):
        server.shutdown()
        return None

    # Select inventory
    if args.inventory == "production":
        inventory = REPO_ROOT / "ansible" / "inventory"
        extra = ["--vault-password-file", args.vault_password_file] if args.vault_password_file else []
    else:
        inventory = TEST_INVENTORY
        extra = []

    # The server pulls the prebuilt NFS root (issue #34): CI builds the
    # image from the same checkout in the nfsroot job and passes its ref
    # here, so the VM test exercises the production pull path with the
    # PR's own roles baked in.
    extra.extend(["-e", f"img_nfsroot_image={args.nfsroot_image}"])
    extra.extend(package_overrides(args.site_ref, args.poe_ref))
    # The test inventory turns the versioned NFS root on; its keys are made for this run (nfsroot_keys).
    if args.inventory != "production":
        extra.extend(["-e", f"@{nfsroot_keys(workdir / 'nfsroot-keys')}"])

    # The key and become come from the inventory and ansible.cfg, as in
    # production (tests/inventory/group_vars/all/controller.yml names the
    # key generated above).

    # A check-mode run of the server account role first: the rename is
    # pending, and --check must report it rather than fail (and change
    # nothing -- the rename check after site.yml proves the real run did
    # the whole job). A playbook of that one role, not a tagged web.yml
    # (issue #157): see tests/vm/server_user_check.yml.
    if args.inventory != "production":
        rc = run_ansible(SERVER_USER_CHECK, inventory, "test-vm", extra + ["--check"])
        if rc != 0 or not check_server_user_untouched(server, key_path):
            print(f"ERROR: the check-mode server_user run failed (rc={rc}) or changed the host")
            if not args.keep_vm:
                server.shutdown()
                server.cleanup()
            return None

    # Run site.yml (server roles; pulls and site-layers the prebuilt NFS root)
    rc = run_ansible("site.yml", inventory, "test-vm", extra)
    if rc != 0:
        print(f"ERROR: site.yml failed with exit code {rc}")
        if args.keep_vm:
            print(f"VM kept alive. SSH: ssh -i {key_path} -p {SSH_PORT} -o StrictHostKeyChecking=no debian@127.0.0.1")
            return None
        server.shutdown()
        server.cleanup()
        return None

    # roles/sshd has reloaded sshd by the end of its play: the running daemon,
    # not just its configuration, must now refuse the password.
    if not server_pubkey_only(key_path):
        if not args.keep_vm:
            server.shutdown()
            server.cleanup()
        return None

    if revoked_keys and not revoked_keys_check(server, key_path, revoked_keys, present=False):
        if not args.keep_vm:
            server.shutdown()
            server.cleanup()
        return None

    if not piroot_check(server, key_path, present=False):
        if not args.keep_vm:
            server.shutdown()
            server.cleanup()
        return None

    if args.inventory != "production" and not (
        check_server_user_rename(server, key_path) and check_jump_key_options(server, key_path)
        and check_cert_renewal(server, key_path)
    ):
        if not args.keep_vm:
            server.shutdown()
            server.cleanup()
        return None

    server.ansible_inventory = inventory
    server.ansible_extra = extra
    return server


# The test inventory renames the VM's pre-existing server account (created
# by tests/vm/cloud_init.py under the old name, with a keypair tagged
# "pre-rename" and a service running as it) to user_name, as tweed's
# videoteam became admin. After site.yml: the old account is gone, the new
# one kept the old keypair, the Pi NFS root trusts that key (fixpi copies
# it), the service came back up as the new name, the account has
# passwordless sudo (server_user_sudo), its authorized_keys lost the
# unmanaged stale key, and its subuid/subgid ranges were renamed.
SERVER_USER_OLD = "testuser"
# fixpi_static_public_keys in tests/inventory/host_vars/test-vm.yml.
STATIC_TEST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKMDhvQ0f6gGDiw1f0Dvj6Kk0CoVS9YGwCKsdPSXi8OD label-station-ci-test"
# jump_test_key_line in tests/inventory/host_vars/test-vm.yml: the jump
# account (roles/jump) must hold this exact line, options included.
JUMP_TEST_LINE = (
    'restrict,port-forwarding,permitopen="10.21.2.48:22" '
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKMDhvQ0f6gGDiw1f0Dvj6Kk0CoVS9YGwCKsdPSXi8OD label-station-ci-test"
)
SERVER_USER_NEW = "admin"
SERVER_USER_RENAME_CHECK = f"""set -ex
if getent passwd {SERVER_USER_OLD}; then echo "{SERVER_USER_OLD} still exists"; exit 1; fi
getent passwd {SERVER_USER_NEW} | grep -q ':/home/{SERVER_USER_NEW}:'
pub=$(sudo cat /home/{SERVER_USER_NEW}/.ssh/id_rsa.pub)
case "$pub" in *" pre-rename") ;; *) echo "keypair was regenerated: $pub"; exit 1;; esac
sudo grep -qxF "$pub" /srv/nfs/rpi/current/root/home/pi/.ssh/authorized_keys
static={STATIC_TEST_KEY!r}
sudo grep -qxF "$static" /srv/nfs/rpi/current/root/home/pi/.ssh/authorized_keys || {{ echo "static key missing from home/pi"; exit 1; }}
for other in root home/ansible; do
  if sudo grep -qF "{STATIC_TEST_KEY.split()[1]}" /srv/nfs/rpi/current/root/$other/.ssh/authorized_keys; then echo "static key in $other"; exit 1; fi
done
systemctl is-active server-user-probe.service
test "$(ps -o user= -p "$(systemctl show -p MainPID --value server-user-probe.service)")" = {SERVER_USER_NEW}
test "$(sudo -u {SERVER_USER_NEW} sudo -n id -un)" = root
if sudo grep -q stale-key /home/{SERVER_USER_NEW}/.ssh/authorized_keys; then echo "stale key kept"; exit 1; fi
sudo grep -q . /home/{SERVER_USER_NEW}/.ssh/authorized_keys
grep -qx '{SERVER_USER_NEW}:165536:65536' /etc/subuid
grep -qx '{SERVER_USER_NEW}:165536:65536' /etc/subgid
if grep -q '^{SERVER_USER_OLD}:' /etc/subuid /etc/subgid; then echo "old subid range left"; exit 1; fi
"""


SERVER_USER_UNTOUCHED_CHECK = f"""set -ex
getent passwd {SERVER_USER_OLD}
if getent passwd {SERVER_USER_NEW}; then echo "check mode created {SERVER_USER_NEW}"; exit 1; fi
systemctl is-active server-user-probe.service
sudo grep -q stale-key /home/{SERVER_USER_OLD}/.ssh/authorized_keys
"""


def check_server_user_untouched(server: VMManager, key_path: Path) -> bool:
    """Check a --check run left the pending rename alone."""
    out = server_run(server, key_path, SERVER_USER_UNTOUCHED_CHECK)
    print(f"[server] check-mode server account check:\n{out}")
    return out.startswith("rc=0\n")


def check_server_user_rename(server: VMManager, key_path: Path) -> bool:
    """Check roles/server_user renamed the VM's old server account in place."""
    out = server_run(server, key_path, SERVER_USER_RENAME_CHECK)
    print(f"[server] server account rename check:\n{out}")
    if not out.startswith("rc=0\n"):
        print("ERROR: the server account rename or the root's static key check failed (see the output above)")
        return False
    return True


def check_jump_key_options(server: VMManager, key_path: Path) -> bool:
    """Check the jump account's authorized_keys holds the options-prefixed test line verbatim."""
    out = server_run(
        server, key_path,
        f"set -e\nsudo grep -cxF {shlex.quote(JUMP_TEST_LINE)} /home/pi/.ssh/authorized_keys\n",
    )
    print(f"[server] jump account options line check:\n{out}")
    if not out.startswith("rc=0\n") or out.splitlines()[1:2] != ["1"]:
        print("ERROR: the jump account's authorized_keys does not hold the test line with its options exactly once")
        return False
    return True


# What a renewal does to the server, without Let's Encrypt: new files under
# live/<name>/, then every executable in certbot's deploy hook directory. The
# fingerprint nginx serves must still be the old one before the hooks run
# (nothing else reloads nginx) and the new one after them (the old workers
# may answer for a moment, hence the retries).
CERT_RENEWAL_CHECK = """set -e
name=test.fpgas.online
live=/etc/letsencrypt/live/$name
disk() { sudo openssl x509 -noout -fingerprint -sha256 -in $live/fullchain.pem; }
served() { openssl s_client -connect 127.0.0.1:443 -servername $name </dev/null | openssl x509 -noout -fingerprint -sha256; }
test -n "$(disk)" || { echo "no certificate on disk for $name"; exit 1; }
test "$(served)" = "$(disk)" || { echo "nginx does not serve the certificate on disk to begin with"; exit 1; }
old=$(disk)
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=$name -keyout $live/privkey.pem -out $live/fullchain.pem
test "$(served)" = "$old" || { echo "nginx changed its certificate before the hooks ran"; exit 1; }
for hook in /etc/letsencrypt/renewal-hooks/deploy/*; do sudo "$hook"; done
for try in 1 2 3 4 5 6 7 8 9 10; do
  if test "$(served)" = "$(disk)"; then echo "renewed certificate served after try $try"; exit 0; fi
  sleep 1
done
echo "nginx still serves $(served), not the renewed $(disk)"
exit 1
"""


def check_cert_renewal(server: VMManager, key_path: Path) -> bool:
    """Check a renewed certificate reaches nginx through certbot's deploy hooks (issue #304)."""
    out = server_run(server, key_path, CERT_RENEWAL_CHECK)
    print(f"[server] certificate renewal check:\n{out}")
    if not out.startswith("rc=0\n"):
        print("ERROR: nginx does not serve a certificate certbot has renewed")
        return False
    return True


def inventory_versioned() -> bool:
    """Whether the test inventory turns the versioned Pi NFS root on (nfsroot_versioned in test-vm.yml)."""
    return yaml.safe_load((TEST_INVENTORY.parent / "host_vars/test-vm.yml").read_text()).get("nfsroot_versioned") is True


def server_side(args, server: VMManager, log_path: Path, version_b_log: Path) -> bool:
    """The server's half of the Pi phase, in the background: verify-server.yml, then (with the versioned NFS root)
    version B built by tests/vm/nfsroot_version_b.yml. B comes after verify-server, which so never sees work/ or
    work.lock. The playbook's output goes to version_b_log, printed by main()."""
    ok = verify_server(args, server, log_path)
    if args.inventory == "production" or not inventory_versioned():
        return ok
    started = time.monotonic()
    rc = run_ansible(NFSROOT_VERSION_B, server.ansible_inventory, "test-vm", server.ansible_extra,
                     log_path=version_b_log)
    print(f"[server] version B built in {time.monotonic() - started:.0f} s (rc={rc})")
    if rc != 0:
        print(f"ERROR: {NFSROOT_VERSION_B.name} failed with exit code {rc}")
    return ok and rc == 0


def verify_server(args, server: VMManager, log_path: Path | None = None) -> bool:
    """Run verify-server.yml against the converged server VM."""
    rc = run_ansible("verify-server.yml", server.ansible_inventory, "test-vm", server.ansible_extra,
                     log_path=log_path)
    if rc != 0:
        print(f"ERROR: verify-server.yml failed with exit code {rc}")
        return False
    key_path = server.workdir / "test_key"
    if args.ssh_to_server:
        print(f"\nSSH into server: ssh -i {key_path} -p {SSH_PORT} -o StrictHostKeyChecking=no debian@127.0.0.1")
        print("Press Ctrl+C to exit and continue teardown.")
        try:
            subprocess.run([
                "ssh", "-i", str(key_path), "-p", str(SSH_PORT),
                "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null",
                "debian@127.0.0.1",
            ])
        except KeyboardInterrupt:
            pass
    return True


def ensure_qemu_rpi() -> tuple[str, str, str]:
    """Ensure qemu-rpi packages are available. Returns (qemu_bin, pxeboot_bin, pxeboot_dtb).

    Tries system-installed packages first, then falls back to downloading
    from GitHub releases.
    """
    try:
        qemu_bin = find_qemu_rpi_binary()
    except FileNotFoundError:
        print("[pi] qemu-rpi not found system-wide, downloading...")
        download_qemu_rpi(IMAGES_DIR)
        qemu_bin = find_qemu_rpi_binary()

    try:
        pxeboot_bin, pxeboot_dtb = find_pxeboot_firmware()
    except FileNotFoundError:
        print("[pi] pxeboot firmware not found, downloading...")
        download_qemu_rpi(IMAGES_DIR)
        pxeboot_bin, pxeboot_dtb = find_pxeboot_firmware()

    return qemu_bin, pxeboot_bin, pxeboot_dtb


def server_run(server: VMManager, key_path: Path, cmd: str, timeout: int = 120) -> str:
    """Run a shell command on the server VM; return rc + stdout + stderr."""
    ssh = server.wait_for_ssh(port=SSH_PORT, key_path=key_path)
    try:
        rc, out, err = run_command(ssh, cmd, timeout)
        return f"rc={rc}\n{out}{err}"
    finally:
        ssh.close()


# The server's view of the Pi, printed when verify-pi fails: neighbour entry,
# ping, VLAN counters, sockets, dnsmasq/nfs journal. It tells a Pi that went
# silent (qemu-rpi's GENET TX freeze, fixed in rpi-qemu#16) from one that
# answers but fails a check.
SERVER_NET_DIAG = (
    "set -x; ip neigh show 10.21.1.1; ping -c 3 -W 2 10.21.1.1; "
    "ip neigh show 10.21.1.1; ip -s link show v2101; ip -4 addr show v2101; "
    "ss -tni dst 10.21.1.1; "
    "sudo journalctl --no-pager -n 40 -u dnsmasq -u nfs-server; "
    "sudo dmesg | tail -n 40"
)


def pi_shell(pi: VMManager, host: str, key_path: Path, proxy: str):
    """A function running a shell command on the Pi as pi; returns rc + stdout + stderr.

    One ssh connection, kept: each handshake with the emulated Pi takes tens of
    seconds. A command whose connection broke (the cable was out), or that has
    not ended within its timeout, reconnects and runs once more, unless
    `again` is False: for one that must not run twice. A connection is waited for up to `ssh_wait` seconds."""
    held = {}

    def run(cmd: str, timeout: int = 180, again: bool = True, ssh_wait: int = 300) -> str:
        for attempt in (1, 2):
            if "ssh" not in held:
                held["ssh"] = pi.wait_for_ssh(host=host, port=22, username="pi", key_path=key_path,
                                              proxy_jump=proxy, timeout=ssh_wait)
            try:
                rc, out, err = run_command(held["ssh"], cmd, timeout)
                return f"rc={rc}\n{out}{err}"
            except (paramiko.SSHException, OSError, EOFError):
                held.pop("ssh").close()
                if attempt == 2 or not again:
                    raise
        raise AssertionError("unreachable")

    return run


# One ssh try in a wait for the Pi: the console is read for a kernel fault between tries, so a dead kernel is seen
# within about this long. A wait's total is its own and unchanged.
SSH_TRY_SECONDS = 30


def wait_for_pi_ssh(pi: VMManager, faults: kernel_faults.KernelFaults, label: str, timeout: int,
                    **ssh) -> paramiko.SSHClient | None:
    """pi.wait_for_ssh(**ssh) in SSH_TRY_SECONDS tries within `timeout` seconds in all, reading the console for a
    kernel fault before each: None at once, with the fault's lines printed, when there is one. TimeoutError at the
    total, as wait_for_ssh. Nothing is retried beyond the wait itself and nothing is reset."""
    start = time.monotonic()
    deadline = start + timeout
    while True:
        fault = faults.check()
        if fault:
            print("\n".join(fault.describe(label, "while the test waited for ssh", time.monotonic() - start)),
                  flush=True)
            return None
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"[{pi.name}] SSH not ready after {timeout}s")
        try:
            return pi.wait_for_ssh(timeout=min(SSH_TRY_SECONDS, max(1, int(left))), **ssh)
        except TimeoutError:
            continue


def second_boot(pi: VMManager, first: str, host: str, key_path: Path, proxy: str, timeout: int = 1200,
                label: str = "second boot") -> str | None:
    """Hard-reset the virtual Pi (QMP system_reset, as a PoE cycle does) and wait until it answers ssh with a boot
    id other than `first`; return that boot id, or None. The firmware netboots whatever the server serves."""
    print(f"[pi] {label}: resetting the Pi (boot {first})")
    faults = kernel_faults.KernelFaults(pi.serial_log)  # only what the console prints after the reset
    pi.monitor.command("system_reset")
    start = time.monotonic()
    deadline = start + timeout

    def faulted() -> bool:
        fault = faults.check()
        if fault:
            print("\n".join(fault.describe(label, f"after the reset (the boot before was {first})",
                                           time.monotonic() - start)), flush=True)
            dump_pi_serial_logs(pi)
        return fault is not None

    while time.monotonic() < deadline:
        time.sleep(30)
        if faulted():
            return None
        try:
            ssh = pi.wait_for_ssh(host=host, port=22, username="pi", key_path=key_path, proxy_jump=proxy,
                                  timeout=SSH_TRY_SECONDS)
        except TimeoutError:
            continue
        try:
            now = run_command(ssh, "cat /proc/sys/kernel/random/boot_id", 60)[1].strip()
        except (paramiko.SSHException, OSError, EOFError):  # it went away again (TimeoutError is an OSError)
            continue
        finally:
            ssh.close()
        if now and now != first:
            print(f"[pi] {label}: up as boot {now}")
            return now
    if faulted():
        return None
    print(f"ERROR: {label}: the Pi did not come back with a new boot id within {timeout} s of the reset")
    dump_pi_serial_logs(pi)
    return None


def versioned_boots(pi: VMManager, boot: str, host: str, key_path: Path, proxy: str, inventory: Path,
                    on_server: Callable[[str], str], server_quiet: Callable[[], object]) -> int:
    """Publish version B while the Pi runs A, boot it into B, verify it there, then roll the server back to A.
    Returns the phase's rc. The Pi is not rebooted after the rollback: its marker names A, so it would reboot into A
    by itself."""
    server_quiet()
    try:
        a, b = nfsroot_versions_vm.a_and_b(nfsroot_versions_vm.listing(on_server))
        nfsroot_versions_vm.publish(on_server, b)
    except AssertionError as e:
        print(f"ERROR: {e}")
        return 1
    if not nfsroot_versions_vm.pi_after_publish(pi_shell(pi, host, key_path, proxy), a, b):
        return 1
    if not nfsroot_versions_vm.new_logins(
            lambda cmd: pi_password_run(host, pi_password_from_inventory(), key_path, proxy, cmd),
            on_server, host, b):
        return 1
    if second_boot(pi, boot, host, key_path, proxy, label=f"boot of version {b}") is None:
        return 1
    if not (nfsroot_versions_vm.booted_version(pi_shell(pi, host, key_path, proxy), b)
            and nfsroot_versions_vm.server_names(on_server, b, VLAN)):
        return 1
    rc = run_ansible("verify-pi.yml", inventory, "test-pi")
    if rc != 0:
        return rc
    try:
        nfsroot_versions_vm.publish(on_server, a, rollback=True)
    except AssertionError as e:
        print(f"ERROR: {e}")
        return 1
    return 0 if nfsroot_versions_vm.server_names(on_server, a, VLAN) else 1


def start_pi(workdir: Path, switch: AccessPortSwitch) -> VMManager | None:
    """Power on the virtual Pi: it netboots from the server on its own.

    Started as soon as site.yml has converged -- the point at which a real
    deploy's boards are PoE-cycled -- so the TCG boot runs alongside
    verify-server instead of after it.
    """
    qemu_bin, pxeboot_bin, pxeboot_dtb = ensure_qemu_rpi()
    pi = VMManager("pi", workdir)
    pi.boot_pi(
        access_port=switch.access_port,
        qemu_bin=qemu_bin,
        pxeboot_bin=pxeboot_bin,
        pxeboot_dtb=pxeboot_dtb,
    )
    time.sleep(2)
    if not pi.is_alive():
        print(f"ERROR: Pi QEMU process exited with code {pi.process.returncode if pi.process else 'unknown'}")
        if pi.qemu_log.exists():
            print(f"QEMU output:\n{pi.qemu_log.read_text(errors='replace')}")
        return None
    return pi


def netconsole_log_arrived(server: VMManager, key_path: Path, pi_address: str, timeout: int = 120) -> bool:
    """The gateway holds a non-empty netconsole log for the Pi at pi_address (kernel log over UDP).

    netconsole_dir is the group variable in ansible/inventory/group_vars/all/netconsole.yml.
    The Pi is already up, so its boot's datagrams have been sent; the wait only covers the
    receiver's last writes. Fails loudly with the directory listing.
    """
    directory = yaml.safe_load((ANSIBLE_DIR / "inventory/group_vars/all/netconsole.yml").read_text())["netconsole_dir"]
    path = f"{directory}/{pi_address}.log"
    deadline = time.monotonic() + timeout
    while True:
        out = server_run(server, key_path, f"test -s {path} && tail -n 3 {path}")
        if out.startswith("rc=0"):
            print(f"[netconsole] {path} holds the Pi's kernel log:\n{out}")
            return True
        if time.monotonic() > deadline:
            print(f"ERROR: no netconsole log for the Pi at {path} {timeout} s after it booted.")
            print(server_run(server, key_path, f"ls -la {directory}; systemctl status netconsole-recv --no-pager; "
                                               "journalctl -u netconsole-recv --no-pager -n 20"))
            return False
        time.sleep(5)


def phase_pi(args, workdir: Path, server: VMManager, pi: VMManager,
             server_quiet: Callable[[], object] = lambda: None) -> bool:
    """Run the Pi phase: boot QEMU raspi4b with PXE from server.

    Uses qemu-rpi (patched QEMU with GENET ethernet) and qemu-rpi-pxeboot
    firmware (U-Boot with embedded VideoCore PXE sequence). The firmware
    autonomously does DHCP + TFTP from the server's dnsmasq, loads the
    RPi kernel and DTB, and boots into the NFS root.

    The Pi's NIC connects to the vswitch's access port; the server VM is
    already connected to the trunk port (see phase_server), so no separate
    "is the socket listening" wait is needed here -- the vswitch itself
    started listening on both ports before either VM booted (see main()).
    """
    key_path = workdir / "test_key"

    # Monitor serial log for boot milestones. TFTP and the kernel handoff
    # take about a minute under TCG; ten is a hung boot, not a slow one.
    faults = kernel_faults.KernelFaults(pi.serial_log)  # the first boot's kernel, from before it is loaded
    booted, pi_ip = wait_for_pi_boot(pi, timeout=600)
    if not booted:
        print("ERROR: the Pi firmware did not hand off to the kernel.")
        return False

    # The per-port DHCP range gives the Pi on switch 1 port 1 10.21.1.1
    # (ansible/filter_plugins/port_vlans.py), which is test-pi's address in
    # tests/inventory/test-hosts. Anything else is an addressing bug, not a
    # value to paper over (a -e ansible_host override also retargeted every
    # task verify-pi delegates to the server).
    pi_host = PI_ADDRESS
    if pi_ip != PI_ADDRESS:
        print(f"ERROR: the Pi got {pi_ip} from DHCP, expected {PI_ADDRESS} (switch 1 port 1)")
        dump_pi_serial_logs(pi)
        return False
    print(f"[pi] Pi IP: {pi_host}")

    # Wait for SSH via ProxyJump through server
    proxy = proxy_jump_string("debian", "127.0.0.1", SSH_PORT)

    # SSH is the userland-readiness check (the boot wait above ends at the
    # kernel handoff). The userland boot takes 1-2 min under TCG.
    try:
        ssh = wait_for_pi_ssh(pi, faults, "first boot", 600, host=pi_host, port=22, username="pi",
                              key_path=key_path, proxy_jump=proxy)
        if ssh is None:
            dump_pi_serial_logs(pi)
            pi.shutdown()
            return False
        ssh.close()
    except TimeoutError:
        print("ERROR: Pi VM SSH not reachable via ProxyJump.")
        dump_pi_serial_logs(pi)
        pi.shutdown()
        return False

    # The Pi's kernel sends its log by netconsole (netconsole=@/eth-uplink,@10.21.0.1/ on the
    # command line) to the gateway's netconsole-recv. A line in <netconsole_dir>/<its address>.log
    # is a Pi datagram that crossed the VLAN and the firewall's input chain, which the role's own
    # probe (the gateway to itself, over lo) cannot show.
    if not netconsole_log_arrived(server, key_path, pi_host):
        dump_pi_serial_logs(pi)
        pi.shutdown()
        return False

    # What the web terminal's service connects to (tests/vm/web_terminal_reach.py): as its own user on the
    # gateway, the Pi's ssh and nothing else; and through nginx's /wssh/, a login to the Pi works while one to
    # the uplink side's host is refused.
    domain = yaml.safe_load((TEST_INVENTORY.parent / "host_vars/test-vm.yml").read_text())["streaming_frontend_hostname"]
    if not web_terminal_reach.check(lambda cmd: server_run(server, key_path, cmd, timeout=300), domain,
                                    pi_password_from_inventory(), SSH_PORT):
        print("ERROR: the web terminal's service does not connect to the Pi's ssh only")
        pi.shutdown()
        return False

    # The web terminal's login path (password, no key; see the docstring),
    # checked alongside verify-pi: both only read, and each SSH handshake
    # with the emulated Pi takes tens of seconds.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    password_ok = pool.submit(pi_password_login_works, pi_host, pi_password_from_inventory(),
                              key_path, proxy)

    # Run verify-pi.yml against the running Pi (test-pi in the inventory).
    inventory = TEST_INVENTORY
    rc = run_ansible("verify-pi.yml", inventory, "test-pi")
    # Again the way an operator runs it on a live site (ansible/verify-pi.yml's
    # usage): the Pi named only by its address, reached as the automation
    # account through the gateway (-e verify_pi_via), with the site inventory
    # loaded for the gateway. test-pi's host_vars do not apply to a bare
    # address, so its one setting is passed along.
    if rc == 0:
        rc = run_ansible("verify-pi.yml", inventory, PI_ADDRESS, extra_args=[
            "-i", f"{PI_ADDRESS},",
            "-e", f"verify_pi_hosts={PI_ADDRESS}",
            "-e", "verify_pi_via=test-vm",
            "-e", "verify_pi_header_uart_console=true",
        ])
    if not password_ok.result():
        print("ERROR: the pi user's password login failed -- the web terminal cannot log in.")
        rc = rc or 1
    pool.shutdown()
    # The gateway's apt cache asked as a board asks it (tests/vm/apt_cache_check.py): every
    # source the root uses fetches, a host no remap names and a CONNECT tunnel are refused.
    if rc == 0 and not apt_cache_check.run(pi_shell(pi, pi_host, key_path, proxy)):
        rc = 1
    # The uplink counts as the internet for the boards' traffic (tests/vm/uplink_rule.py). Before pi_network,
    # whose last step leaves the Pi unreachable.
    if rc == 0 and not uplink_rule.run(pi_shell(pi, pi_host, key_path, proxy),
                                       lambda cmd: server_run(server, key_path, cmd, timeout=180),
                                       BOARD_SSH_FWD_PORT):
        rc = 1
    # A camera publisher survives a reload of the web nginx and a restart of the RTMP server, and comes back
    # by itself without a reboot of the Pi (tests/vm/rtmp_reconnect.py, issue 203).
    # It reloads and restarts services on the server: wait for anything still reading it (verify-server).
    if rc == 0:
        server_quiet()
    if rc == 0 and not rtmp_reconnect.check(pi_shell(pi, pi_host, key_path, proxy),
                                            lambda cmd: server_run(server, key_path, cmd, timeout=180), PI_ADDRESS):
        rc = 1
    # What only a test can provoke (tests/vm/pi_network.py): renewals, a
    # networkd restart, the gateway's DHCP down past the lease, the cable out.
    first_boot = None
    if rc == 0:
        first_boot = pi_network.run(pi_shell(pi, pi_host, key_path, proxy),
                                    lambda cmd: server_run(server, key_path, cmd, timeout=180),
                                    pi.set_link, PI_ADDRESS,
                                    lambda: pi.serial_log.read_text(errors="replace") if pi.serial_log.exists() else "")
        if first_boot is None:
            rc = 1
    # A second boot of the same root, nothing changed between (fpgas.online-infra #271; decided 14 Oct 2026): the
    # root is read-only NFS under a tmpfs overlay (overlayroot=tmpfs), so anything a first boot wrote is gone.
    # verify-pi passing again proves no check rested on a write into the overlay. It also brings the Pi back:
    # the network steps above leave it unreachable on purpose.
    second = second_boot(pi, first_boot, pi_host, key_path, proxy) if rc == 0 else None
    if rc == 0 and second is None:
        rc = 1
    if rc == 0:
        rc = run_ansible("verify-pi.yml", inventory, "test-pi")
    # The versioned NFS root (tests/vm/nfsroot_versions_vm.py; the spec's "In the VM CI"): version B, built by
    # the server's thread after verify-server, is published while the Pi runs A; the Pi reads through its root
    # without ESTALE and its watchdog schedules a reboot. A third boot, a reset as a PoE cycle is, boots B: the
    # kernel mounts B's root, the server names B, and verify-pi passes on B. Then a rollback to A.
    if rc == 0 and args.inventory != "production" and inventory_versioned():
        rc = versioned_boots(pi, second, pi_host, key_path, proxy, inventory,
                             lambda cmd: server_run(server, key_path, cmd, timeout=300), server_quiet)
    if rc != 0:
        print(f"ERROR: the Pi phase failed (rc {rc}): the first ERROR above says at which step")
        print("[server] network view of the Pi at failure:\n"
              + server_run(server, key_path, SERVER_NET_DIAG))
        text = pi.serial_log.read_text(errors="replace") if pi.serial_log.exists() else ""
        print(f"[pi] ===== last 200 lines of kernel serial0 ({len(text)} bytes) =====")
        for line in text.splitlines()[-200:]:
            print(f"  {line}")
        print("[pi] ===== end =====")

    if args.ssh_to_pi:
        print("\nSSH into Pi via ProxyJump:")
        print(f"  ssh -i {key_path} -o StrictHostKeyChecking=no -o ProxyJump=debian@127.0.0.1:{SSH_PORT} pi@{pi_host}")
        print("Press Ctrl+C to exit.")
        try:
            subprocess.run([
                "ssh", "-i", str(key_path),
                "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null",
                "-o", f"ProxyJump=debian@127.0.0.1:{SSH_PORT}",
                f"pi@{pi_host}",
            ])
        except KeyboardInterrupt:
            pass

    if not args.keep_vm:
        pi.shutdown()

    return rc == 0


SITE_GIT = "git+https://github.com/fpgas-online/fpgas.online-site.git"
POE_GIT = "git+https://github.com/fpgas-online/fpgas.online-poe.git"


def git_ref(value):
    """A branch, tag or commit name, as argparse's type: nothing that could reach pip or Ansible as anything else."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", value) or ".." in value:
        raise argparse.ArgumentTypeError(f"not a git ref: {value!r}")
    return value


def package_overrides(site_ref, poe_ref):
    """Ansible extra vars that install the site and poe from those refs (roles/site defaults, roles/site_venv). JSON,
    because the poe value has spaces, which key=value would split on."""
    found = {}
    if site_ref:
        found["site_version"] = site_ref
    if poe_ref:
        found["site_poe_package_override"] = f"fpgas-online-poe[cli] @ {POE_GIT}@{poe_ref}"
    return ["-e", json.dumps(found)] if found else []


def main():
    parser = argparse.ArgumentParser(description="QEMU VM integration tests for fpgas.online")
    # tweed runs Debian 13 (trixie): test the server OS production runs.
    parser.add_argument("--distro", choices=["bookworm", "trixie"], default="trixie")
    parser.add_argument("--phase", choices=["server", "all"], default="all")
    parser.add_argument("--nfsroot-image", type=str, required=True,
                        help="GHCR ref of the prebuilt Pi NFS root the server pulls "
                             "(e.g. ghcr.io/fpgas-online/nfsroot:bookworm-armhf); "
                             "CI passes the image built from the same checkout")
    parser.add_argument("--keep-vm", action="store_true", help="Don't teardown on success")
    parser.add_argument("--site-ref", type=git_ref,
                        help="Install the site, and the packages its gateway-requirements.txt names, from this "
                             "branch, tag or commit of fpgas.online-site instead of main (site_version): for a change "
                             "that needs a site change not merged yet")
    parser.add_argument("--poe-ref", type=git_ref,
                        help="Install fpgas-online-poe from this branch, tag or commit instead of main (on top, "
                             "as site_poe_package_override does)")
    parser.add_argument("--inventory", choices=["minimal", "production"], default="minimal")
    parser.add_argument("--vault-password-file", type=str, help="Vault password file for production inventory")
    parser.add_argument("--ssh-to-server", action="store_true", help="Drop into SSH on server after setup")
    parser.add_argument("--ssh-to-pi", action="store_true", help="Drop into SSH on Pi via ProxyJump")
    args = parser.parse_args()
    # Line-buffered even into a pipe, so CI logs carry true timestamps.
    sys.stdout.reconfigure(line_buffering=True)

    workdir = Path(__file__).parent / "workdir"
    workdir.mkdir(exist_ok=True)

    # The vswitch must be listening on both ports before either VM starts
    # dialing out to it (QEMU socket netdevs with connect= dial once at
    # boot), so it's started here, ahead of both phases, and stopped once
    # both VMs are done with it.
    switch = AccessPortSwitch(VLAN)
    switch.start()

    server = None
    pi = None
    try:
        server = phase_server(args, workdir, switch)
        if server is None:
            print("\nSERVER PHASE FAILED")
            sys.exit(1)
        if args.phase != "all":
            if not verify_server(args, server):
                print("\nSERVER PHASE FAILED")
                sys.exit(1)
            print("\nSERVER PHASE PASSED")
        else:
            # The server is converged: power the Pi on now -- the point at
            # which a real deploy's boards are PoE-cycled -- and verify both
            # sides at once. verify-server only reads, so it runs in the
            # background (output printed when it ends) while the Pi netboots
            # and verify-pi runs against it. The Pi phase waits for it before
            # the RTMP check, which reloads and restarts services on the server.
            pi = start_pi(workdir, switch)
            if pi is None:
                print("\nPI PHASE FAILED")
                sys.exit(1)
            server_log = workdir / "verify-server.log"
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                server_ok = pool.submit(server_side, args, server, server_log, workdir / "nfsroot-version-b.log")
                pi_ok = phase_pi(args, workdir, server, pi, server_quiet=server_ok.result)
                server_passed = server_ok.result()
            print(f"\n{'=' * 60}\nverify-server.yml output (ran alongside the Pi phase)\n{'=' * 60}")
            print(server_log.read_text(errors="replace"))
            version_b_log = workdir / "nfsroot-version-b.log"
            if version_b_log.exists():
                print(f"\n{'=' * 60}\n{NFSROOT_VERSION_B.name} output (version B, after verify-server)\n{'=' * 60}")
                print(version_b_log.read_text(errors="replace"))
            print(f"\nSERVER PHASE {'PASSED' if server_passed else 'FAILED'}")
            print(f"PI PHASE {'PASSED' if pi_ok else 'FAILED'}")
            if not (server_passed and pi_ok):
                sys.exit(1)

    finally:
        if pi is not None and pi.is_alive() and not args.keep_vm:
            pi.shutdown()
        if server and not args.keep_vm:
            server.shutdown()
            server.cleanup()
        switch.stop()

    print("\nALL PHASES PASSED")


if __name__ == "__main__":
    main()
