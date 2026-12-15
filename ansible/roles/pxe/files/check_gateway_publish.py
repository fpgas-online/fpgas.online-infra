#!/usr/bin/python3 -I
"""Verify that a record left on the gateway's socket reaches the fleet broker (run by the verify play, not installed).

It does what dnsmasq's script does, as the user dnsmasq runs it as, with a record of the kind `check`. The site ignores
that kind, so nothing of it is stored or shown. Exit status 0: it came back from the broker.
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
SOCKET = "/run/fpgas-gateway-publish.sock"
USER = "nobody"
WAIT = 20  # seconds; more than the publisher's own limit for one record


def become(name):
    user = pwd.getpwnam(name)
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)


def leave(message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK) as s:
        s.sendto(message, SOCKET)


def check(site, broker):
    """Leave a record once a second until one is back: it can be sent before the broker knows of the subscription."""
    token = str(uuid.uuid4())
    message = json.dumps({"kind": "check", "record": {"token": token}}).encode()
    topic = f"fpgas/{site}/gw/check"
    got, full = b"", ""
    if not os.access(MOSQUITTO_SUB, os.X_OK):
        return f"{MOSQUITTO_SUB} is not there: the pxe role installs it (mosquitto-clients)"
    with subprocess.Popen([MOSQUITTO_SUB, "-h", broker, "-t", topic], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as sub:
        try:
            os.set_blocking(sub.stdout.fileno(), False)
            end = time.monotonic() + WAIT
            while time.monotonic() < end:
                if sub.poll() is not None:
                    return (f"mosquitto_sub on the broker {broker} ended with {sub.returncode}: "
                            f"{sub.stderr.read().decode().strip()[:200]}: see `systemctl status mosquitto`")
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
    become(USER)
    sys.exit(check(conf["site"], conf["broker"]))
