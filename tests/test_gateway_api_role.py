"""roles/gateway_api with the sites' own inventories, its files read by the service's own code."""

import configparser
import hashlib
import json
import os
import pathlib
import re
import subprocess

import jinja2
import pytest
import yaml

REPO = pathlib.Path(__file__).parent.parent
ROLE = REPO / "ansible/roles/gateway_api"
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
# A branch of the service, when it and the role change together.
PACKAGE = os.environ.get("FPGAS_GW_PACKAGE", DEFAULTS["gateway_api_package"])

TOKEN = "t" * 43
OTHER = "-_" + "o" * 41
ON = {
    "gateway_api_enabled": True,
    "gateway_api_tokens": [
        {"name": "web", "token": TOKEN, "rights": ["read", "power", "upload"]},
        {"name": "status-page", "token": OTHER, "rights": ["read"]},
    ],
}
# What a test must not or cannot read: the vault, and a login to the host.
LOCAL = {
    "ansible_connection": "local",
    "ansible_become": False,
    "ansible_python_interpreter": "{{ ansible_playbook_python }}",
    "vault_switch1_snmp_rw_community": "one",
    "vault_switch2_snmp_rw_community": 'two"\\',
}


def play(tmp_path, host, tasks, inventory="ansible/inventory", **variables):
    """Run `tasks` as the host of an inventory; the completed process."""
    book = tmp_path / "book.yml"
    roles = {"roles_path": str(REPO / "ansible/roles")}
    book.write_text(yaml.safe_dump([{"hosts": host, "gather_facts": False, "tasks": tasks}]))
    return subprocess.run(
        ["ansible-playbook", "-i", str(REPO / inventory), "-e", json.dumps(LOCAL | ON | variables), str(book)],
        cwd=REPO, capture_output=True, text=True,
        env=os.environ | {"ANSIBLE_ROLES_PATH": roles["roles_path"], "ANSIBLE_NOCOLOR": "1",
                          "ANSIBLE_FILTER_PLUGINS": str(REPO / "ansible/filter_plugins")})


def include(tasks_from):
    return {"ansible.builtin.include_role": {"name": "gateway_api", "tasks_from": tasks_from}}


def rendered(tmp_path, host="fpgas.online", inventory="ansible/inventory", **variables):
    """The role's files as ansible renders them for a host, in tmp_path."""
    def to(name, template):
        return {"ansible.builtin.template": {"src": str(REPO / "ansible/roles" / template), "dest": str(tmp_path / name)}}

    tasks = [{"ansible.builtin.include_vars": str(ROLE / "defaults/main.yml")},
             {"ansible.builtin.set_fact": ON | variables}, include("check.yml"),
             to("gw.yaml", "gateway_api/templates/gw.yaml.j2"), to("gw.env", "gateway_api/templates/gw.env.j2"),
             to("switches.yml", "switch_vlans/templates/switches.yml.j2")]
    done = play(tmp_path, host, tasks, inventory, **variables)
    assert done.returncode == 0, done.stdout + done.stderr
    return tmp_path


def read(directory):
    """What the service itself reads in the rendered files."""
    done = subprocess.run(["uv", "run", "--no-project", "--with", PACKAGE, "python", str(REPO / "tests/read_gw_yaml.py"),
                           str(directory)], cwd=directory, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout)


@pytest.mark.parametrize("host, inventory, switches", [
    ("fpgas.online", "ansible/inventory", [1, 2]),
    ("test-vm", "tests/inventory", [1]),
])
def test_the_service_reads_what_the_role_writes_from_a_sites_inventory(tmp_path, host, inventory, switches):
    files = rendered(tmp_path, host, inventory)
    setup_port = {"fpgas.online": 1, "test-vm": 2}[host]
    assert read(files) == {
        "port": 8090,
        "board_network": "10.21",
        "never_switch": [[switch, setup_port] for switch in switches],
        "lease_release": True,
        "tokens": {"web": hashlib.sha256(TOKEN.encode()).hexdigest(),
                   "status-page": hashlib.sha256(OTHER.encode()).hexdigest()},
        "power": ["web"],
        "upload": ["web"],
        "uploads": None,
    }
    assert TOKEN not in (files / "gw.yaml").read_text() + (files / "gw.env").read_text()


@pytest.fixture(scope="module")
def key(tmp_path_factory):
    path = tmp_path_factory.mktemp("key") / "board-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    return path


def test_the_service_reads_its_key_to_the_boards_and_their_host_key(tmp_path, key):
    """Both files as the role's own tasks write them, in another place."""
    (tmp_path / "root/etc/ssh").mkdir(parents=True)
    (tmp_path / "root/etc/ssh/ssh_host_ed25519_key.pub").write_text(key.with_suffix(".pub").read_text())
    writes = tasks("uploads.yml")
    for task in writes[1:]:
        (module,) = [m for m in ("ansible.builtin.template", "ansible.builtin.copy") if m in task]
        task[module] = {k: v for k, v in task[module].items() if k not in ("owner", "group")}
        task[module]["dest"] = str(tmp_path / pathlib.Path(task[module]["dest"]).name)
    writes[1]["ansible.builtin.template"]["src"] = str(ROLE / "templates/boards-known-hosts.j2")
    private = key.read_text()
    done = play(tmp_path, "fpgas.online", writes, nfs_root=str(tmp_path), gateway_api_upload_key=private + "\n\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert private.splitlines()[1] not in done.stdout
    uploads = read(rendered(tmp_path, gateway_api_upload_key=private))["uploads"]
    host_key = key.with_suffix(".pub").read_text().split()[1]
    assert uploads == {"max_bytes": 67108864, "host_keys": [["10.21.*.*", host_key]]}


def test_a_key_without_its_lines_is_refused_and_not_shown(tmp_path, key):
    flat = key.read_text().replace("\n", " ")
    done = play(tmp_path, "fpgas.online", [include("check.yml")], gateway_api_upload_key=flat)
    assert done.returncode != 0 and "gateway_api_upload_key is not a private ssh key" in done.stdout
    assert key.read_text().splitlines()[1] not in done.stdout


def test_the_older_site_without_a_vlan_for_each_port_is_refused_before_anything_is_installed(tmp_path):
    done = play(tmp_path, "ps1.fpgas.online", [include("check.yml")])
    assert done.returncode != 0
    assert "A site with the older single-switch setup cannot use it" in re.sub(r"\s+", " ", done.stdout)


def entry(**values):
    return {"name": "web", "token": TOKEN, "rights": ["read"]} | values


@pytest.mark.parametrize("tokens, fault", [
    ([], "it must be a list with an entry"),
    ([entry(token=TOKEN + "\n")], "web: the token is missing, or is not 43"),
    ([entry(token="")], "web: the token is missing, or is not 43"),
    ([{"name": "web", "rights": ["read"]}], "web: the token is missing, or is not 43"),
    ([{"name": "web", "token": TOKEN}], "web: rights must be"),
    ([entry(rights=["power", "read"])], "web: rights must be"),
    ([entry(rights="read")], "web: rights must be"),
    ([entry(name=TOKEN + "T")], "entry 1: the name is missing, or is not"),
    ([entry(), entry(token=OTHER)], "web: the name is there twice"),
    ([entry(), entry(name="other")], "other: another entry has the same token"),
    ([entry(), entry(name="other", token=OTHER, right="read")], "other: has more than"),
])
def test_a_token_that_the_service_would_not_take_is_refused_by_name_and_not_shown(tmp_path, tokens, fault):
    done = play(tmp_path, "fpgas.online", [include("check.yml")], gateway_api_tokens=tokens)
    assert done.returncode != 0
    assert f"gateway_api_tokens: {fault}" in re.sub(r"\s+", " ", done.stdout)
    assert TOKEN not in done.stdout + done.stderr and OTHER not in done.stdout + done.stderr


def test_a_switch_without_a_community_is_refused(tmp_path):
    done = play(tmp_path, "fpgas.online", [include("check.yml")], switches=[{"index": 1}, {"index": 2}])
    assert done.returncode != 0 and "switches without snmp_rw_community: [1, 2]" in done.stdout


def test_the_communities_are_written_as_systemd_reads_them(tmp_path):
    lines = [x for x in (rendered(tmp_path) / "gw.env").read_text().splitlines() if not x.startswith("#")]
    assert lines == ["FPGAS_SWITCHES_CONFIG=/etc/fpgas/switches.yml",
                     'FPGAS_SWITCH_COMMUNITY_1="one"', 'FPGAS_SWITCH_COMMUNITY_2="two\\"\\\\"']


def template(name, **values):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
    return env.from_string((ROLE / "templates" / name).read_text()).render(ansible_managed="managed", **DEFAULTS | values)


def tasks(name):
    return yaml.safe_load((ROLE / "tasks" / name).read_text())


def test_the_unit_has_what_the_services_readme_asks_for():
    unit = configparser.ConfigParser(strict=False, interpolation=None)
    unit.optionxform = str
    unit.read_string(template("fpgas-gw.service.j2"))
    service = unit["Service"]
    assert unit["Unit"]["StartLimitIntervalSec"] == "0"
    assert {key: service[key] for key in ("KillMode", "TimeoutStopSec", "Restart", "RestartSec")} == {
        "KillMode": "mixed", "TimeoutStopSec": "240", "Restart": "on-failure", "RestartSec": "10"}
    assert service["EnvironmentFile"] == "/etc/fpgas-online/gw.env"
    assert service["ExecStart"] == "/opt/fpgas-gw/venv/bin/fpgas-gw serve --config /etc/fpgas-online/gw.yaml"
    assert service["User"] == "fpgas-gw" and "Group" not in service
    assert "\nstate_dir: /var/lib/" + service["StateDirectory"] + "\n" in (ROLE / "templates/gw.yaml.j2").read_text()
    # each would keep the service from calling sudo, or the script it calls from its lock in /run
    assert "NoNewPrivileges" not in service and service["ProtectSystem"] == "full"


def site(cert=True, options=(False, False), **variables):
    stats = {"results": [{"stat": {"exists": there}} for there in (cert, *options)]}
    values = {"gateway_api_host": "gw.example.org", "__gateway_api_cert": cert, "__gateway_api_tls": stats}
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
    env.filters["bool"] = bool
    return env.from_string((ROLE / "templates/nginx-fpgas-gw.conf.j2").read_text()).render(
        ansible_managed="managed", **DEFAULTS | values | variables)


def test_without_a_certificate_nothing_is_passed_to_the_service():
    assert "proxy_pass" not in site(cert=False) and "443" not in site(cert=False).replace("`listen 443 ssl`", "").replace(
        "`listen [::]:443 ssl`", "")


def test_a_token_is_passed_on_over_tls_only():
    plain, tls = site().split("\nserver {\n")[1:]
    assert "listen 80;" in plain and "return 403;" in plain and "proxy_pass" not in plain
    assert "listen 443 ssl;" in tls and "listen [::]:443 ssl;" in tls and "listen 80" not in tls
    # with a path, nginx would decode a file's name before it passes it on
    assert "proxy_pass http://127.0.0.1:8090;\n" in tls


def test_only_the_addresses_that_the_site_names_may_call():
    assert "deny all;" not in site()
    with_addresses = site(gateway_api_allow_from=["192.0.2.7", "2001:db8::/64"])
    assert "    allow 192.0.2.7;\n    allow 2001:db8::/64;\n    deny all;\n" in with_addresses
    assert "allow" not in with_addresses.split("listen 443 ssl;")[0].split("server {", 1)[1]  # ACME stays open


def test_nginx_passes_a_file_on_as_it_arrives_and_leaves_its_size_to_the_service():
    assert "proxy_request_buffering" not in site()
    with_uploads = site(gateway_api_upload_key="k")
    assert "proxy_request_buffering off;" in with_uploads and "client_max_body_size 0;" in with_uploads


def test_nginx_waits_longer_than_the_service_takes():
    (seconds,) = re.findall(r"proxy_read_timeout (\d+)s;", site())
    assert int(seconds) > 10 + 120  # the service's README: for a request's body, and for a switch


def test_the_name_of_the_web_site_is_refused(tmp_path):
    done = play(tmp_path, "fpgas.online", [include("check.yml")], gateway_api_host="welland.fpgas.online")
    assert done.returncode != 0 and "Give the service a name of its own" in re.sub(r"\s+", " ", done.stdout)


@pytest.mark.parametrize("callers, named", [
    (["192.0.2.7", "web.example.invalid"], "['web.example.invalid']"),
    (["192.0.2.7/24"], "['192.0.2.7/24']"),
    (["192.0.2.0/255.255.255.0"], "['192.0.2.0/255.255.255.0']"),
    (["all"], "['all']"),
    ("192.0.2.7", "it is not a list"),
])
def test_a_caller_that_nginx_would_not_take_is_refused_before_anything_is_installed(tmp_path, callers, named):
    done = play(tmp_path, "fpgas.online", [include("check.yml")], gateway_api_allow_from=callers)
    assert done.returncode != 0 and named in re.sub(r"\s+", " ", done.stdout)


def test_addresses_and_networks_are_taken(tmp_path):
    callers = ["192.0.2.7", "192.0.2.0/24", "2001:db8::7", "2001:db8::/64"]
    done = play(tmp_path, "fpgas.online", [include("check.yml")], gateway_api_allow_from=callers)
    assert done.returncode == 0, done.stdout


def test_a_change_of_any_file_or_package_changes_what_is_compared_with_the_last_start():
    (read_files,) = [t for t in tasks("on.yml") if t.get("register") == "__gateway_api_files"]
    paths = read_files["loop"]

    def started(changed=None, packages="fpgas-online-gw @ git+x@1111"):
        results = [{"item": path, "stat": {"checksum": "new" if path == changed else "old"}} for path in paths]
        return template("gw-started.j2", __gateway_api_files={"results": results}, __gateway_api_packages={"stdout": packages})

    assert started() == started()
    assert len({started(), started(packages="fpgas-online-gw @ git+x@2222"), *map(started, paths)}) == 2 + len(paths)
    written = {task[module]["dest"] for task in tasks("on.yml") + tasks("uploads.yml")
               for module in ("ansible.builtin.template", "ansible.builtin.copy") if module in task}
    # sudo reads its rule at each call
    assert written - set(paths) == {"/etc/sudoers.d/fpgas-gw", "/etc/fpgas-online/gw-started"}
    assert "/etc/fpgas/switches.yml" in paths


@pytest.mark.parametrize("name, record, act, after", [
    ("on.yml", "gw-started", "restarted", "ansible.builtin.uri"),
    ("nginx-site.yml", "gw-nginx-loaded", "reloaded", None),
])
def test_a_record_is_gone_before_a_file_changes_and_back_only_after_the_restart(name, record, act, after):
    steps = tasks(name)
    path = f"/etc/fpgas-online/{record}"
    (taken,) = [i for i, t in enumerate(steps) if t.get("vars") == {"__gateway_api_record": path}]
    (loaded,) = [i for i, t in enumerate(steps) if t.get("ansible.builtin.systemd_service", {}).get("state") == act]
    (written,) = [i for i, t in enumerate(steps) if t.get("ansible.builtin.template", {}).get("dest") == path]
    changes = [i for i, t in enumerate(steps) if i != written and
               ("block" in t or "ansible.builtin.template" in t or "ansible.builtin.pip" in t)]
    assert taken < min(changes) <= max(changes) < loaded < written == max(written, loaded)
    if after:
        assert loaded < [i for i, t in enumerate(steps) if after in t][0] < written
    assert f"'{record}.j2'" in steps[loaded]["when"][1]
    # Never absent in between: no-nginx.yml reloads nginx because it is there.
    note = tasks("take-record.yml")[-1]
    assert note["ansible.builtin.copy"]["dest"] == "{{ __gateway_api_record }}" and "when" not in note


def test_every_file_the_role_installs_goes_when_it_is_turned_off():
    removed = {item for name in ("off.yml", "no-uploads.yml") for t in tasks(name) for item in t.get("loop", [])}
    removed |= {f"/etc/fpgas-online/{name}" for name in removed}
    for task in tasks("on.yml") + tasks("uploads.yml"):
        for module in ("ansible.builtin.template", "ansible.builtin.copy"):
            if module in task:
                assert task[module]["dest"] in removed


@pytest.mark.parametrize("name, mode", [("gw.env", "0600"), ("gw.yaml", "0640")])
def test_what_holds_secrets_is_closed_and_never_printed(name, mode):
    (task,) = [t for t in tasks("on.yml") if t.get("ansible.builtin.template", {}).get("dest") == f"/etc/fpgas-online/{name}"]
    assert task["ansible.builtin.template"]["mode"] == mode and task["no_log"] is True


def test_it_is_off_unless_a_site_turns_it_on():
    assert DEFAULTS["gateway_api_enabled"] is False and DEFAULTS["gateway_api_tokens"] == []
    assert DEFAULTS["gateway_api_upload_key"] == DEFAULTS["gateway_api_host"] == ""


def test_off_and_on_are_the_two_ways_of_the_role():
    (on, off) = tasks("main.yml")
    assert (on["ansible.builtin.include_tasks"], on["when"]) == ("on.yml", "gateway_api_enabled | bool")
    assert (off["ansible.builtin.include_tasks"], off["when"]) == ("off.yml", "not gateway_api_enabled | bool")


def test_the_services_user_may_run_one_script_as_root_and_no_more():
    (rule,) = [t["ansible.builtin.copy"] for t in tasks("on.yml") if "ansible.builtin.copy" in t]
    assert rule["content"] == "{{ gateway_api_user }} ALL=(root) NOPASSWD: /usr/local/sbin/fpgas-release-port-lease\n"
    assert rule["dest"] == "/etc/sudoers.d/fpgas-gw" and rule["mode"] == "0440"


def test_the_package_is_taken_anew_at_each_converge():
    (pip,) = [t["ansible.builtin.pip"] for t in tasks("on.yml") if "ansible.builtin.pip" in t]
    assert pip["state"] == "forcereinstall"


def test_verify_takes_no_other_address_than_the_loopback_one():
    (check,) = [t for t in tasks("verify/on.yml") if "loopback" in t["name"]]
    assert check["ansible.builtin.assert"]["that"] == "__gateway_api_v_addresses == ['127.0.0.1:' ~ gateway_api_port]"


@pytest.mark.parametrize("user, code", [("no-such-user-here", 0), ("root", 2)])
def test_verify_of_off_fails_when_the_user_is_left_over(tmp_path, user, code):
    done = play(tmp_path, "fpgas.online", [include("verify/main.yml")], gateway_api_enabled=False, gateway_api_user=user)
    assert done.returncode == code, done.stdout + done.stderr
    assert "Look for the user of the gateway's service" in done.stdout


def test_the_gateways_playbooks_install_and_verify_it():
    plays = yaml.safe_load((REPO / "ansible/site.yml").read_text())
    assert [p["hosts"] for p in plays if "gateway_api" in p.get("roles", [])] == ["nbp"]
    includes = [t.get("ansible.builtin.include_role") for p in yaml.safe_load((REPO / "ansible/verify-server.yml").read_text())
                if p["hosts"] == "nbp" for t in p["tasks"] if "when" not in t]
    assert {"name": "gateway_api", "tasks_from": "verify/main.yml"} in includes


@pytest.mark.skipif("GATEWAY_API_CONTAINER_TEST" not in os.environ, reason="needs docker: set GATEWAY_API_CONTAINER_TEST=1")
def test_the_role_turns_the_service_on_and_off_in_a_container():
    """Nothing privileged: no systemd, so tests/gateway_api/systemctl stands in for it."""
    setup = ("install -m 755 /repo/tests/gateway_api/systemctl /usr/local/bin/systemctl && apt-get -qq update && "
             "apt-get -qq install -y python3 python3-apt curl openssh-client openssl sudo iproute2 >/run/apt.log && "
             "pip install -q --root-user-action ignore ansible-core && "
             "exec python3 /repo/tests/gateway_api/in_container.py")
    done = subprocess.run(["docker", "run", "--rm", "--cpus", "2", "--memory", "4g", "-v", f"{REPO}:/repo:ro",
                           "python:3.13-slim-trixie", "bash", "-c", setup], capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout.endswith("ALL AS EXPECTED\n"), done.stdout + done.stderr


def test_the_container_test_has_a_workflow_of_its_own_and_is_left_out_of_lint():
    name = "tests/test_gateway_api_role.py::test_the_role_turns_the_service_on_and_off_in_a_container"
    own = (REPO / ".github/workflows/gateway-api.yml").read_text()
    assert name in own and f"--deselect {name}" in (REPO / ".github/workflows/lint.yml").read_text()
    runs = yaml.safe_load(own)[True]  # YAML 1.1 reads the key "on" as true
    paths = runs["push"]["paths"]
    assert paths == runs["pull_request"]["paths"]
    assert [p for p in paths if not (REPO / p.removesuffix("/**")).exists()] == []
    for read in ("ansible/roles/gateway_api/**", "ansible/filter_plugins/gateway_api.py", "tests/gateway_api/**"):
        assert read in paths
    linked = {str(f.resolve().relative_to(REPO.resolve()).parent) + "/**" for f in (REPO / "tests/inventory").rglob("*") if f.is_symlink()}
    assert linked and linked <= set(paths)
