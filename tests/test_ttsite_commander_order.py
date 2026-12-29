"""The Tiny Tapeout site's settings name a Commander version only once its bundle is on the server (#348)."""

from pathlib import Path

import yaml

TASKS = Path(__file__).resolve().parent.parent / "ansible" / "roles" / "ttsite" / "tasks"


def test_the_commander_bundles_are_installed_before_the_settings_name_them():
    steps = [task.get("ansible.builtin.include_tasks") for task in yaml.safe_load((TASKS / "main.yml").read_text())]
    assert steps.index("embed.yml") < steps.index("django.yml")
    settings = yaml.safe_load((TASKS / "django.yml").read_text())[0]
    assert "TTSITE_COMMANDER_VERSION" in [line["key"] for line in settings["loop"]]
