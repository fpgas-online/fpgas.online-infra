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
    play([{"ansible.builtin.include_role": {"name": "gateway_api", "tasks_from": "verify/main.yml"}}], **values)


def pid():
    return pathlib.Path("/run/fpgas-gw.pid").read_text()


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
converge("on", **ON)
verify(**ON)

first, key = pid(), ROOT_KEY.read_text()
UPLOADS = ON | {"gateway_api_port": 8091, "gateway_api_upload_key": ROOT_KEY.with_suffix("").read_text()}
ROOT_KEY.unlink()
renewed = ON | {"gateway_api_tokens": [ON["gateway_api_tokens"][0] | {"token": "n" * 43}]}
with open("/etc/fpgas/switches.yml", "a") as f:
    f.write("# changed by a converge that then stopped\n")
converge("stopped before the restart", ok=False, **UPLOADS)
assert pid() == first
ROOT_KEY.write_text(key)
converge("the next one makes up for the restart", **renewed)
assert pid() != first
verify(**renewed)

NAMED = renewed | {"gateway_api_host": "gw.test"}
TLS_OPTIONS.write_text("no such directive;\n")
for title in ("nginx refuses the new site", "and again"):
    assert "no such directive" in converge(title, ok=False, **NAMED).replace('\\"', "") or "unknown directive" in title
    assert not SITE.exists()
    subprocess.run(["nginx", "-t"], check=True, capture_output=True)
TLS_OPTIONS.unlink()
converge("a site that nginx takes", **NAMED)
verify(**NAMED)
assert status("https://gw.test/api/ports") == "401"
before = SITE.read_text()
TLS_OPTIONS.write_text("no such directive;\n")
converge("nginx refuses a changed site: the one from before comes back", ok=False, **NAMED)
assert SITE.read_text() == before
subprocess.run(["nginx", "-t"], check=True, capture_output=True)

NOTES.write_text('{"switch_on": [[1, 1]]}')
assert "[[1, 1]]" in converge("off, with a port that may be off", ok=False)
assert status("https://gw.test/healthz") == "000" and not SITE.exists()
NOTES.unlink()
converge("off")
verify()
assert "changed=0" in converge("off again")
print("ALL AS EXPECTED")
