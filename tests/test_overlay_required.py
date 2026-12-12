"""A Pi whose writable overlay could not be made restarts (issue 337): the initramfs script, run with stand-ins.

overlayroot exits 0 when it fails, and the Pi would run on the read-only shared root with nobody told.
"""

import subprocess
from pathlib import Path

import pytest
import yaml

ONPI = Path(__file__).resolve().parent.parent / "ansible/roles/onpi"
SCRIPT = ONPI / "files/etc/initramfs-tools/scripts/init-bottom/fpgas-overlay-required"
ROOT = "10.21.0.1:/srv/nfs/rpi/bookworm/root /root nfs ro,vers=3 0 0\n"
OVERLAY = "overlayroot /root overlay rw,lowerdir=/media/root-ro 0 0\n"
OTHER = "proc /proc proc rw 0 0\noverlay /rootfs overlay rw 0 0\n"


@pytest.fixture
def start(tmp_path):
    """Runs the script in the place initramfs-tools gives it; returns what panic was told, and the kernel log."""

    def run(cmdline, mounts, panic="", rootmnt="/root"):
        files = {"/scripts/functions": 'panic() { echo "PANIC after $panic: $*"; }\n',
                 "/proc/cmdline": cmdline + "\n", "/proc/mounts": mounts, "/dev/kmsg": ""}
        text = SCRIPT.read_text()
        for path, content in files.items():
            stand_in = tmp_path / path.replace("/", "_")
            stand_in.write_text(content)
            assert path in text
            text = text.replace(path, str(stand_in))
        result = subprocess.run(["sh", "-c", text, "fpgas-overlay-required"], env={"rootmnt": rootmnt, "panic": panic,
                                "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, check=True)
        assert result.stderr == ""
        return result.stdout, (tmp_path / "_dev_kmsg").read_text()

    return run


CMDLINE = "boot=nfs ro panic=30 overlayroot=tmpfs console=tty1"


@pytest.mark.parametrize("cmdline", [CMDLINE, "overlayroot=tmpfs", "ro overlayroot=tmpfs:recurse=0"])
def test_a_pi_with_its_overlay_starts_and_one_without_restarts(start, cmdline):
    assert start(cmdline, OTHER + ROOT + OVERLAY, "30") == ("", "")  # the last one mounted there is in use
    said, log = start(cmdline, OTHER + ROOT, "30")
    assert said.startswith("PANIC after 30: ")
    assert "the root is 'nfs', not an overlay, with overlayroot=tmpfs" in said
    assert log.startswith("<2>fpgas-overlay-required: ")  # a level that reaches the console and the network log


def test_a_root_put_over_the_overlay_again_restarts(start):
    assert start(CMDLINE, ROOT + OVERLAY + ROOT, "30")[0].startswith("PANIC")


def test_no_root_at_all_restarts(start):
    assert "the root is 'not mounted'" in start(CMDLINE, OTHER, "30")[0]


def test_without_panic_on_the_command_line_it_restarts_too(start):
    """The Orange Pis' has none: initramfs-tools would open a shell that nobody sees."""
    assert start(CMDLINE, ROOT)[0].startswith("PANIC after 30: ")
    assert start(CMDLINE, ROOT, "7")[0].startswith("PANIC after 7: ")  # one that is there is kept


def test_the_root_is_where_initramfs_tools_says(start):
    elsewhere = ROOT.replace(" /root ", " /newroot "), OVERLAY.replace(" /root ", " /newroot ")
    assert start(CMDLINE, "".join(elsewhere), "30", rootmnt="/newroot") == ("", "")
    assert start(CMDLINE, ROOT + OVERLAY + elsewhere[0], "30", rootmnt="/newroot")[0].startswith("PANIC")


def test_it_is_written_for_the_initramfs_shell():
    assert SCRIPT.read_text().startswith("#!/bin/sh\n")  # there is no bash there


@pytest.mark.parametrize("cmdline", ["boot=nfs rw", "overlayroot=disabled", "overlayroot=", "xoverlayroot=tmpfs",
                                     "overlayroot=tmpfs ro overlayroot=disabled"])
def test_a_pi_not_asked_for_an_overlay_is_left_alone(start, cmdline):
    assert start(cmdline, ROOT, "30") == ("", "")


@pytest.mark.parametrize("cmdline", ["overlayroot=tmpfsx", "overlayroot=disabled overlayroot=tmpfs"])
def test_a_misspelt_overlay_is_still_one_that_was_asked_for(start, cmdline):
    assert start(cmdline, ROOT, "30")[0].startswith("PANIC")


def test_it_runs_after_overlayroot():
    assert subprocess.run([SCRIPT, "prereqs"], capture_output=True, text=True, check=True).stdout == "overlayroot\n"


def test_the_role_installs_it_executable_after_the_packages():
    """mkinitramfs leaves a script out that is not executable, and says nothing."""
    tasks = yaml.safe_load((ONPI / "tasks/main.yml").read_text())
    included = [task.get("ansible.builtin.include_tasks") for task in tasks]
    assert included.index("overlay_required.yml") > included.index("apt.yml")
    (task,) = yaml.safe_load((ONPI / "tasks/overlay_required.yml").read_text())
    copy = task["ansible.builtin.copy"]
    assert ONPI / "files" / copy["src"] == SCRIPT and copy["mode"] == "0755"
    assert copy["dest"] == f"/{copy['src']}"
