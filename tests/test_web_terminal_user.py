"""The web terminal runs as its own user, and its service connects only to the boards' ssh port.

roles/wssh runs webssh as the system user `wssh` on 127.0.0.1:8888 behind nginx. The firewall's output chain
sends every packet of that user to the chain `web_terminal`, which accepts answers on loopback (to nginx), refuses
anything else to the gateway itself, accepts the boards' port 22 and refuses the rest.

These tests fail if:
  - either form of the firewall template loses the jump, the jump is for another user or not the only one, or the
    chain's four rules change or change order (rendered with the test VM's and ps1's host variables),
  - the firewall role stops creating the user before it writes the rules (nft looks the name up, so a missing
    user makes the whole file invalid on a first run), or site.yml stops running the firewall before the web tier,
  - the unit stops running as that user, on loopback only, with its own limits, or comes back with a socket unit,
  - webssh is no longer pinned to the version the gateway runs,
  - the verify tasks stop checking the user, the listening address and the loaded chain.
"""

import importlib.util
import re
from pathlib import Path

import jinja2
import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ANSIBLE = REPO / "ansible"
FIREWALL = ANSIBLE / "roles/firewall"
WSSH = ANSIBLE / "roles/wssh"
USER = "wssh"
# What the firewall role's user task registers (firewall_web_terminal_user): the template writes the uid.
UID = 997


def _port_vlan_map():
    spec = importlib.util.spec_from_file_location("port_vlans", ANSIBLE / "filter_plugins/port_vlans.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.FilterModule().filters()["port_vlan_map"]


def _firewall_filters():
    spec = importlib.util.spec_from_file_location("firewall_networks", ANSIBLE / "filter_plugins/firewall_networks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.FilterModule().filters()


class _HostVarsLoader(yaml.SafeLoader):
    """Host variables as Ansible reads them, with vaulted values kept as their (unused) cipher text."""


_HostVarsLoader.add_constructor("!vault", lambda loader, node: loader.construct_scalar(node))


def _host_vars(path: Path) -> dict:
    return yaml.load(path.read_text(), Loader=_HostVarsLoader)


def _render(host_vars: Path, **more) -> str:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    env.filters["port_vlan_map"] = _port_vlan_map()
    env.filters.update(_firewall_filters())
    template = env.from_string((FIREWALL / "templates/nftables.conf.j2").read_text())
    group_vars = _host_vars(host_vars.parent.parent / "group_vars/all/all.yml")
    registered = {"firewall_web_terminal_user": {"name": USER, "uid": UID}}
    defaults = yaml.safe_load((FIREWALL / "defaults/main.yml").read_text())
    return template.render(ansible_managed="managed",
                           **(defaults | group_vars | _host_vars(host_vars) | registered | more))


PER_PORT = REPO / "tests/inventory/host_vars/test-vm.yml"
LEGACY = ANSIBLE / "inventory/host_vars/ps1.fpgas.online.yml"
# ps1's inventory does not set eth_local, which the legacy form needs for its masquerade rule.
LEGACY_MISSING = {"eth_local": "eth-local"}
# welland's own inventory, where the switch's management address is in eth-local's /24.
WELLAND = ANSIBLE / "inventory/host_vars/fpgas.online.yml"


def _chain(text: str, name: str) -> list[str]:
    """The rules of `chain <name> { ... }` in table inet filter, one per line, comments and blanks left out."""
    (body,) = re.findall(r"^\s*chain " + name + r" \{\n(.*?)^\s*\}", text, re.S | re.M)
    return [line.strip() for line in body.splitlines() if line.strip() and not line.strip().startswith("#")]


def _web_terminal_rules(boards: str) -> list[str]:
    return [
        'oif "lo" ct state established counter accept;',
        'oif "lo" counter goto web_terminal_refuse;',
        f"ip daddr {boards} tcp dport 22 counter accept;",
        "counter goto web_terminal_refuse;",
    ]


def _boards(host_vars: dict) -> list[str]:
    return [e["ip4"] for e in _port_vlan_map()(host_vars["switches"], host_vars["pib_network"],
                                                 host_vars["pib_network6_base"])]


def test_the_per_port_form_sends_the_web_terminal_user_to_its_chain():
    # The boards by address, from the same port_vlan_map as the DNAT and roles/pxe's per-port ranges.
    text = _render(PER_PORT)
    assert _chain(text, "output") == [
        "type filter hook output priority 0;",
        f"meta skuid {UID} jump web_terminal;",
    ]
    boards = _boards(_host_vars(PER_PORT))
    assert boards == ["10.21.1.1", "10.21.1.2"]
    assert _chain(text, "web_terminal") == _web_terminal_rules("{ " + ", ".join(boards) + " }")


def _accepted(text: str) -> set[str]:
    (line,) = [r for r in _chain(text, "web_terminal") if r.startswith("ip daddr ")]
    return {a.strip() for a in line.removeprefix("ip daddr {").split("}")[0].split(",")}


def test_the_per_port_form_accepts_every_board_and_nothing_on_eth_local():
    # welland: every board 10.21.<switch>.<port> is in the set; eth-local's own /24 (the switch's management
    # address, the pool roles/pxe gives an unconfigured port) is not.
    host_vars = _host_vars(WELLAND)
    accepted = _accepted(_render(WELLAND))
    assert accepted == set(_boards(host_vars))
    assert host_vars["switch"]["host"] == "10.21.0.200"
    assert not [a for a in accepted if a.startswith(f"{host_vars['pib_network']}.0.")]


def test_the_legacy_form_names_the_boards_not_the_network():
    # ps1's network is flat with its switch in it (switch.host): the chain names the boards, by the same
    # address the legacy form's DNAT and roles/pxe's dhcp-host lines give each of them (pib_network.100+port).
    host_vars = _host_vars(LEGACY)
    boards = ", ".join(f"{host_vars['pib_network']}.{100 + pi['port']}" for pi in host_vars["switch"]["nos"])
    text = _render(LEGACY, **LEGACY_MISSING)
    assert _chain(text, "output") == [
        "type filter hook output priority 0;",
        f"meta skuid {UID} jump web_terminal;",
    ]
    assert _chain(text, "web_terminal") == _web_terminal_rules("{ " + boards + " }")
    assert host_vars["switch"]["host"] not in boards


@pytest.mark.parametrize("host_vars", [PER_PORT, LEGACY], ids=["per-port", "legacy"])
def test_the_jump_is_for_the_web_terminal_user_only(host_vars):
    text = _render(host_vars, **(LEGACY_MISSING if host_vars == LEGACY else {}))
    assert re.findall(r"skuid .*", text) == [f"skuid {UID} jump web_terminal;"]
    assert text.count("jump web_terminal") == 1
    assert text.count("chain web_terminal {") == 1


def _tasks(path: Path) -> list[dict]:
    return yaml.safe_load(path.read_text())


@pytest.mark.parametrize("host_vars", [PER_PORT, LEGACY], ids=["per-port", "legacy"])
def test_a_refused_connection_gets_a_tcp_reset_and_anything_else_an_icmp_error(host_vars):
    text = _render(host_vars, **(LEGACY_MISSING if host_vars == LEGACY else {}))
    assert _chain(text, "web_terminal_refuse") == [
        "meta l4proto tcp reject with tcp reset;",
        "reject;",
    ]


def test_the_firewall_role_creates_the_user_before_it_writes_the_rules():
    tasks = _tasks(FIREWALL / "tasks/main.yml")
    names = [t["name"] for t in tasks]
    group_task = tasks[names.index("Create the web terminal's group")]
    assert group_task["ansible.builtin.group"] == {"name": USER, "system": True}
    user_task = tasks[names.index("Create the web terminal's user")]
    assert user_task["ansible.builtin.user"] == {
        "name": USER, "group": USER, "system": True, "shell": "/usr/sbin/nologin", "create_home": False,
        "home": "/nonexistent",
    }
    # The template writes the uid this registers, so the ruleset needs no name lookup when it loads.
    assert user_task["register"] == "firewall_web_terminal_user"
    assert "skuid {{ firewall_web_terminal_user.uid }} jump web_terminal" in \
        (FIREWALL / "templates/nftables.conf.j2").read_text()
    assert (names.index("Create the web terminal's group") < names.index("Create the web terminal's user")
            < names.index("Write nftables rules"))


def test_site_yml_runs_the_firewall_before_the_web_tier():
    plays = yaml.safe_load((ANSIBLE / "site.yml").read_text())
    firewall = next(i for i, p in enumerate(plays) if "firewall" in p.get("roles", []))
    web = next(i for i, p in enumerate(plays) if p.get("import_playbook") == "web.yml")
    assert firewall < web


def test_the_wssh_role_uses_the_user_and_does_not_create_it():
    tasks = _tasks(WSSH / "tasks/main.yml")
    assert not [t for t in tasks if "ansible.builtin.user" in t], "the firewall role owns the user"
    names = [t["name"] for t in tasks]
    check = tasks[names.index("Check the web terminal's user exists")]
    assert check["ansible.builtin.getent"] == {"database": "passwd", "key": USER, "fail_key": True}
    assert names.index("Check the web terminal's user exists") < names.index("Write the wssh service unit")


def _unit() -> dict[str, list[str]]:
    """The unit's settings, continuation lines joined: key -> every value it is given."""
    settings: dict[str, list[str]] = {}
    for line in (WSSH / "templates/wssh.service.j2").read_text().replace("\\\n", " ").splitlines():
        if "=" in line and not line.startswith(("#", "[")):
            key, value = line.split("=", 1)
            settings.setdefault(key.strip(), []).append(" ".join(value.split()))
    return settings


def test_the_service_runs_as_its_own_user_on_loopback_with_its_own_limits():
    unit = _unit()
    assert unit["User"] == [USER]
    assert unit["Group"] == [USER]
    (exec_start,) = unit["ExecStart"]
    assert exec_start.split() == [
        "/usr/local/venv/wssh/bin/wssh", "--address=127.0.0.1", "--port=8888", "--xheaders=True", "--fbidhttp=False",
    ]
    for key, value in {
        "NoNewPrivileges": "yes", "ProtectSystem": "strict", "ProtectHome": "yes", "PrivateTmp": "yes",
        "CapabilityBoundingSet": "", "AmbientCapabilities": "",
    }.items():
        assert unit[key] == [value], key
    assert "Requires" not in unit
    assert "wssh.socket" not in (WSSH / "templates/wssh.service.j2").read_text()


def test_nginx_still_proxies_to_the_address_the_service_listens_on():
    assert "proxy_pass http://127.0.0.1:8888;" in (WSSH / "files/etc/nginx/includes/wssh.conf").read_text()


def test_there_is_no_socket_unit_and_the_old_one_is_removed():
    assert not (WSSH / "files/etc/systemd/system/wssh.socket").exists()
    text = "\n".join(yaml.safe_dump(t) for t in _tasks(WSSH / "tasks/main.yml"))
    assert "wssh.socket" in text, "a gateway that has the old socket unit must lose it"
    tasks = _tasks(WSSH / "tasks/main.yml")
    names = [t["name"] for t in tasks]
    removal = tasks[names.index("Remove the old wssh socket unit")]
    assert removal["ansible.builtin.file"] == {"path": "/etc/systemd/system/wssh.socket", "state": "absent"}
    enable = tasks[names.index("Enable and start the wssh service")]
    assert enable["ansible.builtin.systemd"] == {
        "name": "wssh.service", "daemon_reload": True, "enabled": True, "state": "started",
    }
    assert names.index("Remove the old wssh socket unit") < names.index("Enable and start the wssh service")


def test_the_handler_restarts_the_service():
    handlers = _tasks(WSSH / "handlers/main.yml")
    (restart,) = [h for h in handlers if h["name"] == "Restart wssh"]
    assert restart["ansible.builtin.systemd"] == {"name": "wssh.service", "state": "restarted", "daemon_reload": True}


def test_webssh_is_pinned_to_the_version_the_gateway_runs():
    tasks = _tasks(WSSH / "tasks/main.yml")
    (pip,) = [t for t in tasks if "ansible.builtin.pip" in t]
    assert pip["ansible.builtin.pip"]["name"] == ["webssh==1.6.3"]
    assert "Restart wssh" in pip["notify"]


def test_the_wssh_verify_checks_the_user_and_the_listening_address():
    text = (WSSH / "tasks/verify/main.yml").read_text()
    names = [t["name"] for t in _tasks(WSSH / "tasks/verify/main.yml")]
    for name in (
        "Assert the wssh service runs as the web terminal's user",
        "Assert the wssh service listens on loopback only",
        "Assert the old wssh socket unit is gone",
    ):
        assert name in names
    assert "ss -Hltn" in text


def test_the_firewall_verify_checks_the_loaded_chain():
    text = (FIREWALL / "tasks/verify/main.yml").read_text()
    names = [t["name"] for t in _tasks(FIREWALL / "tasks/verify/main.yml")]
    assert "nft list chain inet filter output" in text
    assert "nft list chain inet filter web_terminal" in text
    assert "Assert the output chain sends the web terminal's user to its chain" in names
    assert "Assert the web terminal's chain holds its four rules in order" in names
