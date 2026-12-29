"""The package cache fetches only from the sources it is set up for.

roles/apt_cache configures apt-cacher-ng so that it fetches only from the
backends its remaps name: ForceManaged, no redirects followed, no CONNECT
tunnels. These tests fail if:
  - the template loses one of those settings, or the never-matching
    PassThroughPattern becomes one that can match,
  - a source the NFS root uses has no remap or no probe, or the stock Debian
    remap's backend is left to the package,
  - verify stops asking for a host no remap names or for a CONNECT tunnel,
  - the report page goes, or the daily cron job that runs expiration through
    it; verify stops reading the settings back, asking for the count with
    and without the credentials, or judging the last maintenance run (run
    here with ansible-playbook on scratch reports), or starts an expiration,
  - the role's acng.conf names a remap other than Debian's two or differs from
    the package's settings, the package's is not diverted first, or verify
    stops failing on a Remap- line for another remap or on AdminAuth set in
    a file other than ours (run here with ansible-playbook on a scratch
    configuration directory),
  - verify stops listing a symlinked *.conf, stops failing when the package's
    acng.conf is no longer the one the template was made from, or stops
    failing when unattended-upgrades is installed without --force-confold,
  - the credentials stop being made once, root's and acng's group's only,
    atomically and out of every log (run here with ansible-playbook),
  - the converge stops removing cache entries that no kept remap stores
    (run here with ansible-playbook on a scratch cache), or verify stops
    failing on one,
  - the VM's check from the Pi (tests/vm/apt_cache_check.py) stops asking
    for every source and every refusal, misreads the Pi's sources.list, or
    its probe script misreports an answer (run here against a local server).
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jinja2
import pytest
import yaml

from tests.vm import apt_cache_check

REPO = Path(__file__).resolve().parent.parent
ROLE = REPO / "ansible/roles/apt_cache"
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
REFUSED = "Forbidden file type or location"
NOT_AUTHORIZED = "Not Authorized"


def _render(**overrides) -> str:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    values = {
        "ansible_managed": "managed",
        "apt_cache_port": 3142,
        "apt_cache_dir": "/var/cache/apt-cacher-ng",
        "apt_cache_bind_addresses": "",
        "apt_cache_upstream_proxy": "",
        "apt_cache_remaps": DEFAULTS["apt_cache_remaps"],
        **overrides,
    }
    return env.from_string((ROLE / "templates/zzz_override.conf.j2").read_text()).render(**values)


def _settings(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        if line and not line.startswith("#") and ":" in line:
            key, value = line.split(":", 1)
            out.setdefault(key.strip(), []).append(value.strip())
    return out


def test_the_cache_fetches_only_through_remaps():
    s = _settings(_render())
    assert s["ForceManaged"] == ["1"]
    assert s["RedirMax"] == ["0"]
    assert s["PassThroughPattern"] == ["$.^"]
    # The stock report page stays: the daily expiration runs through it.
    assert "ReportPage" not in s
    assert "AdminAuth" not in s


def test_the_daily_maintenance_cron_job_is_on():
    tasks = yaml.safe_load((ROLE / "tasks/server.yml").read_text())
    task = next(t for t in tasks if t["name"] == "Keep the daily maintenance cron job on")["ansible.builtin.lineinfile"]
    assert task["path"] == "/etc/default/apt-cacher-ng"
    assert task["state"] == "absent" and re.match(task["regexp"], "NO_CRON_RUN=1")
    verify = (ROLE / "tasks/verify/main.yml").read_text()
    assert "Assert the daily maintenance cron job is on" in verify
    assert "Assert the last maintenance run fetched only through kept remaps" in verify
    assert DEFAULTS["apt_cache_cron_job"] == "/etc/cron.daily/apt-cacher-ng"


def _verify_block() -> list[dict]:
    return next(t for t in yaml.safe_load((ROLE / "tasks/verify/main.yml").read_text()) if "block" in t)["block"]


def test_verify_never_starts_a_maintenance_task():
    # Only the count is asked, with and without the credentials; no expiry,
    # import, mirror or delete, and the cost check is never overridden.
    text = (ROLE / "tasks/verify/main.yml").read_text()
    for word in ("doExpire", "ignoreTradeOff", "doImport", "doMirror", "doDelete", "justRemove", "doTruncate"):
        assert word not in text, word
    assert DEFAULTS["apt_cache_report_check"] == "doCount=1"
    count = next(t for t in _verify_block() if t["name"] == "Ask for the report page's count with the credentials")
    assert count["environment"] == {"ACNGREQ": "?{{ apt_cache_report_check }}"}


def test_verify_asks_the_count_without_and_with_the_credentials():
    assert DEFAULTS["apt_cache_admin_refused_status"] == 401
    assert DEFAULTS["apt_cache_admin_refused_reason"] == NOT_AUTHORIZED
    names = [t["name"] for t in _verify_block()]
    assert names.index("Assert the count is refused without the credentials") < names.index(
        "Assert the count answers with the credentials")
    # Nothing in verify reads the credentials file: acngtool does, as the cron job does.
    for t in _verify_block():
        if "ansible.builtin.slurp" in t:
            assert "maintlog" in t["register"], t["name"]
        assert "admin_auth_file" not in str(t.get("ansible.builtin.command", "")), t["name"]


def test_verify_reads_back_the_settings():
    assert DEFAULTS["apt_cache_settings"] == {"ForceManaged": 1, "RedirMax": 0, "PassThroughPattern": "$.^",
                                              "ReportPage": "{{ apt_cache_report_page }}"}
    s = _settings(_render())
    assert s["ForceManaged"] == ["1"] and s["RedirMax"] == ["0"] and s["PassThroughPattern"] == ["$.^"]
    task = next(t for t in _verify_block() if t["name"] == "Read acng's settings")
    assert task["ansible.builtin.command"]["argv"][3:] == ["printvar", "{{ item.key }}"]


def test_the_credential_tasks_keep_the_password_out_of_logs_and_argv():
    tasks = yaml.safe_load((ROLE / "tasks/server.yml").read_text())
    make = next(t for t in tasks if t["name"] == "Make the report page's credentials")
    assert make["no_log"] is True
    assert make["args"]["creates"] == "{{ apt_cache_admin_auth_file }}"
    script = make["ansible.builtin.shell"]
    assert "umask 077" in script and "mv -T" in script and "/dev/urandom" in script
    # The password goes only through a shell builtin (printf), never to a program's argv.
    lines = [l for l in script.splitlines() if "$pw" in l]
    assert all(l.lstrip().startswith(("pw=", "[[", "printf ")) for l in lines), lines
    mode = next(t for t in tasks if t["name"] == "The credentials file is root's, readable by acng's group only")
    assert mode["ansible.builtin.file"]["mode"] == "0640" and mode["ansible.builtin.file"]["owner"] == "root"


@pytest.mark.parametrize("proxy", ["", "http://10.99.21.1:3142"])
def test_the_settings_do_not_depend_on_the_other_options(proxy):
    s = _settings(_render(apt_cache_upstream_proxy=proxy, apt_cache_bind_addresses="10.21.0.1"))
    assert s["ForceManaged"] == ["1"] and s["PassThroughPattern"] == ["$.^"]


@pytest.mark.parametrize("target", ["bugs.debian.org:443", "changelogs.ubuntu.com:443", "example.com:443", "", "a"])
def test_the_passthrough_pattern_matches_no_target(target):
    # acng compiles it as a POSIX ERE; "$.^" needs a character after the end
    # of the string, which no engine finds. Python's re agrees on that.
    assert re.search(_settings(_render())["PassThroughPattern"][0], target) is None


def test_every_remap_has_a_backend_and_a_probe():
    for r in DEFAULTS["apt_cache_remaps"]:
        assert r["backend"].startswith(("http://", "https://")), r
        assert r["backend"].endswith("/"), r
        assert r["probe"], r


def test_the_nfs_roots_sources_all_have_a_remap():
    # The four fpgas.online repositories, Raspbian and the Raspberry Pi archive.
    paths = {r["path"] for r in DEFAULTS["apt_cache_remaps"]}
    assert {"/raspbian", "/raspberrypi", "/fpgas-online", "/fpgas-online-fpga-tools",
            "/nfsroot-watchdog", "/rpi-hwid"} <= paths
    # Debian (fixpi's armmp source) and its security archive, through the stock remaps.
    assert DEFAULTS["apt_cache_stock_paths"] == ["/debian", "/debian-security"]
    for p in DEFAULTS["apt_cache_stock_paths"]:
        assert any(probe.startswith(p + "/") for probe in DEFAULTS["apt_cache_stock_probes"]), p
    stock = {e["path"] for e in DEFAULTS["apt_cache_nfsroot_stock_prefixes"]}
    assert stock <= set(DEFAULTS["apt_cache_stock_paths"])


def test_the_stock_debian_remap_has_its_backend_written():
    tasks = yaml.safe_load((ROLE / "tasks/server.yml").read_text())
    task = next(t for t in tasks if t.get("ansible.builtin.copy", {}).get("dest") == "/etc/apt-cacher-ng/backends_debian")
    assert "apt_cache_debian_backend" in task["ansible.builtin.copy"]["content"]
    assert task["notify"] == "Restart apt-cacher-ng (apt-cache)"
    assert DEFAULTS["apt_cache_debian_backend"] == "http://deb.debian.org/debian/"


def test_verify_asks_for_unlisted_hosts_and_a_tunnel():
    text = (ROLE / "tasks/verify/main.yml").read_text()
    assert "Assert every remap serves its Release file" in text
    assert "Assert the cache refuses every host that no remap names" in text
    assert "Assert the cache refuses CONNECT tunnels" in text
    assert DEFAULTS["apt_cache_refused_status"] == 403
    assert DEFAULTS["apt_cache_refused_reason"] == REFUSED
    kinds = {p["proxy"] for p in DEFAULTS["apt_cache_refused_probes"]}
    assert kinds == {True, False}
    for p in DEFAULTS["apt_cache_refused_probes"]:
        host = (p["url"].split("//", 1)[1] if p["proxy"] else p["url"].lstrip("/")).split("/", 1)[0]
        assert host not in str(DEFAULTS["apt_cache_remaps"]), p


SOURCES = (
    "# managed\n"
    "# Raspbian, through the gateway's apt cache\n"
    "deb [ arch=armhf ] http://10.21.0.1:3142/raspbian/ bookworm main contrib non-free rpi\n"
)


def test_cache_base_is_read_from_the_raspbian_line():
    assert apt_cache_check.cache_base(SOURCES) == "http://10.21.0.1:3142"


@pytest.mark.parametrize("text", [
    "deb http://raspbian.raspberrypi.com/raspbian/ bookworm main\n",
    "deb https://apt.example.org/raspbian/ bookworm main\n",
    "# nothing\n",
])
def test_cache_base_fails_loud_on_anything_else(text):
    with pytest.raises(ValueError):
        apt_cache_check.cache_base(text)


def test_the_pi_check_asks_every_source_and_every_refusal():
    todo = apt_cache_check.checks(DEFAULTS, "http://10.21.0.1:3142")
    fetched = [c["url"] for c in todo if c["want"] == 200]
    for r in DEFAULTS["apt_cache_remaps"]:
        assert f"http://10.21.0.1:3142{r['path']}/{r['probe']}" in fetched
    for p in DEFAULTS["apt_cache_stock_probes"]:
        assert f"http://10.21.0.1:3142{p}" in fetched
    refused = [c for c in todo if c["want"] == 403]
    assert {c["kind"] for c in refused} == {"get", "proxy", "connect"}
    assert all(c["reason"] == REFUSED for c in refused if c["kind"] != "connect")
    actions = [c for c in todo if c["want"] == 401]
    assert [c["url"] for c in actions] == ["http://10.21.0.1:3142/acng-report.html?doCount=1"]
    assert actions[0]["reason"] == NOT_AUTHORIZED


class _FakeCache:
    """Answers as acng with the role's settings: remap paths 200, other hosts 403, report actions 401."""

    def __init__(self, admin_auth: bool = True) -> None:
        self.asked: list[str] = []
        asked = self.asked
        class Handler(BaseHTTPRequestHandler):
            def _answer(self, code, reason):
                self.send_response(code, reason)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                asked.append(self.path)
                if self.path.startswith(("http://", "/example.invalid/", "/ubuntu/", "/kali/", "/gentoo/")):
                    self._answer(403, REFUSED)
                elif self.path.startswith("/acng-report.html?") and admin_auth:
                    self._answer(401, NOT_AUTHORIZED)
                else:
                    self._answer(200, "OK")

            def do_CONNECT(self):
                self._answer(403, "CONNECT denied (ask the admin to allow HTTPS tunnels)")

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture
def fake_cache():
    cache = _FakeCache()
    yield cache
    cache.httpd.shutdown()


def _probe(todo: list[dict]) -> list[dict]:
    """Run the Pi's probe script as the Pi does (python3 - '<json>')."""
    asked = [{k: c[k] for k in ("kind", "url", "proxy") if k in c} for c in todo]
    out = subprocess.run([sys.executable, "-", json.dumps(asked)], input=apt_cache_check.PI_PROBE,
                         capture_output=True, text=True, timeout=60, check=True).stdout
    line = next(l for l in out.splitlines() if l.startswith(apt_cache_check.MARK))
    return json.loads(line[len(apt_cache_check.MARK):])


def test_the_probe_script_passes_a_cache_that_refuses(fake_cache):
    todo = apt_cache_check.checks(DEFAULTS, fake_cache.base)
    answers = _probe(todo)
    assert apt_cache_check.judge(todo, answers) == []


def test_the_probe_script_fails_a_cache_that_fetches_anything(fake_cache):
    # The proxy request now asks a cache that fetches from any host (it
    # answers 200): judge must name it.
    todo = apt_cache_check.checks(DEFAULTS, fake_cache.base)
    answers = _probe(todo)
    proxied = next(i for i, c in enumerate(todo) if c["kind"] == "proxy")
    answers[proxied] = {"status": 200, "reason": "OK"}
    bad = apt_cache_check.judge(todo, answers)
    assert len(bad) == 1 and "proxy" in bad[0]


def test_the_probe_script_fails_a_cache_without_credentials():
    cache = _FakeCache(admin_auth=False)
    try:
        todo = apt_cache_check.checks(DEFAULTS, cache.base)
        answers = _probe(todo)
    finally:
        cache.httpd.shutdown()
    assert [p for p in cache.asked if "acng-report" in p] == ["/acng-report.html?doCount=1"]
    bad = apt_cache_check.judge(todo, answers)
    assert len(bad) == 1 and "doCount" in bad[0]


def test_judge_fails_a_short_answer_list():
    todo = apt_cache_check.checks(DEFAULTS, "http://10.21.0.1:3142")
    assert apt_cache_check.judge(todo, []) != []


def test_the_vm_harness_runs_the_pi_check():
    text = (REPO / "tests/vm/run_tests.py").read_text()
    assert "apt_cache_check.run(" in text


def _run_tasks(tmp_path, source: Path, names: list[str], cache: Path, **extra) -> subprocess.CompletedProcess:
    """The named tasks of a role task file, run by ansible-playbook on localhost against `cache`."""
    tasks = yaml.safe_load(source.read_text())
    if any("block" in t for t in tasks):
        tasks = next(t for t in tasks if "block" in t)["block"]
    wanted = [t for t in tasks if t["name"] in names]
    assert [t["name"] for t in wanted] == names
    for t in wanted:
        # Not root here: no handlers, and the file keeps this user as owner.
        t.pop("notify", None)
        t.get("ansible.builtin.file", {}).pop("owner", None)
    play_vars = {k: DEFAULTS[k] for k in ("apt_cache_remaps", "apt_cache_stock_remap_names", "apt_cache_kept_entries")}
    play_vars["apt_cache_dir"] = str(cache)
    play_vars.update(extra)
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False, "vars": play_vars, "tasks": wanted}]))
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    env = dict(os.environ, ANSIBLE_CONFIG=str(tmp_path / "ansible.cfg"),
               ANSIBLE_COLLECTIONS_PATH=str(tmp_path / "no-collections"),
               ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default", ANSIBLE_NOCOLOR="1",
               ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False")
    return subprocess.run(["ansible-playbook", "-v", "-i", "localhost,", "play.yml"], env=env, cwd=tmp_path,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)


CLEANUP = ["Find the cache's top-level entries", "Remove cache entries that are not under a kept remap"]
CONTENTS = ["Find the cache's top-level entries", "Assert the cache holds entries of kept remaps only"]


def _cache(tmp_path) -> Path:
    cache = tmp_path / "cache"
    for d in ("raspbian/dists", "raspberrypi/dists", "rpi-hwid-not-a-remap/x", "debrep/dists", "secdeb/dists",
              "_xstore/rsnap", "stale.example/debian/dists", "rp1jtag/dists", "uburep/dists", "127.0.0.1/x"):
        (cache / d).mkdir(parents=True)
    (cache / "_expending_dat").write_text("")
    (cache / "stray-file").write_text("")
    return cache


def test_the_converge_keeps_only_kept_remaps_and_acngs_own_entries(tmp_path):
    cache = _cache(tmp_path)
    p = _run_tasks(tmp_path, ROLE / "tasks/server.yml", CLEANUP, cache)
    assert p.returncode == 0, p.stdout + p.stderr
    assert sorted(x.name for x in cache.iterdir()) == [
        "_expending_dat", "_xstore", "debrep", "raspberrypi", "raspbian", "secdeb"]
    assert (cache / "_xstore/rsnap").is_dir()
    # A second run finds nothing to remove.
    p = _run_tasks(tmp_path, ROLE / "tasks/server.yml", CLEANUP, cache)
    assert p.returncode == 0 and "changed=0" in p.stdout, p.stdout + p.stderr


def test_verify_fails_on_an_entry_no_kept_remap_stores(tmp_path):
    cache = _cache(tmp_path)
    p = _run_tasks(tmp_path, ROLE / "tasks/verify/main.yml", CONTENTS, cache)
    assert p.returncode != 0 and "stale.example" in p.stdout, p.stdout + p.stderr
    _run_tasks(tmp_path, ROLE / "tasks/server.yml", CLEANUP, cache)
    p = _run_tasks(tmp_path, ROLE / "tasks/verify/main.yml", CONTENTS, cache)
    assert p.returncode == 0, p.stdout + p.stderr


def test_every_remap_name_is_kept():
    kept = jinja2.Environment().from_string(DEFAULTS["apt_cache_kept_entries"]).render(**DEFAULTS)
    for r in DEFAULTS["apt_cache_remaps"]:
        assert r["name"] in kept
    assert DEFAULTS["apt_cache_stock_remap_names"] == ["debrep", "secdeb"]


CREDENTIALS = ["Find leftover temporary credential files", "Remove leftover temporary credential files",
               "Make the report page's credentials", "The credentials file is root's, readable by acng's group only"]


def test_the_credentials_are_made_once_atomically_and_never_logged(tmp_path):
    conf = tmp_path / "etc"
    conf.mkdir()
    auth = conf / "admin_auth.conf"
    leftover = conf / ".admin_auth.conf.Xa1b2c3d"
    leftover.write_text("AdminAuth: acng-admin:half-written\n")
    group = subprocess.run(["id", "-gn"], capture_output=True, text=True, check=True).stdout.strip()
    extra = {"apt_cache_admin_auth_file": str(auth), "apt_cache_admin_user": DEFAULTS["apt_cache_admin_user"],
             "apt_cache_group": group}
    p = _run_tasks(tmp_path, ROLE / "tasks/server.yml", CREDENTIALS, tmp_path / "cache", **extra)
    assert p.returncode == 0, p.stdout + p.stderr
    first = auth.read_text()
    m = re.fullmatch(r"AdminAuth: acng-admin:([A-Za-z0-9]{40})\n", first)
    assert m, "the credentials line is not AdminAuth: acng-admin:<40 random characters>"
    assert oct(auth.stat().st_mode & 0o777) == "0o640"
    assert not leftover.exists() and sorted(x.name for x in conf.iterdir()) == ["admin_auth.conf"]
    assert m.group(1) not in p.stdout + p.stderr
    # A second run keeps them.
    p = _run_tasks(tmp_path, ROLE / "tasks/server.yml", CREDENTIALS, tmp_path / "cache", **extra)
    assert p.returncode == 0 and "changed=0" in p.stdout, p.stdout + p.stderr
    assert auth.read_text() == first and m.group(1) not in p.stdout + p.stderr


LAST_RUN = ["Find the last maintenance run's report", "Read the last maintenance run's report",
            "Note that no maintenance run has happened since the credentials were made",
            "Assert the last maintenance run fetched only through kept remaps"]

# Shaped as acng 3.7.5 writes them (src/bgtask.cc, src/cacheman.cc Download).
REPORT_HEAD = ('<html><body>Maintenance task <b>Expiration</b>, apt-cacher-ng version: 3.7.5<br>\n'
               'Server link: <a href="http://IP-of-this-cache-server:3142/acng-report.html">'
               'http://IP-of-this-cache-server:3142/acng-report.html</a><br>\n')
KEPT_RUN = REPORT_HEAD + ("<br>Checking implicitly referenced files...<br>\nChecking/Updating raspbian/dists/bookworm/InRelease...\n<i>(7KiB)</i>\n"
                          "Checking debrep/dists/trixie/Release... (complete)<br>\n<br>Done.<br></body></html>")
STALE_RUN = REPORT_HEAD + ("Error downloading stale.example/debian/dists/x/Release:\n"
                           "<i>(download error, ignored, guessing alternative URL by path)</i>\n<br>Done.<br>")
URL_RUN = REPORT_HEAD + ("Checking/Updating raspberrypi/dists/bookworm/Release...\n<i>Remote peer is not usable but the "
                         "alternative source might be guessed from the path as http://192.0.2.1/debian/x . </i>\n")


def _last_run(tmp_path, report: str | None, older: bool = False) -> subprocess.CompletedProcess:
    logs = tmp_path / "log"
    logs.mkdir(exist_ok=True)
    auth = tmp_path / "admin_auth.conf"
    auth.write_text("AdminAuth: acng-admin:x\n")
    if report is not None:
        f = logs / "maint_1797384117.log.html"
        f.write_text(report)
        t = auth.stat().st_mtime + (-100 if older else 100)
        os.utime(f, (t, t))
    names = ["Check the credentials file"] + LAST_RUN
    return _run_tasks(tmp_path, ROLE / "tasks/verify/main.yml", names, tmp_path / "cache",
                      apt_cache_log_dir=str(logs), apt_cache_admin_auth_file=str(auth),
                      apt_cache_report_page=DEFAULTS["apt_cache_report_page"])


def test_verify_passes_a_last_run_through_kept_remaps(tmp_path):
    p = _last_run(tmp_path, KEPT_RUN)
    assert p.returncode == 0 and "All assertions passed" in p.stdout, p.stdout + p.stderr


@pytest.mark.parametrize("report, named", [(STALE_RUN, "stale.example"), (URL_RUN, "http://192.0.2.1/debian/x")])
def test_verify_fails_a_last_run_outside_the_kept_remaps(tmp_path, report, named):
    p = _last_run(tmp_path, report)
    assert p.returncode != 0 and named in p.stdout, p.stdout + p.stderr


@pytest.mark.parametrize("report, older", [(None, False), (STALE_RUN, True)])
def test_verify_notes_no_run_since_the_credentials_and_passes(tmp_path, report, older):
    # A fresh gateway, or only a run from before this configuration.
    p = _last_run(tmp_path, report, older)
    assert p.returncode == 0 and "the daily cron job has not run since" in p.stdout, p.stdout + p.stderr


# The Remap- lines of apt-cacher-ng 3.7.5-1's acng.conf (Debian 13), and lines around them.
STOCK_ACNG_CONF = """# Repository remapping. See manual for details.
# In this example, some backends files might be generated during package
# installation using information collected on the system.
# Examples:
Remap-debrep: file:deb_mirror*.gz /debian ; file:backends_debian # Debian Archives
Remap-uburep: file:ubuntu_mirrors /ubuntu ; file:backends_ubuntu # Ubuntu Archives
Remap-klxrep: file:kali_mirrors /kali ; file:backends_kali # Kali Linux Archives
Remap-cygwin: file:cygwin_mirrors /cygwin # ; file:backends_cygwin # incomplete, please create this file or specify preferred mirrors here
Remap-sfnet:  file:sfnet_mirrors # ; file:backends_sfnet # incomplete, please create this file or specify preferred mirrors here
Remap-alxrep: file:archlx_mirrors /archlinux # ; file:backend_archlx # Arch Linux
Remap-fedora: file:fedora_mirrors # Fedora Linux
Remap-epel:   file:epel_mirrors # Fedora EPEL
Remap-slrep:  file:sl_mirrors # Scientific Linux
Remap-gentoo: file:gentoo_mirrors.gz /gentoo ; file:backends_gentoo # Gentoo Archives
Remap-secdeb: security.debian.org security.debian.org/debian-security deb.debian.org/debian-security /debian-security cdn-fastly.deb.debian.org/debian-security ; deb.debian.org/debian-security security.debian.org cdn-fastly.deb.debian.org/debian-security
# repository names (see Remap-...) it is administrator's job to avoid conflicts
ReportPage: acng-report.html
"""
SECURITY_CONF = "# This file contains confidental data and should be read-protected.\n#AdminAuth: mooma:moopa\n"
CONF_CHECKS = ["Find acng's configuration files", "Find the configuration files that set AdminAuth",
               "Assert only the credentials file sets AdminAuth", "Find the remaps acng's configuration names",
               "Assert acng's configuration names only the kept remaps"]
# The settings of apt-cacher-ng 3.7.5-1's acng.conf (Debian 13) without its comments, Remap- lines aside.
PACKAGE_SETTINGS = ["CacheDir: /var/cache/apt-cacher-ng", "LogDir: /var/log/apt-cacher-ng",
                    "SupportDir: /usr/lib/apt-cacher-ng", "ReportPage: acng-report.html", "ExThreshold: 4",
                    "FollowIndexFileRemoval: 1", "LocalDirs: acng-doc /usr/share/doc/apt-cacher-ng"]


def _role_acng_conf() -> str:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    return env.from_string((ROLE / "templates/acng.conf.j2").read_text()).render(
        ansible_managed="managed", apt_cache_package_conf_diverted="/etc/apt-cacher-ng/acng.conf.distrib",
        apt_cache_report_page=DEFAULTS["apt_cache_report_page"])


def _confdir(tmp_path) -> Path:
    conf = tmp_path / "etc"
    conf.mkdir()
    (conf / "acng.conf").write_text(_role_acng_conf())
    # The package's file under its diverted name: not *.conf, not read.
    (conf / "acng.conf.distrib").write_text(STOCK_ACNG_CONF + "AdminAuth: pkg:theirs\n")
    (conf / "security.conf").write_text(SECURITY_CONF)
    (conf / "admin_auth.conf").write_text("AdminAuth: acng-admin:our-secret\n")
    (conf / "zzz_override.conf").write_text(_render())
    (conf / "backends_ubuntu.default").write_text("http://archive.ubuntu.com/ubuntu/\n")
    return conf


def _conf_run(tmp_path, conf, names):
    return _run_tasks(tmp_path, ROLE / "tasks/verify/main.yml", names, tmp_path / "cache",
                      apt_cache_conf_dir=str(conf), apt_cache_admin_auth_file=str(conf / "admin_auth.conf"))


def test_the_roles_acng_conf_is_the_packages_with_the_debian_remaps_only():
    lines = [l for l in _role_acng_conf().splitlines() if l and not l.startswith("#")]
    stock = [l for l in STOCK_ACNG_CONF.splitlines() if l.startswith("Remap-")]
    assert [l for l in lines if l.startswith("Remap-")] == [l for l in stock if l.startswith(("Remap-debrep", "Remap-secdeb"))]
    assert [l for l in lines if not l.startswith("Remap-")] == PACKAGE_SETTINGS


def test_the_packages_acng_conf_is_diverted_before_the_roles_is_installed():
    tasks = yaml.safe_load((ROLE / "tasks/server.yml").read_text())
    names = [t["name"] for t in tasks]
    divert = tasks[names.index("Divert the package's acng.conf")]["community.general.dpkg_divert"]
    assert divert == {"path": "{{ apt_cache_conf_dir }}/acng.conf", "divert": "{{ apt_cache_package_conf_diverted }}",
                      "rename": True}
    assert DEFAULTS["apt_cache_package_conf_diverted"] == "{{ apt_cache_conf_dir }}/acng.conf.distrib"
    install = tasks[names.index("Install the role's acng.conf")]
    assert install["ansible.builtin.template"]["src"] == "acng.conf.j2"
    assert names.index("Install apt-cacher-ng") < names.index("Divert the package's acng.conf") < names.index(
        "Install the role's acng.conf")
    assert "Assert the package's acng.conf is diverted" in (ROLE / "tasks/verify/main.yml").read_text()


def test_verify_passes_the_roles_acng_conf_and_fails_the_packages(tmp_path):
    conf = _confdir(tmp_path)
    p = _conf_run(tmp_path, conf, CONF_CHECKS)
    assert p.returncode == 0, p.stdout + p.stderr
    (conf / "acng.conf").write_text(STOCK_ACNG_CONF)
    p = _conf_run(tmp_path, conf, CONF_CHECKS)
    assert p.returncode != 0 and "uburep" in p.stdout and "gentoo" in p.stdout, p.stdout + p.stderr


def test_verify_fails_on_a_remap_put_back(tmp_path):
    conf = _confdir(tmp_path)
    (conf / "zz_local.conf").write_text("  remap-klxrep = file:kali_mirrors /kali ; file:backends_kali\n")
    p = _conf_run(tmp_path, conf, CONF_CHECKS)
    assert p.returncode != 0 and "names the remaps klxrep" in p.stdout, p.stdout + p.stderr


@pytest.mark.parametrize("line", ["AdminAuth: other:theirs", "  adminauth=other:theirs"])
def test_verify_fails_on_adminauth_in_another_file_without_printing_it(tmp_path, line):
    conf = _confdir(tmp_path)
    (conf / "security.conf").write_text(SECURITY_CONF + line + "\n")
    p = _conf_run(tmp_path, conf, CONF_CHECKS)
    assert p.returncode != 0 and "security.conf" in p.stdout, p.stdout + p.stderr
    assert "theirs" not in p.stdout + p.stderr and "our-secret" not in p.stdout + p.stderr


def test_verify_reads_a_symlinked_conf_as_acng_does(tmp_path):
    # acng's glob of *.conf follows a symlink; verify's listing must include it.
    conf = _confdir(tmp_path)
    (tmp_path / "elsewhere.txt").write_text("AdminAuth: other:theirs\n")
    (conf / "zz_link.conf").symlink_to(tmp_path / "elsewhere.txt")
    p = _conf_run(tmp_path, conf, CONF_CHECKS)
    assert p.returncode != 0 and "zz_link.conf" in p.stdout, p.stdout + p.stderr
    assert "theirs" not in p.stdout + p.stderr


PKG_CONF = ["Check the package's acng.conf", "Assert the package's acng.conf is the one the role's template was made from"]


def test_the_package_conf_hash_is_recorded():
    assert re.fullmatch(r"[0-9a-f]{64}", DEFAULTS["apt_cache_package_conf_sha256"])


@pytest.mark.parametrize("matches", [True, False])
def test_verify_fails_when_the_packages_acng_conf_changed(tmp_path, matches):
    distrib = tmp_path / "acng.conf.distrib"
    distrib.write_text(STOCK_ACNG_CONF)
    want = hashlib.sha256(distrib.read_bytes()).hexdigest() if matches else DEFAULTS["apt_cache_package_conf_sha256"]
    p = _run_tasks(tmp_path, ROLE / "tasks/verify/main.yml", PKG_CONF, tmp_path / "cache",
                   apt_cache_package_conf_diverted=str(distrib), apt_cache_package_conf_sha256=want)
    if matches:
        assert p.returncode == 0, p.stdout + p.stderr
    else:
        assert p.returncode != 0 and "Update the template from the new file" in p.stdout, p.stdout + p.stderr


UU_ASSERT = ["Assert unattended-upgrades does not hold apt-cacher-ng's upgrades back"]


@pytest.mark.parametrize("status, dump, passes", [
    ("", [], True),  # not installed
    ("deinstall ok config-files", [], True),
    ("install ok installed", ['APT::Architecture "amd64";'], False),
    ("install ok installed", ['DPkg::Options "";', 'DPkg::Options:: "--force-confdef";'], False),
    ("install ok installed", ['DPkg::Options "";', 'DPkg::Options:: "--force-confold";'], True),
    ("install ok installed", ['Dpkg::Options:: "--force-confold";'], True),
])
def test_verify_on_unattended_upgrades_and_force_confold(tmp_path, status, dump, passes):
    p = _run_tasks(tmp_path, ROLE / "tasks/verify/main.yml", UU_ASSERT, tmp_path / "cache",
                   apt_cache_v_uu={"stdout": status}, apt_cache_v_aptconfig={"stdout_lines": dump})
    if passes:
        assert p.returncode == 0, p.stdout + p.stderr
    else:
        assert p.returncode != 0 and "would hold back every apt-cacher-ng upgrade" in p.stdout, p.stdout + p.stderr


def test_verify_reads_apt_config_with_apt_config_dump():
    block = _verify_block()
    task = next(t for t in block if t["name"] == "Read apt's configuration")
    assert task["ansible.builtin.command"]["argv"] == ["apt-config", "dump", "DPkg::Options"]
