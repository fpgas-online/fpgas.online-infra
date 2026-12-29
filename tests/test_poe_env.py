"""roles/site/templates/poe.env.j2: the switches' communities as systemd reads an EnvironmentFile."""

from pathlib import Path

import jinja2
import pytest
import yaml

TEMPLATES = Path(__file__).resolve().parents[1] / "ansible/roles/site/templates"


def template(name, **values):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), undefined=jinja2.StrictUndefined,
                             trim_blocks=True)  # as ansible's template module renders
    return env.get_template(name).render(ansible_managed="test", **values)


def render(switches):
    return template("poe.env.j2", switches=switches)


def test_each_community_is_double_quoted_with_backslash_and_quote_escaped():
    text = render([{"index": 1, "snmp_rw_community": 'a"b\\c d'}, {"index": 2, "snmp_rw_community": "plain"}])
    lines = [line for line in text.splitlines() if line.startswith("FPGAS_")]
    assert lines == ["FPGAS_SWITCHES_CONFIG=/etc/fpgas/switches.yml",
                     'FPGAS_SWITCH_COMMUNITY_1="a\\"b\\\\c d"',
                     'FPGAS_SWITCH_COMMUNITY_2="plain"']


def test_a_switch_without_a_community_gets_no_line():
    assert "FPGAS_SWITCH_COMMUNITY_3" not in render([{"index": 3}])


@pytest.mark.parametrize("unit", ["fleet-consumer.service.j2", "switch-poller.service.j2"])
def test_the_services_that_speak_to_the_switches_read_it(unit):
    text = template(unit, user_name="u", django_dir="/d", switches=[{"index": 1}])
    assert "\nEnvironmentFile=/etc/fpgas/poe.env\n" in text.split("[Service]")[1]


def test_the_fleet_consumer_starts_without_it_on_a_host_with_no_switches_file():
    assert "poe.env" not in template("fleet-consumer.service.j2", user_name="u", django_dir="/d")


def test_a_changed_community_reaches_every_service_that_read_the_old_one():
    tasks = yaml.safe_load((TEMPLATES.parent / "tasks/gunicorn.yml").read_text())
    (task,) = [t for t in tasks if t.get("ansible.builtin.template", {}).get("dest") == "/etc/fpgas/poe.env"]
    assert set(task["notify"]) == {"Restart django services", "Restart switch-poller", "Restart fleet-consumer"}


@pytest.mark.parametrize("tasks, name", [
    ("fpgas-online-site.yml", "Restart what runs from the site's virtualenv when a package changed, or the last run did not finish"),
    ("django.yml", "FLEET_MQTT broker address, login and client id for the fleet consumer and the switch poller"),
    ("django.yml", "Switch poller and lease release settings (per-port hosts)"),
])
def test_what_changes_the_poe_package_or_its_settings_restarts_every_service_that_uses_it(tasks, name):
    (task,) = [t for t in yaml.safe_load((TEMPLATES.parent / "tasks" / tasks).read_text()) if t["name"] == name]
    assert set(task["notify"]) == {"Restart django services", "Restart switch-poller", "Restart fleet-consumer"}
