"""web.yml: what its roles notify runs, whichever of the roles a gateway skips (issue 333)."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
PLAY = yaml.safe_load((ANSIBLE / "web.yml").read_text())[0]
ROLES = [role if isinstance(role, dict) else {"role": role} for role in PLAY["roles"]]


def handlers(role):
    file = ANSIBLE / "roles" / role / "handlers/main.yml"
    return yaml.safe_load(file.read_text()) if file.exists() else []


def notified(tasks):
    """The handlers that these tasks notify, also those in a block."""
    for task in tasks or []:
        names = task.get("notify") or []
        yield from [names] if isinstance(names, str) else names
        for part in ("block", "rescue", "always"):
            yield from notified(task.get(part))


def test_each_handler_name_is_defined_once_in_the_web_play():
    """Of two, the last role's is used, and is skipped with its role: on a gateway without tt_boards that left nginx, gunicorn
    and daphne on their old configuration and code (issue 333). So what several roles notify is in `site`, which always runs."""
    defined = {}
    for role in ROLES:
        for handler in handlers(role["role"]):
            defined.setdefault(handler["name"], []).append(role["role"])
    assert defined["Reload nginx"] == defined["Restart django services"] == ["site"] and {"role": "site"} in ROLES
    assert {name: roles for name, roles in defined.items() if len(roles) > 1} == {}


def test_reload_nginx_does_not_restart_it():
    """A restart would cut every web terminal and other open connection through nginx, for a changed include."""
    (reload,) = [handler for handler in handlers("site") if handler["name"] == "Reload nginx"]
    assert reload["ansible.builtin.systemd"] == {"name": "nginx", "state": "reloaded"}


@pytest.mark.parametrize("gateway", [{}, {"fleet_broker": True}, {"tt_boards": ["x"]}, {"webrtc_additional_hosts": ["x"]},
                                     {"fleet_broker": True, "tt_boards": ["x"], "webrtc_additional_hosts": ["x"], "switches": ["x"]}])
def test_a_notified_handler_runs_whichever_roles_the_gateway_skips(tmp_path, gateway):
    """The roles of web.yml under their own conditions, each with one changed task that notifies what its real tasks do. The
    handlers have their real names and conditions; they write their name down instead of touching a service."""
    for role in ROLES:
        names = {name for file in sorted((ANSIBLE / "roles" / role["role"] / "tasks").rglob("*.yml"))
                 for name in notified(yaml.safe_load(file.read_text()))}
        task = {"name": "A change", "ansible.builtin.command": "true", "changed_when": True, "notify": sorted(names)}
        stand_ins = [{"name": handler["name"], "ansible.builtin.shell": f"echo '{handler['name']}' >> {tmp_path}/ran",
                      "changed_when": True, **({"when": handler["when"]} if "when" in handler else {})}
                     for handler in handlers(role["role"])]
        for part, content in (("tasks", [task]), ("handlers", stand_ins)):
            file = tmp_path / "roles" / role["role"] / part / "main.yml"
            file.parent.mkdir(parents=True)
            file.write_text(yaml.safe_dump(content))
    play = {"hosts": "localhost", "connection": "local", "gather_facts": False, "roles": ROLES}
    (tmp_path / "play.yml").write_text(yaml.safe_dump([play]))
    (tmp_path / "ansible.cfg").write_text(f"[defaults]\nlocal_tmp = {tmp_path}/tmp\nremote_tmp = {tmp_path}/tmp\n")
    run = subprocess.run([shutil.which("ansible-playbook"), "-i", "localhost,", "play.yml", "-e", yaml.safe_dump(gateway, default_flow_style=True)],
                         cwd=tmp_path, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert run.returncode == 0, run.stdout
    ran = (tmp_path / "ran").read_text().splitlines()
    assert ran.count("Reload nginx") == ran.count("Restart django services") == 1, ran
