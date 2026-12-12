"""A converge of unchanged code restarts nothing (fpgas.online-site issue 235), so each change must ask for its own restart."""

from pathlib import Path

import pytest
import yaml

ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
READ_AT_START = ("local_settings.py", "/etc/environment", "/etc/systemd/system/", "item[0]")


def tasks(role, name):
    return yaml.safe_load((ANSIBLE / "roles" / role / "tasks" / name).read_text())


def writes(task):
    """The file that a task writes, or ''."""
    for module in ("template", "copy", "lineinfile"):
        options = task.get(f"ansible.builtin.{module}")
        if options:
            return options.get("dest") or options.get("path")
    return ""


@pytest.mark.parametrize("role, name", [("site", file.name) for file in (ANSIBLE / "roles/site/tasks").glob("*.yml")]
                         + [("ttsite", "django.yml")])
def test_what_the_services_read_at_their_start_restarts_them_when_it_changes(role, name):
    for task in tasks(role, name):
        created_empty = task.get("ansible.builtin.copy", {}).get("force") is False
        if any(part in writes(task) for part in READ_AT_START) and not created_empty:
            notify = task.get("notify") or []
            assert any(handler.startswith("Restart ") for handler in ([notify] if isinstance(notify, str) else notify)), task["name"]


def test_each_handler_name_is_defined_once_in_the_web_play():
    """Of two, the last role's is used, and is skipped with its role: on a gateway without tt_boards that left nginx, gunicorn
    and daphne on their old configuration and code (issue 333). So what several roles notify is in `site`, which always runs."""
    (play,) = yaml.safe_load((ANSIBLE / "web.yml").read_text())
    defined = {}
    for role in play["roles"]:
        name = role if isinstance(role, str) else role["role"]
        file = ANSIBLE / "roles" / name / "handlers/main.yml"
        for handler in yaml.safe_load(file.read_text()) if file.exists() else []:
            defined.setdefault(handler["name"], []).append(name)
    assert defined["Reload nginx"] == defined["Restart django services"] == ["site"] and "site" in play["roles"]
    assert {name: roles for name, roles in defined.items() if len(roles) > 1} == {}


def test_a_run_that_ends_before_the_restarts_is_remembered():
    """The note is written before anything is installed, and taken away only after the handlers of the roles."""
    written = [task for task in tasks("site", "fpgas-online-site.yml") if writes(task) == "{{ site_unfinished_file }}"]
    assert len(written) == 1
    names = [task["name"] for task in tasks("site", "fpgas-online-site.yml")]
    assert names.index(written[0]["name"]) < names.index("Install the fpgas.online Django site")
    (play,) = yaml.safe_load((ANSIBLE / "web.yml").read_text())
    assert play["post_tasks"][-1]["ansible.builtin.file"] == {"path": "{{ site_unfinished_file }}", "state": "absent"}


def test_nothing_of_the_site_is_installed_past_its_list():
    """pip by itself, in the site's or the switch CLI's virtualenv, would take the newest again."""
    for role in ("site", "switch_vlans", "site_venv", "ttsite"):
        for file in (ANSIBLE / "roles" / role / "tasks").rglob("*.yml"):
            for task in yaml.safe_load(file.read_text()) or []:
                assert "ansible.builtin.pip" not in task, f"{file}: {task['name']}"
