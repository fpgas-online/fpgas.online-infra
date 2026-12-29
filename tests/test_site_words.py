"""roles/site/tasks/django.yml: the words for where the site is and whom to write to, as local_settings.py gets them.
The role's own tasks run here with ansible-playbook against a scratch file."""

import ast
import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
ROLE = REPO / "ansible/roles/site"
TASKS = ["Assert the site's place and contact addresses are of the form the pages need",
         "The site's place and contact addresses"]
DEFAULTS = {k: v for k, v in yaml.safe_load((ROLE / "defaults/main.yml").read_text()).items()
            if k in ("site_place", "site_place_short", "site_contact_emails")}


class Inventory(yaml.SafeLoader):
    """Host variables with their vaulted values left as they are."""


Inventory.add_constructor("!vault", lambda loader, node: node.value)


def converge(tmp_path, before="", **variables):
    """(whether the play passed, what it said, the settings the file then holds)."""
    tasks = [t for t in yaml.safe_load((ROLE / "tasks/django.yml").read_text()) if t["name"] in TASKS]
    assert [t["name"] for t in tasks] == TASKS
    assert tasks[1].pop("notify") == ["Restart django services"]
    settings = tmp_path / "pib/local_settings.py"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text(before)
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks,
        "vars": {"django_dir": str(tmp_path), "django_project_name": "pib", **DEFAULTS, **variables}}]))
    config = tmp_path / "ansible.cfg"
    config.write_text("[defaults]\n")
    result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)], cwd=tmp_path, text=True,
                            stdin=subprocess.DEVNULL, capture_output=True,
                            env={**os.environ, "ANSIBLE_CONFIG": str(config), "ANSIBLE_NOCOLOR": "1"})
    found = ast.parse(settings.read_text()).body
    return (result.returncode == 0, result.stdout + result.stderr,
            {node.targets[0].id: ast.literal_eval(node.value) for node in found})


def test_a_host_that_names_no_place_gets_empty_settings_over_old_ones(tmp_path):
    passed, said, settings = converge(tmp_path, before='SITE_PLACE = "Somewhere"\nSITE_CONTACT_EMAILS = ["a@b.example"]\n')
    assert passed, said
    assert settings == {"SITE_PLACE": "", "SITE_PLACE_SHORT": "", "SITE_CONTACT_EMAILS": []}


def test_the_values_reach_python_as_they_are(tmp_path):
    words = {"site_place": "Kai's \"Hall\": C:\\new, Zürich", "site_place_short": "Kai's", "site_contact_emails":
             ["one@example.org", "two+x@example.org"]}
    passed, said, settings = converge(tmp_path, before="DEBUG = False\n", **words)
    assert passed, said
    assert settings == {"DEBUG": False, **{name.upper(): value for name, value in words.items()}}


@pytest.mark.parametrize("wrong", [
    {"site_contact_emails": "one@example.org"},  # would be one address a letter
    {"site_contact_emails": ["one@example.org", "nobody"]},
    {"site_contact_emails": ["one@example.org?bcc=two@example.org"]},
    {"site_contact_emails": None},
    {"site_place": ["Welland"]},
    {"site_place_short": None},
])
def test_a_value_of_the_wrong_form_stops_the_run_before_anything_is_written(tmp_path, wrong):
    passed, said, settings = converge(tmp_path, **wrong)
    assert not passed and "roles/site/defaults/main.yml" in said
    assert settings == {}


@pytest.mark.parametrize("host, place, short", [
    ("fpgas.online", "Welland, South Australia", "Welland"),
    ("ps1.fpgas.online", "Pumping Station: One, Chicago", "PS1"),
])
def test_each_site_names_its_own_place_and_somebody_to_write_to(tmp_path, host, place, short):
    variables = yaml.load((REPO / f"ansible/inventory/host_vars/{host}.yml").read_text(), Inventory)  # noqa: S506
    passed, said, settings = converge(tmp_path, **{name: variables[name] for name in DEFAULTS})
    assert passed, said
    assert (settings["SITE_PLACE"], settings["SITE_PLACE_SHORT"]) == (place, short)
    assert len(settings["SITE_CONTACT_EMAILS"]) == 2
