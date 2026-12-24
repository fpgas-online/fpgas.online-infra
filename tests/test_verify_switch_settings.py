"""roles/site/tasks/verify/switch_settings.yml: the running services have the switches' settings, and no run prints one.

The real tasks run here against a real process whose environment is the test's, with a `systemctl` on PATH that names
it. They fail if a service without a setting, or with an old community, passes, or if a community is in the output.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
VERIFY = REPO / "ansible/roles/site/tasks/verify"
NOW = {"FPGAS_SWITCHES_CONFIG": "/etc/fpgas/switches.yml", "FPGAS_SWITCH_COMMUNITY_1": 'now"one\\ a',
       "FPGAS_SWITCH_COMMUNITY_2": "now-two"}
SWITCHES = [{"index": 1, "snmp_rw_community": NOW["FPGAS_SWITCH_COMMUNITY_1"]},
            {"index": 2, "snmp_rw_community": NOW["FPGAS_SWITCH_COMMUNITY_2"]}, {"index": 3}]


@pytest.fixture
def verify(tmp_path):
    """Run `tasks` (a file of the verify directory, or a list) with -vvv on a service with the given environment."""
    running = []

    def go(environ, tasks="switch_settings.yml", **variables):
        service = subprocess.Popen([sys.executable, "-c", "import time; print(flush=True); time.sleep(600)"], env=environ,
                                   stdout=subprocess.PIPE)
        running.append(service)
        service.stdout.readline()  # it runs, so /proc has its environment and not this process's
        systemctl = tmp_path / "bin/systemctl"
        systemctl.parent.mkdir(exist_ok=True)
        asks = "show -p MainPID --value"
        systemctl.write_text(f"""#!/bin/sh
case "$*" in "{asks} fleet-consumer"|"{asks} gunicorn") echo {service.pid};; *) echo "asked: $*" >&2; exit 1;; esac
""")
        systemctl.chmod(0o755)
        if isinstance(tasks, str):
            tasks = [{"name": "The tasks under test", "ansible.builtin.include_tasks": str(VERIFY / tasks)}]
        play = tmp_path / "play.yml"
        play.write_text(json.dumps([{
            "hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks,
            "vars": {"switches": SWITCHES, "site_v_switch_services": ["fleet-consumer"], **variables}}]))
        env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "PATH": f"{systemctl.parent}:{os.environ['PATH']}",
               # ansible.cfg's become = True is for production: a test never escalates
               "ANSIBLE_BECOME": "False",
               "ANSIBLE_CONFIG": str(REPO / "ansible.cfg")}  # and not the one of whoever runs this
        r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-vvv", "-e",
                            json.dumps({"ansible_python_interpreter": sys.executable}), str(play)],
                           env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        out = r.stdout + r.stderr
        # As Ansible prints them: plain, or inside JSON. The play file's own values are never in the output either.
        for secret in ("now-two", "old-two", "now\\\"one", 'now"one'):
            assert secret not in out, "a community was printed"
        return r.returncode, out

    yield go
    for service in running:
        service.kill()
        service.communicate()


def test_a_service_with_all_settings_passes(verify):
    rc, out = verify(NOW)
    assert rc == 0, out


def test_a_service_without_any_is_named_with_what_it_lacks(verify):
    rc, out = verify({"PATH": "/usr/bin"})
    assert rc != 0
    assert ("fleet-consumer runs without FPGAS_SWITCH_COMMUNITY_1, FPGAS_SWITCH_COMMUNITY_2, FPGAS_SWITCHES_CONFIG"
            " (from /etc/fpgas/poe.env)") in out


@pytest.mark.parametrize("name", NOW)
def test_one_missing_setting_fails(verify, name):
    rc, out = verify({k: v for k, v in NOW.items() if k != name})
    assert rc != 0 and f"fleet-consumer runs without {name} (" in out


def test_a_service_that_still_has_an_old_community_fails(verify):
    rc, out = verify({**NOW, "FPGAS_SWITCH_COMMUNITY_2": "old-two"})
    assert rc != 0 and "not restarted since a change: fleet-consumer (FPGAS_SWITCH_COMMUNITY_2)" in out


def test_a_service_that_does_not_run_fails(verify, tmp_path):
    tasks = [{"name": "No process", "ansible.builtin.copy": {"dest": str(tmp_path / "bin/systemctl"), "mode": "0755",
                                                           "content": "#!/bin/sh\necho 0\n"}},
             {"name": "The tasks under test", "ansible.builtin.include_tasks": str(VERIFY / "switch_settings.yml")}]
    rc, _ = verify(NOW, tasks)
    assert rc != 0


def test_reading_the_netconsole_setting_prints_no_community(verify):
    """The other task that reads the running site's environment."""
    main = yaml.safe_load((VERIFY / "main.yml").read_text())
    tasks = [t for t in main if "site_v_gunicorn_environ" in json.dumps(t)]
    assert len(tasks) == 2
    rc, out = verify({**NOW, "FPGAS_NETCONSOLE_DIR": "/var/log/nc"}, tasks, netconsole_dir="/var/log/nc")
    assert rc == 0, out
    rc, _ = verify(NOW, tasks, netconsole_dir="/var/log/nc")
    assert rc != 0


def test_the_verify_play_finds_the_check(verify, tmp_path):
    """verify-server.yml takes the role's verify/main.yml by tasks_from, and a relative include in it is looked for from
    the role's tasks/. Run the include as main.yml has it, by that road, on a service that lacks a setting."""
    main = yaml.safe_load((VERIFY / "main.yml").read_text())
    (include,) = [t for t in main if "switch_settings.yml" in str(t.get("ansible.builtin.include_tasks"))]
    include["vars"]["site_v_switch_services"] = ["fleet-consumer"]  # the stand-in systemctl knows it
    role = tmp_path / "roles/site/tasks/verify"
    role.mkdir(parents=True)
    (role / "main.yml").write_text(json.dumps([include]))
    (role / "switch_settings.yml").write_text((VERIFY / "switch_settings.yml").read_text())
    by_role = [{"name": "Verify", "ansible.builtin.include_role": {"name": str(tmp_path / "roles/site"),
                                                                  "tasks_from": "verify/main.yml"}}]
    rc, out = verify(NOW, by_role, fleet_broker=True)
    assert rc == 0, out
    rc, out = verify({"PATH": "/usr/bin"}, by_role, fleet_broker=True)
    assert rc != 0 and "fleet-consumer runs without" in out


def test_every_service_that_reads_the_settings_is_checked():
    """A unit that starts to read poe.env is named in the list of the check, too."""
    (include,) = [t for t in yaml.safe_load((VERIFY / "main.yml").read_text())
                  if "switch_settings.yml" in str(t.get("ansible.builtin.include_tasks"))]
    templates = VERIFY.parents[1] / "templates"
    units = {f.name.split(".")[0].removesuffix("-poe") for f in templates.glob("*.j2")
             if "\nEnvironmentFile=/etc/fpgas/poe.env" in f.read_text()}
    assert set(include["vars"]["site_v_switch_services"]) == units
