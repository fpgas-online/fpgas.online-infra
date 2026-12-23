"""tests/vm/nfsroot_versions_vm.py: the VM test's checks of the versioned NFS root, without a VM."""

import json

import pytest

from tests.vm import nfsroot_versions_vm as v

A, B = "20261224T010000Z-aaaa", "20261224T011500Z-bbbb"
MARK = "1798033389 1 {}"


def entry(name, published, marker_names=None):
    return {"name": name, "current": False, "published": published, "version": name if published else None,
            "marker": MARK.format(marker_names) if marker_names else None, "locked": False, "link": None}


def lister(current, *versions):
    return lambda cmd: "rc=0\n" + json.dumps({"current": current, "versions": list(versions)}) + "\n"


def test_a_and_b_are_current_and_the_one_unpublished_version():
    assert v.a_and_b(json.loads(lister(A, entry(A, True, A), entry(B, False))("")[5:])) == (A, B)


@pytest.mark.parametrize("versions", [
    [entry(A, True, A)],  # no B
    [entry(A, True, A), entry(B, False), entry("c", False)],  # two orphans
])
def test_a_and_b_refuse_anything_but_one_orphan(versions):
    with pytest.raises(AssertionError):
        v.a_and_b({"current": A, "versions": versions})


def test_a_and_b_refuse_no_current():
    with pytest.raises(AssertionError):
        v.a_and_b({"current": None, "versions": [entry(B, False)]})


def test_publish_and_rollback_name_the_command_and_fail_loudly():
    seen = []
    v.publish(lambda cmd: seen.append(cmd) or "rc=0\n{}", B)
    v.publish(lambda cmd: seen.append(cmd) or "rc=0\n{}", A, rollback=True)
    assert seen == [f"sudo nfsroot-generation publish /srv/nfs/rpi {B}",
                    f"sudo nfsroot-generation rollback /srv/nfs/rpi {A}"]
    with pytest.raises(AssertionError):
        v.publish(lambda cmd: "rc=1\nnfsroot-generation publish: refused", B)


STATUS_OK = f"""proc /proc proc defaults 0 0
10.21.0.1:/srv/nfs/rpi/versions/{A}/root / nfs ro 0 0
Linux pi-sw1-p1 6.12 aarch64 GNU/Linux
NFS root:          /media/root-ro
root generation:   {MARK.format(B)}
version:           {A}
reboot at:         Thu 24 Dec 2026 01:20:00 UTC (in 240s)
"""


def test_the_pi_after_publish_passes_with_a_reboot_scheduled_and_no_estale():
    assert v.pi_after_publish(lambda cmd: "rc=0\n" + STATUS_OK, A, B)


@pytest.mark.parametrize("out", [
    "rc=1\n" + STATUS_OK,
    "rc=0\n" + STATUS_OK + "cat: /home/pi/.ssh/authorized_keys: Stale file handle\n",
    "rc=0\n" + STATUS_OK.replace("reboot at:", "warning sent:"),
    "rc=0\n" + STATUS_OK.replace(f"version:           {A}", f"version:           {B}"),
    "rc=0\n" + STATUS_OK.replace(f"versions/{A}/root /", "current/root /"),
])
def test_the_pi_after_publish_fails_on_each_fault(out):
    assert not v.pi_after_publish(lambda cmd: out, A, B)


LOG_A = f"[    0.000000] Kernel command line: console=ttyAMA0 nfsroot=10.21.0.1:/srv/nfs/rpi/versions/{A}/root,vers=3 ro\n"
LOG_B = f"[    0.000000] Kernel command line: console=ttyAMA0 nfsroot=10.21.0.1:/srv/nfs/rpi/versions/{B}/root,vers=3 ro\n"


def test_the_kernel_line_is_read_only_after_the_offset():
    log = "Booting Linux\n" + LOG_A + "reset\nBooting Linux\n" + LOG_B
    offset = log.index("reset")
    assert v.booted_version(log, offset, B)
    assert not v.booted_version(log, 0, B)  # the first boot's line comes first
    assert v.kernel_nfsroot(log, 0) == f"10.21.0.1:/srv/nfs/rpi/versions/{A}/root,vers=3"


def test_a_shorter_file_is_read_from_its_start():
    assert v.booted_version(LOG_B, 10_000, B)


def test_no_kernel_line_yet_is_not_a_boot_of_b():
    assert v.kernel_nfsroot("Booting Linux\n", 0) is None
    assert not v.booted_version("Booting Linux\n", 0, B)


def server_runner(current, versions, tftp_out):
    def run(cmd):
        if "nfsroot-generation list" in cmd:
            return lister(current, *versions)(cmd)
        assert "tftp://" in cmd and "v2101" in cmd
        return tftp_out
    return run


def test_the_server_names_b_when_current_markers_and_tftp_do():
    tftp = f"rc=0\nconsole=ttyAMA0 nfsroot=10.21.0.1:/srv/nfs/rpi/versions/{B}/root,vers=3\n"
    assert v.server_names(server_runner(B, [entry(A, True, B), entry(B, True, B)], tftp), B, 2101)


@pytest.mark.parametrize("current, versions, tftp", [
    (A, [entry(A, True, B), entry(B, True, B)], f"rc=0\nnfsroot=x:/srv/nfs/rpi/versions/{B}/root"),
    (B, [entry(A, True, A), entry(B, True, B)], f"rc=0\nnfsroot=x:/srv/nfs/rpi/versions/{B}/root"),
    (B, [entry(A, True, B), entry(B, True, B)], f"rc=0\nnfsroot=x:/srv/nfs/rpi/versions/{A}/root"),
    (B, [entry(A, True, B), entry(B, True, B)], "rc=28\ncurl: (28) Timeout"),
])
def test_the_server_check_fails_on_each_fault(current, versions, tftp):
    assert not v.server_names(server_runner(current, versions, tftp), B, 2101)


def test_results_that_are_not_the_harness_s_are_refused():
    with pytest.raises(ValueError):
        v.rc_of("no rc line")
