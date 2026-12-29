"""roles/site/tasks/django.yml: SNMP_SWITCH_OWED_ON_FINISHER, as local_settings.py gets it from
site_snmp_switch_owed_on_finisher. The role's own tasks run here with ansible-playbook against a scratch file."""

import ast
import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
ROLE = REPO / "ansible/roles/site"
TASKS = ["Assert site_snmp_switch_owed_on_finisher is true or false, and true only where the switch poller runs",
         "Switch poller and lease release settings (per-port hosts)"]
DEFAULT = yaml.safe_load((ROLE / "defaults/main.yml").read_text())["site_snmp_switch_owed_on_finisher"]
POLLER_HOST = {"switches": [{"index": 1}], "fleet_broker": True, "fleet_site": "here"}


class Inventory(yaml.SafeLoader):
    """Host variables with their vaulted values left as they are."""


Inventory.add_constructor("!vault", lambda loader, node: node.value)


def host_vars(path):
    return yaml.load((REPO / path).read_text(), Inventory)  # noqa: S506 -- a SafeLoader that keeps !vault as text


def converge(tmp_path, before="", **variables):
    """(whether the play passed, what it said, the settings the file then holds)."""
    tasks = [t for t in yaml.safe_load((ROLE / "tasks/django.yml").read_text()) if t["name"] in TASKS]
    assert [t["name"] for t in tasks] == TASKS
    tasks[1].pop("notify")
    settings = tmp_path / "pib/local_settings.py"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text(before)
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks,
        "vars": {"django_dir": str(tmp_path), "django_project_name": "pib",
                 "site_snmp_switch_owed_on_finisher": DEFAULT, **variables}}]))
    config = tmp_path / "ansible.cfg"
    config.write_text("[defaults]\n")
    result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)], cwd=tmp_path, text=True,
                            stdin=subprocess.DEVNULL, capture_output=True,
                            env={**os.environ, "ANSIBLE_CONFIG": str(config), "ANSIBLE_NOCOLOR": "1"})
    found = ast.parse(settings.read_text()).body
    return (result.returncode == 0, result.stdout + result.stderr,
            {node.targets[0].id: ast.literal_eval(node.value) for node in found})


def test_it_is_off_unless_a_site_says_otherwise():
    assert DEFAULT is False


@pytest.mark.parametrize("value", [True, False])
def test_a_poller_host_gets_the_value_as_a_python_bool_over_an_old_one(tmp_path, value):
    passed, said, settings = converge(tmp_path, before=f"SNMP_SWITCH_OWED_ON_FINISHER = {not value}\n",
                                      site_snmp_switch_owed_on_finisher=value, **POLLER_HOST)
    assert passed, said
    assert settings["SNMP_SWITCH_OWED_ON_FINISHER"] is value


@pytest.mark.parametrize("host", [{}, {"switches": [{"index": 1}]}, {"fleet_broker": True, "fleet_site": "here"},
                                  {**POLLER_HOST, "fleet_broker": False}])
def test_true_where_no_switch_poller_runs_stops_the_run_before_anything_is_written(tmp_path, host):
    passed, said, settings = converge(tmp_path, site_snmp_switch_owed_on_finisher=True, **host)
    assert not passed and "roles/site/defaults/main.yml" in said
    assert settings == {}


@pytest.mark.parametrize("wrong", ["True", "yes", 1, None])
def test_a_value_that_is_not_a_boolean_stops_the_run(tmp_path, wrong):
    """poe refuses every switch request for a setting that is not True or False: the run stops first."""
    passed, said, settings = converge(tmp_path, site_snmp_switch_owed_on_finisher=wrong, **POLLER_HOST)
    assert not passed and "roles/site/defaults/main.yml" in said
    assert settings == {}


def test_welland_turns_it_on_and_its_poller_runs(tmp_path):
    variables = host_vars("ansible/inventory/host_vars/fpgas.online.yml")
    assert variables["site_snmp_switch_owed_on_finisher"] is True
    passed, said, settings = converge(tmp_path, **{name: variables[name] for name in
                                                   ("site_snmp_switch_owed_on_finisher", "switches", "fleet_broker",
                                                    "fleet_site")})
    assert passed, said
    assert settings["SNMP_SWITCH_OWED_ON_FINISHER"] is True


@pytest.mark.parametrize("path", ["ansible/inventory/host_vars/ps1.fpgas.online.yml",
                                  "tests/inventory/host_vars/test-vm.yml"])
def test_the_other_sites_leave_it_off(path):
    assert "site_snmp_switch_owed_on_finisher" not in host_vars(path)
