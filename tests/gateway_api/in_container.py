"""Turns roles/gateway_api on and off in a container, with the real service and nginx: run by tests/test_gateway_api_role.py.
/repo is the checkout. No switch is asked: 127.0.0.1 has none, and only reading is tried."""

import json
import os
import pathlib
import shutil
import socket
import subprocess

TOKEN = "t" * 43
ROOT_KEY = pathlib.Path("/srv/root/etc/ssh/ssh_host_ed25519_key.pub")
SITE = pathlib.Path("/etc/nginx/sites-enabled/fpgas-gw.conf")
NOTES = pathlib.Path("/var/lib/fpgas-gw/switch-on.json")
OTHERS_FILE = pathlib.Path("/etc/nginx/conf.d/another.conf")
TLS_OPTIONS = pathlib.Path("/etc/letsencrypt/options-ssl-nginx.conf")
SETTINGS = {"ansible_connection": "local", "ansible_become": False, "ansible_python_interpreter": "/usr/bin/python3",
            "pib_network": ".".join(socket.gethostbyname(socket.gethostname()).split(".")[:2]), "nfs_root": "/srv",
            "site_certbot": False}
ON = {"gateway_api_enabled": True, "gateway_api_tokens": [{"name": "web", "token": TOKEN, "rights": ["read"]}]}


def play(tasks, ok=True, **values):
    pathlib.Path("/run/play.yml").write_text(json.dumps([{"hosts": "test-vm", "gather_facts": False, "tasks": tasks}]))
    done = subprocess.run(["ansible-playbook", "-i", "/repo/tests/inventory", "-e", json.dumps(SETTINGS | values),
                           "/run/play.yml"], capture_output=True, text=True)
    assert (done.returncode == 0) == ok, done.stdout[-6000:] + done.stderr
    assert TOKEN not in done.stdout
    return done.stdout


def converge(title, **values):
    print(title, flush=True)
    return play([{"ansible.builtin.include_role": {"name": "gateway_api"}}], **values)


def verify(**values):
    return play([{"ansible.builtin.include_role": {"name": "gateway_api", "tasks_from": "verify/main.yml"}}], **values)


def pid():
    return pathlib.Path("/run/fpgas-gw.pid").read_text()


def community():
    """What the running service has in its environment. Read as its user: root may not, in a plain container."""
    return subprocess.run(["cat", f"/proc/{pid()}/environ"], user="fpgas-gw", group="fpgas-gw", extra_groups=[],
                          check=True, stdout=subprocess.PIPE).stdout


def status(url):
    return subprocess.run(["curl", "-sk", "-o", "/dev/null", "-w", "%{http_code}", "--resolve", "gw.test:443:127.0.0.1", url],
                          capture_output=True, text=True).stdout


os.environ |= {"ANSIBLE_ROLES_PATH": "/repo/ansible/roles", "ANSIBLE_FILTER_PLUGINS": "/repo/ansible/filter_plugins"}
for directory in ("/etc/fpgas", "/var/log/netconsole", ROOT_KEY.parent, "/etc/letsencrypt/live/gw.test"):
    os.makedirs(directory, exist_ok=True)
shutil.copy("/repo/ansible/roles/pxe/files/fpgas-release-port-lease", "/usr/local/sbin/")
subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(ROOT_KEY.with_suffix(""))], check=True)
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=gw.test", "-keyout", "privkey.pem",
                "-out", "fullchain.pem"], cwd="/etc/letsencrypt/live/gw.test", check=True, capture_output=True)
play([{"ansible.builtin.template": {"src": "/repo/ansible/roles/switch_vlans/templates/switches.yml.j2",
                                    "dest": "/etc/fpgas/switches.yml"}}])

assert "changed=0" in converge("off, on a gateway that never had it")
verify()
ON["gateway_api_upload_key"] = ROOT_KEY.with_suffix("").read_text()
converge("on", **ON)
verify(**ON)

# A new community is on the disk when the converge stops, because the root has no host key.
first, key = pid(), ROOT_KEY.read_text()
changed = ON | {"switches": [{"index": 1, "access_ports": 2, "snmp_rw_community": "new"}]}
ROOT_KEY.unlink()
converge("stopped before the restart", ok=False, **changed)
assert pid() == first
subprocess.run(["systemctl", "restart", "fpgas-gw"], check=True)
by_hand = pid()
assert b'COMMUNITY_1=new' in community()
ROOT_KEY.write_text(key)
converge("after a restart by hand, back to what was there before: it must be loaded again", **ON)
second = pid()
assert second not in (first, by_hand) and b"COMMUNITY_1=test-community" in community()

NAMED = ON | {"gateway_api_host": "gw.test"}
TLS_OPTIONS.write_text("no such directive;\n")
assert "unknown directive" in converge("nginx refuses the new site, and the service has no news", ok=False, **NAMED)
assert pid() == second and not SITE.exists()
subprocess.run(["nginx", "-t"], check=True, capture_output=True)
TLS_OPTIONS.unlink()
converge("a site that nginx takes", **NAMED)
verify(**NAMED)
assert status("https://gw.test/api/ports") == "401"
before = SITE.read_text()
OTHERS_FILE.write_text("not ours;\n")
said = converge("another file breaks nginx's configuration: our site stays", ok=False, **NAMED)
assert "the fault is in another file" in said and str(OTHERS_FILE) in said and SITE.read_text() == before
OTHERS_FILE.unlink()
converge("the other file is mended", **NAMED)
TLS_OPTIONS.write_text("no such directive;\n")
converge("nginx refuses a changed site: the one from before comes back", ok=False, **NAMED)
assert SITE.read_text() == before
subprocess.run(["nginx", "-t"], check=True, capture_output=True)


def refused_with_the_one_from_before():
    """The site's file is gone, and nginx still gives the service out, as it has loaded it."""
    TLS_OPTIONS.write_text("# good\n")
    converge("a site with certbot's options", **NAMED)
    TLS_OPTIONS.write_text("no such directive;\n")
    for title in ("nginx refuses the new site and the one from before", "and once more"):
        converge(title, ok=False, **NAMED)
        assert not SITE.exists() and status("https://gw.test/api/ports") == "401"


refused_with_the_one_from_before()
converge("no name any more: nginx must give the service out no longer", **ON)
assert status("https://gw.test/api/ports") == "000"
verify(**ON)
refused_with_the_one_from_before()
converge("off after that: the same")
assert status("https://gw.test/api/ports") == "000"
verify()

TLS_OPTIONS.unlink()
converge("on again", **NAMED)
assert status("https://gw.test/api/ports") == "401"
NOTES.write_text('{"switch_on": [[1, 1]]}')
assert "[[1, 1]]" in converge("off, with a port that may be off", ok=False)
assert status("https://gw.test/healthz") == "000" and not SITE.exists()
NOTES.unlink()
converge("off")
verify()
assert "changed=0" in converge("off again")
subprocess.run(["useradd", "--system", "fpgas-gw"], check=True)
said = verify(ok=False)
assert "fpgas-gw:x:" in said and "there is [" not in said, said  # the user, and no file
print("ALL AS EXPECTED")
