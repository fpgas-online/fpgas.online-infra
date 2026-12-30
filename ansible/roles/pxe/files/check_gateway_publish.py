#!/usr/bin/python3 -I
"""Verify that a record left on the gateway's socket reaches the fleet broker (run by the verify play, not installed).

It does what dnsmasq's script does, as the user dnsmasq runs it as, with a record of the kind `check`. The site ignores
that kind, so nothing of it is stored or shown. Exit status 0: it came back from the broker.

The broker sends an anonymous client nothing (roles/mqtt, fpgas.online-site issue 258), so mosquitto_sub logs in with
the gateway's login, from the options file it reads in $XDG_CONFIG_HOME (roles/mqtt_credentials), readable by root
only: the check runs as root, and only the record is left on the socket as that user, by a child of its own.
"""

import json
import os
import pwd
import socket
import subprocess
import sys
import time
import uuid

EVENTS_CONF = "/etc/fpgas/lease-events.conf"
MOSQUITTO_SUB = "/usr/bin/mosquitto_sub"
BROKER_LOGIN = "/etc/fpgas-mqtt"
SOCKET = "/run/fpgas-gateway-publish.sock"
USER = "nobody"
WAIT = 20  # seconds; more than the publisher's own limit for one record
# What the child that leaves a record runs: this file is not readable by that user (Ansible's script module copies it
# into root's own directory). Exit status 75 (EX_TEMPFAIL): the socket's queue was full.
LEAVE = """import socket, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK) as s:
    try:
        s.sendto(sys.stdin.buffer.read(), sys.argv[1])
    except BlockingIOError:
        sys.exit(75)
"""


def become(name):
    user = pwd.getpwnam(name)
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)


def leave(message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK) as s:
        s.sendto(message, SOCKET)


def leave_as(name):
    """leave(), done as the user `name` by a child process, with the same exceptions."""
    def leave_(message):
        done = subprocess.run([sys.executable, "-I", "-c", LEAVE, SOCKET], input=message, capture_output=True,
                              preexec_fn=lambda: become(name), timeout=10, check=False)
        if done.returncode == 75:
            raise BlockingIOError("the socket's queue is full")
        if done.returncode != 0:
            raise OSError(done.stderr.decode().strip().splitlines()[-1:] or [f"exit status {done.returncode}"])
    return leave_


def check(site, broker, leave=leave):
    """Leave a record once a second until one is back: it can be sent before the broker knows of the subscription."""
    token = str(uuid.uuid4())
    message = json.dumps({"kind": "check", "record": {"token": token}}).encode()
    topic = f"fpgas/{site}/gw/check"
    got, full = b"", ""
    if not os.access(MOSQUITTO_SUB, os.X_OK):
        return f"{MOSQUITTO_SUB} is not there: the pxe role installs it (mosquitto-clients)"
    if not os.path.isfile(os.path.join(BROKER_LOGIN, "mosquitto_sub")):
        return f"no broker login at {BROKER_LOGIN}/mosquitto_sub: roles/mqtt_credentials makes it"
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "XDG_CONFIG_HOME": BROKER_LOGIN}
    with subprocess.Popen([MOSQUITTO_SUB, "-h", broker, "-t", topic], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env) as sub:
        try:
            os.set_blocking(sub.stdout.fileno(), False)
            end = time.monotonic() + WAIT
            while time.monotonic() < end:
                if sub.poll() is not None:
                    said = sub.stderr.read().decode().strip()[:200]
                    return (f"mosquitto_sub on the broker {broker} ended with {sub.returncode} "
                            f"(see `systemctl status mosquitto`); "
                            + (f'it said: "{said}"' if said else "it said nothing"))
                try:
                    leave(message)
                    full = ""
                except BlockingIOError:
                    full = " (the socket's queue was full at the last try)"  # a burst of real records: try again
                except OSError as exc:
                    return f"the record was not taken at {SOCKET}: {exc}"
                time.sleep(1)
                got += sub.stdout.read() or b""
                if token.encode() in got:
                    return None
        finally:
            sub.kill()
    return f"no record came back on {topic} in {WAIT} s{full}: see `journalctl -u fpgas-gateway-publish`"


if __name__ == "__main__":
    with open(EVENTS_CONF, encoding="utf-8") as f:
        conf = dict(line.strip().split("=", 1) for line in f if "=" in line and not line.startswith("#"))
    sys.exit(check(conf["site"], conf["broker"], leave=leave_as(USER)))
