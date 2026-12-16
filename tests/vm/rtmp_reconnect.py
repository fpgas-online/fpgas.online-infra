"""A Pi's camera publisher survives what a converge does to the RTMP server, without a reboot (issue 203).

The RTMP server is nginx-rtmp.service, an nginx of its own that is never reloaded (roles/stream_server,
rtmp-server.conf.j2). Two things a converge does to it, checked on the virtual gateway once the virtual Pi is up:

1. A reload of the web nginx (certificate renewals, deploys) leaves the publisher where it is: the same connection,
   on nginx-rtmp's one worker, and no worker of nginx-rtmp shutting down. Before issue 203 that reload left every
   publisher on a worker shutting down, out of reach of mediamtx's pulls.
2. A restart of nginx-rtmp (any change of its configuration, and the first converge with it) cuts the publisher,
   and the Pi publishes again by itself, to the new worker, within RECONNECT_WITHIN seconds.

The virtual Pi has no camera, so fpgas-cam.service does not run there. The publisher is a stand-in: a transient
unit with fpgas-cam.service's own restart settings, read from that unit on the Pi, and the end of its pipeline
(x264enc, flvmux, rtmpsink to the gateway's /pib/ application), fed by a test source.
"""

import re
import time
from collections.abc import Callable

UNIT = "fpgas-rtmp-reconnect-test"
STREAM = "rtmp-reconnect-test"
RTMP_PORT = 1935
# Under TCG the emulated Pi takes a while to start GStreamer and x264.
PUBLISH_WITHIN = 300
RECONNECT_WITHIN = 180
CLOSE_WITHIN = 60

Shell = Callable[..., str]


def ok(out: str) -> bool:
    return out.startswith("rc=0\n")


def body(out: str) -> str:
    return out.split("\n", 1)[1] if "\n" in out else ""


def unit_settings(show: str) -> dict[str, str]:
    """`systemctl show -p A -p B` output as a dict."""
    return dict(line.split("=", 1) for line in show.splitlines() if "=" in line)


def connections(ss_text: str, peer: str) -> list[tuple[int, set[int]]]:
    """From `ss -Htnp state established`, the connections from `peer`: its port and the pids that hold them."""
    found = []
    for line in ss_text.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        host, _, port = fields[3].rpartition(":")
        host = host.strip("[]")
        if host.startswith("::ffff:"):
            host = host[len("::ffff:"):]
        if host == peer and port.isdigit():
            found.append((int(port), {int(pid) for pid in re.findall(r"pid=(\d+)", line)}))
    return found


def workers(ps_text: str) -> dict[int, str]:
    """From `ps --ppid N -o pid=,args=`: the worker processes, pid -> command line. The cache manager (hls_cleanup)
    is a child too, and serves no connection."""
    found = {}
    for line in ps_text.splitlines():
        pid, _, args = line.strip().partition(" ")
        if pid.isdigit() and "worker process" in args:
            found[int(pid)] = args.strip()
    return found


class Gateway:
    def __init__(self, server_sh: Shell, pi_address: str):
        self.sh = server_sh
        self.pi = pi_address

    def rtmp_workers(self) -> dict[int, str]:
        main = body(self.sh("systemctl show nginx-rtmp -p MainPID --value")).strip()
        if not main.isdigit() or main == "0":
            return {}
        return workers(body(self.sh(f"ps --ppid {main} -o pid=,args=")))

    def publishers(self) -> list[tuple[int, set[int]]]:
        return connections(body(self.sh(f"sudo ss -Htnp state established '( sport = :{RTMP_PORT} )'")), self.pi)

    def wait_publisher(self, within: int, not_port: int | None = None) -> tuple[int, int, dict[int, str]] | None:
        """Wait for one connection from the Pi held by a live worker of nginx-rtmp; its port, worker and workers."""
        deadline = time.monotonic() + within
        while time.monotonic() < deadline:
            live = self.rtmp_workers()
            for port, pids in self.publishers():
                held = pids & set(live)
                if port != not_port and held:
                    return port, held.pop(), live
            time.sleep(5)
        return None


def check(pi_sh: Shell, server_sh: Shell, pi_address: str) -> bool:
    gateway = Gateway(server_sh, pi_address)
    real = unit_settings(body(pi_sh("systemctl show fpgas-cam.service -p Restart -p RestartUSec")))
    if real.get("Restart") != "always" or not real.get("RestartUSec"):
        print(f"ERROR: fpgas-cam.service on the Pi does not restart always ({real}): a cut publisher would stay away")
        return False
    route = pi_sh("ip -json route show default | jq -r '.[0].gateway'")
    target = body(route).strip()
    if not ok(route) or not target:
        print(f"ERROR: the Pi has no default gateway to publish to: {route}")
        return False
    pipeline = (f"/usr/bin/gst-launch-1.0 -q videotestsrc is-live=true ! "
                f"video/x-raw,width=160,height=120,framerate=6/1 ! "
                f"x264enc key-int-max=6 bframes=0 tune=zerolatency speed-preset=ultrafast ! "
                f"h264parse ! queue ! flvmux ! rtmpsink location=rtmp://{target}/pib/{STREAM}")
    start = pi_sh(f"sudo systemd-run --unit={UNIT} --property=Restart={real['Restart']} "
                  f"--property=RestartSec={real['RestartUSec']} {pipeline}", again=False)
    if not ok(start):
        print(f"ERROR: could not start the stand-in publisher on the Pi: {start}")
        return False
    try:
        passed = _check(pi_sh, gateway)
    finally:
        pi_sh(f"sudo systemctl stop {UNIT}; sudo systemctl reset-failed {UNIT}")
    # Gone before the next checks: verify-pi counts the Pi's RTMP connections against its camera.
    deadline = time.monotonic() + CLOSE_WITHIN
    while gateway.publishers():
        if time.monotonic() > deadline:
            print(f"ERROR: the stand-in publisher still publishes {CLOSE_WITHIN} s after it was stopped: "
                  f"{gateway.publishers()}")
            return False
        time.sleep(5)
    return passed


def _check(pi_sh: Shell, gateway: Gateway) -> bool:
    first = gateway.wait_publisher(PUBLISH_WITHIN)
    if first is None:
        print(f"ERROR: the stand-in publisher did not reach nginx-rtmp within {PUBLISH_WITHIN} s:\n"
              + pi_sh(f"sudo systemctl status --no-pager {UNIT}; sudo journalctl -u {UNIT} --no-pager -n 40")
              + gateway.sh(f"sudo ss -Htnp '( sport = :{RTMP_PORT} )'; sudo journalctl -u nginx-rtmp --no-pager -n 40"))
        return False
    port, worker, _ = first
    print(f"[rtmp] the Pi publishes from port {port} to nginx-rtmp's worker {worker}")

    reload = gateway.sh("sudo systemctl reload nginx")
    if not ok(reload):
        print(f"ERROR: the web nginx did not reload: {reload}")
        return False
    time.sleep(10)
    live = gateway.rtmp_workers()
    held = [pids for p, pids in gateway.publishers() if p == port]
    if list(live) != [worker] or "shutting down" in live.get(worker, "") or not held or worker not in held[0]:
        print(f"ERROR: a reload of the web nginx moved the publisher: nginx-rtmp's workers {live}, "
              f"connections {gateway.publishers()}, expected port {port} on worker {worker} alone")
        return False
    print("[rtmp] a reload of the web nginx left the publisher on the same connection and worker")

    restart = gateway.sh("sudo systemctl restart nginx-rtmp")
    if not ok(restart):
        print(f"ERROR: nginx-rtmp did not restart: {restart}")
        return False
    began = time.monotonic()
    again = gateway.wait_publisher(RECONNECT_WITHIN, not_port=port)
    if again is None:
        print(f"ERROR: after a restart of nginx-rtmp the Pi did not publish again within {RECONNECT_WITHIN} s:\n"
              + pi_sh(f"sudo systemctl status --no-pager {UNIT}; sudo journalctl -u {UNIT} --no-pager -n 40"))
        return False
    new_port, new_worker, live = again
    if new_worker == worker or len(live) != 1:
        print(f"ERROR: after the restart the publisher is on worker {new_worker} of {live} (before: {worker})")
        return False
    print(f"[rtmp] after a restart of nginx-rtmp the Pi published again by itself in "
          f"{time.monotonic() - began:.0f} s, from port {new_port} to the new worker {new_worker}")
    return True

