"""roles/fleet_watchdog's templates, rendered: the VM test's host has no `switches:`, so the role does not run there."""

import base64
import configparser
import pathlib
import sys

import jinja2
import yaml

REPO = pathlib.Path(__file__).parent.parent
ROLE = REPO / "ansible/roles/fleet_watchdog"
sys.path.insert(0, str(REPO / "ansible/filter_plugins"))
import port_vlans  # noqa: E402

VARS = {
    "ansible_managed": "managed",
    "user_name": "web",
    "pib_network": "10.21",
    "pib_network6_base": "2001:db8:1:21",
    "switches": [{"index": 1, "access_ports": 3}, {"index": 2, "access_ports": 2}],
    "__fleet_watchdog_host_key": {"content": base64.b64encode(b"ssh-ed25519 AAAAkey root@build\n").decode()},
    "nfs_root": "/srv/nfs/rpi/bookworm",
    **yaml.safe_load((ROLE / "defaults/main.yml").read_text()),
}


def render(name, **more):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
    env.filters.update(port_vlans.FilterModule().filters())
    env.filters["b64decode"] = lambda s: base64.b64decode(s).decode()
    return env.from_string((ROLE / "templates" / name).read_text()).render({**VARS, **more})


def test_known_hosts_has_every_board_port_with_the_roots_key():
    lines = [line for line in render("known_hosts.j2").splitlines() if not line.startswith("#")]
    ports = ["10.21.1.1", "10.21.1.2", "10.21.1.3", "10.21.2.1", "10.21.2.2"]
    assert lines == [f"{ip} ssh-ed25519 AAAAkey" for ip in ports]


def test_the_configuration_names_the_files_the_gateway_has():
    config = yaml.safe_load(render("watchdog.yml.j2"))
    assert config == {
        "switches_config": "/etc/fpgas/switches.yml",
        "pib_network": "10.21",
        "ssh_key": "/home/web/.ssh/id_rsa",
        "known_hosts": "/etc/fpgas/watchdog_known_hosts",
        "state_dir": "/var/lib/fleet-watchdog",
        "nfs_root": "/srv/nfs/rpi/bookworm/root",
        "max_recovery_attempts": 5,
    }


def test_the_setup_port_of_every_switch_is_left_alone():
    config = yaml.safe_load(render("watchdog.yml.j2", setup_port=1))
    assert config["exclude"] == {1: [1], 2: [1]}


def test_a_change_of_the_switches_files_or_of_a_package_changes_the_file_that_restarts_the_service():
    def inputs(env="aa", switches="bb", commit="1111", library="0.1.post34"):
        files = [("/etc/fpgas/poe.env", env), ("/etc/fpgas/switches.yml", switches)]
        results = [{"item": path, "stat": {"checksum": checksum}} for path, checksum in files]
        program = f"fpgas-online-poe @ git+https://github.com/fpgas-online/fpgas.online-poe.git@{commit}"
        freeze = f"{program}\npython-netgear-switch-library=={library}"
        read = {"__fleet_watchdog_inputs": {"results": results}, "__fleet_watchdog_packages": {"stdout": freeze}}
        return render("watchdog_inputs.j2", **read)

    assert inputs() == inputs()
    assert len({inputs(), inputs(env="ab"), inputs(switches="bc"), inputs(commit="2222"), inputs(library="0.1.post35")}) == 5


def test_the_root_is_the_one_nfsroot_generation_publishes():
    # the lock and the marker this service waits for are written there
    for name in ("begin.yml", "end.yml"):
        tasks = (REPO / "ansible/roles/nfsroot_generation/tasks" / name).read_text()
        assert "{{ nfs_root }}/root" in tasks, name
    assert (ROLE / "templates/watchdog.yml.j2").read_text().count("nfs_root: {{ nfs_root }}/root\n") == 1


def test_the_unit_runs_as_the_server_account_and_keeps_its_state_where_the_configuration_says():
    unit = configparser.ConfigParser(strict=False, interpolation=None)
    unit.optionxform = str
    unit.read_string(render("fleet-watchdog.service.j2"))
    service = unit["Service"]
    assert service["User"] == "web"
    assert service["EnvironmentFile"] == "/etc/fpgas/poe.env"
    assert service["ExecStart"] == "/opt/fpgas-switch/venv/bin/fpgas-fleet-watchdog --config /etc/fpgas/watchdog.yml"
    config = yaml.safe_load(render("watchdog.yml.j2"))
    assert config["state_dir"] == "/var/lib/" + service["StateDirectory"]
    # ProtectHome=read-only, not true: the ssh key is in the account's home
    assert config["ssh_key"].startswith("/home/") and service["ProtectHome"] == "read-only"


def test_it_is_off_unless_a_site_turns_it_on():
    assert VARS["fleet_watchdog_enabled"] is False


def test_the_venv_is_the_one_switch_vlans_installs_into():
    defaults = yaml.safe_load((REPO / "ansible/roles/switch_vlans/defaults/main.yml").read_text())
    assert VARS["fleet_watchdog_venv"] == defaults["switch_vlans_cli_venv"]


def test_a_board_that_does_not_answer_gets_five_power_cycles_before_it_is_given_up():
    # A Pi 3B+ of revision 1.4 hangs in its boot firmware at a restart, and on a cold boot, and a power cycle brings it
    # back only some of the time (nfsroot-watchdog issue 15). The service's own cap of 3 leaves about one root deploy in
    # ten with a board a person has to bring back; 5 leaves about one in seventy.
    assert VARS["fleet_watchdog_max_recovery_attempts"] == 5
    assert yaml.safe_load(render("watchdog.yml.j2"))["max_recovery_attempts"] == 5


def test_a_site_can_set_its_own_cap():
    config = yaml.safe_load(render("watchdog.yml.j2", fleet_watchdog_max_recovery_attempts=3))
    assert config["max_recovery_attempts"] == 3
