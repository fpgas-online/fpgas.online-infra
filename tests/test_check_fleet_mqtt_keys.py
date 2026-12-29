"""roles/site's check that the installed fleet consumer and switch poller log in to the broker (site issue 258)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROLE = Path(__file__).resolve().parent.parent / "ansible" / "roles" / "site"
SCRIPT = ROLE / "files" / "check_fleet_mqtt_keys.py"


def run(tmp_path, *args):
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30)


@pytest.fixture
def installed(tmp_path):
    """Two command modules as the packages install them: one that logs in, one from before; neither importable
    without Django, so the check must not import them."""
    for package, keys in (("new", '("host", "port", "username", "password")'), ("old", None)):
        d = tmp_path / package / "management" / "commands"
        d.mkdir(parents=True)
        source = "raise ImportError('imported: it must be read, not imported')\n"
        if keys:
            source += f"FLEET_MQTT_KEYS = {keys}\n"
        (d / "cmd.py").write_text(source)
    return tmp_path


def test_a_command_that_logs_in_passes(installed):
    done = run(installed, "new.management.commands.cmd=change A")
    assert done.returncode == 0 and done.stderr == "", done


def test_an_older_command_fails_naming_the_change_it_needs(installed):
    done = run(installed, "new.management.commands.cmd=change A", "old.management.commands.cmd=change B")
    assert done.returncode == 1
    assert "old.management.commands.cmd does not log in to the broker (FLEET_MQTT_KEYS: None); it needs change B" \
        in done.stderr
    assert "change A" not in done.stderr


def test_a_command_that_is_not_installed_fails(installed):
    done = run(installed, "absent.cmd=change C")
    assert done.returncode == 1 and "absent.cmd is not installed" in done.stderr


def test_the_role_checks_both_commands_before_it_writes_the_login():
    tasks = yaml.safe_load((ROLE / "tasks" / "django.yml").read_text())
    names = [t["name"] for t in tasks]
    check = names.index("The installed fleet consumer and switch poller log in to the broker")
    assert check < names.index("FLEET_MQTT broker address, login and client id for the fleet consumer and the switch "
                               "poller")
    cmd = tasks[check]["ansible.builtin.script"]["cmd"]
    assert "fleet.management.commands.fleet_consumer=" in cmd
    assert "snmp_switch.management.commands.switch_poller=" in cmd
