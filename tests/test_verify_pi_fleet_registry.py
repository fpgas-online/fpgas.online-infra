"""verify-pi reads a Pi's registration from the site's registry contract, /fleet/registry.json (issue #297).

The decision is filter_plugins/fleet_registry.py's: these tests give it registry answers for each case, and run the
two tasks of verify-pi.yml as it writes them, the read answered without a site.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ANSIBLE = REPO / "ansible"
VERIFY_PI = ANSIBLE / "verify-pi.yml"
sys.path.insert(0, str(ANSIBLE / "filter_plugins"))
from fleet_registry import fleet_registry_faults  # noqa: E402

(PLAY,) = [p for p in yaml.safe_load(VERIFY_PI.read_text()) if p["name"] == "Verify running Pi"]
FRESH = PLAY["vars"]["verify_pi_registry_fresh_s"]

SERIAL, BOOT = "10000000abcdef01", "0d7c3b6c2b4b4ad5a1c2f0e9d8c7b6a5"
GENERATED = "2026-12-30T01:00:00.123456+00:00"
PI = [SERIAL, BOOT, "active"]


def machine(serial=SERIAL, boot_id=BOOT, current_boot=True, last_seen="2026-12-30T00:59:30.000001+00:00",
            network="record"):
    entry = {"serial": serial, "hostname": "pi-sw1-p1", "last_seen": last_seen}
    entry["network"] = (None if network is None else
                        {"state": "routable", "boot_id": boot_id, "current_boot": current_boot, "error": None})
    return entry


def answer(*machines, status=200, generated_at=GENERATED, content=None):
    document = {"site": "test", "machines": list(machines)}
    if generated_at is not None:
        document["generated_at"] = generated_at
    return {"status": status, "msg": "OK (unknown bytes)" if status == 200 else "Status code was 502",
            "content": json.dumps(document) if content is None else content}


def fault(reply, pi=PI):
    return fleet_registry_faults(reply, [pi], FRESH)[0]


def test_a_pi_registered_from_this_boot_and_heard_just_now_passes():
    assert fault(answer(machine(), machine(serial="10000000ffffffff", boot_id="x" * 32))) == ""


def test_a_pi_heard_ten_minutes_before_the_registry_fails():
    # The page's "online" stays true until the offline will reaches the site; this does not wait for it.
    why = fault(answer(machine(last_seen="2026-12-30T00:50:00+00:00")))
    assert f"600 s before the registry was made at {GENERATED}: more than {FRESH} s" in why


def test_the_freshness_bound_is_the_play_variable():
    edge = "2026-12-30T00:57:30.123456+00:00"  # exactly FRESH (150) seconds before GENERATED
    assert FRESH == 150
    assert fault(answer(machine(last_seen=edge))) == ""
    assert "151 s" in fault(answer(machine(last_seen="2026-12-30T00:57:29.123456+00:00")))


def test_a_pi_registered_from_a_previous_boot_fails():
    why = fault(answer(machine(boot_id="1" * 32, current_boot=True)))
    assert f"registered from boot {'1' * 32}, not this boot ({BOOT})" in why


def test_a_pi_with_no_record_of_this_boot_fails_and_says_so():
    why = fault(answer(machine(boot_id="1" * 32, current_boot=False)))
    assert f"no network-state record of this boot ({BOOT})" in why


def test_a_record_of_this_boot_but_a_registration_of_another_fails():
    why = fault(answer(machine(current_boot=False)))
    assert "registered from another boot" in why


def test_a_pi_with_no_network_record_at_all_fails():
    assert "holds no network-state record" in fault(answer(machine(network=None)))


@pytest.mark.parametrize("entries, count", [((), 0), ((machine(), machine()), 2)])
def test_a_serial_listed_other_than_once_fails(entries, count):
    assert f"lists {count} machines with serial {SERIAL}, not one" in fault(answer(*entries))


def test_a_pi_never_heard_fails():
    assert "gives no time when" in fault(answer(machine(last_seen=None)))


@pytest.mark.parametrize("reply, says", [
    (answer(machine(), status=502), "answered 502: Status code was 502"),
    ({"status": -1, "msg": "Connection failure: timed out", "content": ""}, "answered -1: Connection failure"),
    (answer(content="<html>Server Error</html>"), "is not the registry contract"),
    (answer(content='{"machines": {}}'), "is not the registry contract"),
    (answer(machine(), generated_at=None), "is not the registry contract"),
    (answer(machine(), generated_at="yesterday"), "is not the registry contract"),
    (answer(machine(), generated_at="2026-12-30T01:00:00"), "is not the registry contract"),  # no offset
    (None, "was not read"),
])
def test_an_answer_that_is_not_the_registry_fails_every_pi(reply, says):
    faults = fleet_registry_faults(reply, [PI, ["10000000ffffffff", BOOT, "active"]], FRESH)
    assert len(faults) == 2 and all(says in f for f in faults), faults


def test_a_bad_answer_is_shown_as_printable_ascii_only():
    why = fault(answer(content="\x1b[2Jnot json\u202e" + "x" * 500))
    assert "\x1b" not in why and "\u202e" not in why and "?[2Jnot json?" in why
    assert why.endswith("x" * 10) and len(why) < 400


def test_no_failure_text_carries_a_jinja_opener():
    why = fault(answer(content="{{ 7*7 }} {% if 1 %}x{% endif %} {# c #} {\"a\": {\"b\": 1}}"))
    assert "{{" not in why and "{%" not in why and "{#" not in why
    assert "{ { 7*7 }}" in why and '{"a": {"b": 1}}' in why  # JSON stays as it was


def test_the_comment_names_its_sources_and_copies_no_value_of_theirs():
    text = VERIFY_PI.read_text()
    comment = text.split("    verify_pi_registry_fresh_s:")[0].rsplit("\n\n", 1)[-1].split("verify_pi_server: >-")[-1]
    assert "BEAT_SECONDS" in comment and "fleet-scripts/fleet_agent.py" in comment
    assert not any(n in comment for n in ("60", "90", "1.5"))


# --- the tasks, as verify-pi.yml writes them ---------------------------------

TASKS = ["Read the site's fleet registry for every Pi of this run",
         "Assert the site's fleet registry has this Pi registered from this boot"]


def _task(name: str) -> dict:
    (task,) = [t for t in PLAY["tasks"] if t.get("name") == name]
    return dict(task)


def _run(tmp_path: Path, reply: dict) -> tuple[int, str]:
    read, check = (_task(n) for n in TASKS)
    # The read, without a site: the registry answer as uri would give it, at once.
    del read["ansible.builtin.uri"]
    read["ansible.builtin.set_fact"] = {"verify_pi_registry_reply": reply}
    for key in ("delegate_to", "become", "until", "retries", "delay", "failed_when", "register", "vars"):
        read.pop(key)
    check["vars"]["verify_pi_registry"] = "{{ verify_pi_registry_reply }}"
    playbook = tmp_path / "play.yml"
    playbook.write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False,
        "vars": {"verify_pi_fleet": True, "verify_pi_registry_fresh_s": FRESH,
                 "verify_pi_identity": {"stdout_lines": PI}},
        "tasks": [read, check],
    }]))
    (tmp_path / "ansible.cfg").write_text(f"[defaults]\nfilter_plugins = {ANSIBLE / 'filter_plugins'}\n")
    env = dict(os.environ, ANSIBLE_CONFIG=str(tmp_path / "ansible.cfg"), ANSIBLE_NOCOLOR="1",
               ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default", ANSIBLE_LOCALHOST_WARNING="False",
               ANSIBLE_INVENTORY_UNPARSED_WARNING="False")
    result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(playbook)], env=env, cwd=tmp_path,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def test_the_assert_passes_a_registered_pi(tmp_path):
    rc, output = _run(tmp_path, answer(machine()))
    assert rc == 0, output


def test_the_assert_fails_a_pi_from_a_previous_boot_with_its_reason(tmp_path):
    rc, output = _run(tmp_path, answer(machine(boot_id="1" * 32)))
    assert rc != 0 and "not this boot" in output, output


def test_the_read_asks_for_the_contract_once_per_run_with_a_timeout():
    read = _task(TASKS[0])
    assert read["ansible.builtin.uri"]["url"] == "http://localhost/fleet/registry.json"
    assert read["run_once"] is True and read["ansible.builtin.uri"]["timeout"] > 0
    assert read["failed_when"] is False  # judged per Pi by the assert, with its own text


OTHER = ["10000000ffffffff", "1" * 32, "active"]


def _read_for_two_pis(tmp_path: Path, body: str) -> tuple[str, str]:
    """The read as verify-pi.yml writes it (only the socket, the gateway and sudo left out), against a local web
    server serving body as /fleet/registry.json, for the Pis PI and OTHER, with one retry: (ansible's output, the
    server's log)."""
    site = tmp_path / "site" / "fleet"
    site.mkdir(parents=True)
    (site / "registry.json").write_text(body)
    server = subprocess.Popen([sys.executable, "-u", "-m", "http.server", "--bind", "127.0.0.1", "0"],
                              cwd=tmp_path / "site", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        port = server.stdout.readline().split("port ")[1].split(" ")[0]
        read, check = (_task(n) for n in TASKS)
        uri = dict(read["ansible.builtin.uri"], url=f"http://127.0.0.1:{port}/fleet/registry.json")
        del uri["unix_socket"], uri["headers"]
        read["ansible.builtin.uri"] = uri
        for key in ("delegate_to", "become"):
            read.pop(key)
        read.update(retries=1, delay=0)
        (tmp_path / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "all", "connection": "local", "gather_facts": False,
            "vars": {"verify_pi_fleet": True, "verify_pi_registry_fresh_s": FRESH},
            "tasks": [read, check],
        }]))
        (tmp_path / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": {
            "pi-a": {"verify_pi_identity": {"stdout_lines": PI}, "ansible_python_interpreter": sys.executable},
            "pi-b": {"verify_pi_identity": {"stdout_lines": OTHER}, "ansible_python_interpreter": sys.executable},
        }}}))
        (tmp_path / "ansible.cfg").write_text(f"[defaults]\nfilter_plugins = {ANSIBLE / 'filter_plugins'}\n")
        env = dict(os.environ, ANSIBLE_CONFIG=str(tmp_path / "ansible.cfg"), ANSIBLE_NOCOLOR="1",
                   ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default")
        result = subprocess.run(["ansible-playbook", "-i", str(tmp_path / "hosts.yml"), str(tmp_path / "play.yml")],
                                env=env, cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=300)
    finally:
        server.terminate()
        log = server.communicate()[0]
    return result.stdout + result.stderr, log


def test_a_web_answer_that_looks_like_a_template_is_not_rendered(tmp_path):
    output, _ = _read_for_two_pis(tmp_path, "{{ 7*7 }} {{ lookup('env', 'HOME') }}")
    assert "is not the registry contract" in output, output
    (shown,) = {line for line in output.splitlines() if '"msg": "the site' in line}  # both Pis: the same text
    assert shown.endswith(""": { { 7*7 }} { { lookup('env', 'HOME') }}\""""), output


def test_one_read_judges_every_pi_of_the_run(tmp_path):
    """The read as verify-pi.yml writes it (only the socket, the gateway and sudo left out), against a local web
    server, for two Pis: one registered, one registered from a previous boot. The read runs once, tries until its
    retries run out because one Pi never passes, and each Pi gets its own verdict."""
    output, log = _read_for_two_pis(
        tmp_path, answer(machine(), machine(serial=OTHER[0], boot_id="2" * 32))["content"])
    assert log.count("GET /fleet/registry.json") == 2, log  # once per try (1 retry), not once per Pi
    assert "FAILED - RETRYING" in output, output
    recap = output.split("PLAY RECAP")[1]
    assert "pi-a" in recap and "failed=0" in recap.split("pi-a")[1].split("\n")[0], output
    assert "failed=1" in recap.split("pi-b")[1].split("\n")[0], output
    assert f"registered from boot {'2' * 32}, not this boot ({'1' * 32})" in output, output


AFTER = ["Read the fleet agent's state again, after the registry read",
         "Assert the fleet agent is still active after the registry read"]


def test_the_agent_is_asked_again_on_the_pi_after_the_registry_read():
    names = [t.get("name") for t in PLAY["tasks"]]
    read, check = (names.index(n) for n in TASKS)
    again, still = (names.index(n) for n in AFTER)
    assert names.index("Assert the fleet agent is active") < read < check < again < still
    task = _task(AFTER[0])
    assert task["ansible.builtin.command"]["argv"] == ["systemctl", "is-active", "fpgas-fleet-agent.service"]
    assert "delegate_to" not in task and "run_once" not in task  # on each Pi, not on the server


@pytest.mark.parametrize("state, fails", [("active", False), ("inactive", True), ("failed", True), ("", True)])
def test_an_agent_that_stopped_after_the_collection_fails_with_its_own_text(tmp_path, state, fails):
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False,
        "vars": {"verify_pi_fleet": True, "verify_pi_fleet_agent_after": {"stdout": state}},
        "tasks": [_task(AFTER[1])],
    }]))
    result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(tmp_path / "play.yml")],
                            env=dict(os.environ, ANSIBLE_NOCOLOR="1"), cwd=tmp_path, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=300)
    output = result.stdout + result.stderr
    assert (result.returncode != 0) == fails, output
    if fails:
        assert ("the fleet agent stopped between the collection and the registry read"
                f" (systemctl is-active: {state})") in output, output


def test_no_task_reads_the_page_markup_any_more():
    assert "badge online" not in VERIFY_PI.read_text()
