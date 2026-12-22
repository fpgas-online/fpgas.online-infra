"""The img role never takes a half-copied Pi root for a complete one (#370).

Runs the role's real tasks (ansible/roles/img/tasks/pull.yml without the apt
install, then extract.yml) with ansible-playbook and the real rsync against a
scratch root.
podman is played by a script whose "images" are directories. A copy can be
made to die after its first file, as it would on a full disk.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
PULL = REPO / "ansible/roles/img/tasks/pull.yml"
EXTRACT = REPO / "ansible/roles/img/tasks/extract.yml"
OLD, NEW = "sha256:" + "a" * 64, "sha256:" + "b" * 64

PODMAN = """#!/bin/sh
# Called as: podman pull REF | image inspect --format X REF | image mount REF | image umount REF
for ref in "$@"; do :; done
case "$1 $2" in
  "pull "*|"image umount") ;;
  "image inspect") echo "${ref#*@}" ;;
  "image mount") echo "$IMAGES/${ref#*@}" ;;
  *) echo "unexpected: podman $*" >&2; exit 2 ;;
esac
"""

# Arguments: the rsync options, then FROM/ and TO/.
RSYNC = """#!/bin/sh
for to in "$@"; do from=$last; last=$to; done
echo "$to" >> "$COPIES"
if [ "$(cat "$DIE_IN")" = "$(basename "$to")" ]; then
  cp "$from/first" "$to/first"
  echo "the copy died" >&2
  exit 12
fi
exec "$RSYNC_REAL" "$@"
"""


@pytest.fixture
def gateway(tmp_path):
    rsync = shutil.which("rsync")
    assert rsync, "this test needs rsync"
    for digest, name in ((OLD, "old"), (NEW, "new")):
        for tree in ("boot", "root"):
            d = tmp_path / "images" / digest / tree
            d.mkdir(parents=True)
            (d / "first").write_text(f"{name}\n")
            (d / "second").write_text(f"{name}\n")
    programs = tmp_path / "bin"
    programs.mkdir()
    for name, text in (("podman", PODMAN), ("rsync", RSYNC)):
        (programs / name).write_text(text)
        (programs / name).chmod(0o755)
    (tmp_path / "die-in").write_text("nothing")
    (tmp_path / "copies").write_text("")

    tasks = yaml.safe_load(PULL.read_text())
    assert tasks[0]["name"] == "Install podman and rsync"
    (tmp_path / "pull.yml").write_text(yaml.safe_dump(tasks[1:] + yaml.safe_load(EXTRACT.read_text())))
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False,
        "vars": {"nfs_root": str(tmp_path / "srv"), "img_pull_retries": 0, "img_pull_delay": 0,
                 "img_pull_retryable": "none", "img_prefetch": {}},
        "tasks": [{"ansible.builtin.import_tasks": "pull.yml"}],
    }]))
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    for tree in ("boot", "root"):
        (tmp_path / "srv" / tree).mkdir(parents=True)
    env = dict(os.environ, PATH=f"{programs}:{os.environ['PATH']}", RSYNC_REAL=rsync,
               IMAGES=str(tmp_path / "images"), DIE_IN=str(tmp_path / "die-in"), COPIES=str(tmp_path / "copies"),
               ANSIBLE_CONFIG=str(tmp_path / "ansible.cfg"), ANSIBLE_COLLECTIONS_PATH=str(tmp_path / "no-collections"),
               ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default", ANSIBLE_NOCOLOR="1",
               ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False")

    class Gateway:
        stamp = tmp_path / "srv/.image-digest"

        def converge(self, digest, die_in="nothing"):
            """Run the role pinned to digest; returns the copies it started."""
            (tmp_path / "die-in").write_text(die_in)
            (tmp_path / "copies").write_text("")
            p = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-e", f"img_nfsroot_image=registry/nfsroot@{digest}", "play.yml"],
                env=env, cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            output = p.stdout + p.stderr
            if die_in == "nothing":
                assert p.returncode == 0, output
            else:
                assert p.returncode != 0 and "the copy died" in output, output
            return [Path(c).name for c in (tmp_path / "copies").read_text().split()]

        def files(self):
            return {f"{f.parent.name}/{f.name}": f.read_text().strip() for f in (tmp_path / "srv").glob("*/*")}

    return Gateway()


ALL = ("boot/first", "boot/second", "root/first", "root/second")


def test_a_complete_copy_is_recorded_and_not_repeated(gateway):
    assert gateway.converge(OLD) == ["boot", "root"]
    assert gateway.files() == dict.fromkeys(ALL, "old")
    assert gateway.stamp.read_text() == OLD + "\n"
    assert gateway.converge(OLD) == []
    assert gateway.stamp.read_text() == OLD + "\n"


@pytest.mark.parametrize("tree", ["boot", "root"])
@pytest.mark.parametrize("digest, name", [(OLD, "old"), (NEW, "new")])
def test_any_image_is_copied_whole_after_a_copy_that_died(gateway, tree, digest, name):
    gateway.converge(OLD)
    gateway.converge(NEW, die_in=tree)
    assert set(gateway.files().values()) == {"old", "new"}, "the copy did not die half way"
    stamp_left = gateway.stamp.exists()
    assert gateway.converge(digest) == ["boot", "root"]
    assert gateway.files() == dict.fromkeys(ALL, name)
    assert gateway.stamp.read_text() == digest + "\n"
    assert not stamp_left, "a half-copied root must name no image"


def test_the_role_pulls_then_extracts():
    """site.yml runs the role's main.yml: the pull, then the copy, in that order
    (the tests above build their own play from the two files)."""
    main = yaml.safe_load((REPO / "ansible/roles/img/tasks/main.yml").read_text())
    assert [t["ansible.builtin.import_tasks"] for t in main] == ["pull.yml", "extract.yml"]
    pull = yaml.safe_load(PULL.read_text())
    assert pull[-1]["name"] == "Read the pulled image digest"
    assert yaml.safe_load(EXTRACT.read_text())[0]["name"] == "Read the extraction stamp"
