"""Every apt source of the Pi root is one the package cache serves.

The root's sources come from roles/apt_cache's templates (sources.list,
raspi.list), fpgas_apt's repository line and fixpi's Debian armmp source,
the last two with their upstream URLs in the CI image, rewritten onto the
cache by apt_cache/tasks/nfsroot.yml. These tests fail if:
  - one of those sources, after the rewrite, is not under a path of a remap
    the cache has (run here with ansible-playbook on a scratch root),
  - verify stops failing on a root source under a path no remap serves,
  - the VM's check from the Pi (tests/vm/apt_cache_check.py) stops failing
    on an error or a warning of `apt-get update` other than the one known
    warning (by its full text), or on a download that does not come from
    the Raspberry Pi archive through the cache.
"""

import os
import re
import subprocess
from pathlib import Path

import jinja2
import pytest
import yaml

from tests.vm import apt_cache_check

REPO = Path(__file__).resolve().parent.parent
ROLES = REPO / "ansible/roles"
DEFAULTS = yaml.safe_load((ROLES / "apt_cache/defaults/main.yml").read_text())
FPGAS_APT = yaml.safe_load((ROLES / "fpgas_apt/defaults/main.yml").read_text())
CACHE = "https://apt.example.org"
SERVED = [r["path"] for r in DEFAULTS["apt_cache_remaps"]] + DEFAULTS["apt_cache_stock_paths"]


def _jinja(text: str, **values) -> str:
    return jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(text).render(
        ansible_managed="managed", **values)


def _tasks(path: Path) -> list[dict]:
    tasks = yaml.safe_load(path.read_text())
    if any("block" in t for t in tasks):
        tasks = next(t for t in tasks if "block" in t)["block"]
    return tasks


def _play(tmp_path: Path, tasks: list[dict], play_vars: dict) -> subprocess.CompletedProcess:
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False, "vars": play_vars, "tasks": tasks}]))
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    env = dict(os.environ, ANSIBLE_CONFIG=str(tmp_path / "ansible.cfg"),
               ANSIBLE_COLLECTIONS_PATH=str(tmp_path / "no-collections"),
               ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default", ANSIBLE_NOCOLOR="1",
               ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False")
    return subprocess.run(["ansible-playbook", "-v", "-i", "localhost,", "play.yml"], env=env, cwd=tmp_path,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)


def _image_sources() -> dict[str, str]:
    """sources.list.d of the CI image: fpgas_apt and fixpi with no cache, so their upstream URLs."""
    repo_task = next(t for t in yaml.safe_load((ROLES / "fpgas_apt/tasks/repo.yml").read_text())
                     if t.get("name") == "Add the apt repository {{ repo_name }}")
    line = repo_task["ansible.builtin.copy"]["content"]
    repos = {"apt": "fpgas_apt_upstream_url",
             "fpgas.online-fpga-tools": "fpgas_apt_fpga_tools_upstream_url",
             "nfsroot-watchdog": "fpgas_apt_nfsroot_watchdog_upstream_url",
             "rpi-hwid": "fpgas_apt_rpi_hwid_upstream_url"}
    out = {f"{name}.list": _jinja(line, repo_name=name, repo_url=FPGAS_APT[var], repo_suite="bookworm")
           for name, var in repos.items()}
    out["debian-armmp.sources"] = _jinja((ROLES / "fixpi/templates/apt/debian-armmp.sources.j2").read_text(),
                                         apt_cache_url="")
    return out


def _uris(text: str) -> list[str]:
    return re.findall(r"^\s*deb\s+(?:\[[^\]]*\]\s+)?(\S+)", text, re.M) + re.findall(r"^URIs:\s*(\S+)", text, re.M)


def test_every_root_source_is_under_a_path_the_cache_serves(tmp_path):
    lists = tmp_path / "nfs/root/etc/apt/sources.list.d"
    lists.mkdir(parents=True)
    image = _image_sources()
    for name, text in image.items():
        (lists / name).write_text(text)
    assert sorted(u.split("/")[2] for t in image.values() for u in _uris(t)) == sorted(
        ["apt.fpgas.online", "fpgas.online", "fpgas.online", "mith.ro", "deb.debian.org"])
    names = ["Find the NFS root's other apt sources", "Point the NFS root's other apt sources at the cache"]
    tasks = [t for t in _tasks(ROLES / "apt_cache/tasks/nfsroot.yml") if t["name"] in names]
    p = _play(tmp_path, tasks, {"nfs_root": str(tmp_path / "nfs"), "apt_cache_url": CACHE,
                                "apt_cache_host": "apt.example.org", "apt_cache_remaps": DEFAULTS["apt_cache_remaps"],
                                "apt_cache_nfsroot_stock_prefixes": DEFAULTS["apt_cache_nfsroot_stock_prefixes"]})
    assert p.returncode == 0, p.stdout + p.stderr
    served = {n: (lists / n).read_text() for n in image}
    for tpl in ("sources.list", "raspi.list"):
        served[tpl] = _jinja((ROLES / f"apt_cache/templates/{tpl}.j2").read_text(), apt_cache_url=CACHE,
                             dist="bookworm")
    paths = {}
    for name, text in served.items():
        for uri in _uris(text):
            assert uri.startswith(CACHE + "/"), f"{name}: {uri} is not on the cache"
            paths[name] = "/" + uri[len(CACHE) + 1:].split("/")[0]
    assert paths == {"apt.list": "/fpgas-online", "fpgas.online-fpga-tools.list": "/fpgas-online-fpga-tools",
                     "nfsroot-watchdog.list": "/nfsroot-watchdog", "rpi-hwid.list": "/rpi-hwid",
                     "debian-armmp.sources": "/debian", "sources.list": "/raspbian", "raspi.list": "/raspberrypi"}
    assert set(paths.values()) <= set(SERVED)


SERVED_ASSERT = "Assert every NFS root source is under a path the cache serves"


@pytest.mark.parametrize("extra, unserved", [
    ("", None),
    (f"deb {CACHE}/example.org/debian bookworm main\n", "/example.org"),
    (f"URIs: {CACHE}/kali\n", "/kali"),
])
def test_verify_fails_a_root_source_no_remap_serves(tmp_path, extra, unserved):
    sources = "".join(f"deb {CACHE}{p}/ bookworm main\n" for p in SERVED) + extra
    task = next(t for t in _tasks(ROLES / "apt_cache/tasks/verify/main.yml") if t["name"] == SERVED_ASSERT)
    p = _play(tmp_path, [task], {"nfs_root": "/srv/nfs/rpi/bookworm", "apt_cache_url": CACHE,
                                 "apt_cache_remaps": DEFAULTS["apt_cache_remaps"],
                                 "apt_cache_stock_paths": DEFAULTS["apt_cache_stock_paths"],
                                 "apt_cache_v_sources": {"stdout": sources}})
    if unserved is None:
        assert p.returncode == 0, p.stdout + p.stderr
    else:
        assert p.returncode != 0, p.stdout + p.stderr
        assert f"no remap serves, so `apt-get update` on a board fails for them: {unserved}." in p.stdout


# Output of `apt-get update` (apt 2.6) through the cache, as pi_sh returns it.
UPDATE_OK = """rc=0
Hit:1 http://10.21.0.1:3142/raspbian bookworm InRelease
Get:2 http://10.21.0.1:3142/fpgas-online/bookworm ./ InRelease [2,601 B]
Reading package lists...
"""
UPDATE_403 = """rc=100
Err:1 http://10.21.0.1:3142/example.org/debian bookworm InRelease
  403  Forbidden file type or location [IP: 10.21.0.1 3142]
Reading package lists...
E: Failed to fetch http://10.21.0.1:3142/example.org/debian/dists/bookworm/InRelease  403  Forbidden file type or location [IP: 10.21.0.1 3142]
"""
UPDATE_WARNING = """rc=0
Hit:1 http://10.21.0.1:3142/raspbian bookworm InRelease
W: http://10.21.0.1:3142/raspbian/dists/bookworm/InRelease: Key is stored in legacy trusted.gpg keyring
"""


def test_update_problems():
    base = "http://10.21.0.1:3142"
    assert apt_cache_check.update_problems(UPDATE_OK, base) == ([], [])
    bad, accepted = apt_cache_check.update_problems(UPDATE_403, base)
    assert bad[0] == "apt-get update ended with rc=100" and bad[1].startswith("Err:1 ") and bad[2].startswith("E: ")
    assert accepted == []
    assert apt_cache_check.update_problems(UPDATE_WARNING, base) == ([UPDATE_WARNING.splitlines()[2]], [])
    assert apt_cache_check.update_problems("rc=0\nWarning: something\nError: else\n", base) == (
        ["Warning: something", "Error: else"], [])


KNOWN = ("W: http://10.21.0.1:3142/raspbian/dists/bookworm/InRelease: Key is stored in legacy trusted.gpg keyring "
         "(/etc/apt/trusted.gpg), see the DEPRECATION section in apt-key(8) for details.")


def test_update_accepts_only_the_known_warning_by_its_full_text():
    base = "http://10.21.0.1:3142"
    ok = f"rc=0\nHit:1 {base}/raspbian bookworm InRelease\n{KNOWN}\nReading package lists...\n"
    assert apt_cache_check.update_problems(ok, base) == ([], [KNOWN])
    # The same warning for another source, another cache address, or any change of text still fails.
    for other in (KNOWN.replace("/raspbian/", "/raspberrypi/"), KNOWN.replace("10.21.0.1", "10.21.0.9"),
                  KNOWN.rstrip("."), KNOWN + " extra"):
        out = f"rc=0\n{other}\n"
        assert apt_cache_check.update_problems(out, base) == ([other], [])
    # With another warning beside it, that one fails and the known one is still only accepted.
    both = f"rc=0\n{KNOWN}\nW: something else\n"
    assert apt_cache_check.update_problems(both, base) == (["W: something else"], [KNOWN])
    # An error status fails even when the only warning is the known one.
    assert apt_cache_check.update_problems(f"rc=100\n{KNOWN}\n", base) == (["apt-get update ended with rc=100"], [KNOWN])


def test_the_update_asks_every_source_to_succeed():
    assert apt_cache_check.APT_UPDATE == "sudo env LC_ALL=C apt-get update --error-on=any"


BASE = "http://10.21.0.1:3142"
DEB = "raspi-config_20250813_all.deb"
DOWNLOAD_OK = f"""rc=0
'{BASE}/raspberrypi/pool/main/r/raspi-config/{DEB}' {DEB} 37848 SHA256:0123
Get:1 {BASE}/raspberrypi bookworm/main armhf raspi-config all 20250813 [37.8 kB]
Fetched 37.8 kB in 0s (120 kB/s)
total 40
-rw-r--r-- 1 pi pi 37848 Dec 16 13:32 {DEB}
"""


def test_download_problems():
    pkg = apt_cache_check.DOWNLOAD_PACKAGE
    assert apt_cache_check.download_problems(DOWNLOAD_OK, pkg, BASE) == []
    other = DOWNLOAD_OK.replace(f"{BASE}/raspberrypi/pool", f"{BASE}/raspbian/pool", 1)
    assert apt_cache_check.download_problems(other, pkg, BASE) == [
        f"{pkg} comes from {BASE}/raspbian/pool/main/r/raspi-config/{DEB}, not from {BASE}/raspberrypi/"]
    short = DOWNLOAD_OK.replace(f"37848 Dec 16 13:32 {DEB}", f"1000 Dec 16 13:32 {DEB}")
    assert apt_cache_check.download_problems(short, pkg, BASE) == [f"no {DEB} of 37848 bytes was downloaded"]
    failed = f"rc=100\nE: Unable to locate package {pkg}\n"
    assert apt_cache_check.download_problems(failed, pkg, BASE) == [
        f"the download of {pkg} ended with rc=100", f"apt names 0 files for {pkg}, want 1"]


def test_the_download_asks_for_where_and_then_downloads():
    cmd = apt_cache_check.download_command("raspi-config")
    assert "apt-get --print-uris download raspi-config && LC_ALL=C apt-get download raspi-config && ls -l" in cmd
