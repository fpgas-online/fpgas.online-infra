"""roles/switch_vlans: no run shows a switch's SNMP write community, and a failure still says what went wrong (#365).

The role's own tasks run here with -vvv and a stand-in for fpgas-switch-setup. It records the community it was given,
and whether any process on the machine has one on its command line while it runs.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
ONE, TWO = " made$up 'one'\\x ", 'made"up=two'
SWITCHES = [{"index": 1, "mgmt_host": "192.0.2.1", "snmp_rw_community": ONE},
            {"index": 2, "mgmt_host": "192.0.2.2", "snmp_rw_community": TWO}]
TOOL = '''#!{python}
import json, os, pathlib, sys
given = os.environ.get("FPGAS_SWITCH_COMMUNITY", "")
switch = sys.argv[sys.argv.index("--switch") + 1]
shown = []
for p in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
    try:
        text = p.read_bytes().decode(errors="replace")
    except OSError:
        continue
    shown += [text for part in ("made$up", 'made"up') if part in text]
(pathlib.Path({here!r}) / f"switch{{switch}}.json").write_text(json.dumps([given, sys.argv[1:], shown]))
if switch in {fails!r}:
    sys.exit(f"snmpset -c {{given}} {{switch}}: Timeout: No Response")
if switch in {changes!r}:
    print("set_pvid 5 2105")
'''


@pytest.fixture
def converge(tmp_path):
    def go(fails=(), changes=(), **variables):
        tool = tmp_path / "venv/bin/fpgas-switch-setup"
        tool.parent.mkdir(parents=True, exist_ok=True)
        tool.write_text(TOOL.format(python=sys.executable, here=str(tmp_path), fails=fails, changes=changes))
        tool.chmod(0o755)
        tasks = yaml.safe_load((REPO / "ansible/roles/switch_vlans/tasks/main.yml").read_text())
        first = next(i for i, t in enumerate(tasks) if t["name"] == "Assert every switch has a write community")
        play = tmp_path / "play.yml"
        play.write_text(json.dumps([{
            "hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks[first:],
            "vars": {"switches": SWITCHES, "switch_vlans_cli_venv": str(tmp_path / "venv"), **variables}}]))
        env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_CONFIG": str(REPO / "ansible.cfg"),
               # ansible.cfg's become = True is for production: a test never escalates
               "ANSIBLE_BECOME": "False"}
        r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-vvv", "-e",
                            json.dumps({"ansible_python_interpreter": sys.executable}), str(play)],
                           env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
        out = r.stdout + r.stderr
        # Parts no quoting changes, so a community in any form is found.
        for part in ("made$up", "made\\$up", 'made"up', 'made\\"up', "up=two"):
            assert part not in out, "a community was printed"
        calls = {int(f.stem[-1]): json.loads(f.read_text()) for f in tmp_path.glob("switch*.json")}
        assert not [c for c in calls.values() if c[2]], "a community was on a command line"
        return r.returncode, out, calls

    return go


def test_each_switch_is_set_up_with_its_own_community(converge):
    rc, out, calls = converge()
    assert rc == 0, out
    assert {n: c[0] for n, c in calls.items()} == {1: ONE, 2: TWO}
    assert calls[2][1] == ["--config", "/etc/fpgas/switches.yml", "--switch", "2", "--apply"]
    assert "changed=0" in out


def test_what_the_tool_changed_counts_as_a_change(converge):
    rc, out, _ = converge(changes=("2",))
    assert rc == 0 and "changed=1" in out


def test_a_failure_names_the_switch_and_the_tools_error_without_the_community(converge):
    rc, out, calls = converge(fails=("2",))
    assert rc != 0 and set(calls) == {1, 2}
    assert "switch 2 (192.0.2.2)" in out and "Timeout: No Response" in out
    assert "switch 1 (192.0.2.1): " not in out


@pytest.mark.parametrize("without", [{}, {"snmp_rw_community": ""}])
def test_a_switch_without_a_community_is_named_and_no_switch_is_touched(converge, without):
    rc, out, calls = converge(switches=[SWITCHES[0], {"index": 2, "mgmt_host": "192.0.2.2", **without}])
    assert rc != 0 and calls == {} and "switches without snmp_rw_community: 2" in out


def test_a_host_that_does_not_manage_its_switches_runs_nothing(converge):
    rc, out, calls = converge(switches_manage=False)
    assert rc == 0 and calls == {}, out
