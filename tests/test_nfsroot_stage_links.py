"""Which Pi root builds check the .link files (fpgas.online-infra #305).

The upgraded stage (ci-nfsroot-upgrade.yml) is RasPiOS with its packages
upgraded: fpgas-online-setup-pi, whose 11-eth-uplink.link names the NICs, is
installed only later, by ci-nfsroot.yml. `check-links` therefore belongs to
the finished root alone. On the stage it can only fail, and it failed every
scheduled build from 18 October 2026, while the PR builds, which converge
main's last image and never build a stage, stayed green.

Each playbook's own "Finish the chroot session" task runs here with
ansible-playbook, through the role's real stop.yml and kernels.yml, against a
miniature root. Three things are replaced: where the helper is installed, what
dpkg says is installed (nothing), and what an initramfs holds (exactly the
root's .link files: a fresh image).
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ROLE = REPO / "ansible/roles/nspawn_pi"
HELPER = ROLE / "files/nfsroot_kernels.py"
INSTALLED_HELPER = "/usr/local/sbin/nfsroot-kernels"
STAGE = "ci-nfsroot-upgrade.yml"
FINISHED = "ci-nfsroot.yml"
NO_NAME = "no .link file matches its onboard NIC"

# What fpgas-online-setup-pi installs, and what RasPiOS itself ships (an empty mask).
SETUP_PI_LINK = ("[Match]\nType=ether\n"
                 "Path=platform-3f980000.usb-usb-0:1.1.1:1.0 platform-fd580000.ethernet "
                 "platform-1f00100000.ethernet platform-1c30000.ethernet\n\n[Link]\nName=eth-uplink\n")

STUBBED_HELPER = """\
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("nfsroot_kernels", {helper!r})
nk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nk)
nk.dpkg_kernel_packages = lambda nfs_root: {{}}
nk.initramfs_links = lambda nfs_root, version: nk.root_links(nfs_root)
sys.exit(nk.main())
"""


def finish_task(playbook: str) -> dict:
    """The playbook's own task that ends the chroot session."""
    tasks = [task for play in yaml.safe_load((REPO / "ansible" / playbook).read_text())
             for task in play.get("tasks", [])
             if task.get("ansible.builtin.include_role", {}).get("tasks_from") == "stop.yml"]
    assert len(tasks) == 1, f"{playbook} finishes the chroot session {len(tasks)} times"
    return tasks[0]


def make_nfsroot(path: Path, links: dict[str, str]) -> Path:
    version = "6.12.109+rpt-rpi-v8"
    boot = path / "root/boot"
    boot.mkdir(parents=True)
    (path / "root/lib/modules" / version / "kernel").mkdir(parents=True)
    network = path / "root/etc/systemd/network"
    network.mkdir(parents=True)
    for name, content in links.items():
        (network / name).write_text(content)
    (boot / f"vmlinuz-{version}").write_bytes(b"v8")
    initrd = boot / f"initrd.img-{version}"
    initrd.write_bytes(b"initrd")
    newest = initrd.stat().st_mtime + 60  # newer than everything it is built from
    os.utime(initrd, (newest, newest))
    (path / "boot").mkdir()
    (path / "boot/kernel8.img").write_bytes(b"v8")
    return path


def finish(tmp_path: Path, playbook: str, links: dict[str, str]) -> subprocess.CompletedProcess:
    role = tmp_path / "roles/nspawn_pi"
    shutil.copytree(ROLE, role)
    kernels = role / "tasks/kernels.yml"
    text = kernels.read_text()
    assert INSTALLED_HELPER in text
    kernels.write_text(text.replace(INSTALLED_HELPER, str(tmp_path / "nfsroot-kernels")))
    (role / "files/nfsroot_kernels.py").write_text(
        "#!/usr/bin/env python3\n" + STUBBED_HELPER.format(helper=str(HELPER)))

    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{
        "hosts": "localhost",
        "connection": "local",
        "gather_facts": False,
        "vars": {
            "nfs_root": str(make_nfsroot(tmp_path / "nfs", links)),
            "tftp_root": str(tmp_path / "tftp"),
        },
        "tasks": [finish_task(playbook)],
    }]))
    config = tmp_path / "ansible.cfg"
    config.write_text(f"[defaults]\nroles_path = {tmp_path / 'roles'}\n")
    return subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(play)],
        env=dict(
            os.environ,
            ANSIBLE_CONFIG=str(config),
            ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default",
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_LOCALHOST_WARNING="False",
            ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
        ),
        cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True,
    )


def test_the_upgraded_stage_builds_without_setup_pi(tmp_path):
    """The stage as RasPiOS ships it: masks for the distribution's defaults and nothing that names an uplink."""
    result = finish(tmp_path, STAGE, {"99-default.link": ""})
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_stage_still_checks_its_kernels(tmp_path):
    """Only the .link check is the finished root's; the kernel set check runs on the stage too."""
    result = finish(tmp_path, STAGE, {"99-default.link": ""})
    assert "Assert the NFS root kernel set has not drifted back" in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("links, passes", [
    ({"99-default.link": ""}, False),
    ({"99-default.link": "", "11-eth-uplink.link": SETUP_PI_LINK}, True),
], ids=["without setup-pi", "with setup-pi"])
def test_the_finished_root_must_name_every_uplink(tmp_path, links, passes):
    """The published image keeps the check: a root whose setup-pi file is missing must fail its build."""
    result = finish(tmp_path, FINISHED, links)
    output = result.stdout + result.stderr
    assert (result.returncode == 0) is passes, output
    assert (NO_NAME in output) is not passes, output
