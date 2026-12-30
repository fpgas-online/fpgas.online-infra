"""The gateway's lease scripts (roles/pxe/files): fpgas-release-port-lease, fpgas-lease-event and fpgas-gateway-publish.

Loaded from their files as they are installed (no .py suffix). The release script's paths are constants; these
tests call its functions with test files, which its command line cannot do."""

import importlib.machinery
import importlib.util
import ipaddress
import json
import queue
import socket
import subprocess
import threading
import time
import types
from pathlib import Path

import pytest

FILES = Path(__file__).resolve().parents[1] / "ansible/roles/pxe/files"


def load(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(FILES / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


release = load("fpgas-release-port-lease")
event = load("fpgas-lease-event")
publisher = load("fpgas-gateway-publish")
checker = load("check_gateway_publish.py")

# what roles/pxe/templates/ports.conf.j2 renders, two ports and the quarantine range
PORTS_CONF = """\
interface=v2101
dhcp-range=tag:v2101,10.21.1.1,10.21.1.1,255.255.0.0,5m
dhcp-range=tag:v2101,2404:e80:a137:2101::1,2404:e80:a137:2101::1,off-link,64,5m
interface=v2248
dhcp-range=tag:v2248,10.21.2.48,10.21.2.48,255.255.0.0,5m
dhcp-range=tag:v2248,2404:e80:a137:2102::48,2404:e80:a137:2102::48,off-link,64,5m
interface=eth-local
dhcp-range=tag:eth-local,10.21.0.128,10.21.0.150,255.255.255.0,1h
"""
SERVER_DUID = "00:01:00:01:2e:4c:7a:10:52:54:00:12:34:56"
CLIENT_DUID = "00:04:a1:b2:c3:d4:e5:f6:07:18:29:3a:4b:5c:6d:7e:8f:90"
LEASES = f"""\
1791941144 b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *
1791965048 98:fe:54:13:f5:9c 10.21.1.1 pi-sw1-p1 01:98:fe:54:13:f5:9c
duid {SERVER_DUID}
1791959703 318764444 2404:e80:a137:2102::48 pi-sw2-p48 {CLIENT_DUID}
"""


# --- the arguments: the boundary ------------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [
    [],
    ["v2248"],
    ["v2248", "--cause"],
    ["v2248", "--cause", "link-down", "extra"],
    ["v2248", "--why", "link-down"],
    ["eth0", "--cause", "link-down"],
    ["eth-local", "--cause", "link-down"],
    ["v2248;id", "--cause", "link-down"],
    ["../v2248", "--cause", "link-down"],
    ["v22488", "--cause", "link-down"],
    ["", "--cause", "link-down"],
    ["v2248", "--cause", "because"],
    ["v2248", "--cause", "link-down;id"],
])
def test_anything_but_a_port_interface_and_a_known_cause_is_refused(argv):
    with pytest.raises(release.Refused):
        release.parse_args(argv)


def test_a_port_interface_and_a_cause_are_accepted():
    assert release.parse_args(["v2248", "--cause", "power-cycle"]) == ("v2248", "power-cycle")


def test_an_interface_ports_conf_does_not_name_is_refused():
    with pytest.raises(release.Refused, match="not an interface"):
        release.port_addresses(PORTS_CONF, "v2249")


def test_the_ports_own_two_addresses_come_from_ports_conf():
    assert release.port_addresses(PORTS_CONF, "v2248") == [
        ipaddress.ip_address("10.21.2.48"), ipaddress.ip_address("2404:e80:a137:2102::48")]


def test_main_refuses_with_exit_2_before_reading_anything(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("read or ran something")
    monkeypatch.setattr(release, "release_port", refuse)
    monkeypatch.setattr(release.syslog, "syslog", lambda *a: None)
    assert release.main(["eth0", "--cause", "link-down"]) == 2


# --- the lease file -------------------------------------------------------------------------------------------


PORT_48 = {ipaddress.ip_address("10.21.2.48"), ipaddress.ip_address("2404:e80:a137:2102::48")}


def test_the_ports_leases_are_read_with_the_server_duid():
    duid, leases = release.parse_leases(LEASES, PORT_48)
    assert duid == SERVER_DUID
    assert [(str(x["address"]), x.get("mac"), x.get("iaid"), x["client_id"]) for x in leases] == [
        ("10.21.2.48", "b8:27:eb:e3:e7:e4", None, None),
        ("2404:e80:a137:2102::48", None, "318764444", CLIENT_DUID),
    ]


@pytest.mark.parametrize("bad", [
    "1791941144 b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48",
    "1791941144 b8:27:eb:e3:e7:e4 10.21.2.48 $(id) *",
    "1791941144 b8:27:eb:e3:e7:e4 10.21.2.48 pi -x *",
    "1791941144 --iface 10.21.2.48 pi-sw2-p48 *",
    "1791959703 --server-id 2404:e80:a137:2102::48 pi-sw2-p48 00:04",
    "\u0661791941144 b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *",  # a digit isdigit() takes but int() should not
])
def test_a_line_of_the_ports_own_address_not_in_dnsmasqs_shape_is_a_failure(bad):
    with pytest.raises(release.Failed):
        release.parse_leases(LEASES + bad + "\n", PORT_48)


@pytest.mark.parametrize("other", [
    "1791941144 b8:27:eb:e3:e7:e4 10.21.0.130 Tims_MacBook 01:b8:27:eb:e3:e7:e4",  # "_" is legal in dnsmasq names
    "1791959703 T318764444 2404:e80:a137:2102::99 my_laptop 00:04:a1",  # a temporary IPv6 lease
    "1791941144 06-01:23:45:67:89:ab 10.21.0.131 ring *",  # a non-Ethernet hardware type
    "1791941144 b8:27:eb",  # another line caught half written
])
def test_other_clients_lines_never_stop_a_ports_release(other):
    duid, leases = release.parse_leases(LEASES + other + "\n", PORT_48)
    assert [str(x["address"]) for x in leases] == ["10.21.2.48", "2404:e80:a137:2102::48"]


def test_the_ports_v6_lease_without_the_duid_line_is_a_failure():
    with pytest.raises(release.Failed, match="duid"):
        release.parse_leases(LEASES.replace(f"duid {SERVER_DUID}\n", ""), PORT_48)


def test_a_read_counts_only_when_two_reads_agree(tmp_path):
    path = tmp_path / "leases"
    texts = iter(["", LEASES, LEASES])  # caught empty mid-rewrite, then whole twice

    def sleep(seconds):
        path.write_text(next(texts))

    path.write_text("1791941144 b8:27:eb")
    duid, leases = release.read_leases(path, PORT_48, sleep)
    assert len(leases) == 2


def test_a_file_that_never_reads_the_same_twice_is_a_failure(tmp_path):
    path = tmp_path / "leases"
    count = iter(range(100))

    def sleep(seconds):
        path.write_text(LEASES * (next(count) + 2))  # different on every read

    path.write_text(LEASES)
    with pytest.raises(release.Failed, match="did not read the same"):
        release.read_leases(path, PORT_48, sleep)


# --- the release ----------------------------------------------------------------------------------------------


# when the release was asked (the script's start): after every lease of LEASES was granted (expiry less 5 min)
STARTED = 1_791_965_000.0


def write(tmp_path, leases):
    (tmp_path / "ports.conf").write_text(PORTS_CONF)
    (tmp_path / "leases").write_text(leases)
    return tmp_path / "ports.conf", tmp_path / "leases"


class Gateway:
    """dnsmasq answering the tools: each release removes that lease from the file (or does not, if told)."""

    def __init__(self, leases_path, honour=True, broker_up=True):
        self.path, self.honour, self.ran, self.published, self.logged = leases_path, honour, [], [], []
        self.broker_up = broker_up

    def publish(self, record):
        """publish_record's answer: True when the broker took the record."""
        if self.broker_up:
            self.published.append(record)
        return self.broker_up

    def run(self, argv, **kwargs):
        assert kwargs["env"] == release.CHILD_ENV and kwargs["timeout"] == release.TOOL_TIMEOUT
        self.ran.append(argv)
        if self.honour:
            address = argv[2] if argv[0] == release.DHCP_RELEASE else argv[argv.index("--ip") + 1]
            lines = [line for line in self.path.read_text().splitlines() if f" {address} " not in line]
            self.path.write_text("\n".join(lines) + "\n")
        return types.SimpleNamespace(returncode=0, stderr="")

    def call(self, iface, cause, ports_conf, started=STARTED, wall=None):
        clock = iter(range(0, 100))
        return release.release_port(iface, cause, ports_conf=ports_conf, lease_file=self.path, run=self.run,
                                    publish=self.publish, log=lambda p, m: self.logged.append(m),
                                    sleep=lambda s: None, clock=lambda: next(clock), started=started,
                                    wall=lambda: started + 60 if wall is None else wall)


def test_both_leases_of_the_port_are_released_with_dnsmasqs_tools_and_logged(tmp_path):
    ports_conf, leases = write(tmp_path, LEASES)
    gw = Gateway(leases)
    assert gw.call("v2248", "link-down", ports_conf) == 2
    assert gw.ran == [
        ["/usr/bin/dhcp_release", "v2248", "10.21.2.48", "b8:27:eb:e3:e7:e4"],
        ["/usr/bin/dhcp_release6", "--iface", "v2248", "--ip", "2404:e80:a137:2102::48", "--client-id", CLIENT_DUID,
         "--iaid", "318764444", "--server-id", SERVER_DUID],
    ]
    assert gw.logged == ["released v4 10.21.2.48 b8:27:eb:e3:e7:e4 on v2248 (cause: link-down)",
                         "released v6 2404:e80:a137:2102::48 IAID 318764444 on v2248 (cause: link-down)"]
    assert [(r["event"], r["switch"], r["port"], r["hostname"], r["family"], r["cause"]) for r in gw.published] == [
        ("released", 2, 48, "pi-sw2-p48", 4, "link-down"), ("released", 2, 48, "pi-sw2-p48", 6, "link-down")]
    # another port's lease is untouched
    assert " 10.21.1.1 " in leases.read_text()


def test_a_client_id_is_passed_exactly_as_the_file_has_it(tmp_path):
    ports_conf, leases = write(tmp_path, LEASES)
    gw = Gateway(leases)
    gw.call("v2101", "power-off", ports_conf)
    assert gw.ran == [["/usr/bin/dhcp_release", "v2101", "10.21.1.1", "98:fe:54:13:f5:9c", "01:98:fe:54:13:f5:9c"]]


def test_a_port_with_no_lease_releases_nothing(tmp_path):
    ports_conf, leases = write(tmp_path, LEASES)
    gw = Gateway(leases)
    (tmp_path / "ports.conf").write_text(PORTS_CONF + "interface=v2203\ndhcp-range=tag:v2203,10.21.2.3,10.21.2.3,"
                                                      "255.255.0.0,5m\n")
    assert gw.call("v2203", "down-port", ports_conf) == 0
    assert gw.ran == [] and gw.published == []


def test_a_lease_still_there_after_the_release_is_a_failure(tmp_path):
    ports_conf, leases = write(tmp_path, LEASES)
    gw = Gateway(leases, honour=False)
    with pytest.raises(release.Failed, match="still leased"):
        gw.call("v2248", "link-down", ports_conf)
    assert gw.published == []


def test_a_release_whose_record_is_not_published_still_releases_and_says_so(tmp_path):
    ports_conf, leases = write(tmp_path, LEASES)
    gw = Gateway(leases, broker_up=False)
    with pytest.raises(release.Unpublished, match="released 2, but 2 lease record"):
        gw.call("v2248", "link-down", ports_conf)
    # both leases were released and logged before the records were lost
    assert len(gw.ran) == 2 and " 10.21.2.48 " not in leases.read_text()
    assert gw.logged == ["released v4 10.21.2.48 b8:27:eb:e3:e7:e4 on v2248 (cause: link-down)",
                         "released v6 2404:e80:a137:2102::48 IAID 318764444 on v2248 (cause: link-down)"]


def test_one_record_lost_of_two_is_still_unpublished_and_the_other_is_sent(tmp_path):
    ports_conf, leases = write(tmp_path, LEASES)
    gw = Gateway(leases)
    answers = iter([True, False])  # the v4 record reaches the broker, the v6 one does not

    def publish(record):
        took = next(answers)
        if took:
            gw.published.append(record)
        return took
    gw.publish = publish
    with pytest.raises(release.Unpublished, match="released 2, but 1 lease record"):
        gw.call("v2248", "link-down", ports_conf)
    assert [r["family"] for r in gw.published] == [4]


def test_a_tool_that_fails_is_a_failure(tmp_path):
    ports_conf, leases = write(tmp_path, LEASES)
    gw = Gateway(leases)
    gw.run = lambda argv, **k: types.SimpleNamespace(returncode=255, stderr="bind failed")
    with pytest.raises(release.Failed, match="exited 255"):
        gw.call("v2248", "link-down", ports_conf)


# --- a lease granted after the release was asked (#453) --------------------------------------------------------


V4_48 = ipaddress.ip_address("10.21.2.48")
V6_48 = ipaddress.ip_address("2404:e80:a137:2102::48")


def test_the_ports_lease_time_is_read_for_each_of_its_addresses():
    assert release.port_lease_times(PORTS_CONF, "v2248") == {V4_48: 300, V6_48: 300}


@pytest.mark.parametrize("field, seconds", [
    ("45s", 120),  # dnsmasq raises a lease time under two minutes to 120 s (option.c, dhcp-range)
    ("120s", 120), ("5m", 300), ("12h", 43200), ("2d", 172800), ("1w", 604800), ("5M", 300), ("infinite", None),
])
def test_dnsmasqs_lease_time_forms_are_read_as_it_reads_them(field, seconds):
    text = f"interface=v2248\ndhcp-range=tag:v2248,10.21.2.48,10.21.2.48,255.255.0.0,{field}\n"
    assert release.port_lease_times(text, "v2248") == {V4_48: seconds}


@pytest.mark.parametrize("line", [
    "dhcp-range=tag:v2248,10.21.2.48,10.21.2.48,255.255.0.0",  # no lease time: dnsmasq would take its default
    "dhcp-range=tag:v2248,2404:e80:a137:2102::48,2404:e80:a137:2102::48,off-link,64",  # "64" is the prefix length
    "dhcp-range=tag:v2248,10.21.2.48,10.21.2.48,255.255.0.0,300",  # a bare number cannot be told from a field
    "dhcp-range=tag:v2248,10.21.2.48,10.21.2.48,255.255.0.0,5x",
    "dhcp-range=tag:v2248,10.21.2.48,10.21.2.48,255.255.0.0,deprecated",
])
def test_a_lease_time_that_cannot_be_read_is_a_failure_and_nothing_is_released(tmp_path, line):
    with pytest.raises(release.Failed, match="lease time"):
        release.port_lease_times(f"interface=v2248\n{line}\n", "v2248")
    ports_conf, leases = write(tmp_path, LEASES)
    ports_conf.write_text(f"interface=v2248\n{line}\n")
    gw = Gateway(leases)
    with pytest.raises(release.Failed, match="lease time"):
        gw.call("v2248", "power-cycle", ports_conf)
    assert gw.ran == [] and gw.published == []


def test_at_a_link_down_the_boards_lease_was_granted_before_and_is_released(tmp_path):
    """The switch poller's own case: the link goes down, then the script starts, so the board's lease is older."""
    granted = STARTED - 100
    ports_conf, leases = write(tmp_path, f"{int(granted) + 300} b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *\n")
    gw = Gateway(leases)
    assert gw.call("v2248", "link-down", ports_conf) == 1
    assert gw.ran == [["/usr/bin/dhcp_release", "v2248", "10.21.2.48", "b8:27:eb:e3:e7:e4"]]
    assert gw.logged == ["released v4 10.21.2.48 b8:27:eb:e3:e7:e4 on v2248 (cause: link-down)"]


def test_a_lease_renewed_late_in_its_life_but_before_the_cut_is_released(tmp_path):
    """dnsmasq sets the expiry to now + the lease time at every renewal (lease.c lease_set_expires): a lease first
    granted long ago and renewed 20 s before the release was asked is dated by that renewal, still before."""
    renewed = STARTED - 20
    ports_conf, leases = write(tmp_path, f"{int(renewed) + 300} b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *\n")
    gw = Gateway(leases)
    assert gw.call("v2248", "power-cycle", ports_conf) == 1


def test_a_lease_granted_after_the_release_was_asked_is_left_and_the_port_named(tmp_path):
    """The race of #453: the release waited on its lock past the port's power-on, and the board booted again."""
    granted = STARTED + 30
    ports_conf, leases = write(tmp_path, f"{int(granted) + 300} 98:fe:54:13:f5:4e 10.21.2.48 pi-sw2-p48 *\n")
    gw = Gateway(leases)
    assert gw.call("v2248", "power-cycle", ports_conf, wall=STARTED + 35) == 0
    assert gw.ran == [] and gw.published == []
    assert gw.logged == ["v2248: left 1 lease granted after the release was asked (cause: power-cycle)"]
    assert "10.21.2.48" not in gw.logged[0] and "98:fe" not in gw.logged[0]


def test_a_lease_dated_in_the_second_the_release_was_asked_is_released_and_one_a_second_later_is_left(tmp_path):
    """dnsmasq's expiry is whole seconds from a "now" taken no later than the grant: a lease dated exactly at the
    start may have been granted before it, so only a grant dated after the start is fresh."""
    ports_conf, leases = write(tmp_path, f"{int(STARTED) + 300} b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *\n")
    gw = Gateway(leases)
    assert gw.call("v2248", "power-cycle", ports_conf, wall=STARTED + 5) == 1
    ports_conf, leases = write(tmp_path, f"{int(STARTED) + 1 + 300} 98:fe:54:13:f5:4e 10.21.2.48 pi-sw2-p48 *\n")
    gw = Gateway(leases)
    assert gw.call("v2248", "power-cycle", ports_conf, wall=STARTED + 5) == 0
    assert gw.ran == []


def test_two_boards_on_one_port_the_old_lease_is_released_and_the_fresh_one_left(tmp_path):
    """The old board's IPv6 lease from before the cut, and the new board's IPv4 lease from after it."""
    text = (f"{int(STARTED) + 30 + 300} 98:fe:54:13:f5:4e 10.21.2.48 pi-sw2-p48 *\n"
            f"duid {SERVER_DUID}\n"
            f"{int(STARTED) - 200 + 300} 318764444 2404:e80:a137:2102::48 pi-sw2-p48 {CLIENT_DUID}\n")
    ports_conf, leases = write(tmp_path, text)
    gw = Gateway(leases)
    assert gw.call("v2248", "power-cycle", ports_conf, wall=STARTED + 40) == 1
    assert [argv[0] for argv in gw.ran] == ["/usr/bin/dhcp_release6"]
    assert [r["family"] for r in gw.published] == [6]
    assert gw.logged == ["v2248: left 1 lease granted after the release was asked (cause: power-cycle)",
                         "released v6 2404:e80:a137:2102::48 IAID 318764444 on v2248 (cause: power-cycle)"]
    assert " 10.21.2.48 " in leases.read_text()


def test_a_lease_with_no_expiry_cannot_be_dated_and_is_released(tmp_path):
    """An expiry of 0 is dnsmasq's infinite lease (lease.c lease_set_expires): nothing proves it fresh."""
    ports_conf, leases = write(tmp_path, "0 b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *\n")
    gw = Gateway(leases)
    assert gw.call("v2248", "power-cycle", ports_conf) == 1


def test_a_port_whose_lease_time_is_infinite_has_its_leases_released(tmp_path):
    ports_conf, leases = write(tmp_path, f"{int(STARTED) + 400} b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *\n")
    ports_conf.write_text("interface=v2248\ndhcp-range=tag:v2248,10.21.2.48,10.21.2.48,255.255.0.0,infinite\n")
    gw = Gateway(leases)
    assert gw.call("v2248", "power-cycle", ports_conf) == 1


def test_a_lease_granted_under_an_earlier_longer_lease_time_is_released(tmp_path):
    """Its expiry is further off than a lease granted now could have: it is not dated by today's lease time."""
    ports_conf, leases = write(tmp_path, f"{int(STARTED) + 36000} b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *\n")
    gw = Gateway(leases)
    assert gw.call("v2248", "power-cycle", ports_conf) == 1


def test_a_lease_granted_after_the_release_does_not_count_as_the_old_one_still_there(tmp_path):
    """The new board leases the address the moment the old lease is gone: the release still confirms."""
    ports_conf, leases = write(tmp_path, f"{int(STARTED) - 100 + 300} b8:27:eb:e3:e7:e4 10.21.2.48 pi-sw2-p48 *\n")
    gw = Gateway(leases)
    run = gw.run

    def released_then_leased_again(argv, **kwargs):
        done = run(argv, **kwargs)
        leases.write_text(f"{int(STARTED) + 50 + 300} 98:fe:54:13:f5:4e 10.21.2.48 pi-sw2-p48 *\n")
        return done
    gw.run = released_then_leased_again
    assert gw.call("v2248", "power-cycle", ports_conf, wall=STARTED + 55) == 1
    assert [r["mac"] for r in gw.published] == ["b8:27:eb:e3:e7:e4"]


def test_main_dates_the_leases_by_its_start_before_the_lock(installed, monkeypatch):
    times = iter([1000.0, 2000.0])
    monkeypatch.setattr(release.time, "time", lambda: next(times))
    order = []
    monkeypatch.setattr(release, "take_lock", lambda lock: order.append(("lock", release.time.time())))
    monkeypatch.setattr(release, "release_port", lambda *a, **k: order.append(("release", k["started"])))
    assert release.main(["v2248", "--cause", "power-cycle"]) == 0
    assert order == [("lock", 2000.0), ("release", 1000.0)]


# --- the lease event script -----------------------------------------------------------------------------------

NOW = 1_791_941_000.0
ENV = {"DNSMASQ_INTERFACE": "v2248", "DNSMASQ_LEASE_EXPIRES": "1791941300", "DNSMASQ_TIME_REMAINING": "300"}
PORTS = event.port_table(PORTS_CONF)


def test_a_new_v4_lease_is_a_record_with_the_shared_names():
    doc = event.record(["add", "b8:27:eb:e3:e7:e4", "10.21.2.48", "pi-sw2-p48"], ENV, NOW, PORTS)
    assert doc == {"schema": 1, "switch": 2, "port": 48, "hostname": "pi-sw2-p48", "at": "2026-10-14T01:23:20+00:00",
                   "event": "add", "family": 4, "address": "10.21.2.48", "mac": "b8:27:eb:e3:e7:e4", "server": None,
                   "lifetime_s": 300, "acked_at": "2026-10-14T01:23:20+00:00", "expires": 1791941300,
                   "interface": "v2248"}


def test_a_renewal_is_an_ack_and_a_restart_reread_of_an_older_lease_is_not():
    # both come as "old", and on IPv4 both carry DNSMASQ_DATA_MISSING=1 (dnsmasq 2.91): the time left tells them apart
    renewal = event.record(["old", "b8:27:eb:e3:e7:e4", "10.21.2.48"], {**ENV, "DNSMASQ_DATA_MISSING": "1"}, NOW,
                           PORTS)
    reread = event.record(["old", "b8:27:eb:e3:e7:e4", "10.21.2.48"],
                          {**ENV, "DNSMASQ_DATA_MISSING": "1", "DNSMASQ_TIME_REMAINING": "170"}, NOW, PORTS)
    assert renewal["acked_at"] is not None and renewal["lifetime_s"] == 300
    assert reread["acked_at"] is None


def test_the_port_table_maps_each_ports_own_two_addresses_to_its_interface_and_lease_time():
    assert PORTS == {
        ipaddress.ip_address("10.21.1.1"): ("v2101", 300),
        ipaddress.ip_address("2404:e80:a137:2101::1"): ("v2101", 300),
        ipaddress.ip_address("10.21.2.48"): ("v2248", 300),
        ipaddress.ip_address("2404:e80:a137:2102::48"): ("v2248", 300),
    }  # the quarantine range (10.21.0.128-150) is not one address, so it is no port's
    assert event.port_table("dhcp-range=tag:v2248,10.21.2.48,10.21.2.48,255.255.0.0,12h\n") == {
        ipaddress.ip_address("10.21.2.48"): ("v2248", 43200)}


def test_a_v6_lease_takes_its_mac_from_the_environment():
    doc = event.record(["add", CLIENT_DUID, "2404:e80:a137:2102::48"], {**ENV, "DNSMASQ_MAC": "b8:27:eb:e3:e7:e4"},
                       NOW, PORTS)
    assert (doc["family"], doc["mac"]) == (6, "b8:27:eb:e3:e7:e4")


@pytest.mark.parametrize("args, env", [
    (["add", "b8:27:eb:e3:e7:e4", "10.21.0.130"], {"DNSMASQ_INTERFACE": "eth-local"}),  # the quarantine pool
    (["add", "b8:27:eb:e3:e7:e4", "10.21.2.47"], ENV),  # an address that is no port's own, whatever the interface
    (["tftp", "52624", "10.21.2.48", "/srv/tftp/bootcode.bin"], ENV),
    (["init"], {}),
    (["arp-add", "b8:27:eb:e3:e7:e4", "10.21.2.48"], ENV),
    (["add", "b8:27:eb:e3:e7:e4", "not-an-address"], ENV),
])
def test_anything_but_a_per_port_lease_event_is_not_published(args, env):
    assert event.record(args, env, NOW, PORTS) is None


def test_a_netboot_file_that_was_sent_is_a_record_of_its_port():
    assert event.netboot_record(["tftp", "52624", "10.21.2.48", "/srv/tftp/5a3b/bootcode.bin"], NOW, PORTS) == {
        "schema": 1, "switch": 2, "port": 48, "hostname": "pi-sw2-p48", "at": "2026-10-14T01:23:20+00:00",
        "file": "bootcode.bin", "bytes": 52624, "address": "10.21.2.48", "interface": "v2248"}


@pytest.mark.parametrize("args", [
    ["tftp", "52624", "10.21.0.130", "/srv/tftp/bootcode.bin"],  # the quarantine pool is no port's
    ["tftp", "52624", "not-an-address", "/srv/tftp/bootcode.bin"],
    ["tftp", "many", "10.21.2.48", "/srv/tftp/bootcode.bin"],
    ["tftp", "0", "10.21.2.48", "/srv/tftp/"],
    ["tftp", "52624", "10.21.2.48"],
    ["add", "b8:27:eb:e3:e7:e4", "10.21.2.48", "pi-sw2-p48"],
])
def test_anything_but_a_file_sent_to_a_port_is_no_netboot_record(args):
    assert event.netboot_record(args, NOW, PORTS) is None


@pytest.fixture()
def gateway_ports(tmp_path, monkeypatch):
    """The event script's ports.conf: the gateway's two port shapes, and port 30 of switch 2 beside port 2."""
    path = tmp_path / "ports.conf"
    path.write_text(PORTS_CONF + V2202_V2230)
    monkeypatch.setattr(event, "PORTS_CONF", str(path))


# as roles/pxe/templates/ports.conf.j2 renders switch 2's ports 2 and 30: both IPv6 ranges in 2404:e80:a137:2102::/64
V2202_V2230 = """\
interface=v2202
dhcp-range=tag:v2202,10.21.2.2,10.21.2.2,255.255.0.0,5m
dhcp-range=tag:v2202,2404:e80:a137:2102::2,2404:e80:a137:2102::2,off-link,64,5m
interface=v2230
dhcp-range=tag:v2230,10.21.2.30,10.21.2.30,255.255.0.0,5m
dhcp-range=tag:v2230,2404:e80:a137:2102::30,2404:e80:a137:2102::30,off-link,64,5m
"""


def published(monkeypatch):
    sent = []
    monkeypatch.setattr(event, "hand_over", lambda kind, doc: sent.append(doc))
    return sent


def test_a_v6_lease_is_filed_under_its_addresss_port_not_the_interface_dnsmasq_names(gateway_ports, monkeypatch):
    # what dnsmasq gave the script on the welland gateway on 14 Oct 2026 for the hub Pi on switch 2 port 30: its log
    # said DHCPREPLY(v2230), the script was told DNSMASQ_INTERFACE=v2202 (every port of a switch shares the /64)
    sent = published(monkeypatch)
    env = {"DNSMASQ_INTERFACE": "v2202", "DNSMASQ_MAC": "98:fe:54:13:f5:9c", "DNSMASQ_LEASE_EXPIRES": "1791957002",
           "DNSMASQ_TIME_REMAINING": "300", "DNSMASQ_IAID": "318764444"}
    event.main(["old", "00:03:00:01:98:fe:54:13:f5:9c", "2404:e80:a137:2102::30", "rpi5-new-13f59c"], env, NOW)
    (doc,) = sent
    assert (doc["switch"], doc["port"], doc["hostname"], doc["interface"]) == (2, 30, "pi-sw2-p30", "v2230")


def test_a_v4_lease_is_filed_under_its_addresss_port_too(gateway_ports, monkeypatch):
    sent = published(monkeypatch)
    event.main(["old", "98:fe:54:13:f5:9c", "10.21.2.30", "pi-sw2-p30"], {**ENV, "DNSMASQ_INTERFACE": "v2202"}, NOW)
    assert [(d["port"], d["interface"]) for d in sent] == [(30, "v2230")]


def test_without_ports_conf_nothing_is_published(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(event, "PORTS_CONF", str(tmp_path / "absent" / "ports.conf"))
    sent = published(monkeypatch)
    assert event.main(["add", "b8:27:eb:e3:e7:e4", "10.21.2.48"], ENV, NOW) == 0
    assert sent == [] and "ports.conf" in capsys.readouterr().err


@pytest.mark.parametrize("args", [["add", "b8:27:eb:e3:e7:e4", "10.21.2.48"],
                                  ["tftp", "52624", "10.21.2.48", "/srv/tftp/bootcode.bin"]])
def test_the_event_script_exits_0_and_says_when_nothing_takes_its_record(gateway_ports, tmp_path, monkeypatch, capsys,
                                                                         args):
    monkeypatch.setattr(event, "SOCKET", str(tmp_path / "absent"))
    assert event.main(args, ENV, NOW) == 0
    assert "10.21.2.48 not published: [Errno 2]" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["bootcode.bin", "start.elf", "start4.elf", "config.txt", "cmdline.txt", "kernel8.img",
                                  "kernel_2712.img", "initramfs7", "initramfs_2712", "default-arm-sunxi", "vmlinuz",
                                  "initrd.img"])
def test_the_files_that_say_how_far_a_boot_got_are_published(gateway_ports, monkeypatch, name):
    sent = published(monkeypatch)
    event.main(["tftp", "1", "10.21.2.48", f"/srv/tftp/{name}"], {}, NOW)
    assert [d["file"] for d in sent] == [name]


@pytest.mark.parametrize("name", ["fixup.dat", "bcm2710-rpi-3-b-plus.dtb", "overlays/disable-bt.dtbo", "overlay_map.dtb",
                                  "overlays/README", ""])
def test_the_other_boot_files_are_not(monkeypatch, name):
    monkeypatch.setattr(event, "PORTS_CONF", "/absent: not even read")
    sent = published(monkeypatch)
    assert event.main(["tftp", "1", "10.21.2.48", f"/srv/tftp/{name}"], {}, NOW) == 0 and sent == []


# --- the service that publishes the records --------------------------------------------------------------------


@pytest.fixture()
def gateway_socket(tmp_path, monkeypatch):
    """The socket systemd makes for the service, where the event script looks for it."""
    monkeypatch.chdir(tmp_path)  # a socket's path has about 100 characters at most, and tmp_path can be longer
    monkeypatch.setattr(event, "SOCKET", "gw.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind("gw.sock")
        yield sock


def serve(sock):
    threading.Thread(target=publisher.serve, args=(sock, "welland", "10.21.0.1"), daemon=True).start()


def test_each_record_goes_from_the_script_to_its_topic_in_order(gateway_ports, gateway_socket, monkeypatch):
    ran = queue.Queue()
    monkeypatch.setattr(publisher.subprocess, "run",
                        lambda argv, **k: ran.put((argv, k["timeout"])) or types.SimpleNamespace(returncode=0))
    serve(gateway_socket)
    event.main(["add", "b8:27:eb:e3:e7:e4", "10.21.2.48"], ENV, NOW)
    event.main(["tftp", "52624", "10.21.2.48", "/srv/tftp/bootcode.bin"], {}, NOW)
    (lease, timeout), (netboot, _) = ran.get(timeout=5), ran.get(timeout=5)
    assert lease[:7] == ["/usr/bin/mosquitto_pub", "-h", "10.21.0.1", "-q", "1", "-t", "fpgas/welland/gw/lease"]
    assert json.loads(lease[-1]) == event.record(["add", "b8:27:eb:e3:e7:e4", "10.21.2.48"], ENV, NOW, PORTS)
    assert netboot[6] == "fpgas/welland/gw/netboot" and json.loads(netboot[-1])["file"] == "bootcode.bin"
    assert timeout == publisher.TIMEOUT


@pytest.mark.parametrize("service", ["running", "stuck"])
def test_the_script_never_waits_for_a_broker_that_hangs(gateway_ports, gateway_socket, monkeypatch, capsys, service):
    """A boot of the whole fleet against a broker that hangs: every call returns in milliseconds, the queues have an
    end, and what they cannot hold is said. "stuck": the service does not even take the records off the socket."""
    # for good: a thread that went on after the test would publish with the real mosquitto_pub
    monkeypatch.setattr(publisher.subprocess, "run", lambda argv, **k: threading.Event().wait())
    monkeypatch.setattr(publisher, "QUEUE", 50)
    if service == "running":
        serve(gateway_socket)
    took = []
    for n in range(1500):
        start = time.perf_counter()
        assert event.main(["tftp", "1", "10.21.2.48", "/srv/tftp/kernel8.img"], {}, NOW) == 0
        took.append(time.perf_counter() - start)
    assert sorted(took)[len(took) // 2] < 0.005 and max(took) < 0.5  # the longest is the test machine's own pause
    err = capsys.readouterr().err
    if service == "running":
        assert err.count("records dropped: 50 were waiting for the broker") == 1  # once a minute, not once a record
    else:
        assert "kernel8.img 10.21.2.48 not published: [Errno 11]" in err


FAKE_SUB = """#!/bin/sh
echo "$@" > sub.args
echo "$XDG_CONFIG_HOME" > sub.login
touch broker.log
exec tail -n +1 -f broker.log
"""


@pytest.fixture()
def fake_broker(gateway_socket, tmp_path, monkeypatch):
    """A broker that is a file: mosquitto_pub adds to it, mosquitto_sub follows it. The publishing can be broken."""
    (tmp_path / "sub").write_text(FAKE_SUB)
    (tmp_path / "sub").chmod(0o755)
    monkeypatch.setattr(checker, "MOSQUITTO_SUB", str(tmp_path / "sub"))
    monkeypatch.setattr(checker, "SOCKET", "gw.sock")
    monkeypatch.setattr(checker, "WAIT", 4)
    (tmp_path / "login").mkdir()
    (tmp_path / "login" / "mosquitto_sub").write_text("-u fpgas-gateway\n-P x\n")
    monkeypatch.setattr(checker, "BROKER_LOGIN", str(tmp_path / "login"))
    published = []

    def publish(site, broker, kind, record):
        published.append((site, broker, kind))
        with open("broker.log", "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
    monkeypatch.setattr(publisher, "publish", publish)
    return published


def test_verify_passes_when_a_record_comes_back_from_the_broker(gateway_socket, fake_broker, tmp_path):
    serve(gateway_socket)
    assert checker.check("welland", "10.21.0.1") is None
    assert fake_broker[0] == ("welland", "10.21.0.1", "check")
    assert (tmp_path / "sub.args").read_text() == "-h 10.21.0.1 -t fpgas/welland/gw/check\n"
    # logged in, from the options file: the password is not on the command line
    assert (tmp_path / "sub.login").read_text() == f"{tmp_path / 'login'}\n"


def test_verify_fails_without_the_broker_login(fake_broker, monkeypatch, tmp_path):
    """An anonymous mosquitto_sub would be sent nothing (fpgas.online-site issue 258): say what is missing instead."""
    monkeypatch.setattr(checker, "BROKER_LOGIN", str(tmp_path / "absent"))
    assert checker.check("welland", "10.21.0.1") == (
        f"no broker login at {tmp_path / 'absent'}/mosquitto_sub: roles/mqtt_credentials makes it")


def test_the_child_leaves_the_record_as_the_real_script_does(gateway_socket, fake_broker, monkeypatch):
    """leave_as() runs LEAVE in a child; here as this test's own user (becoming another needs root)."""
    import getpass
    monkeypatch.setattr(checker, "become", lambda name: None)
    serve(gateway_socket)
    assert checker.check("welland", "10.21.0.1", leave=checker.leave_as(getpass.getuser())) is None
    assert fake_broker[0] == ("welland", "10.21.0.1", "check")


def test_the_child_says_when_the_socket_is_full_or_gone(gateway_socket, fake_broker, monkeypatch):
    import getpass
    monkeypatch.setattr(checker, "become", lambda name: None)
    with pytest.raises(BlockingIOError):
        for _ in range(10000):
            event.hand_over("lease", {})
    with pytest.raises(BlockingIOError):
        checker.leave_as(getpass.getuser())(b"{}")
    monkeypatch.setattr(checker, "SOCKET", "gone.sock")
    with pytest.raises(OSError, match="No such file"):
        checker.leave_as(getpass.getuser())(b"{}")


def test_verify_fails_when_the_records_do_not_reach_the_broker(gateway_socket, fake_broker, monkeypatch):
    """The service runs and is active, which is all that verify looked at before (#357)."""
    monkeypatch.setattr(publisher, "publish", lambda *a: None)
    serve(gateway_socket)
    assert "no record came back on fpgas/welland/gw/check in 4 s" in checker.check("welland", "10.21.0.1")


def test_verify_waits_while_a_burst_of_records_fills_the_socket(gateway_socket, fake_broker):
    with pytest.raises(BlockingIOError):
        for _ in range(10000):
            event.hand_over("lease", {})
    threading.Timer(1.5, serve, (gateway_socket,)).start()
    assert checker.check("welland", "10.21.0.1") is None
    assert {kind for _, _, kind in fake_broker} == {"lease", "check"}


def test_verify_fails_when_nothing_takes_the_records_off_the_socket(gateway_socket, fake_broker):
    with pytest.raises(BlockingIOError):
        for _ in range(10000):
            event.hand_over("lease", {})
    assert "in 4 s (the socket's queue was full at the last try)" in checker.check("welland", "10.21.0.1")


def test_verify_fails_without_the_socket_or_the_broker(fake_broker, monkeypatch):
    monkeypatch.setattr(checker, "SOCKET", "gone.sock")
    assert "the record was not taken at gone.sock" in checker.check("welland", "10.21.0.1")
    monkeypatch.setattr(checker, "SOCKET", "gw.sock")
    monkeypatch.setattr(checker, "MOSQUITTO_SUB", "/usr/bin/false")
    assert checker.check("welland", "10.21.0.1") == (
        "mosquitto_sub on the broker 10.21.0.1 ended with 1 (see `systemctl status mosquitto`); it said nothing")
    monkeypatch.setattr(checker, "MOSQUITTO_SUB", "/usr/bin/not-installed")
    assert checker.check("welland", "10.21.0.1").startswith("/usr/bin/not-installed is not there")


def test_mosquitto_subs_own_words_come_last_after_the_advice(fake_broker, monkeypatch, tmp_path):
    # #384: the advice first, mosquitto_sub's stderr quoted at the end.
    sub = tmp_path / "mosquitto_sub"
    sub.write_text("#!/bin/sh\necho 'Error: Connection refused' >&2\nexit 14\n")
    sub.chmod(0o755)
    monkeypatch.setattr(checker, "SOCKET", "gw.sock")
    monkeypatch.setattr(checker, "MOSQUITTO_SUB", str(sub))
    assert checker.check("welland", "10.21.0.1") == (
        "mosquitto_sub on the broker 10.21.0.1 ended with 14 (see `systemctl status mosquitto`); "
        'it said: "Error: Connection refused"')


def test_the_journal_names_a_verify_record_without_empty_fields(monkeypatch, capsys):
    monkeypatch.setattr(publisher, "MOSQUITTO_PUB", "/usr/bin/false")
    publisher.publish("welland", "10.21.0.1", "check", {"token": "x"})
    publisher.publish("welland", "10.21.0.1", "lease", {"event": "old", "address": "10.21.1.1"})
    err = capsys.readouterr().err
    assert "publish: check not published: mosquitto_pub exited 1" in err
    assert "publish: lease old 10.21.1.1 not published" in err


def test_verify_uses_the_socket_and_the_config_of_the_real_scripts():
    assert (checker.SOCKET, checker.EVENTS_CONF) == ("/run/fpgas-gateway-publish.sock", publisher.EVENTS_CONF)
    assert checker.WAIT > publisher.TIMEOUT


def test_a_full_queue_keeps_the_newest_records(gateway_socket, monkeypatch):
    waiting, at_the_broker, receive = [], threading.Event(), publisher.receive
    monkeypatch.setattr(publisher, "QUEUE", 3)
    monkeypatch.setattr(publisher, "receive", lambda sock, q: waiting.append(q) or receive(sock, q))
    monkeypatch.setattr(publisher, "publish", lambda *a: at_the_broker.set() or threading.Event().wait())
    serve(gateway_socket)
    event.hand_over("lease", {"n": 0})
    assert at_the_broker.wait(5)  # this one, and the others wait
    for n in range(1, 9):
        event.hand_over("lease", {"n": n})
    end = time.monotonic() + 5
    while (kept := [doc["n"] for _, doc in list(waiting[0].queue)]) != [6, 7, 8] and time.monotonic() < end:
        time.sleep(0.01)
    assert kept == [6, 7, 8]


def test_an_error_nobody_thought_of_ends_the_service_not_one_thread(monkeypatch, capsys):
    """Else the service would look alive and publish nothing; systemd starts it again."""
    def broken(*args):
        raise MemoryError("out of it")
    exits = []
    monkeypatch.setattr(publisher, "publish", broken)
    monkeypatch.setattr(publisher.os, "_exit", exits.append)
    waiting = queue.Queue()
    waiting.put(("lease", {}))
    publisher.publish_all(waiting, "welland", "10.21.0.1")
    assert exits == [1] and "MemoryError: out of it" in capsys.readouterr().err


@pytest.mark.parametrize("fault, says", [
    (lambda argv, **k: types.SimpleNamespace(returncode=5, stderr="Connection refused"), "exited 5: Connection refused"),
    (lambda argv, **k: (_ for _ in ()).throw(publisher.subprocess.TimeoutExpired(argv, 3)), "timed out after 3 seconds"),
])
def test_a_record_the_broker_did_not_take_is_said(monkeypatch, capsys, fault, says):
    monkeypatch.setattr(publisher.subprocess, "run", fault)
    publisher.publish("welland", "10.21.0.1", "lease", {"event": "add", "address": "10.21.2.48"})
    err = capsys.readouterr().err
    assert "lease add 10.21.2.48 not published" in err and says in err


@pytest.mark.parametrize("data", [b"", b"not json", b"[]", b'{"kind": "port", "record": {}}',
                                  b'{"kind": "../x", "record": {}}', b'{"kind": "lease"}', b"\xff\xfe"])
def test_anything_but_a_record_is_ignored(data):
    with pytest.raises(ValueError):
        publisher.parse(data)


@pytest.mark.parametrize("text", ["site=welland\n", "broker=10.21.0.1\n", "site=Wel land\nbroker=10.21.0.1\n",
                                  "site=welland\nbroker=gateway\n"])
def test_a_config_without_a_site_and_a_broker_address_is_refused(tmp_path, text):
    path = tmp_path / "lease-events.conf"
    path.write_text(text)
    for module in (release, publisher):
        with pytest.raises(ValueError):
            module.read_config(path)


# --- the release script's main(), past the arguments ------------------------------------------------------------


@pytest.fixture()
def installed(tmp_path, monkeypatch):
    """The release script's file constants pointed at test files, as an installed host has them."""
    ports_conf, leases = write(tmp_path, LEASES)
    monkeypatch.setattr(release, "PORTS_CONF", str(ports_conf))
    monkeypatch.setattr(release, "LEASE_FILE", str(leases))
    monkeypatch.setattr(release, "LOCK_FILE", str(tmp_path / "lock"))
    monkeypatch.setattr(release.syslog, "syslog", lambda *a: None)
    published = []
    monkeypatch.setattr(release, "publish_record", lambda record: published.append(record) or True)
    return leases, published


def test_main_releases_and_exits_0(installed, monkeypatch):
    leases, published = installed
    gw = Gateway(leases)
    monkeypatch.setattr(release.subprocess, "run", gw.run)
    assert release.main(["v2248", "--cause", "power-off"]) == 0
    assert len(gw.ran) == 2 and [r["cause"] for r in published] == ["power-off", "power-off"]


def test_main_exits_1_when_the_lease_is_still_there(installed, monkeypatch):
    leases, published = installed
    gw = Gateway(leases, honour=False)
    monkeypatch.setattr(release.subprocess, "run", gw.run)
    monkeypatch.setattr(release, "CONFIRM_SECONDS", 0)
    assert release.main(["v2248", "--cause", "link-down"]) == 1
    assert published == []


def test_main_exits_3_when_released_but_a_record_was_not_published(installed, monkeypatch):
    leases, _ = installed
    gw = Gateway(leases)
    monkeypatch.setattr(release.subprocess, "run", gw.run)
    monkeypatch.setattr(release, "publish_record", lambda record: False)
    assert release.main(["v2248", "--cause", "power-off"]) == 3
    assert len(gw.ran) == 2 and " 10.21.2.48 " not in leases.read_text()


def test_main_refuses_an_interface_its_ports_conf_does_not_have(installed, monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("ran a tool")
    monkeypatch.setattr(release.subprocess, "run", refuse)
    assert release.main(["v2299", "--cause", "link-down"]) == 2


def test_a_broken_lease_events_config_does_not_stop_the_release(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "EVENTS_CONF", str(tmp_path / "missing.conf"))
    logged = []
    monkeypatch.setattr(release, "log", lambda priority, message: logged.append(message))
    assert release.publish_record({"event": "released"}) is False
    assert any("not published" in m for m in logged)


def test_a_release_record_is_not_published_without_the_broker_login(tmp_path, monkeypatch):
    """Anonymous, the broker would drop it without a word (fpgas.online-site issue 258): say so in the log instead."""
    conf = tmp_path / "lease-events.conf"
    conf.write_text("site=welland\nbroker=10.21.0.1\n")
    monkeypatch.setattr(release, "EVENTS_CONF", str(conf))
    monkeypatch.setattr(release, "BROKER_LOGIN", str(tmp_path / "absent"))
    monkeypatch.setattr(release.subprocess, "run", lambda *a, **k: pytest.fail("ran mosquitto_pub"))
    logged = []
    monkeypatch.setattr(release, "log", lambda priority, message: logged.append(message))
    assert release.publish_record({"event": "released"}) is False
    assert logged == [f"lease record not published: no broker login ({tmp_path / 'absent'}/mosquitto_pub, "
                      "roles/mqtt_credentials)"]


def test_a_release_record_is_published_with_the_broker_login(tmp_path, monkeypatch):
    conf = tmp_path / "lease-events.conf"
    conf.write_text("site=welland\nbroker=10.21.0.1\n")
    (tmp_path / "login").mkdir()
    (tmp_path / "login" / "mosquitto_pub").write_text("-u fpgas-gateway\n-P x\n")
    monkeypatch.setattr(release, "EVENTS_CONF", str(conf))
    monkeypatch.setattr(release, "BROKER_LOGIN", str(tmp_path / "login"))
    calls = []
    monkeypatch.setattr(release.subprocess, "run",
                        lambda argv, **k: calls.append((argv, k)) or subprocess.CompletedProcess(argv, 0))
    assert release.publish_record({"event": "released"}) is True
    (argv, kwargs), = calls
    assert "-P" not in argv and "-u" not in argv  # the password is not on a command line
    assert kwargs["env"] == {**release.CHILD_ENV, "XDG_CONFIG_HOME": str(tmp_path / "login")}


def test_a_release_record_the_broker_refuses_is_not_published(tmp_path, monkeypatch):
    conf = tmp_path / "lease-events.conf"
    conf.write_text("site=welland\nbroker=10.21.0.1\n")
    (tmp_path / "login").mkdir()
    (tmp_path / "login" / "mosquitto_pub").write_text("-u fpgas-gateway\n-P x\n")
    monkeypatch.setattr(release, "EVENTS_CONF", str(conf))
    monkeypatch.setattr(release, "BROKER_LOGIN", str(tmp_path / "login"))
    monkeypatch.setattr(release.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 5))
    logged = []
    monkeypatch.setattr(release, "log", lambda priority, message: logged.append(message))
    assert release.publish_record({"event": "released"}) is False
    assert logged == ["lease record not published: mosquitto_pub exited 5"]


def test_the_publisher_needs_the_login_systemd_hands_over(tmp_path):
    with pytest.raises(SystemExit, match="LoadCredential=mosquitto_pub:/etc/fpgas-mqtt/mosquitto_pub"):
        publisher.login_env({})
    with pytest.raises(SystemExit):
        publisher.login_env({"CREDENTIALS_DIRECTORY": str(tmp_path)})  # handed over, but not the login
    (tmp_path / "mosquitto_pub").write_text("-u fpgas-gateway\n-P x\n")
    assert publisher.login_env({"CREDENTIALS_DIRECTORY": str(tmp_path)}) == {
        **publisher.CHILD_ENV, "XDG_CONFIG_HOME": str(tmp_path)}
    unit = (FILES / "fpgas-gateway-publish.service").read_text()
    assert "LoadCredential=mosquitto_pub:/etc/fpgas-mqtt/mosquitto_pub\n" in unit


def test_the_lock_waits_a_bounded_time_for_another_release(tmp_path):
    import fcntl
    path = tmp_path / "lock"
    with open(path, "w") as holder, open(path, "w") as second:
        fcntl.flock(holder, fcntl.LOCK_EX)
        waits = []
        with pytest.raises(release.Failed, match="another release"):
            release.take_lock(second, sleep=waits.append)
        assert len(waits) == release.LOCK_SECONDS * 2
        fcntl.flock(holder, fcntl.LOCK_UN)
        release.take_lock(second, sleep=waits.append)  # free now: taken at once


def test_a_lease_from_an_earlier_longer_lease_time_reread_at_start_is_not_an_ack():
    reread = event.record(["old", "b8:27:eb:e3:e7:e4", "10.21.2.48"],
                          {**ENV, "DNSMASQ_DATA_MISSING": "1", "DNSMASQ_TIME_REMAINING": "36000"}, NOW, PORTS)
    assert reread["acked_at"] is None


def test_a_temporary_v6_lease_on_the_ports_address_is_left_to_run_out():
    text = LEASES + "1791959703 T318764444 2404:e80:a137:2102::48 pi-sw2-p48 00:04:a1\n"
    _, leases = release.parse_leases(text, PORT_48)
    assert [x.get("iaid") for x in leases] == [None, "318764444"]


def test_the_port_table_reads_the_rendered_template_and_maps_v6_by_address_not_by_shared_prefix():
    """ports.conf.j2 as roles/pxe renders it, switch 2 with 30 ports: ports 2 and 30 share the switch's /64."""
    import sys

    import jinja2

    sys.path.insert(0, str(FILES.parents[2] / "filter_plugins"))
    from port_vlans import port_vlan_map

    env = jinja2.Environment(loader=jinja2.FileSystemLoader(FILES.parent / "templates"),
                             undefined=jinja2.StrictUndefined)
    env.filters["port_vlan_map"] = port_vlan_map
    text = env.get_template("ports.conf.j2").render(
        ansible_managed="test", switches=[{"index": 2, "access_ports": 30}], pib_network="10.21",
        pib_network6_base="2404:e80:a137:21", pib_domain="test.example", eth_local="eth-local")
    table = event.port_table(text)
    assert len(table) == 60  # two addresses per port, none for the quarantine range
    assert table[ipaddress.ip_address("2404:e80:a137:2102::30")] == ("v2230", 300)
    assert table[ipaddress.ip_address("2404:e80:a137:2102::2")] == ("v2202", 300)
    assert table[ipaddress.ip_address("10.21.2.30")] == ("v2230", 300)
    assert ipaddress.ip_address("10.21.0.130") not in table
    # the release script reads the same lease time, for each port's two addresses
    assert release.port_lease_times(text, "v2230") == {ipaddress.ip_address("10.21.2.30"): 300,
                                                       ipaddress.ip_address("2404:e80:a137:2102::30"): 300}
