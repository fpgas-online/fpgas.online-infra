"""The fleet broker's access rules, on the real mosquitto (site issue 258).

roles/mqtt's config and ACL templates, and roles/mqtt_credentials' options
file for mosquitto_pub, are rendered and run. 127.0.0.1 stands for
eth_local_address. Only the port is changed, to a free one, and the files'
paths, so that the test needs no root and cannot meet a broker already
running. CI installs mosquitto and mosquitto-clients (lint.yml); without them
the test is skipped, and CI fails on a skip.
"""

import shutil
import socket
import subprocess
import time
from pathlib import Path

import jinja2
import pytest
import yaml

ROLES = Path(__file__).resolve().parent.parent / "ansible" / "roles"
HOST = "127.0.0.1"
SITE = "welland"
USER = "fpgas-gateway"
PASSWORD = "0123456789abcdefghijABCDEFGHIJ0123456789"
# What the consumer used before: in the site's public code
PUBLIC_ID = "fpgas-site-fleet-consumer"
SECRET_ID = "fpgas-site-0123456789abcdefghijklmnopqrstuv"

# Debian installs the broker and mosquitto_passwd where a user's PATH may not reach
MOSQUITTO, MOSQUITTO_PASSWD = (shutil.which(name) or next(
    (str(p) for p in (Path("/usr/sbin") / name, Path("/usr/bin") / name) if p.exists()), None)
    for name in ("mosquitto", "mosquitto_passwd"))
pytestmark = pytest.mark.skipif(
    None in (MOSQUITTO, MOSQUITTO_PASSWD) or not shutil.which("mosquitto_pub") or not shutil.which("mosquitto_sub"),
    reason="needs mosquitto and mosquitto-clients",
)


def render(text, **values):
    return jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True).from_string(text).render(
        **values)


def template(name, **values):
    return render((ROLES / "mqtt" / "templates" / name).read_text(), **values)


def defaults():
    return yaml.safe_load((ROLES / "mqtt_credentials" / "defaults" / "main.yml").read_text())


def free_port():
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


class Broker:
    """The broker as roles/mqtt configures it, in `directory`; start() again after stop() keeps its database."""

    def __init__(self, directory):
        self.dir, self.port, self.proc = directory, free_port(), None
        acl = directory / "fpgas-fleet.acl"
        acl.touch(mode=0o600)
        acl.write_text(template("fpgas-fleet.acl.j2", fleet_site=SITE, mqtt_credentials_user=defaults()[
            "mqtt_credentials_user"]))
        passwd = directory / "fpgas-fleet.passwd"
        # as roles/mqtt writes it, then hashed in place
        passwd.write_text(f"{USER}:{PASSWORD}\n")
        passwd.chmod(0o600)
        subprocess.run([MOSQUITTO_PASSWD, "-U", str(passwd)], check=True, capture_output=True, timeout=10)
        assert PASSWORD not in passwd.read_text()
        conf = template("fpgas-fleet.conf.j2", eth_local_address=HOST)
        for old, new in ((f"listener 1883 {HOST}", f"listener {self.port} {HOST}"),
                         ("/etc/mosquitto/fpgas-fleet.acl", str(acl)),
                         ("/etc/mosquitto/fpgas-fleet.passwd", str(passwd))):
            assert conf.count(old) == 1, old
            conf = conf.replace(old, new)
        settings = [line.split()[0] for line in conf.splitlines() if line.strip() and not line.startswith("#")]
        assert "per_listener_settings" not in settings, "with it mosquitto 2.0 keeps nothing for an offline session"
        (directory / "mosquitto.conf").write_text(conf + f"persistence_location {directory}/\n")

    def start(self):
        self.proc = subprocess.Popen([MOSQUITTO, "-c", str(self.dir / "mosquitto.conf")], cwd=self.dir,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 10
        while True:
            try:
                socket.create_connection((HOST, self.port), timeout=1).close()
                return
            except OSError:
                if self.proc.poll() is not None or time.monotonic() > deadline:
                    self.proc.kill()
                    pytest.fail(f"mosquitto did not listen on {HOST}:{self.port}: {self.proc.communicate()[0]}")
                time.sleep(0.05)

    def stop(self):
        self.proc.terminate()
        out = self.proc.communicate(timeout=10)[0]
        print(out)
        assert "Warning" not in out, out


@pytest.fixture
def broker(tmp_path):
    b = Broker(tmp_path)
    b.start()
    yield b
    b.stop()


GATEWAY = ["-u", USER, "-P", PASSWORD]


def subscriber(broker, client_id, login=(), topic="fpgas/#", persistent=False):
    """A mosquitto_sub that prints every message it gets, `topic payload` a line."""
    argv = ["mosquitto_sub", "-h", HOST, "-p", str(broker.port), "-i", client_id, "-q", "1", "-t", topic, "-v",
            *login]
    if persistent:
        argv.append("-c")
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(0.5)  # subscribed before anything is published
    assert proc.poll() is None, proc.communicate()
    return proc


def publish(broker, topic, payload="x", login=(), env=None):
    subprocess.run(["mosquitto_pub", "-h", HOST, "-p", str(broker.port), "-q", "1", "-t", topic, "-m", payload,
                    *login], check=True, timeout=10, capture_output=True, text=True, env=env)


def received(proc):
    time.sleep(0.5)
    proc.terminate()
    out, err = proc.communicate(timeout=10)
    return out.splitlines(), err


def test_a_pi_publishes_its_records_and_the_gateway_reads_them(broker):
    site = subscriber(broker, SECRET_ID, GATEWAY, persistent=True)
    publish(broker, f"fpgas/{SITE}/pi/0123abcd/event", "boot")
    publish(broker, f"fpgas/{SITE}/gw/lease", "lease", GATEWAY)
    lines, err = received(site)
    assert lines == [f"fpgas/{SITE}/pi/0123abcd/event boot", f"fpgas/{SITE}/gw/lease lease"], err


def test_a_pi_cannot_publish_the_gateways_records_or_another_sites(broker):
    site = subscriber(broker, SECRET_ID, GATEWAY)
    publish(broker, f"fpgas/{SITE}/gw/lease", "forged")
    publish(broker, f"fpgas/{SITE}/gw/port", "forged")
    publish(broker, "fpgas/elsewhere/pi/0123abcd/event", "forged")
    publish(broker, "other/topic", "forged")
    publish(broker, f"fpgas/{SITE}/pi/0123abcd/status", "real")
    lines, err = received(site)
    assert lines == [f"fpgas/{SITE}/pi/0123abcd/status real"], err


def test_a_pi_reads_nothing(broker):
    pi = subscriber(broker, "a-pi", topic="#")
    publish(broker, f"fpgas/{SITE}/gw/lease", "lease", GATEWAY)
    publish(broker, f"fpgas/{SITE}/pi/0123abcd/event", "boot")
    lines, err = received(pi)
    assert lines == [], err


def test_a_wrong_password_is_refused(broker):
    done = subprocess.run(["mosquitto_pub", "-h", HOST, "-p", str(broker.port), "-t", f"fpgas/{SITE}/gw/lease",
                           "-m", "x", "-u", USER, "-P", "wrong"], timeout=10, capture_output=True, text=True)
    assert done.returncode != 0 and "not authori" in done.stderr, done


def test_the_public_id_does_not_cut_the_site_off(broker):
    """The site's session lives under its secret id: a Pi that connects with the id of the site's public code gets a
    session of its own, which reads nothing; the site's stays connected and keeps receiving."""
    site = subscriber(broker, SECRET_ID, GATEWAY, persistent=True)
    impostor = subscriber(broker, PUBLIC_ID, persistent=True)
    publish(broker, f"fpgas/{SITE}/pi/0123abcd/event", "after")
    assert site.poll() is None, "the site's connection was ended"
    lines, err = received(site)
    assert lines == [f"fpgas/{SITE}/pi/0123abcd/event after"], err
    assert received(impostor)[0] == []


@pytest.mark.parametrize("restart", [False, True], ids=["broker-up", "broker-restarted"])
def test_what_comes_while_the_consumer_is_away_waits_for_it(broker, restart):
    """The fleet consumer relies on its persistent session: what is published while it restarts, or while the broker
    does, is delivered when it is back."""
    received(subscriber(broker, SECRET_ID, GATEWAY, persistent=True))
    publish(broker, f"fpgas/{SITE}/pi/0123abcd/event", "while-away")
    publish(broker, f"fpgas/{SITE}/gw/lease", "lease-while-away", GATEWAY)
    if restart:
        broker.stop()
        broker.start()
        publish(broker, f"fpgas/{SITE}/pi/0123abcd/event", "after-restart")
    lines, err = received(subscriber(broker, SECRET_ID, GATEWAY, persistent=True))
    expected = [f"fpgas/{SITE}/pi/0123abcd/event while-away", f"fpgas/{SITE}/gw/lease lease-while-away"]
    assert lines == expected + ([f"fpgas/{SITE}/pi/0123abcd/event after-restart"] if restart else []), err


def test_the_options_file_logs_mosquitto_pub_in(broker, tmp_path):
    """roles/mqtt_credentials' options file, as the gateway's publishers use it ($XDG_CONFIG_HOME/mosquitto_pub)."""
    tasks = yaml.safe_load((ROLES / "mqtt_credentials" / "tasks" / "main.yml").read_text())
    (task,) = [t for t in tasks if t["name"] == "The login for mosquitto_pub and mosquitto_sub"]
    assert task["loop"] == ["mosquitto_pub", "mosquitto_sub"] and task["no_log"] is True
    config = tmp_path / "login"
    config.mkdir()
    (config / "mosquitto_pub").write_text(render(task["ansible.builtin.copy"]["content"],
                                                 mqtt_credentials_user=USER, mqtt_credentials_password=PASSWORD))
    site = subscriber(broker, SECRET_ID, GATEWAY)
    publish(broker, f"fpgas/{SITE}/gw/lease", "with-the-file", env={"PATH": "/usr/bin:/bin",
                                                                       "XDG_CONFIG_HOME": str(config)})
    publish(broker, f"fpgas/{SITE}/gw/lease", "without-it", env={"PATH": "/usr/bin:/bin"})
    lines, err = received(site)
    assert lines == [f"fpgas/{SITE}/gw/lease with-the-file"], err
