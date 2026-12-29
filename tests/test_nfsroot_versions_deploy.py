"""The versioned NFS root, step 3b: the deploy builds and stores a version.

docs/superpowers/specs/2026-10-02-nfsroot-versions-design.md, "Deploying a
version" and "Testing" ("Deploy chain"). The role's real task files run here
with ansible-playbook against a temporary base, never escalating: the layout,
the build lock, the preflight, the build tree, the keys, the checks, the
link-dest copy and the rename. A fixture tree stands in for img's
extraction and fixpi's site layer, which need root and the machine
(`podman image mount`, other uids, /usr/local/sbin, apt); for those the
static test below is the guard before the VM run.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.test_nfsroot_generation import CLI
from tests.test_nfsroot_versions import REPO, failed, legacy, ok, play, site_vars, tree

ROLE = REPO / "ansible/roles/nfsroot_versions"
KEY_FILES = yaml.safe_load((ROLE / "vars/main.yml").read_text())["nfsroot_versions_key_files"]
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
HOST_KEY_PUBS = {t: f"ssh-{t} AAAAtest{t}key test" for t in ["rsa", "ecdsa", "ed25519"]}


def keys() -> dict:
    """Throwaway key values: only their bytes and modes matter here."""
    out = {k["var"]: f"TEST {k['var']}\n" for k in KEY_FILES}
    out |= {f"nfsroot_ssh_host_{t}_key_pub": v for t, v in HOST_KEY_PUBS.items()}
    return out


def legacy_host_keys(old: Path, **override: str) -> None:
    """The in-place tree's public host keys: the inventory's, but for override."""
    (old / "root/etc/ssh").mkdir(parents=True, exist_ok=True)
    for t, v in HOST_KEY_PUBS.items():
        (old / f"root/etc/ssh/ssh_host_{t}_key.pub").write_text(override.get(t, v.rsplit(" ", 1)[0] + " root@tweed") + "\n")


def deploy_vars(base: Path, **more) -> dict:
    """Publishing is off unless a test turns it on (publish_vars): most tests
    look at the stored version, which publishing writes into."""
    return site_vars(base, **{**keys(),
                              "nfsroot_versions_publish": False,
                              "nfsroot_versions_pi_uid": os.getuid(),
                              "nfsroot_versions_root_gid": os.getgid(),
                              "nfsroot_versions_pi_gid": os.getgid(),
                              **more})


def role(tasks_from: str) -> dict:
    return {"ansible.builtin.include_role": {"name": "nfsroot_versions", "tasks_from": tasks_from}}


def fixture(path: Path, extra: dict[str, str] | None = None) -> Path:
    """What img's extraction and fixpi leave in a build tree, apart from the
    files that name the version (written by the chain) and the keys."""
    files = {
        "root/bin/bash": "#!bash\n",
        "root/etc/os-release": "ID=raspbian\n",
        "root/etc/ssh/sshd_config": "Include /etc/ssh/sshd_config.d/*.conf\n",
        "root/usr/lib/libsame.so": "same in every version\n",
        "root/usr/lib/libchanged.so": "version A\n",
        "root/usr/lib/libsneaky.so": "contents A\n",
        "root/home/pi/.ssh/authorized_keys": "ssh-ed25519 AAAA operator\n",
        "boot/kernel8.img": "kernel\n",
        **(extra or {}),
    }
    for rel, content in files.items():
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content)
        os.utime(f, (1_700_000_000, 1_700_000_000))
    return path


def chain(tmp_path: Path, variables: dict, digest: str, tree_from: Path, boot_names: str | None = None,
          before_store: list | None = None) -> subprocess.CompletedProcess:
    """deploy.yml's steps from the lock to the unlock, with the fixture tree
    copied in where img's extract.yml and fixpi run."""
    inv = tmp_path / "hosts"
    inv.write_text(f"[nbp]\nserver ansible_connection=local ansible_python_interpreter={sys.executable}\n")
    names = boot_names or "{{ __nfsroot_versions_dest }}/boot {{ __nfsroot_versions_dest }}/root"
    build = [
        role("prepare.yml"),
        {"name": "Stand in for img's extraction", "ansible.builtin.command": {
            "argv": ["rsync", "-aHAX", f"{tree_from}/", "{{ __nfsroot_versions_build }}/"]}},
        {"name": "Stand in for the extraction stamp", "ansible.builtin.copy": {
            "content": "{{ img_digest.stdout }}\n", "dest": "{{ __nfsroot_versions_build }}/.image-digest",
            "mode": "0644"}},
        role("keys.yml"),
        {"name": "Stand in for fixpi's boot files", "ansible.builtin.copy": {
            "content": f"nfsroot=10.21.0.1:{names},nfsvers=3\n", "dest": "{{ __nfsroot_versions_build }}/{{ item }}",
            "mode": "0644"}, "loop": ["boot/cmdline.txt", "boot/cmdline-pi5.txt", "root/etc/fstab"]},
        *(before_store or []),
        role("check.yml"),
        role("store.yml"),
        role("publish.yml"),
    ]
    pb = tmp_path / "chain.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "nbp",
        "gather_facts": False,
        "vars": {"nfsroot_versions_root_uid": os.getuid(), "img_digest": {"stdout": digest}, **variables},
        "tasks": [role("layout.yml"), role("preflight.yml"), role("lock.yml"),
                  {"block": build, "always": [role("unlock.yml")]}],
    }]))
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(REPO / "ansible/roles"), "ANSIBLE_NOCOLOR": "1",
           "ANSIBLE_BECOME": "False", "ANSIBLE_LOCALHOST_WARNING": "False",
           "ANSIBLE_STDOUT_CALLBACK": "ansible.builtin.default"}
    return subprocess.run(["ansible-playbook", "-i", str(inv), str(pb)], capture_output=True, text=True,
                          env=env, cwd=tmp_path, stdin=subprocess.DEVNULL)


needs_cli = pytest.mark.skipif(
    CLI is None, reason="set NFSROOT_GENERATION to fpgas-online/nfsroot-watchdog's src/nfsroot-generation")


def publish_vars(base: Path, **more) -> dict:
    return deploy_vars(base, **{"nfsroot_versions_publish": True, "nfsroot_generation_cmd": str(CLI),
                                "nfsroot_versions_publish_delay": 0, **more})


def versions(base: Path) -> list[Path]:
    return sorted(p for p in (base / "versions").iterdir() if p.name != "legacy-bookworm")


def snapshot(version: Path) -> dict:
    """Each file's inode, contents, mode and mtime: what must never change."""
    return {str(p.relative_to(version)): (p.lstat().st_ino, p.read_bytes(), p.lstat().st_mode, p.lstat().st_mtime_ns)
            for p in sorted(version.rglob("*")) if p.is_file()}


@pytest.fixture
def base(tmp_path: Path) -> Path:
    b = tmp_path / "srv"
    b.mkdir()
    return b


# --- the deploy chain ------------------------------------------------------------

def test_two_deploys_make_two_versions_that_share_what_is_the_same(tmp_path, base):
    ok(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image-a")))
    [a] = versions(base)
    assert a.name.endswith("-" + "a" * 12) and len(a.name) == len("20261223T010203Z-") + 12
    before = snapshot(a)

    b_tree = fixture(tmp_path / "image-b", {"root/usr/lib/libchanged.so": "version B, longer\n",
                                           # same size and mtime as A's, other bytes
                                           "root/usr/lib/libsneaky.so": "contents B\n"})
    (tmp_path / "srv/current").unlink()
    (tmp_path / "srv/current").symlink_to(f"versions/{a.name}")
    out = ok(chain(tmp_path, deploy_vars(base), DIGEST_B, b_tree))
    a2, b = versions(base)
    assert a2 == a and b.name.endswith("-" + "b" * 12)

    # Version A was not written.
    assert snapshot(a) == before
    # The same file is one inode; a changed one is not, even with A's size and mtime.
    ino = lambda v, rel: (v / rel).lstat().st_ino  # noqa: E731
    assert ino(a, "root/usr/lib/libsame.so") == ino(b, "root/usr/lib/libsame.so")
    assert ino(a, "boot/kernel8.img") == ino(b, "boot/kernel8.img")
    assert ino(a, "root/usr/lib/libchanged.so") != ino(b, "root/usr/lib/libchanged.so")
    assert (a / "root/usr/lib/libsneaky.so").stat().st_size == (b / "root/usr/lib/libsneaky.so").stat().st_size
    assert ino(a, "root/usr/lib/libsneaky.so") != ino(b, "root/usr/lib/libsneaky.so")
    assert (b / "root/usr/lib/libsneaky.so").read_text() == "contents B\n"
    # Each version's boot files name its own root.
    assert f"{b}/root" in (b / "boot/cmdline.txt").read_text()
    assert f"{a}/root" in (a / "boot/cmdline.txt").read_text()
    assert (b / ".image-digest").read_text() == DIGEST_B + "\n"
    # Nothing of nfsroot-watchdog's server side, nothing left in work/, no lock.
    assert not (b / "root/etc/nfsroot-watchdog").exists()
    assert list((base / "work").iterdir()) == []
    assert not (base / "work.lock").exists()
    # current was not touched: publishing is off here (publish_vars turns it on).
    assert os.readlink(base / "current") == f"versions/{a.name}"
    assert f"{b.name}: " in out and "files have more than one link" in out


GEN = "root/etc/nfsroot-watchdog/generation"
VERSION = "root/etc/nfsroot-watchdog/version"


def marker_names(v: Path) -> str:
    """The version a marker names: its third field."""
    return (v / GEN).read_text().split()[2]


@needs_cli
def test_a_published_deploy_becomes_current_and_every_published_version_names_it(tmp_path, base):
    old = legacy(base)
    fixture(old)
    legacy_host_keys(old)
    (old / "root/etc/nfsroot-watchdog").chmod(0o755)
    out = ok(chain(tmp_path, publish_vars(base), DIGEST_A, fixture(tmp_path / "image-a")))
    [a] = versions(base)
    assert os.readlink(base / "current") == f"versions/{a.name}"
    assert (a / VERSION).read_text() == a.name + "\n"
    assert marker_names(a) == a.name
    # the in-place tree's boards see the new marker and restart into A
    assert marker_names(old) == a.name
    assert f"{a.name} is current (it was legacy-bookworm)" in out
    a_files = {k: v for k, v in snapshot(a).items() if not k.startswith("root/etc/nfsroot-watchdog/")}
    a_marker_ino = (a / GEN).lstat().st_ino

    out = ok(chain(tmp_path, publish_vars(base), DIGEST_B, fixture(tmp_path / "image-b", {
        "root/usr/lib/libchanged.so": "version B\n"})))
    a2, b = versions(base)
    assert a2 == a
    assert os.readlink(base / "current") == f"versions/{b.name}"
    assert (b / VERSION).read_text() == b.name + "\n"
    assert {marker_names(v) for v in (a, b, old)} == {b.name}
    # A keeps its own name, and nothing of A but its marker was written. The
    # marker is a new file (written beside it and renamed over it), never
    # written in place: an inode A shares with another tree would otherwise
    # change there too.
    assert (a / VERSION).read_text() == a.name + "\n"
    assert {k: v for k, v in snapshot(a).items() if not k.startswith("root/etc/nfsroot-watchdog/")} == a_files
    assert (a / GEN).lstat().st_ino != a_marker_ino
    assert (a / "root/usr/lib/libsame.so").lstat().st_ino == (b / "root/usr/lib/libsame.so").lstat().st_ino
    assert f"{b.name} is current (it was {a.name})" in out
    assert not (base / "work.lock").exists()


@needs_cli
def test_the_first_publish_on_a_fresh_site_moves_current_off_the_empty_tree(tmp_path, base):
    out = ok(chain(tmp_path, publish_vars(base), DIGEST_A, fixture(tmp_path / "image")))
    [a] = versions(base)
    assert os.readlink(base / "current") == f"versions/{a.name}"
    assert marker_names(a) == a.name
    # `empty` is not an entry of versions/: nfsroot-generation saw no current version
    assert f"{a.name} is current (it was nothing)" in out


def test_with_publishing_off_the_version_is_stored_and_left_unpublished(tmp_path, base):
    out = ok(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image")))
    [a] = versions(base)
    assert not (a / "root/etc/nfsroot-watchdog").exists()
    assert os.readlink(base / "current") == "empty"
    assert f"{a.name} is stored in versions/ and NOT published" in out
    assert "is current (it was" not in out


@needs_cli
def test_a_refused_publish_is_retried_then_stops_the_run_and_releases_the_lock(tmp_path, base):
    old = legacy(base)
    fixture(old)
    legacy_host_keys(old)
    (old / "root/etc/nfsroot-watchdog").chmod(0o755)
    # a begin/end update running in (or died in) the in-place tree
    (old / "root/etc/nfsroot-watchdog/update.lock").write_text("1797549883 2026-12-17T23:24:43Z x\n")
    out = failed(chain(tmp_path, publish_vars(base), DIGEST_A, fixture(tmp_path / "image")),
                 "update.lock exists in legacy-bookworm", "(2 retries left)", "(1 retries left)")
    [a] = versions(base)
    assert not (a / GEN).exists()
    # current still names the in-place tree, whose marker is unchanged
    assert os.readlink(base / "current") == "versions/legacy-bookworm"
    assert marker_names(old) == "x"
    assert not (base / "work.lock").exists()
    assert "is current" not in out


def test_the_keys_are_the_inventory_s_with_their_modes(tmp_path, base):
    ok(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image")))
    [v] = versions(base)
    for k in KEY_FILES:
        f = v / "root" / k["path"]
        assert f.read_text() == keys()[k["var"]].strip() + "\n", k["path"]
        assert oct(f.stat().st_mode & 0o777) == "0o" + k["mode"].lstrip("0"), k["path"]
    for d in ["root/root/.ssh", "root/home/pi/.ssh"]:
        assert oct((v / d).stat().st_mode & 0o777) == "0o700"


def test_the_first_version_on_a_site_with_the_in_place_tree_shares_its_files(tmp_path, base):
    old = legacy(base)
    fixture(old)
    legacy_host_keys(old)
    (old / "root/etc/nfsroot-watchdog").chmod(0o755)
    out = ok(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image")))
    [v] = versions(base)
    assert (v / "root/usr/lib/libsame.so").lstat().st_ino == (old / "root/usr/lib/libsame.so").lstat().st_ino
    assert "shared with legacy-bookworm" in out
    # the in-place tree's own nfsroot-watchdog files are not carried over
    assert not (v / "root/etc/nfsroot-watchdog").exists()


def test_a_failed_build_leaves_the_versions_and_releases_the_lock(tmp_path, base):
    failed(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image"),
           boot_names="/srv/nfs/rpi/current/root"),
           "do not name")
    assert versions(base) == []
    assert not (base / "work.lock").exists()
    # the half-built tree stays until the next run clears it
    [left] = list((base / "work").iterdir())
    ok(chain(tmp_path, deploy_vars(base), DIGEST_B, fixture(tmp_path / "image")))
    assert not left.exists() and len(versions(base)) == 1


def test_a_lock_that_is_held_stops_the_deploy_and_stays(tmp_path, base):
    ok(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image")))
    (base / "work.lock").mkdir()
    failed(chain(tmp_path, deploy_vars(base), DIGEST_B, fixture(tmp_path / "image")),
           f"rmdir {base}/work.lock")
    assert (base / "work.lock").is_dir()
    assert len(versions(base)) == 1


@pytest.mark.parametrize("make, words", [
    ("root/etc/nfsroot-watchdog/generation", ["only", "nfsroot-generation publish"]),
    ("missing:root/bin/bash", ["has no root/bin/bash"]),
    ("missing:root/home/pi/.ssh/authorized_keys", ["has no root/home/pi/.ssh/authorized_keys"]),
])
def test_the_checks_refuse_a_tree_that_cannot_be_a_version(tmp_path, base, make, words):
    image = fixture(tmp_path / "image")
    if make.startswith("missing:"):
        (image / make.removeprefix("missing:")).unlink()
    else:
        (image / make).parent.mkdir(parents=True)
        (image / make).write_text("1 x\n")
    failed(chain(tmp_path, deploy_vars(base), DIGEST_A, image), *words)
    assert versions(base) == []


def test_the_checks_refuse_a_tree_from_another_image(tmp_path, base):
    stamp = {"name": "Stand in for a stale stamp", "ansible.builtin.copy": {
        "content": DIGEST_B + "\n", "dest": "{{ __nfsroot_versions_build }}/.image-digest", "mode": "0644"}}
    failed(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image"), before_store=[stamp]),
           "not the", DIGEST_A)
    assert versions(base) == []


def setup_tree(names: str) -> dict:
    """Stand in for fixpi's setup-port.yml: the setup port's cmdline files
    (setup_port_tree.py makes the directory itself)."""
    return {"name": "Stand in for the setup port's tree", "block": [
        {"ansible.builtin.file": {"path": "{{ __nfsroot_versions_build }}/boot-setup", "state": "directory",
                                  "mode": "0755"}},
        {"ansible.builtin.copy": {
            "content": f"nfsroot=10.21.0.1:{names},nfsvers=3 fpgas.setup_port=1\n",
            "dest": "{{ __nfsroot_versions_build }}/boot-setup/{{ item }}", "mode": "0644"},
         "loop": ["cmdline.txt", "cmdline-pi5.txt"]}]}


def test_a_site_with_a_setup_port_stores_its_tree_naming_the_version(tmp_path, base):
    own = "{{ __nfsroot_versions_dest }}/root"
    ok(chain(tmp_path, deploy_vars(base, setup_port=1), DIGEST_A, fixture(tmp_path / "image"),
             before_store=[setup_tree(own)]))
    (v,) = versions(base)
    assert f"{v}/root" in (v / "boot-setup/cmdline.txt").read_text()


@pytest.mark.parametrize("names", ["{{ __nfsroot_versions_dest }}/root {{ nfsroot_base_dir }}/current/root",
                                   "{{ nfsroot_base_dir }}/bookworm/root"])
def test_the_checks_refuse_a_setup_port_tree_that_does_not_name_the_version(tmp_path, base, names):
    failed(chain(tmp_path, deploy_vars(base, setup_port=1), DIGEST_A, fixture(tmp_path / "image"),
                 before_store=[setup_tree(names)]), "do not name", "boot-setup/cmdline.txt")
    assert versions(base) == []


def test_a_site_with_a_setup_port_refuses_a_version_without_its_tree(tmp_path, base):
    failed(chain(tmp_path, deploy_vars(base, setup_port=1), DIGEST_A, fixture(tmp_path / "image")),
           "has no boot-setup/cmdline.txt, boot-setup/cmdline-pi5.txt")
    assert versions(base) == []


def test_the_checks_refuse_boot_files_that_also_name_current(tmp_path, base):
    failed(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image"),
                 boot_names=f"{{{{ __nfsroot_versions_dest }}}}/root {base}/current/root"), "do not name")
    assert versions(base) == []


def test_a_digest_that_cannot_name_a_version_is_refused(tmp_path, base):
    failed(chain(tmp_path, deploy_vars(base), "sha256:XYZ", fixture(tmp_path / "image")), "not sha256:<64 hex>")


# --- the preflight -----------------------------------------------------------------

def test_a_missing_key_is_refused_before_anything_is_written(tmp_path, base):
    v = deploy_vars(base)
    del v["vault_nfsroot_pi_id_ssh_rsa"]
    failed(chain(tmp_path, v, DIGEST_A, fixture(tmp_path / "image")), "does not define vault_nfsroot_pi_id_ssh_rsa")
    assert not (base / "work.lock").exists() and versions(base) == []


def test_a_host_key_that_differs_from_the_in_place_tree_s_is_refused(tmp_path, base):
    legacy_host_keys(legacy(base), ecdsa="ssh-ecdsa AAAAotherkey root@tweed")
    failed(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image")),
           "nfsroot_ssh_host_ecdsa_key_pub is not the host key", "capture them")
    assert not (base / "work.lock").exists()


def test_an_in_place_tree_without_its_host_keys_is_refused(tmp_path, base):
    """Not a silent skip: the boards' pinned keys could not be compared."""
    legacy(base)
    failed(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image")), "ssh_host_rsa_key.pub")
    assert not (base / "work.lock").exists() and versions(base) == []


def test_an_empty_key_is_refused(tmp_path, base):
    out = failed(chain(tmp_path, deploy_vars(base, vault_nfsroot_root_id_ssh_rsa="  \n"), DIGEST_A,
                       fixture(tmp_path / "image")), "vault_nfsroot_root_id_ssh_rsa", "or defines it empty")
    assert "TEST vault" not in out
    assert not (base / "work.lock").exists()


def test_a_lock_that_cannot_be_made_says_why(tmp_path):
    """Only an existing work.lock is "another run": any other mkdir failure is itself."""
    out = failed(play(tmp_path, "lock.yml", site_vars(tmp_path / "no-such-base")), "No such file or directory",
                 "could not make the build lock")
    assert "another site.yml" not in out


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a mode 0555 directory")
def test_a_lock_in_a_base_that_cannot_be_written_says_why(tmp_path, base):
    base.chmod(0o555)
    try:
        out = failed(play(tmp_path, "lock.yml", site_vars(base)), "could not make the build lock",
                     "Permission denied")
    finally:
        base.chmod(0o755)
    assert "another site.yml" not in out
    assert not (base / "work.lock").exists()


def test_a_file_in_the_lock_s_place_is_not_a_held_lock(tmp_path, base):
    (base / "work.lock").write_text("not a lock\n")
    out = failed(play(tmp_path, "lock.yml", site_vars(base)), "could not make the build lock",
                 "something that is not a directory is there")
    assert "another site.yml" not in out
    assert (base / "work.lock").read_text() == "not a lock\n"


def test_a_held_lock_is_decided_from_the_directory_not_from_mkdir_s_words(tmp_path, base):
    """Ansible keeps the session's locale, so mkdir's "File exists" may be in another language."""
    text = (ROLE / "tasks/lock.yml").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "File exists" not in code and "stderr" not in code.split("Stop at a build lock that cannot be made")[0]
    (base / "work.lock").mkdir()
    out = failed(play(tmp_path, "lock.yml", site_vars(base)), "another site.yml is building a version",
                 f"rmdir {base}/work.lock")
    assert "could not make" not in out
    assert (base / "work.lock").is_dir()


def test_a_name_taken_during_the_build_is_refused(tmp_path, base):
    squat = {"name": "Stand in for a version that appears during the build", "ansible.builtin.file": {
        "path": "{{ __nfsroot_versions_dest }}", "state": "directory", "mode": "0755"}}
    failed(chain(tmp_path, deploy_vars(base), DIGEST_A, fixture(tmp_path / "image"), before_store=[squat]),
           "appeared during the build")
    [v] = versions(base)
    assert list(v.iterdir()) == []


@pytest.mark.parametrize("bump", ["never", "always"])
def test_a_leftover_bump_is_refused(tmp_path, base, bump):
    failed(chain(tmp_path, deploy_vars(base, nfsroot_generation_bump=bump), DIGEST_A, fixture(tmp_path / "image")),
           f"nfsroot_generation_bump={bump}", "nfsroot-generation inhibit")


def test_the_deploy_is_refused_on_a_single_root_site(tmp_path, base):
    r = chain(tmp_path, deploy_vars(base, nfsroot_versioned=False), DIGEST_A, fixture(tmp_path / "image"))
    failed(r, "nfsroot_versioned true")
    assert tree(base) == {}


# --- deploy.yml ----------------------------------------------------------------------

DEPLOY = yaml.safe_load((ROLE / "tasks/deploy.yml").read_text())


def test_deploy_yml_runs_the_steps_in_order_under_the_lock():
    head = [t.get("ansible.builtin.include_role", t.get("ansible.builtin.include_tasks")) for t in DEPLOY[:4]]
    assert head == [{"name": "fixpi", "tasks_from": "github_keys.yml"}, "preflight.yml",
                    {"name": "img", "tasks_from": "pull.yml"}, "lock.yml"]
    block = DEPLOY[4]
    steps = [t.get("ansible.builtin.include_role", t.get("ansible.builtin.include_tasks")) for t in block["block"]]
    assert steps == ["prepare.yml", {"name": "img", "tasks_from": "extract.yml"}, "keys.yml",
                     {"name": "apt_cache", "tasks_from": "nfsroot.yml"}, {"name": "fixpi"},
                     "check.yml", "store.yml", "publish.yml"]
    assert [t["ansible.builtin.include_tasks"] for t in block["always"]] == ["unlock.yml"]
    for t in block["block"]:
        if "ansible.builtin.include_role" in t:
            assert t["vars"]["nfs_root"] == "{{ __nfsroot_versions_build }}", t["name"]
    fixpi = next(t for t in block["block"] if t.get("ansible.builtin.include_role") == {"name": "fixpi"})
    assert fixpi["vars"]["nfsroot_mount_dir"] == "{{ __nfsroot_versions_dest }}"


def test_site_yml_runs_deploy_yml_on_a_versioned_site_and_the_single_root_chain_otherwise():
    plays = yaml.safe_load((REPO / "ansible/site.yml").read_text())
    [play] = [p for p in plays if p.get("name") == "Update the Pi NFS root"]
    deploy, single = play["tasks"]
    assert deploy["ansible.builtin.include_role"] == {"name": "nfsroot_versions", "tasks_from": "deploy.yml"}
    assert deploy["when"] == "nfsroot_versioned | bool"
    assert single["when"] == "not nfsroot_versioned | bool"
    steps = [t.get("ansible.builtin.include_role", t.get("ansible.builtin.import_role")) for t in single["block"]]
    assert steps == [{"name": "fixpi", "tasks_from": "github_keys.yml"},
                     {"name": "nfsroot_generation", "tasks_from": "begin.yml"},
                     {"name": "img"}, {"name": "apt_cache", "tasks_from": "nfsroot.yml"}, {"name": "fixpi"},
                     {"name": "nfsroot_generation"}]
    # Nothing else runs the deploy but site.yml and the VM test's second version, which never publishes.
    users = sorted(f for f in [*REPO.glob("ansible/**/*.yml"), *REPO.glob("tests/vm/**/*")]
                   if f.is_file() and ROLE not in f.parents
                   and re.search(r"tasks_from:\s*deploy\.yml", f.read_text(errors="replace")))
    assert users == [REPO / "ansible/site.yml", REPO / "tests/vm/nfsroot_version_b.yml"]
    [b_play] = yaml.safe_load((REPO / "tests/vm/nfsroot_version_b.yml").read_text())
    facts, b_task = b_play["tasks"]
    assert facts["ansible.builtin.include_role"] == {"name": "apt_cache", "tasks_from": "facts.yml"}
    assert b_task["ansible.builtin.include_role"] == {"name": "nfsroot_versions", "tasks_from": "deploy.yml"}
    assert b_task["vars"] == {"nfsroot_versions_publish": False}


def included_task_files() -> dict[str, str]:
    """Every task file deploy.yml runs, by path: its own includes, img's two,
    apt_cache's, and fixpi's main.yml with every file that includes."""
    roles = REPO / "ansible/roles"
    files = {p: p.read_text() for p in [*ROLE.glob("tasks/*.yml")] if p.name not in ("guard.yml", "layout.yml")}
    files |= {p: p.read_text() for p in [roles / "img/tasks/pull.yml", roles / "img/tasks/extract.yml",
                                         roles / "apt_cache/tasks/nfsroot.yml"]}
    todo = [roles / "fixpi/tasks/main.yml"]
    while todo:
        p = todo.pop()
        if p in files:
            continue
        files[p] = p.read_text()
        for t in yaml.safe_load(files[p]) or []:
            inc = t.get("ansible.builtin.include_tasks") or t.get("ansible.builtin.import_tasks")
            if isinstance(inc, dict):
                inc = inc["file"]
            if inc:
                todo.append(roles / "fixpi/tasks" / inc)
    return {str(p.relative_to(REPO)): t for p, t in files.items()}


def test_the_deploy_s_tasks_never_name_the_served_tree():
    """The spec's static test: nothing the deploy runs writes through current,
    the served boot dir or a literal root path. The exceptions: netboot.yml's
    /srv/tftp links, which name the served tree on purpose (step 5), and the
    role's own read of current (store.yml) and of the legacy root
    (preflight.yml)."""
    files = included_task_files()
    assert "ansible/roles/fixpi/tasks/userconf.yml" in files and "ansible/roles/fixpi/tasks/sunxi.yml" in files
    bad = []
    for path, text in files.items():
        for n, line in enumerate(text.splitlines(), 1):
            code = line.split("#", 1)[0]
            for word in ["tftp_root", "nfsroot_served_dir", "/srv/nfs", "/srv/tftp"]:
                if word in code and not (path.endswith("fixpi/tasks/netboot.yml") and netboot_link_line(word, code)):
                    bad.append(f"{path}:{n}: {line.strip()}")
    assert bad == []


def netboot_link_line(word: str, code: str) -> bool:
    """netboot.yml's /srv/tftp lines, and the links' sources, which name the
    served tree. tftp_root and setup_port_tftp_root stay forbidden there too."""
    return word == "/srv/tftp" or (word == "nfsroot_served_dir" and code.strip().startswith(
        'src: "{{ nfsroot_served_dir }}/boot'))


def test_the_private_keys_are_never_logged():
    for f in ["keys.yml"]:
        for t in yaml.safe_load((ROLE / "tasks" / f).read_text()):
            if "ansible.builtin.copy" in t:
                assert t.get("no_log") is True and t.get("diff") is False, t["name"]


# --- fixpi on a versioned site -------------------------------------------------------

USERCONF = yaml.safe_load((REPO / "ansible/roles/fixpi/tasks/userconf.yml").read_text())


def test_fixpi_skips_the_shadow_warning_and_never_regenerates_a_vault_keypair():
    warn = next(t for t in USERCONF if t["name"].startswith("Reboot every Pi booted from this root"))
    assert warn["when"] == "fixpi_pi_pw_set is changed and not nfsroot_versioned | bool"
    gen = next(t for t in USERCONF if t["name"] == "Generate ssh keys for pi users pi and root")
    # with the flag off the module's own default, as before
    assert gen["community.crypto.openssh_keypair"]["regenerate"] == "{{ 'never' if nfsroot_versioned | bool else omit }}"
