"""The versioned NFS root, step 7: verify-server and verify-pi check the layout.

docs/superpowers/specs/2026-10-02-nfsroot-versions-design.md, "Verification". The role's
verify.yml runs here with ansible-playbook against layouts made by the real deploy chain and
fpgas-online/nfsroot-watchdog's real nfsroot-generation (NFSROOT_GENERATION). The new
verify-pi and exportfs tasks run as they are in their playbooks, taken out by name, against
the outputs they read.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.test_nfsroot_versions import REPO, failed, legacy, ok, play
from tests.test_nfsroot_versions_deploy import (DIGEST_A, DIGEST_B, GEN, chain, deploy_vars, fixture,
                                               legacy_host_keys, needs_cli, publish_vars, versions)

DIGEST_C = "sha256:" + "c" * 64

pytestmark = needs_cli


@pytest.fixture
def base(tmp_path: Path) -> Path:
    b = tmp_path / "srv"
    b.mkdir()
    return b


def verify(tmp_path: Path, b: Path, **more) -> subprocess.CompletedProcess:
    return play(tmp_path, "verify.yml", publish_vars(b, **more))


def two_published(tmp_path: Path, b: Path) -> tuple[Path, Path]:
    ok(chain(tmp_path, publish_vars(b), DIGEST_A, fixture(tmp_path / "image-a")))
    ok(chain(tmp_path, publish_vars(b), DIGEST_B, fixture(tmp_path / "image-b")))
    a, v = versions(b)
    return a, v


# --- verify.yml (verify-server on a versioned site) ------------------------------------

def test_a_site_after_two_published_deploys_passes(tmp_path, base):
    a, b = two_published(tmp_path, base)
    out = ok(verify(tmp_path, base))
    assert "Never published" not in out


def test_a_site_moved_from_the_in_place_tree_passes(tmp_path, base):
    """versions/legacy-bookworm -> ../bookworm: publish writes its marker and version file
    through the link, and its boot files name bookworm/root, which is right for it, so the
    boot-file check must leave the symlinked entry out."""
    tree = legacy(base)
    legacy_host_keys(tree)
    for name in ("cmdline.txt", "cmdline-pi5.txt"):
        (tree / "boot" / name).write_text(f"nfsroot=10.21.0.1:{tree}/root,nfsvers=3\n")
    ok(play(tmp_path, "layout.yml", publish_vars(base)))
    ok(chain(tmp_path, publish_vars(base), DIGEST_A, fixture(tmp_path / "image-a")))
    [a] = versions(base)
    assert (tree / "root/etc/nfsroot-watchdog/version").read_text() == "legacy-bookworm\n"
    assert (tree / GEN).read_text().split()[2] == a.name
    out = ok(verify(tmp_path, base))
    assert "Never published" not in out


def test_an_unpublished_version_is_listed_not_failed(tmp_path, base):
    two_published(tmp_path, base)
    ok(chain(tmp_path, deploy_vars(base), DIGEST_C, fixture(tmp_path / "image-c")))
    *_, c = versions(base)
    out = ok(verify(tmp_path, base))
    assert f"Never published (no board boots them; publish or delete by hand): {c.name}" in out


def test_a_fresh_site_whose_current_names_the_empty_tree_fails(tmp_path, base):
    ok(play(tmp_path, "layout.yml", publish_vars(base)))
    failed(verify(tmp_path, base), f"{base}/current does not name an entry of versions/", "current is none")


def test_a_published_version_whose_marker_names_an_old_version_fails(tmp_path, base):
    a, b = two_published(tmp_path, base)
    # a publish that stopped before it reached A
    (a / GEN).write_text(f"1797549883 2026-12-17T23:24:43Z {a.name}\n")
    failed(verify(tmp_path, base), "whose marker does not name", f"{a.name} (marker", "publish")


def test_a_published_version_whose_version_file_is_not_its_name_fails(tmp_path, base):
    a, b = two_published(tmp_path, base)
    (a / "root/etc/nfsroot-watchdog/version").write_text(f"{b.name}\n")
    failed(verify(tmp_path, base), f'{a.name} (marker', f'version file "{b.name}"')


def test_an_update_lock_in_any_version_fails(tmp_path, base):
    a, b = two_published(tmp_path, base)
    (a / "root/etc/nfsroot-watchdog/update.lock").write_text("1797549883 x\n")
    failed(verify(tmp_path, base), f"{a.name} hold etc/nfsroot-watchdog/update.lock")


@pytest.mark.parametrize("text", ["nfsroot=10.21.0.1:{base}/current/root,nfsvers=3\n",
                                  "nfsroot=10.21.0.1:{base}/versions/{other}/root,nfsvers=3\n"])
def test_a_version_whose_boot_files_name_another_root_fails(tmp_path, base, text):
    a, b = two_published(tmp_path, base)
    (b / "boot/cmdline-pi5.txt").write_text(text.format(base=base, other=a.name))
    failed(verify(tmp_path, base), f"{b.name}/boot/cmdline-pi5.txt do not name their own version's root")


@pytest.mark.parametrize("leave", ["work.lock", "work/20261223T010203Z-dddddddddddd"])
def test_a_build_area_left_by_a_dead_deploy_fails(tmp_path, base, leave):
    two_published(tmp_path, base)
    (base / leave).mkdir()
    failed(verify(tmp_path, base), f"{base}/work holds", "a deploy died")


def test_verify_server_runs_it_on_a_versioned_site_only():
    plays = yaml.safe_load((REPO / "ansible/verify-server.yml").read_text())
    tasks = [t for p in plays for t in p.get("tasks", []) if isinstance(t, dict)]
    [task] = [t for t in tasks if t.get("name") == "Check the versioned NFS root"]
    assert task["ansible.builtin.include_role"] == {"name": "nfsroot_versions", "tasks_from": "verify.yml"}
    assert task["when"] == "nfsroot_versioned | bool"


# --- tasks taken out of their playbooks ------------------------------------------------

def run_tasks(tmp_path: Path, tasks: list[dict], variables: dict) -> subprocess.CompletedProcess:
    pb = tmp_path / "tasks.yml"
    pb.write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False,
                                   "vars": variables, "tasks": tasks}]))
    env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False",
           "ANSIBLE_STDOUT_CALLBACK": "ansible.builtin.default"}
    return subprocess.run(["ansible-playbook", "-i", "localhost,", str(pb)], capture_output=True, text=True,
                          env=env, cwd=tmp_path, stdin=subprocess.DEVNULL)


def named(path: str, names: list[str]) -> list[dict]:
    data = yaml.safe_load((REPO / path).read_text())
    tasks = [t for p in data for t in p.get("tasks", [])] if isinstance(data[0], dict) and "hosts" in data[0] else data
    found = {t.get("name"): t for t in tasks}
    return [found[n] for n in names]


VERIFY_PI = ["Read the version lines of nfsroot-watchdog's status",
             "Assert the booted version is the one the marker names",
             "Assert a versioned root's client prints its version"]


def status(*lines: str) -> dict:
    """`nfsroot-watchdog status` as the client prints it: label, colon, padding, value."""
    out = [f"{label + ':':<18} {value}" for label, value in [("NFS root", "/media/root-ro"), *lines]]
    return {"rc": 0, "stdout": "\n".join(out), "stdout_lines": out}


def pi_vars(lines: list, version_file: bool) -> dict:
    return {"verify_pi_watchdog_status": status(*lines), "ansible_hostname": "pi-sw2-p41",
            "verify_pi_nfsroot_version_file": {"stat": {"exists": version_file}}}


V = "20261223T010203Z-aaaaaaaaaaaa"


@pytest.mark.parametrize("lines, version_file", [
    # a versioned root: the booted version is the one the marker names
    ([("slot", "12"), ("root generation", f"1797549883 2026-12-17T23:24:43Z {V}"), ("version", V),
      ("reboot at", "Wed Dec 23 01:02:03 UTC 2026 (in 5s)")], True),
    # a single-root site: no version line and no version file
    ([("root generation", "1797549883 2026-12-17T23:24:43Z x")], False),
    ([("root generation", "none")], False),
])
def test_verify_pi_passes_a_consistent_board(tmp_path, lines, version_file):
    ok(run_tasks(tmp_path, named("ansible/verify-pi.yml", VERIFY_PI), pi_vars(lines, version_file)))


@pytest.mark.parametrize("lines, version_file, words", [
    # the marker names another version: the board reboots into it, or the publish stopped
    ([("root generation", "1797549883 2026-12-17T23:24:43Z other"), ("version", V)], True,
     [f"booted version {V}", "1797549883 2026-12-17T23:24:43Z other"]),
    # a marker with no version field next to a version line
    ([("root generation", "1797549883 2026-12-17T23:24:43Z"), ("version", V)], True, [f"booted version {V}"]),
    ([("root generation", "none"), ("version", V)], True, [f"booted version {V}"]),
    # an old client on a versioned root
    ([("root generation", f"1797549883 2026-12-17T23:24:43Z {V}")], True, ["prints no version: line"]),
])
def test_verify_pi_fails_an_inconsistent_board(tmp_path, lines, version_file, words):
    failed(run_tasks(tmp_path, named("ansible/verify-pi.yml", VERIFY_PI), pi_vars(lines, version_file)),
           *words)


def test_the_collector_reports_the_kernel_modules_and_the_version_file():
    text = (REPO / "ansible/verify-pi.yml").read_text()
    assert '"kernel_modules": exists("/lib/modules/" + uname.release),' in text
    assert '"nfsroot_version_file": exists("/media/root-ro/etc/nfsroot-watchdog/version"),' in text
    [modules] = named("ansible/verify-pi.yml", ["Assert the running kernel's modules are in the root"])
    assert modules["ansible.builtin.assert"]["that"] == "verify_pi_kernel_modules.stat.exists"
    # the version file is read where the status assert requires the root to be
    assert "'NFS root:          /media/root-ro' in verify_pi_watchdog_status.stdout_lines" in text


EXPORTS = "ansible/roles/nfs/tasks/verify/main.yml"


@pytest.mark.parametrize("lines, good", [
    (["/srv/nfs/rpi/versions", "\t\t10.21.0.0/16(sync,wdelay,hide,no_subtree_check,ro)"], True),
    (["/srv/nfs/rpi/versions\t10.21.0.0/16(ro)", "/srv/nfs/rpi/bookworm/boot\t10.21.0.0/16(ro)"], True),
    (["/srv/nfs/rpi/versions-old\t10.21.0.0/16(ro)", "/srv/nfs/rpi/bookworm\t10.21.0.0/16(ro)"], False),
    ([], False),
])
def test_the_exports_check_reads_exportfs(tmp_path, lines, good):
    [task] = named(EXPORTS, ["Assert the NFS server exports the versions"])
    r = run_tasks(tmp_path, [task], {"nfsroot_versioned": True, "nfsroot_base_dir": "/srv/nfs/rpi",
                                     "nfs_exportfs": {"stdout_lines": lines}})
    if good:
        ok(r)
    else:
        failed(r, "exportfs -v has no line for /srv/nfs/rpi/versions")
