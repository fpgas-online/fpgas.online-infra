"""The shared session's files go to the inventory's `user`, and verify-pi checks the same user (#405)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _tasks(path):
    return yaml.safe_load((ROOT / path).read_text())


def test_onpi_puts_the_files_in_the_inventory_user_s_home():
    (task,) = [t for t in _tasks("ansible/roles/onpi/tasks/shell.yml")
               if t["name"] == "Put the shared session's files in the pi user's home"]
    copy = task["ansible.builtin.copy"]
    assert copy["dest"] == "/home/{{ user }}/{{ item }}"
    assert copy["owner"] == copy["group"] == "{{ user }}"


def test_onpi_makes_the_upload_folders_in_the_same_home():
    (task,) = _tasks("ansible/roles/onpi/tasks/tweeks.yml")[:1]
    f = task["ansible.builtin.file"]
    assert f["path"] == "/home/{{ user }}/{{ item }}"
    assert f["owner"] == f["group"] == "{{ user }}"


def test_the_user_is_defined_for_the_image_build_too():
    srv = ROOT / "ansible/inventory-ci-nfsroot/group_vars/all/srv.yml"
    assert srv.is_symlink() and srv.resolve() == (ROOT / "ansible/inventory/group_vars/all/srv.yml").resolve()
    assert yaml.safe_load(srv.read_text())["user"] == "pi"


def test_verify_pi_checks_the_same_user():
    plays = _tasks("ansible/verify-pi.yml")
    tasks = [t for play in plays for t in play.get("tasks", [])]
    (task,) = [t for t in tasks if t.get("name") == "Compare the pi user's session files with the package's"]
    script = task["ansible.builtin.command"]["argv"][-1]
    assert "/home/pi" not in script and " pi;" not in script
    assert script.count("{{ user | default('pi') }}") == 3
