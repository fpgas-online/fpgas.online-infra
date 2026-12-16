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
        "site_version": "consumer-client-id",
        "site_poe_package_override": "fpgas-online-poe[cli] @ git+https://github.com/fpgas-online/fpgas.online-poe.git"
                                     "@poller-login",
    }


def test_the_names_are_the_site_roles_own():
    """A misspelt variable would be ignored without a word, and main installed."""
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "ansible/roles/site_venv/tasks/source.yml").read_text()
    assert "site_version | default('main')" in text
    assert "site_poe_package_override is match(site_venv_poe_form)" in text


@pytest.mark.parametrize("ref", ["main", "a1b2c3d", "v1.2.3", "fix/issue-258"])
def test_a_git_ref_is_taken(ref):
    assert run_tests.git_ref(ref) == ref


@pytest.mark.parametrize("ref", ["", "-e", "a b", "a;b", "../x", "a@b", "x" * 201, "$(id)"])
def test_anything_else_is_refused(ref):
    with pytest.raises(argparse.ArgumentTypeError):
        run_tests.git_ref(ref)
