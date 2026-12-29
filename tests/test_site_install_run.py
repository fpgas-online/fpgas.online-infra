"""The site's install tasks as ansible runs them: what restarts the services, and which commit goes where. The role files are the
real ones; pinned_venv.py, which tests/test_pinned_venv.py covers, is replaced by one that logs how it was called."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[1] / "ansible/roles"
RESTARTS = ["Restart django services", "Restart fleet-consumer", "Restart switch-poller"]
# Says `changed` while the file `differs` is there. A merge comes after each call, to catch a second look at the branch.
STAND_IN = """import subprocess, sys
from pathlib import Path
root = Path({root!r})
with (root / "calls").open("a") as log:
    log.write(sys.executable + " " + sys.argv[sys.argv.index("--site") + 1].rsplit("@")[-1] + "\\n")
subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", root / "site.git", "commit", "-q", "--allow-empty",
                "-m", "a merge"], check=True)
print("pip says something")
print("changed" if (root / "differs").exists() else "unchanged")
"""


class Gateway:
    def __init__(self, root):
        self.root, self.unfinished = root, root / "unfinished"
        for role in ("site_venv", "switch_vlans"):
            shutil.copytree(ROLES / role, root / "roles" / role)
        (root / "roles/site_venv/files/pinned_venv.py").write_text(STAND_IN.format(root=str(root)))
        cli = root / "roles/switch_vlans/tasks/install_cli.yml"
        cli.write_text(yaml.safe_dump([task for task in yaml.safe_load(cli.read_text()) if "ansible.builtin.apt" not in task]))
        subprocess.run(["git", "init", "-q", "-b", "main", root / "site.git"], check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", root / "site.git", "commit", "-q",
                        "--allow-empty", "-m", "first"], check=True)
        for venv in ("django/venv", "cli"):
            (root / venv / "bin").mkdir(parents=True)
            (root / venv / "bin/pip").touch()
            (root / venv / "bin/python").symlink_to(sys.executable)
        web = yaml.safe_load((ROLES.parent / "web.yml").read_text())[0]
        handlers = [{"name": name, "ansible.builtin.shell": f"echo '{name}' >> {root}/restarts"} for name in RESTARTS]
        tasks = [{"ansible.builtin.include_tasks": str(ROLES / "site/tasks/fpgas-online-site.yml")},
                 {"ansible.builtin.fail": {"msg": "a later role fails"}, "when": "breaks | default(false)"}]
        play = {"hosts": "localhost", "gather_facts": False, "tasks": tasks, "handlers": handlers, "post_tasks": web["post_tasks"]}
        (root / "play.yml").write_text(yaml.safe_dump([play]))
        (root / "ansible.cfg").write_text(f"[defaults]\nroles_path = {root}/roles\nlocal_tmp = {root}/tmp\nremote_tmp = {root}/tmp\n")

    def converge(self, differs=False, **more):
        """(went well, the handlers that ran, [virtualenv and commit of each install])"""
        for name in ("calls", "restarts", "differs"):
            (self.root / name).unlink(missing_ok=True)
        if differs:
            (self.root / "differs").touch()
        given = {"django_dir": f"{self.root}/django", "switch_vlans_cli_venv": f"{self.root}/cli", "switches": [{"index": 1}],
                 "site_venv_source_dir": f"{self.root}/source", "site_venv_site_repo": f"file://{self.root}/site.git",
                 "site_unfinished_file": str(self.unfinished), "ansible_python_interpreter": sys.executable, **more}
        given = {name: value for name, value in given.items() if value is not None}
        (self.root / "vars.yml").write_text(yaml.safe_dump(given))
        ansible = Path(sys.executable).parent / "ansible-playbook"
        result = subprocess.run([ansible, "-i", "localhost,", "-c", "local", "-e", f"@{self.root}/vars.yml", self.root / "play.yml"],
                                env={**os.environ, "ANSIBLE_CONFIG": f"{self.root}/ansible.cfg"}, text=True, cwd=self.root,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        print(result.stdout)
        log = self.root / "restarts"
        calls = self.root / "calls"
        return (result.returncode == 0, log.read_text().splitlines() if log.exists() else [],
                [line.split() for line in calls.read_text().splitlines()] if calls.exists() else [])


@pytest.fixture
def gateway(tmp_path):
    return Gateway(tmp_path)


def test_services_restart_when_a_package_changed_and_only_then(gateway):
    assert gateway.converge(differs=True)[:2] == (True, RESTARTS)
    assert gateway.converge()[:2] == (True, [])


def test_the_run_after_one_that_broke_off_restarts_them(gateway):
    assert gateway.converge(differs=True, breaks=True)[:2] == (False, [])
    assert gateway.unfinished.exists()
    assert gateway.converge()[:2] == (True, RESTARTS)
    assert not gateway.unfinished.exists()
    assert gateway.converge()[:2] == (True, [])


def test_the_site_and_the_switch_cli_get_the_same_commit_even_if_main_moves(gateway):
    good, _, calls = gateway.converge()
    assert good and [python for python, _ in calls] == [f"{gateway.root}/{venv}/bin/python" for venv in ("django/venv", "cli")]
    assert calls[0][1] == calls[1][1] and len(calls[0][1]) == 40


def test_a_gateway_without_switches_has_no_switch_cli(gateway):
    good, _, calls = gateway.converge(switches=None)
    assert good and len(calls) == 1
