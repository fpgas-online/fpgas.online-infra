"""The NFS exports of a single-root and a versioned site.

docs/superpowers/specs/2026-10-02-nfsroot-versions-design.md, "NFS exports"
(step 4 of "Implementation order"). The nfs role's real export_dirs.yml and
templates/exports.j2 run here with ansible-playbook, never escalating, against
a temporary base: what /etc/exports would say, written to a temporary file.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ROLE = REPO / "ansible/roles/nfs"
OPTS = "10.21.0.1/16(ro,sync,no_subtree_check,no_root_squash)"


def exports(tmp_path: Path, **variables) -> list[str]:
    """The lines of /etc/exports, without the two comment lines."""
    inv = tmp_path / "hosts"
    inv.write_text(f"[nbp]\nserver ansible_connection=local ansible_python_interpreter={sys.executable}\n")
    out = tmp_path / "exports"
    pb = tmp_path / "pb.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "nbp",
        "gather_facts": False,
        "vars": {"eth_local_address": "10.21.0.1", "eth_local_netmask": "16", "nfsroot_versioned": False,
                 **variables},
        "tasks": [
            {"ansible.builtin.include_role": {"name": "nfs", "tasks_from": "export_dirs.yml"}},
            {"ansible.builtin.template": {"src": str(ROLE / "templates/exports.j2"), "dest": str(out),
                                          "mode": "0644"}},
        ],
    }]))
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(REPO / "ansible/roles"), "ANSIBLE_NOCOLOR": "1",
           "ANSIBLE_BECOME": "False", "ANSIBLE_LOCALHOST_WARNING": "False"}
    r = subprocess.run(["ansible-playbook", "-i", str(inv), str(pb)], capture_output=True, text=True, env=env,
                       cwd=tmp_path, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    text = out.read_text()
    # main's template ends with a blank line, and the rendered file keeps it
    assert text.endswith(")\n\n"), repr(text)
    lines = text.splitlines()
    assert lines[1] == "#" and lines[0].startswith("# ")
    return lines[2:-1]


@pytest.fixture
def base(tmp_path: Path) -> Path:
    b = tmp_path / "srv"
    b.mkdir()
    return b


def versioned(base: Path) -> dict:
    return {"nfsroot_versioned": True, "nfsroot_base_dir": str(base), "nfsroot_legacy_dir": str(base / "bookworm"),
            "nfs_root": str(base / "current")}


def test_a_single_root_site_exports_its_root_s_boot_and_root(tmp_path):
    assert exports(tmp_path, nfs_root="/srv/nfs/rpi/bookworm") == [
        f"/srv/nfs/rpi/bookworm/boot {OPTS}",
        f"/srv/nfs/rpi/bookworm/root {OPTS}",
    ]


def test_a_fresh_versioned_site_exports_versions_alone(tmp_path, base):
    assert exports(tmp_path, **versioned(base)) == [f"{base}/versions {OPTS}"]


def test_a_versioned_site_keeps_the_legacy_lines_while_the_tree_exists(tmp_path, base):
    (base / "bookworm/boot").mkdir(parents=True)
    (base / "bookworm/root").mkdir()
    assert exports(tmp_path, **versioned(base)) == [
        f"{base}/versions {OPTS}",
        f"{base}/bookworm/boot {OPTS}",
        f"{base}/bookworm/root {OPTS}",
    ]


@pytest.mark.parametrize("make", ["file", "link"])
def test_a_legacy_name_that_is_not_a_directory_is_refused(tmp_path, base, make):
    """Not dropped: a dropped line would be withdrawn from the boards that mounted it."""
    (base / "bookworm").mkdir()
    (base / "bookworm/root").mkdir()
    if make == "file":
        (base / "bookworm/boot").write_text("")
    else:
        (base / "bookworm/boot").symlink_to(base / "bookworm/root")
    with pytest.raises(AssertionError, match="exists but is not a directory"):
        exports(tmp_path, **versioned(base))


def test_a_legacy_tree_half_removed_by_hand_keeps_the_line_that_exists(tmp_path, base):
    (base / "bookworm/root").mkdir(parents=True)
    assert exports(tmp_path, **versioned(base)) == [f"{base}/versions {OPTS}", f"{base}/bookworm/root {OPTS}"]


def test_a_versioned_site_never_exports_current(tmp_path, base):
    (base / "bookworm/boot").mkdir(parents=True)
    (base / "bookworm/root").mkdir()
    lines = exports(tmp_path, **versioned(base))
    assert not [line for line in lines if "/current" in line]


def test_the_role_creates_versions_not_current_on_a_versioned_site():
    tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
    dirs = next(t for t in tasks if t["name"] == "Create some dirs")
    assert dirs["loop"] == ("{{ [nfsroot_base_dir ~ '/versions'] if nfsroot_versioned | bool\n"
                            "   else [nfs_root, nfs_root ~ '/boot', nfs_root ~ '/root'] }}")
    names = [t["name"] for t in tasks]
    assert names.index("Choose the directories to export") < names.index("Write etc/exports")


def test_verify_checks_every_exported_directory_and_no_current():
    tasks = yaml.safe_load((ROLE / "tasks/verify/main.yml").read_text())
    names = [t["name"] for t in tasks]
    inc = tasks[names.index("Choose the directories /etc/exports must name")]
    assert inc["ansible.builtin.include_tasks"] == "{{ role_path }}/tasks/export_dirs.yml"
    assert names.index("Read /etc/exports") < names.index("Assert /etc/exports exports each of them")
    assert tasks[names.index("Assert /etc/exports does not export current")]["when"] == "nfsroot_versioned | bool"


def verify_asserts(tmp_path: Path, content: str, **variables) -> subprocess.CompletedProcess:
    """verify/main.yml's own two assert tasks, on an /etc/exports given here."""
    tasks = yaml.safe_load((ROLE / "tasks/verify/main.yml").read_text())
    asserts = [t for t in tasks if t["name"] in ("Assert /etc/exports exports each of them",
                                                 "Assert /etc/exports does not export current")]
    assert len(asserts) == 2
    inv = tmp_path / "hosts"
    inv.write_text(f"[nbp]\nserver ansible_connection=local ansible_python_interpreter={sys.executable}\n")
    pb = tmp_path / "verify.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "nbp", "gather_facts": False,
        "vars": {"nfsroot_versioned": False, "nfs_exports_content": {"stdout": content,
                                                                     "stdout_lines": content.splitlines()},
                 **variables},
        "tasks": [{"ansible.builtin.include_role": {"name": "nfs", "tasks_from": "export_dirs.yml"}}, *asserts],
    }]))
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(REPO / "ansible/roles"), "ANSIBLE_NOCOLOR": "1",
           "ANSIBLE_BECOME": "False", "ANSIBLE_LOCALHOST_WARNING": "False"}
    return subprocess.run(["ansible-playbook", "-i", str(inv), str(pb)], capture_output=True, text=True, env=env,
                          cwd=tmp_path, stdin=subprocess.DEVNULL)


def test_verify_passes_the_rendered_exports(tmp_path, base):
    (base / "bookworm/boot").mkdir(parents=True)
    (base / "bookworm/root").mkdir()
    content = "# Ansible managed\n#\n" + "\n".join(exports(tmp_path, **versioned(base))) + "\n"
    r = verify_asserts(tmp_path, content, **versioned(base))
    assert r.returncode == 0, r.stdout + r.stderr


def test_verify_refuses_exports_without_the_legacy_root(tmp_path, base):
    (base / "bookworm/boot").mkdir(parents=True)
    (base / "bookworm/root").mkdir()
    content = f"# Ansible managed\n#\n{base}/versions {OPTS}\n# {base}/bookworm/root {OPTS}\n"
    r = verify_asserts(tmp_path, content, **versioned(base))
    assert r.returncode != 0 and f"has no line for {base}/bookworm/boot, {base}/bookworm/root" in r.stdout


def test_verify_refuses_an_export_of_current(tmp_path, base):
    content = f"{base}/versions {OPTS}\n{base}/current/root {OPTS}\n"
    r = verify_asserts(tmp_path, content, **versioned(base))
    assert r.returncode != 0 and f"/etc/exports names {base}/current" in r.stdout


def test_verify_on_a_single_root_site_needs_both_lines(tmp_path):
    r = verify_asserts(tmp_path, f"/srv/nfs/rpi/bookworm/root {OPTS}\n", nfs_root="/srv/nfs/rpi/bookworm")
    assert r.returncode != 0 and "has no line for /srv/nfs/rpi/bookworm/boot" in r.stdout
