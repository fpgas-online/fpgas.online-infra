"""PackageKit stays out of the Pi root (fpgas.online-infra issue 411).

PackageKit's apt hook starts packagekitd over D-Bus after every `apt-get update` and prints
"Error: Timeout was reached" when a board is too busy to start it in time; on the virtual Pi that line
failed the VM test's apt cache check (tests/vm/apt_cache_check.py), which stays strict. The root does not
need PackageKit, nor software-properties-common, which depends on it and is how it came in.

These tests fail if onpi installs software-properties-common again, stops purging the three packages, purges
them without first simulating that nothing else goes, or if the image build stops asserting they are gone.
"""

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
APT = REPO / "ansible/roles/onpi/tasks/apt.yml"
CI_NFSROOT = REPO / "ansible/ci-nfsroot.yml"
GONE = ["packagekit", "packagekit-tools", "software-properties-common"]


def tasks():
    return yaml.safe_load(APT.read_text())


def index(name):
    (found,) = [i for i, t in enumerate(tasks()) if t.get("name") == name]
    return found


def test_nothing_installs_packagekit_or_software_properties():
    for task in tasks():
        apt = task.get("ansible.builtin.apt") or {}
        if apt.get("state", "present") in ("present", "latest"):
            names = apt.get("name") or []
            assert not set(GONE) & set(names if isinstance(names, list) else [names]), task["name"]


def test_the_three_are_purged_after_the_install():
    purge = tasks()[index("Remove PackageKit and software-properties-common")]["ansible.builtin.apt"]
    assert purge == {"name": GONE, "state": "absent", "purge": True}
    assert index("Install packages") < index("Remove PackageKit and software-properties-common")


def test_the_purge_is_simulated_and_checked_first():
    sim = tasks()[index("Simulate the removal of PackageKit and software-properties-common")]
    assert sim["ansible.builtin.command"]["argv"] == ["apt-get", "--simulate", "purge", *GONE]
    check = tasks()[index("Assert the removal of PackageKit takes nothing else")]
    extra = check["vars"]["onpi_packagekit_purge_extra"]
    # apt-get --simulate prints one "Purg <package> [...]" line per package it would purge.
    assert "onpi_packagekit_purge_sim.stdout_lines | select('match', '^Purg ') | map('split') | map(attribute=1)" in extra
    for name in GONE:
        assert f"'{name}'" in extra
    assert check["ansible.builtin.assert"]["that"] == "onpi_packagekit_purge_extra | length == 0"
    assert (index("Simulate the removal of PackageKit and software-properties-common")
            < index("Assert the removal of PackageKit takes nothing else")
            < index("Remove PackageKit and software-properties-common"))


def test_the_image_build_asserts_they_are_gone():
    plays = yaml.safe_load(CI_NFSROOT.read_text())
    found = [t for p in plays for t in p.get("tasks", []) + p.get("post_tasks", [])
             if t.get("name") == "Assert PackageKit is not in the root"]
    assert len(found) == 1
    (task,) = found
    assert task["loop"] == GONE
    assert task["failed_when"] == "ci_nfsroot_absent_status.stdout == 'install ok installed'"
