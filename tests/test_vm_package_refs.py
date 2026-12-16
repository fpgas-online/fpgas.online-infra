"""The VM test's --site-ref and --poe-ref: install a site or poe change that is not merged yet, with this one."""

import argparse
import json

import pytest

from tests.vm import run_tests


def test_no_ref_changes_nothing():
    assert run_tests.package_overrides(None, None) == []


def test_the_refs_become_the_site_roles_package_variables():
    opt, value = run_tests.package_overrides("consumer-client-id", "poller-login")
    assert opt == "-e"
    assert json.loads(value) == {
        "site_package": "fpgas-online-site @ git+https://github.com/fpgas-online/fpgas.online-site.git"
                        "@consumer-client-id",
        "site_poe_package_override": "fpgas-online-poe[cli] @ git+https://github.com/fpgas-online/fpgas.online-poe.git"
                                     "@poller-login",
    }


def test_the_names_are_the_site_roles_own():
    """A misspelt variable would be ignored without a word, and main installed."""
    import yaml
    from pathlib import Path
    defaults = yaml.safe_load((Path(__file__).resolve().parent.parent / "ansible/roles/site/defaults/main.yml").read_text())
    assert "site_package" in defaults
    tasks = (Path(__file__).resolve().parent.parent / "ansible/roles/site/tasks/fpgas-online-site.yml").read_text()
    assert "site_poe_package_override" in tasks


@pytest.mark.parametrize("ref", ["main", "a1b2c3d", "v1.2.3", "fix/issue-258"])
def test_a_git_ref_is_taken(ref):
    assert run_tests.git_ref(ref) == ref


@pytest.mark.parametrize("ref", ["", "-e", "a b", "a;b", "../x", "a@b", "x" * 201, "$(id)"])
def test_anything_else_is_refused(ref):
    with pytest.raises(argparse.ArgumentTypeError):
        run_tests.git_ref(ref)
