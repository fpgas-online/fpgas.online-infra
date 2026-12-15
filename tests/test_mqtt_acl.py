"""The fleet broker's two listeners, on the real mosquitto (site issue 258).

roles/mqtt's config and ACL templates are rendered and run. 127.0.0.1 stands
for the gateway's own listener, 127.0.0.2 for eth_local_address, the Pis'.
Only the port is changed, to a free one, so that the test needs no root and
cannot meet a broker already running. CI installs mosquitto and
mosquitto-clients (lint.yml); without them the test is skipped, and CI fails
on a skip.
"""

import shutil
import socket
import subprocess
import time
from pathlib import Path

import jinja2
import pytest

ROLE = Path(__file__).resolve().parent.parent / "ansible" / "roles" / "mqtt" / "templates"
GATEWAY, PIS = "127.0.0.1", "127.0.0.2"
SITE = "welland"
# What the consumer used before: in the site's public code
PUBLIC_ID = "fpgas-site-fleet-consumer"
SECRET_ID = "fpgas-site-0123456789abcdefghijklmnopqrstuv"

# Debian installs the broker in /usr/sbin, which is not on a user's PATH
MOSQUITTO = shutil.which("mosquitto") or ("/usr/sbin/mosquitto" if Path("/usr/sbin/mosquitto").exists() else None)
pytestmark = pytest.mark.skipif(
    MOSQUITTO is None or not shutil.which("mosquitto_pub") or not shutil.which("mosquitto_sub"),
    reason="needs mosquitto and mosquitto-clients",
)


def render(name, **values):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(ROLE), undefined=jinja2.StrictUndefined,
                             keep_trailing_newline=True)
    return env.get_template(name).render(**values)


def free_port():
    with socket.socket() as s:
        s.bind((GATEWAY, 0))
        return s.getsockname()[1]


@pytest.fixture
def broker(tmp_path):
    port = free_port()
    acl = tmp_path / "fpgas-fleet.acl"
    acl.write_text(render("fpgas-fleet.acl.j2", fleet_site=SITE))
    conf = render("fpgas-fleet.conf.j2", eth_local_address=PIS)
    assert conf.count("listener 1883 ") == 2 and conf.count("acl_file /etc/mosquitto/fpgas-fleet.acl") == 1
    conf = conf.replace("listener 1883 ", f"listener {port} ").replace("/etc/mosquitto/fpgas-fleet.acl", str(acl))
    (tmp_path / "mosquitto.conf").write_text(conf)
    proc = subprocess.Popen([MOSQUITTO, "-c", str(tmp_path / "mosquitto.conf")], cwd=tmp_path,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    deadline = time.monotonic() + 10
    for host in (GATEWAY, PIS):
        while True:
            try:
                socket.create_connection((host, port), timeout=1).close()
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    proc.kill()
                    pytest.fail(f"mosquitto did not listen on {host}:{port}: {proc.communicate()[0]}")
                time.sleep(0.05)
    yield port
    proc.terminate()
    out = proc.communicate(timeout=10)[0]
    print(out)


def subscriber(port, host, client_id, topic="fpgas/#", persistent=False):
    """A mosquitto_sub that prints every message it gets, `topic payload` a line."""
    argv = ["mosquitto_sub", "-h", host, "-p", str(port), "-i", client_id, "-q", "1", "-t", topic, "-v"]
    if persistent:
        argv.append("-c")
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(0.5)  # subscribed before anything is published
    assert proc.poll() is None, proc.communicate()
    return proc


def publish(port, host, topic, payload="x"):
    subprocess.run(["mosquitto_pub", "-h", host, "-p", str(port), "-q", "1", "-t", topic, "-m", payload],
                   check=True, timeout=10, capture_output=True, text=True)


def received(proc):
    time.sleep(0.5)
    proc.terminate()
    out, err = proc.communicate(timeout=10)
    return out.splitlines(), err


def test_a_pi_publishes_its_records_and_the_gateway_reads_them(broker):
    site = subscriber(broker, GATEWAY, SECRET_ID, persistent=True)
    publish(broker, PIS, f"fpgas/{SITE}/pi/0123abcd/event", "boot")
    publish(broker, GATEWAY, f"fpgas/{SITE}/gw/lease", "lease")
    lines, err = received(site)
    assert lines == [f"fpgas/{SITE}/pi/0123abcd/event boot", f"fpgas/{SITE}/gw/lease lease"], err


def test_a_pi_cannot_publish_the_gateways_records_or_another_sites(broker):
    site = subscriber(broker, GATEWAY, SECRET_ID)
    publish(broker, PIS, f"fpgas/{SITE}/gw/lease", "forged")
    publish(broker, PIS, f"fpgas/{SITE}/gw/port", "forged")
    publish(broker, PIS, f"fpgas/elsewhere/pi/0123abcd/event", "forged")
    publish(broker, PIS, "other/topic", "forged")
    publish(broker, PIS, f"fpgas/{SITE}/pi/0123abcd/status", "real")
    lines, err = received(site)
    assert lines == [f"fpgas/{SITE}/pi/0123abcd/status real"], err


def test_a_pi_reads_nothing(broker):
    pi = subscriber(broker, PIS, "a-pi", topic="#")
    publish(broker, GATEWAY, f"fpgas/{SITE}/gw/lease", "lease")
    publish(broker, PIS, f"fpgas/{SITE}/pi/0123abcd/event", "boot")
    lines, err = received(pi)
    assert lines == [], err


def test_the_public_id_on_the_pis_listener_does_not_cut_the_site_off(broker):
    """The site's session lives under its secret id: a Pi that connects with the id of the site's public code gets a
    session of its own, which reads nothing; the site's stays connected and keeps receiving."""
    site = subscriber(broker, GATEWAY, SECRET_ID, persistent=True)
    impostor = subscriber(broker, PIS, PUBLIC_ID, persistent=True)
    publish(broker, PIS, f"fpgas/{SITE}/pi/0123abcd/event", "after")
    assert site.poll() is None, "the site's connection was ended"
    lines, err = received(site)
    assert lines == [f"fpgas/{SITE}/pi/0123abcd/event after"], err
    assert received(impostor)[0] == []
