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


def test_the_gateway_login_is_the_jump_accounts_key_hop():
    cmd = v.gateway_key_login_command("10.21.1.1")
    assert cmd.startswith("sudo su - pi -c ")
    assert "BatchMode=yes" in cmd and "pi@10.21.1.1" in cmd and "authorized_keys" in cmd


def test_both_new_logins_pass():
    seen = []
    def gateway(cmd):
        seen.append(cmd)
        return "rc=0\npi\n"
    assert v.new_logins(lambda cmd: "rc=0\npi\n", gateway, "10.21.1.1", B)
    assert seen == [v.gateway_key_login_command("10.21.1.1")]


@pytest.mark.parametrize("password_out, gateway_out", [
    ("rc=255\npassword login failed: AuthenticationException: Authentication failed.\n", "rc=0\npi\n"),
    ("rc=0\npi\n", "rc=255\nPermission denied (publickey).\n"),
    ("rc=1\ncat: /home/pi/.ssh/authorized_keys: Stale file handle\n", "rc=0\npi\n"),
    ("rc=0\npi\n", "rc=0\nansible\n"),
])
def test_the_new_logins_fail_on_each_fault(password_out, gateway_out):
    assert not v.new_logins(lambda cmd: password_out, lambda cmd: gateway_out, "10.21.1.1", B)


def booted(version, mounted=None):
    """PI_BOOTED's output on a Pi booted with `version` and its lower layer mounted from `mounted`."""
    return (f"rc=0\nconsole=ttyAMA0 root=/dev/nfs nfsroot=10.21.0.1:/srv/nfs/rpi/versions/{version}/root,nfsvers=3,tcp ro\n"
            f"10.21.0.1:/srv/nfs/rpi/versions/{mounted or version}/root\n")


def test_the_pi_booted_b():
    assert v.booted_version(lambda cmd: booted(B), B)
    assert v.kernel_nfsroot(booted(B)) == f"/srv/nfs/rpi/versions/{B}/root"


@pytest.mark.parametrize("out", [
    booted(A),
    booted(B, mounted=A),
    booted(B).replace("rc=0", "rc=1"),
    "rc=0\nconsole=ttyAMA0 ro\n",
])
def test_the_boot_of_b_fails_on_each_fault(out):
    assert not v.booted_version(lambda cmd: out, B)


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
