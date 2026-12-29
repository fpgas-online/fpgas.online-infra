"""The Pi root makes lldpd announce the interface name, and verify-pi reads what lldpd sends (issue #268).

PORT_IDS are lldpd 1.0.16's own answers (Debian bookworm, 12 December 2026)
without and with the setting. The assert runs through ansible exactly as
verify-pi.yml writes it.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ONPI = REPO / "ansible/roles/onpi"
VERIFY_PI = REPO / "ansible/verify-pi.yml"
ASSERT = "Assert the uplink announces its name as the LLDP port id"
PORT_IDS = {
    "default": {"type": "mac", "value": "02:42:ac:11:00:05"},
    "ifname": {"type": "ifname", "value": "eth-uplink"},
}


def answer(*interfaces):
    """`lldpcli -f json0 show interfaces` for (name, port id) pairs."""
    return json.dumps({"lldp": [{"interface": [
        {"name": name, "status": [{"value": "RX and TX"}],
         "port": [{"id": [port_id], "descr": [{"value": name}]}], "ttl": [{"ttl": "120"}]}
        for name, port_id in interfaces]}]})


def run_assert(tmp_path, stdout):
    (play,) = [p for p in yaml.safe_load(VERIFY_PI.read_text()) if p["name"] == "Verify running Pi"]
    (task,) = [t for t in play["tasks"] if t.get("name") == ASSERT]
    assert "when" not in task
    playbook = tmp_path / "play.yml"
    playbook.write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False, "become": False,
        "vars": {"ansible_hostname": "pi-sw1-p1", "verify_pi_network": {"uplink": "eth-uplink"},
                 "verify_pi_lldp_interfaces": {"rc": 0, "stdout": stdout, "stderr": ""}},
        "tasks": [task]}]))
    return subprocess.run(["uv", "run", "ansible-playbook", "-i", "localhost,", str(playbook)], cwd=REPO,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          env={**os.environ, "ANSIBLE_BECOME": "false"})


def test_the_interface_name_passes(tmp_path):
    result = run_assert(tmp_path, answer(("eth0", PORT_IDS["default"]), ("eth-uplink", PORT_IDS["ifname"])))
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("stdout", [
    answer(("eth-uplink", PORT_IDS["default"])),  # the setting is not in force
    answer(("eth0", PORT_IDS["ifname"])),  # lldpd does not send on the uplink
    json.dumps({"lldp": [{}]}),
    "",
])
def test_anything_else_fails_with_the_reason(tmp_path, stdout):
    result = run_assert(tmp_path, stdout)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "lldpd announces" in result.stdout, result.stdout


def test_the_root_carries_the_setting():
    (task,) = yaml.safe_load((ONPI / "tasks/lldpd.yml").read_text())
    copy = task["ansible.builtin.copy"]
    assert copy["dest"] == "/etc/lldpd.d/fpgas-port-id.conf"  # lldpd reads *.conf there
    lines = (ONPI / "files" / copy["src"]).read_text().splitlines()
    assert [line for line in lines if not line.startswith("#")] == ["configure lldp portidsubtype ifname"]
    includes = [t.get("ansible.builtin.include_tasks") for t in yaml.safe_load((ONPI / "tasks/main.yml").read_text())]
    assert "lldpd.yml" in includes
