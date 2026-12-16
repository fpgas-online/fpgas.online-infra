"""The package cache fetches only from the sources it is set up for.

roles/apt_cache configures apt-cacher-ng so that it fetches only from the
backends its remaps name: ForceManaged, no redirects followed, no CONNECT
tunnels. These tests fail if:
  - the template loses one of those settings, or the never-matching
    PassThroughPattern becomes one that can match,
  - a source the NFS root uses has no remap or no probe, or the stock Debian
    remap's backend is left to the package,
  - verify stops asking for a host no remap names, for a CONNECT tunnel, or
    for the report page,
  - the report page comes back, or the daily cron job that drives it,
  - the converge stops removing cache entries that no kept remap stores
    (run here with ansible-playbook on a scratch cache), or verify stops
    failing on one,
  - the VM's check from the Pi (tests/vm/apt_cache_check.py) stops asking
    for every source and every refusal, misreads the Pi's sources.list, or
    its probe script misreports an answer (run here against a local server).
"""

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
    assert s["ReportPage"] == [""]


def test_the_daily_maintenance_cron_job_is_off():
    tasks = yaml.safe_load((ROLE / "tasks/server.yml").read_text())
    task = next(t for t in tasks if "ansible.builtin.lineinfile" in t)
    assert task["ansible.builtin.lineinfile"]["path"] == "/etc/default/apt-cacher-ng"
    assert task["ansible.builtin.lineinfile"]["line"] == "NO_CRON_RUN=1"
    verify = (ROLE / "tasks/verify/main.yml").read_text()
    assert "grep -x NO_CRON_RUN=1 /etc/default/apt-cacher-ng" in verify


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
    urls = [p["url"] for p in DEFAULTS["apt_cache_refused_probes"]]
    assert "/acng-report.html" in urls and "/acng-report.html?doCount=1" in urls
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


class _FakeCache:
    """Answers as acng with the role's settings: remap paths 200; other hosts and the report page 403."""

    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def _answer(self, code, reason):
                self.send_response(code, reason)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                if self.path.startswith(("http://", "/example.invalid/", "/acng-report.html")):
                    self._answer(403, REFUSED)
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


def test_judge_fails_a_short_answer_list():
    todo = apt_cache_check.checks(DEFAULTS, "http://10.21.0.1:3142")
    assert apt_cache_check.judge(todo, []) != []


def test_the_vm_harness_runs_the_pi_check():
    text = (REPO / "tests/vm/run_tests.py").read_text()
    assert "apt_cache_check.run(" in text


def _run_tasks(tmp_path, source: Path, names: list[str], cache: Path) -> subprocess.CompletedProcess:
    """The named tasks of a role task file, run by ansible-playbook on localhost against `cache`."""
    tasks = yaml.safe_load(source.read_text())
    if any("block" in t for t in tasks):
        tasks = next(t for t in tasks if "block" in t)["block"]
    wanted = [t for t in tasks if t["name"] in names]
    assert [t["name"] for t in wanted] == names
    play_vars = {k: DEFAULTS[k] for k in ("apt_cache_remaps", "apt_cache_stock_remap_names", "apt_cache_kept_entries")}
    play_vars["apt_cache_dir"] = str(cache)
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False, "vars": play_vars, "tasks": wanted}]))
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    env = dict(os.environ, ANSIBLE_CONFIG=str(tmp_path / "ansible.cfg"),
               ANSIBLE_COLLECTIONS_PATH=str(tmp_path / "no-collections"),
               ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default", ANSIBLE_NOCOLOR="1",
               ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False")
    return subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml"], env=env, cwd=tmp_path,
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
        "_expending_dat", "_xstore", "debrep", "raspberrypi", "raspbian", "secdeb", "uburep"]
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
    assert DEFAULTS["apt_cache_stock_remap_names"] == ["debrep", "secdeb", "uburep", "klxrep", "gentoo"]
