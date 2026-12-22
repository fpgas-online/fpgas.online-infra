"""TFTP on a single-root and a versioned site.

docs/superpowers/specs/2026-10-02-nfsroot-versions-design.md, "TFTP" and "The
setup port's boot tree" (step 5 of "Implementation order"). The real tasks of
fixpi's netboot.yml and verify/main.yml and of pxe's main.yml run here with
ansible-playbook, never escalating. Where a task names a fixed system path
(/srv/tftp), the test runs a copy of the task with that path moved under a
temporary directory, and checks that the copy differs in nothing else.
"""

import copy
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
FIXPI = REPO / "ansible/roles/fixpi/tasks"
PXE = REPO / "ansible/roles/pxe/tasks"


def tasks_of(path: Path, *names: str) -> list[dict]:
    """The named tasks of a task file, in the order given; each must be there once."""
    tasks = yaml.safe_load(path.read_text())
    out = []
    for name in names:
        found = [t for t in tasks if t.get("name") == name]
        assert len(found) == 1, (path, name, len(found))
        out.append(copy.deepcopy(found[0]))
    return out


def run(tmp_path: Path, tasks: list[dict], variables: dict, check: bool = False) -> subprocess.CompletedProcess:
    inv = tmp_path / "hosts"
    inv.write_text(f"[nbp]\nserver ansible_connection=local ansible_python_interpreter={sys.executable}\n")
    pb = tmp_path / "pb.yml"
    pb.write_text(yaml.safe_dump([{"hosts": "nbp", "gather_facts": False, "vars": variables, "tasks": tasks}]))
    env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_BECOME": "False", "ANSIBLE_LOCALHOST_WARNING": "False",
           "ANSIBLE_STDOUT_CALLBACK": "ansible.builtin.default"}
    return subprocess.run(["ansible-playbook", "-i", str(inv), str(pb), *(["--check"] if check else [])],
                          capture_output=True, text=True, env=env, cwd=tmp_path, stdin=subprocess.DEVNULL)


def ok(r: subprocess.CompletedProcess) -> str:
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout + r.stderr


def failed(r: subprocess.CompletedProcess, *words: str) -> str:
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    for w in words:
        assert w in out, out
    return out


@pytest.fixture
def base(tmp_path: Path) -> Path:
    b = tmp_path / "srv"
    b.mkdir()
    return b


# --- fixpi's /srv/tftp links (netboot.yml) ----------------------------------------

LINKS = ("Link bootcode.bin in tftp root because pi netboot not too smart.",
         "Link pi serial-num to boot dir, cuz that is how it works.")


def link_tasks(tftp: Path) -> list[dict]:
    """netboot.yml's two link tasks with /srv/tftp moved to `tftp`."""
    tasks = tasks_of(FIXPI / "netboot.yml", *LINKS)
    for t in tasks:
        f = t["ansible.builtin.file"]
        assert f["dest"].startswith("/srv/tftp/"), f
        f["dest"] = str(tftp) + f["dest"].removeprefix("/srv/tftp")
    return tasks


def links(tmp_path: Path, base: Path, **variables) -> dict:
    tftp = tmp_path / "tftp"
    tftp.mkdir()
    ok(run(tmp_path, link_tasks(tftp), {"switch": {"nos": [{"sn": "1234abcd"}]}, **variables}))
    return {p.name: os.readlink(p) for p in sorted(tftp.iterdir())}


def test_on_a_single_root_site_the_links_name_the_root_as_on_main(tmp_path, base):
    root = base / "bookworm"
    (root / "boot").mkdir(parents=True)
    (root / "boot/bootcode.bin").write_text("")
    v = {"nfsroot_versioned": False, "nfs_root": str(root), "nfsroot_served_dir": str(root)}
    assert links(tmp_path, base, **v) == {"bootcode.bin": f"{root}/boot/bootcode.bin", "1234abcd": f"{root}/boot"}


def test_a_single_root_site_keeps_main_s_refusal_of_a_missing_target(tmp_path, base):
    """No force with the flag off: a link to nothing still fails, as on main."""
    root = base / "bookworm"
    tftp = tmp_path / "tftp"
    tftp.mkdir()
    failed(run(tmp_path, link_tasks(tftp)[:1], {"nfsroot_versioned": False, "nfs_root": str(root),
                                                 "nfsroot_served_dir": str(root)}), "does not exist")


def test_inside_a_versioned_deploy_the_links_name_current_not_the_build(tmp_path, base):
    """F2 of the step 3b review: with nfs_root the tree being built, main's
    links named work/<id>, which the deploy renames away."""
    work = base / "work/20261223T000000Z-0123456789ab"
    (work / "boot").mkdir(parents=True)
    (work / "boot/bootcode.bin").write_text("")
    (base / "empty/boot").mkdir(parents=True)
    (base / "current").symlink_to("empty")
    got = links(tmp_path, base, nfsroot_versioned=True, nfs_root=str(work),
                nfsroot_served_dir=str(base / "current"))
    assert got == {"bootcode.bin": f"{base}/current/boot/bootcode.bin", "1234abcd": f"{base}/current/boot"}


def test_the_link_tasks_name_only_the_served_tree():
    for t in tasks_of(FIXPI / "netboot.yml", *LINKS):
        f = t["ansible.builtin.file"]
        assert f["src"].startswith("{{ nfsroot_served_dir }}/boot"), f
        assert f["force"] == "{{ nfsroot_versioned | bool }}", f


# --- pxe's setup-port TFTP root ------------------------------------------------

def setup_dir_task(path: Path) -> list[dict]:
    t = tasks_of(PXE / "main.yml", "Create the setup port's TFTP root")
    assert t[0]["ansible.builtin.file"]["path"] == "{{ setup_port_tftp_root }}"
    t[0]["ansible.builtin.file"]["path"] = str(path)
    return t


def test_a_single_root_site_creates_the_setup_port_s_tftp_root(tmp_path, base):
    target = base / "bookworm/boot-setup"
    ok(run(tmp_path, setup_dir_task(target), {"switches": [{"name": "sw1"}], "setup_port": 1,
                                              "nfsroot_versioned": False}))
    assert target.is_dir()


def test_a_versioned_site_never_creates_the_setup_port_s_tftp_root_through_current(tmp_path, base):
    """It would write into a published version or the legacy tree."""
    (base / "bookworm/boot").mkdir(parents=True)
    (base / "current").symlink_to("bookworm")
    out = ok(run(tmp_path, setup_dir_task(base / "current/boot-setup"),
                 {"switches": [{"name": "sw1"}], "setup_port": 1, "nfsroot_versioned": True}))
    assert "skipped=1" in out and "changed=0" in out, out
    assert not (base / "bookworm/boot-setup").exists()


# --- fixpi's verify: the sunxi PXE config ----------------------------------------

SUNXI = ("Read the sunxi PXE config",
         "Resolve the tree current names, for the sunxi PXE config",
         "Resolve the base, for the sunxi PXE config",
         "Assert current names a tree under the base",
         "Assert sunxi PXE config names the default DTB and the NFS root")


def sunxi(tmp_path: Path, served: Path, names: str, **variables) -> subprocess.CompletedProcess:
    """fixpi's sunxi verify tasks against a config, under the served tree's boot/,
    that names `names` as its root."""
    cfg = served / "boot/pxelinux.cfg/default-arm-sunxi"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f"fdt sunxi/dtbs/sun8i-h3-orangepi-pc.dtb\nappend root=/dev/nfs nfsroot=10.21.0.1:{names},v3 ro\n")
    return run(tmp_path, tasks_of(FIXPI / "verify/main.yml", *SUNXI), {
        "sunxi_boards": [{"name": "opi"}], "sunxi_default_dtb": "sun8i-h3-orangepi-pc.dtb",
        "eth_local_address": "10.21.0.1", "tftp_root": str(served / "boot"), **variables})


def test_a_single_root_site_checks_the_sunxi_config_as_on_main(tmp_path, base):
    root = base / "bookworm"
    v = {"nfsroot_versioned": False, "nfs_root": str(root)}
    ok(sunxi(tmp_path, root, f"{root}/root", **v))
    failed(sunxi(tmp_path, root, f"{base}/other/root", **v), "does not point at")


def test_a_versioned_site_expects_the_version_current_names(tmp_path, base):
    version = base / "versions/20261223T000000Z-0123456789ab"
    version.mkdir(parents=True)
    (base / "current").symlink_to(f"versions/{version.name}")
    v = {"nfsroot_versioned": True, "nfs_root": str(base / "current"), "nfsroot_base_dir": str(base)}
    ok(sunxi(tmp_path, base / "current", f"{version}/root", **v))
    failed(sunxi(tmp_path, base / "current", f"{base}/current/root", **v), "does not point at", f"{version}/root")


def test_a_versioned_site_serving_the_legacy_tree_expects_the_legacy_root(tmp_path, base):
    """current -> versions/legacy-bookworm -> ../bookworm: the legacy tree's
    config names its own path, which is what current resolves to."""
    (base / "bookworm/root").mkdir(parents=True)
    (base / "versions").mkdir()
    (base / "versions/legacy-bookworm").symlink_to("../bookworm")
    (base / "current").symlink_to("versions/legacy-bookworm")
    v = {"nfsroot_versioned": True, "nfs_root": str(base / "current"), "nfsroot_base_dir": str(base)}
    ok(sunxi(tmp_path, base / "current", f"{base}/bookworm/root", **v))
    failed(sunxi(tmp_path, base / "current", f"{base}/versions/legacy-bookworm/root", **v), "does not point at")


def test_a_base_reached_through_a_link_expects_the_path_the_config_names(tmp_path):
    """The config names <base>/versions/<id>/root as written, not the base's
    real path (review of PR 440, finding 1)."""
    real = tmp_path / "data/rpi"
    version = real / "versions/20261223T000000Z-0123456789ab"
    version.mkdir(parents=True)
    (real / "current").symlink_to(f"versions/{version.name}")
    base = tmp_path / "srv"
    base.symlink_to(real)
    v = {"nfsroot_versioned": True, "nfs_root": str(base / "current"), "nfsroot_base_dir": str(base)}
    ok(sunxi(tmp_path, base / "current", f"{base}/versions/{version.name}/root", **v))


def test_a_current_that_is_not_a_link_fails_loud(tmp_path, base):
    (base / "current/boot").mkdir(parents=True)
    v = {"nfsroot_versioned": True, "nfs_root": str(base / "current"), "nfsroot_base_dir": str(base)}
    failed(sunxi(tmp_path, base / "current", f"{base}/current/root", **v), "is not a link to a tree under")
