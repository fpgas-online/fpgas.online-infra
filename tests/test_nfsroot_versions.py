"""The versioned NFS root, step 2: the variables, the guard and the layout.

docs/superpowers/specs/2026-10-02-nfsroot-versions-design.md, "Implementation
order" step 2. The role's real task files (roles/nfsroot_versions,
tasks/guard.yml and tasks/layout.yml) run here with ansible-playbook against a
temporary base directory, never escalating; the variables are the real
group_vars/all/srv.yml, rendered by Ansible.
"""

import json
import os
import subprocess
import sys
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
SRV = REPO / "ansible/inventory/group_vars/all/srv.yml"
SITE = REPO / "ansible/site.yml"


def play(tmp_path: Path, tasks_from: str, variables: dict, check: bool = False) -> subprocess.CompletedProcess:
    """Run one task file of roles/nfsroot_versions on localhost."""
    inv = tmp_path / "hosts"
    inv.write_text(f"[nbp]\nserver ansible_connection=local ansible_python_interpreter={sys.executable}\n")
    pb = tmp_path / "pb.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "nbp",
        "gather_facts": False,
        "vars": {"nfsroot_versions_root_uid": os.getuid(), **variables},
        "tasks": [{"ansible.builtin.include_role": {"name": "nfsroot_versions", "tasks_from": tasks_from}}],
    }]))
    env = {
        **os.environ,
        "ANSIBLE_ROLES_PATH": str(REPO / "ansible/roles"),
        "ANSIBLE_NOCOLOR": "1",
        # The repo's ansible.cfg sets become = True for production runs.
        "ANSIBLE_BECOME": "False",
        "ANSIBLE_LOCALHOST_WARNING": "False",
        "ANSIBLE_STDOUT_CALLBACK": "ansible.builtin.default",
    }
    r = subprocess.run(["ansible-playbook", "-i", str(inv), str(pb), *(["--check"] if check else [])],
                       capture_output=True, text=True, env=env, cwd=tmp_path, stdin=subprocess.DEVNULL)
    uid = os.getuid()
    for p in [tmp_path, *tmp_path.rglob("*")]:
        assert p.lstat().st_uid == uid, f"{p} is owned by uid {p.lstat().st_uid}: a task ran with become"
    return r


def ok(r: subprocess.CompletedProcess) -> str:
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    return out


def failed(r: subprocess.CompletedProcess, *words: str) -> str:
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    for w in words:
        assert w in out, out
    return out


def changed(out: str) -> int:
    recap = [line for line in out.splitlines() if line.startswith("server") and "changed=" in line]
    assert len(recap) == 1, out
    return int(recap[0].split("changed=")[1].split()[0])


@pytest.fixture
def base(tmp_path: Path) -> Path:
    b = tmp_path / "srv"
    b.mkdir()
    return b


def legacy(base: Path, marker: bool = True) -> Path:
    tree = base / "bookworm"
    (tree / "boot").mkdir(parents=True)
    (tree / "root/etc/nfsroot-watchdog").mkdir(parents=True)
    if marker:
        (tree / "root/etc/nfsroot-watchdog/generation").write_text("1797549883 2026-12-17T23:24:43Z x\n")
    return tree


def site_vars(base: Path, **more) -> dict:
    return {
        "nfsroot_versioned": True,
        "nfsroot_base_dir": str(base),
        "nfsroot_legacy_dir": str(base / "bookworm"),
        "switches": [{"name": "sw1"}],
        "nfsroot_versions_min_free_gb": 0,
        **more,
    }


def tree(base: Path) -> dict:
    """Every name under base: 'dir', 'file', or '-> target'."""
    out = {}
    for p in sorted(base.rglob("*")):
        rel = str(p.relative_to(base))
        out[rel] = f"-> {os.readlink(p)}" if p.is_symlink() else "dir" if p.is_dir() else "file"
    return out


# --- the variables -------------------------------------------------------------

NAMES = ["nfs_root", "tftp_root", "setup_port_tftp_root", "nfsroot_served_dir",
         "nfsroot_base_dir", "nfsroot_legacy_dir", "nfsroot_versioned",
         "nfsroot_boot_build_dir", "nfsroot_setup_build_dir"]


def render(tmp_path: Path, names: list[str] = NAMES, expect_fail: bool = False, **host_vars) -> dict | str:
    """srv.yml's values for one host, as Ansible renders them from an inventory
    whose group_vars/all/srv.yml is the real one and whose host_vars are these.
    With expect_fail, the run must fail; its output is returned."""
    inv = tmp_path / "inventory"
    (inv / "group_vars/all").mkdir(parents=True, exist_ok=True)
    (inv / "host_vars").mkdir(exist_ok=True)
    link = inv / "group_vars/all/srv.yml"
    if not link.is_symlink():
        link.symlink_to(SRV)
    (inv / "hosts").write_text(f"[nbp]\nserver ansible_connection=local ansible_python_interpreter={sys.executable}\n")
    (inv / "host_vars/server.yml").write_text(yaml.safe_dump(host_vars or {}))
    out = tmp_path / "vars.json"
    pb = tmp_path / "render.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "nbp",
        "gather_facts": False,
        "tasks": [{"ansible.builtin.copy": {
            "dest": str(out),
            "content": "{{ " + "{" + ", ".join(f"'{n}': {n}" for n in names) + "} | to_json }}",
            "mode": "0644",
        }}],
    }]))
    env = {**os.environ, "ANSIBLE_BECOME": "False", "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False"}
    r = subprocess.run(["ansible-playbook", "-i", str(inv / "hosts"), str(pb)], capture_output=True, text=True,
                       env=env, cwd=tmp_path, stdin=subprocess.DEVNULL)
    if expect_fail:
        assert r.returncode != 0, r.stdout + r.stderr
        return r.stdout + r.stderr
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(out.read_text())


def test_with_the_flag_off_the_paths_are_main_s(tmp_path):
    """The values main renders, for a per-port-VLAN site and a MAC-table site."""
    v = render(tmp_path, switches=[{"name": "sw1"}])
    assert v["nfsroot_versioned"] is False
    assert v["nfs_root"] == "/srv/nfs/rpi/bookworm"
    assert v["tftp_root"] == "/srv/nfs/rpi/bookworm/boot"
    assert v["setup_port_tftp_root"] == "/srv/nfs/rpi/bookworm/boot-setup"
    v = render(tmp_path)
    assert v["nfs_root"] == "/srv/nfs/rpi/bookworm"
    assert v["tftp_root"] == "/srv/tftp"


def test_a_dist_change_moves_the_single_root_but_not_the_legacy_name(tmp_path):
    v = render(tmp_path, dist="trixie", switches=[])
    assert v["nfs_root"] == "/srv/nfs/rpi/trixie"
    assert v["nfsroot_legacy_dir"] == "/srv/nfs/rpi/bookworm"


@pytest.mark.parametrize("switches", [[{"name": "sw1"}], None])
def test_with_the_flag_off_the_build_and_mount_paths_are_the_served_ones(tmp_path, switches):
    """Step 3a: the templates and writers moved to these names; with the flag
    off each is exactly the name it replaced."""
    hv = {"switches": switches} if switches else {}
    v = render(tmp_path, names=[*NAMES, "nfsroot_mount_dir"], **hv)
    assert v["nfsroot_mount_dir"] == v["nfs_root"] == "/srv/nfs/rpi/bookworm"
    assert v["nfsroot_boot_build_dir"] == v["tftp_root"]
    assert v["nfsroot_setup_build_dir"] == v["setup_port_tftp_root"] == "/srv/nfs/rpi/bookworm/boot-setup"


def test_inside_a_versioned_deploy_the_build_paths_are_the_tree_being_built(tmp_path):
    """The deploy sets nfs_root (and nfsroot_mount_dir) on its includes; here a
    host var stands in for that, since host vars outrank group_vars too."""
    work = "/srv/nfs/rpi/work/20261223T000000Z-0123456789ab"
    v = render(tmp_path, nfsroot_versioned=True, switches=[{"name": "sw1"}], nfs_root=work)
    assert v["nfsroot_boot_build_dir"] == work + "/boot"
    assert v["nfsroot_setup_build_dir"] == work + "/boot-setup"
    # dnsmasq still serves current, the fleet's tree and the setup port's
    assert v["tftp_root"] == "/srv/nfs/rpi/current/boot"
    assert v["setup_port_tftp_root"] == "/srv/nfs/rpi/current/boot-setup"


def test_outside_the_deploy_a_versioned_site_has_no_mount_dir(tmp_path):
    out = render(tmp_path, names=["nfsroot_mount_dir"], expect_fail=True,
                 nfsroot_versioned=True, switches=[{"name": "sw1"}])
    assert "nfsroot_mount_dir is set only inside the versioned deploy" in out


@pytest.mark.parametrize("template, count", [
    ("ansible/roles/fixpi/templates/boot/cmdline.txt.j2", 1),
    ("ansible/roles/fixpi/templates/boot/cmdline-pi5.txt.j2", 1),
    ("ansible/roles/fixpi/templates/etc/fstab.j2", 2),
    ("ansible/roles/fixpi/templates/boot/default-arm-sunxi.j2", 1),
])
def test_the_boot_files_name_the_mount_dir_not_nfs_root(template, count):
    text = (REPO / template).read_text()
    assert text.count("{{ nfsroot_mount_dir }}/") == count
    assert "nfs_root" not in text


def test_with_the_flag_on_everything_goes_through_current(tmp_path):
    v = render(tmp_path, nfsroot_versioned=True, switches=[{"name": "sw1"}])
    assert v["nfsroot_served_dir"] == "/srv/nfs/rpi/current"
    assert v["nfs_root"] == "/srv/nfs/rpi/current"
    assert v["tftp_root"] == "/srv/nfs/rpi/current/boot"
    assert v["setup_port_tftp_root"] == "/srv/nfs/rpi/current/boot-setup"


# --- the guard -----------------------------------------------------------------

def test_the_guard_passes_a_single_root_site(tmp_path, base):
    legacy(base)
    ok(play(tmp_path, "guard.yml", {"nfsroot_versioned": False, "nfsroot_base_dir": str(base)}))


@pytest.mark.parametrize("make", [
    lambda b: (b / "versions").mkdir(),
    lambda b: (b / "current").symlink_to("versions/x"),  # dangling: still the layout
    lambda b: (b / "current").symlink_to("empty"),
])
def test_the_guard_refuses_a_single_root_run_on_a_versioned_site(tmp_path, base, make):
    legacy(base)
    make(base)
    failed(play(tmp_path, "guard.yml", {"nfsroot_versioned": False, "nfsroot_base_dir": str(base)}),
           "nfsroot_versioned is false", "nfsroot-generation rollback")
    assert (base / "bookworm/root/etc/nfsroot-watchdog/generation").exists()


def test_the_guard_refuses_the_layout_on_a_mac_table_site(tmp_path, base):
    v = site_vars(base)
    del v["switches"]
    failed(play(tmp_path, "guard.yml", v), "defines no switches")


def test_the_guard_lets_a_per_port_site_turn_the_layout_on(tmp_path, base):
    """The VM test boots from the versioned layout (step 8), so the guard no longer refuses it."""
    ok(play(tmp_path, "guard.yml", site_vars(base)))
    assert tree(base) == {}


# --- the layout ----------------------------------------------------------------

def test_a_fresh_gateway_gets_current_naming_the_empty_tree(tmp_path, base):
    out = ok(play(tmp_path, "layout.yml", site_vars(base)))
    assert changed(out) > 0
    assert tree(base) == {
        "current": "-> empty",
        "empty": "dir", "empty/boot": "dir", "empty/root": "dir",
        "versions": "dir", "work": "dir",
    }
    assert (base / "current/boot").is_dir()  # dnsmasq can open its TFTP root
    assert changed(ok(play(tmp_path, "layout.yml", site_vars(base)))) == 0


def test_a_fresh_gateway_with_a_setup_port_gets_its_empty_tftp_root_too(tmp_path, base):
    """dnsmasq gives current/boot-setup to the setup port's VLAN, and does not
    start if it cannot open a TFTP root."""
    ok(play(tmp_path, "layout.yml", site_vars(base, setup_port=1)))
    t = tree(base)
    assert t["empty/boot-setup"] == "dir"
    assert {k for k in t if k.startswith("empty/")} == {"empty/boot", "empty/root", "empty/boot-setup"}
    assert (base / "current/boot-setup").is_dir()


def test_a_setup_port_named_while_current_is_empty_gets_its_tftp_root(tmp_path, base):
    """Review of PR 440, finding 2: the first layout run had no setup port."""
    ok(play(tmp_path, "layout.yml", site_vars(base)))
    assert not (base / "empty/boot-setup").exists()
    ok(play(tmp_path, "layout.yml", site_vars(base, setup_port=1)))
    assert (base / "current/boot-setup").is_dir()


def test_the_empty_tree_is_left_alone_once_current_names_a_version(tmp_path, base):
    ok(play(tmp_path, "layout.yml", site_vars(base)))
    (base / "versions/v1/boot").mkdir(parents=True)
    (base / "current").unlink()
    (base / "current").symlink_to("versions/v1")
    before = tree(base)
    assert changed(ok(play(tmp_path, "layout.yml", site_vars(base, setup_port=1)))) == 0
    assert tree(base) == before


def test_a_site_with_the_in_place_tree_gets_it_as_an_entry(tmp_path, base):
    legacy(base)
    ok(play(tmp_path, "layout.yml", site_vars(base)))
    t = tree(base)
    assert t["versions/legacy-bookworm"] == "-> ../bookworm"
    assert t["current"] == "-> versions/legacy-bookworm"
    assert "empty" not in t
    assert (base / "current/boot").is_dir()
    assert changed(ok(play(tmp_path, "layout.yml", site_vars(base)))) == 0


def test_the_layout_never_re_points_current(tmp_path, base):
    legacy(base)
    ok(play(tmp_path, "layout.yml", site_vars(base)))
    (base / "versions/20261223T000000Z-0123456789ab/boot").mkdir(parents=True)
    (base / "versions/20261223T000000Z-0123456789ab/root").mkdir()
    (base / "current").unlink()
    (base / "current").symlink_to("versions/20261223T000000Z-0123456789ab")
    assert changed(ok(play(tmp_path, "layout.yml", site_vars(base)))) == 0
    assert os.readlink(base / "current") == "versions/20261223T000000Z-0123456789ab"


def test_the_layout_never_touches_the_legacy_tree(tmp_path, base):
    tree_before = legacy(base)
    before = {p: (p.lstat().st_ino, p.lstat().st_mtime_ns) for p in [tree_before, *tree_before.rglob("*")]}
    ok(play(tmp_path, "layout.yml", site_vars(base)))
    after = {p: (p.lstat().st_ino, p.lstat().st_mtime_ns) for p in [tree_before, *tree_before.rglob("*")]}
    assert after == before


@pytest.mark.parametrize("name, make, words", [
    ("versions", lambda p: p.write_text(""), "is not a directory"),
    ("work", lambda p: p.symlink_to("elsewhere"), "is not a directory"),
    ("work.lock", lambda p: p.write_text(""), "is not a directory"),
    ("empty", lambda p: p.write_text(""), "is not a directory"),
    ("nfsroot-generation.lock", lambda p: p.mkdir(), "is not a regular file"),
    ("current", lambda p: p.mkdir(), "is not a symbolic link"),
])
def test_the_layout_refuses_a_name_that_is_something_else(tmp_path, base, name, make, words):
    make(base / name)
    before = tree(base)
    failed(play(tmp_path, "layout.yml", site_vars(base)), f"{base}/{name} exists", words)
    assert tree(base) == before


def test_the_layout_refuses_a_legacy_entry_naming_something_else(tmp_path, base):
    legacy(base)
    (base / "versions").mkdir()
    (base / "versions/legacy-bookworm").symlink_to("../bookworm.old")
    failed(play(tmp_path, "layout.yml", site_vars(base)), "is not a symbolic link to ../bookworm")
    assert not (base / "current").exists()


def test_the_layout_refuses_a_legacy_tree_without_a_marker(tmp_path, base):
    legacy(base, marker=False)
    failed(play(tmp_path, "layout.yml", site_vars(base)), "has no root/etc/nfsroot-watchdog/generation")
    assert not (base / "current").is_symlink()


def test_the_layout_refuses_without_the_free_space(tmp_path, base):
    failed(play(tmp_path, "layout.yml", site_vars(base, nfsroot_versions_min_free_gb=10**9)),
           "GB free and a deploy needs 1000000000", "nfsroot-generation list")
    assert not (base / "current").is_symlink()


def free_gb(path: Path) -> float:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize / 1e9


def test_the_free_space_is_measured_in_gb(tmp_path, base):
    """Passes 1 GB below the real figure and fails 1 GB above it, naming it."""
    free = free_gb(base)
    ok(play(tmp_path, "layout.yml", site_vars(base, nfsroot_versions_min_free_gb=max(0, int(free) - 1))))
    out = failed(play(tmp_path, "layout.yml", site_vars(base, nfsroot_versions_min_free_gb=int(free) + 2)),
                 "GB free and a deploy needs")
    said = float(out.split(" GB free and a deploy needs")[0].rsplit(" ", 1)[1])
    assert abs(said - free) < 1, (said, free)


def test_a_check_run_of_a_fresh_gateway_passes_and_writes_nothing(tmp_path, base):
    ok(play(tmp_path, "layout.yml", site_vars(base), check=True))
    assert tree(base) == {}
    legacy(base)
    before = tree(base)
    ok(play(tmp_path, "layout.yml", site_vars(base), check=True))
    assert tree(base) == before


def test_a_check_run_without_even_the_base_passes(tmp_path):
    ok(play(tmp_path, "layout.yml", site_vars(tmp_path / "absent"), check=True))
    assert not (tmp_path / "absent").exists()


def test_current_is_not_recreated_over_a_version(tmp_path, base):
    """Someone removed current: naming the legacy root again would roll the fleet back."""
    legacy(base)
    ok(play(tmp_path, "layout.yml", site_vars(base)))
    (base / "versions/20261223T000000Z-0123456789ab/boot").mkdir(parents=True)
    (base / "current").unlink()
    (base / "work").rmdir()
    (base / "versions/legacy-bookworm").unlink()
    before = tree(base)
    failed(play(tmp_path, "layout.yml", site_vars(base)),
           "current is missing, but versions/ holds 20261223T000000Z-0123456789ab", "nfsroot-generation rollback")
    assert tree(base) == before  # refused before any write


def test_the_layout_refuses_a_legacy_root_outside_the_base(tmp_path, base):
    failed(play(tmp_path, "layout.yml", site_vars(base, nfsroot_legacy_dir=str(tmp_path / "bookworm"))),
           "must be directly in")
    assert tree(base) == {}


def test_the_layout_refuses_a_legacy_root_that_is_a_file(tmp_path, base):
    (base / "bookworm").write_text("")
    failed(play(tmp_path, "layout.yml", site_vars(base)), "is not a directory with boot/ and root/")
    assert tree(base) == {"bookworm": "file"}


def test_the_layout_refuses_a_site_without_the_flag(tmp_path, base):
    failed(play(tmp_path, "layout.yml", site_vars(base, nfsroot_versioned=False)), "nfsroot_versioned true")
    assert tree(base) == {}


# --- site.yml ------------------------------------------------------------------

def test_site_yml_runs_the_guard_first_and_the_layout_after_the_install():
    first = yaml.safe_load(SITE.read_text())[0]
    assert first["pre_tasks"][0]["ansible.builtin.include_role"] == {
        "name": "nfsroot_versions", "tasks_from": "guard.yml"}
    names = [t["ansible.builtin.include_role"] for t in first["tasks"]]
    assert names.index({"name": "nfsroot_generation", "tasks_from": "install.yml"}) < names.index(
        {"name": "nfsroot_versions", "tasks_from": "layout.yml"})
    layout = next(t for t in first["tasks"]
                  if t["ansible.builtin.include_role"].get("tasks_from") == "layout.yml")
    assert layout["when"] == "nfsroot_versioned | bool"
    # before the background pull (its free-space check) and before pxe
    second = yaml.safe_load(SITE.read_text())[1]
    assert second["name"] == "Start pulling the Pi NFS root image"


def test_only_the_ci_vm_turns_the_flag_on():
    """srv.yml sets it false for every site; the CI VM (test-vm.yml) turns it on, so the VM test boots from the
    versioned layout (step 8). No production inventory sets it until its cut-over (step 10)."""
    assert re.search(r"^nfsroot_versioned: false$", SRV.read_text(), re.M)
    files = [*REPO.glob("ansible/**/*"), *REPO.glob("tests/inventory/**/*")]
    setters = {f.relative_to(REPO): re.findall(r"^nfsroot_versioned\s*:.*$", f.read_text(errors="replace"), re.M)
               for f in files if f.is_file() and f.resolve() != SRV
               and re.search(r"nfsroot_versioned\s*[:=]", f.read_text(errors="replace"))}
    assert setters == {Path("tests/inventory/host_vars/test-vm.yml"): ["nfsroot_versioned: true"]}
