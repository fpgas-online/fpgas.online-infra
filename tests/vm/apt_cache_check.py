"""The gateway's apt cache as a board sees it, checked from the virtual Pi.

verify-server asks the cache on the gateway itself. This asks it the way a
board does, over the board's own network, at the address the Pi's
sources.list names:

1. every source the root uses still fetches: each remap's probe and the
   stock Debian ones (roles/apt_cache/defaults/main.yml), answered 200;
2. a host that no remap names is refused, as a path under the cache and as
   a proxy request, with the role's refusal status and reason;
3. a CONNECT tunnel is refused;
4. the report page's count, which changes nothing, is refused without the
   credentials (every action of the page is behind the same check);
5. `apt-get update` over every source of the root ends with no error and
   no warning but KNOWN_WARNING, and one package downloads from the
   Raspberry Pi archive.

The requests are made by a short Python script on the Pi (python3 is in
every root; curl need not be). Fails loud: one wrong answer fails the run,
and every answer is printed.
"""

import json
import re
import shlex
from pathlib import Path
from urllib.parse import urlsplit

import yaml

DEFAULTS = Path(__file__).resolve().parents[2] / "ansible/roles/apt_cache/defaults/main.yml"

# The Raspbian line of the root's sources.list (roles/apt_cache/templates/sources.list.j2).
_RASPBIAN = re.compile(r"^deb\s+(?:\[[^\]]*\]\s+)?(\S+?)/raspbian/?\s", re.M)

# The line of PI_PROBE's output that carries its answers (stderr may follow it).
MARK = "APT_CACHE_ANSWERS "

# Runs on the Pi: python3 - '<json checks>'. Prints one JSON list of answers.
PI_PROBE = r'''
import json, socket, sys, urllib.error, urllib.request
from urllib.parse import urlsplit

def get(url, proxy):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy} if proxy else {}))
    try:
        with opener.open(url, timeout=300) as r:
            return r.status, r.reason
    except urllib.error.HTTPError as e:
        return e.code, e.reason
    except OSError as e:
        return None, repr(e)

def connect(proxy, target):
    p = urlsplit(proxy)
    try:
        with socket.create_connection((p.hostname, p.port), timeout=60) as s:
            s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            line = s.makefile("rb").readline().decode(errors="replace").split(" ", 2)
            return int(line[1]), line[2].strip()
    except (OSError, ValueError, IndexError) as e:
        return None, repr(e)

out = []
for c in json.loads(sys.argv[1]):
    if c["kind"] == "connect":
        status, reason = connect(c["proxy"], c["url"])
    else:
        status, reason = get(c["url"], c.get("proxy"))
    out.append({"status": status, "reason": reason})
print("APT_CACHE_ANSWERS " + json.dumps(out))
'''


def cache_base(sources_list: str) -> str:
    """The cache's base URL, from the Raspbian line of the Pi's sources.list."""
    m = _RASPBIAN.search(sources_list)
    if not m:
        raise ValueError(f"no Raspbian source in the Pi's sources.list:\n{sources_list}")
    base = m.group(1)
    parts = urlsplit(base)
    # Proxy requests and CONNECT go to acng itself, which serves plain http on
    # its own port; the https name proxies only the remap paths (nginx).
    if parts.scheme != "http" or parts.port is None or parts.path not in ("", "/"):
        raise ValueError(f"the Pi's cache is {base}, not acng's plain http address and port")
    return base.rstrip("/")


def checks(defaults: dict, base: str) -> list[dict]:
    """What to ask the cache, and the answer each must get."""
    out = []
    for r in defaults["apt_cache_remaps"]:
        out.append({"kind": "get", "url": f"{base}{r['path']}/{r['probe']}", "want": 200})
    for p in defaults["apt_cache_stock_probes"]:
        out.append({"kind": "get", "url": f"{base}{p}", "want": 200})
    refused = {"want": defaults["apt_cache_refused_status"], "reason": defaults["apt_cache_refused_reason"]}
    for p in defaults["apt_cache_refused_probes"]:
        if p["proxy"]:
            out.append({"kind": "proxy", "url": p["url"], "proxy": base, **refused})
        else:
            out.append({"kind": "get", "url": f"{base}{p['url']}", **refused})
    out.append({"kind": "connect", "url": defaults["apt_cache_refused_connect"], "proxy": base,
                "want": defaults["apt_cache_refused_status"]})
    out.append({"kind": "get", "url": f"{base}/{defaults['apt_cache_report_page']}?{defaults['apt_cache_report_check']}",
                "want": defaults["apt_cache_admin_refused_status"], "reason": defaults["apt_cache_admin_refused_reason"]})
    return out


def command(todo: list[dict]) -> str:
    """The shell command that runs PI_PROBE on the Pi over these checks."""
    asked = [{k: c[k] for k in ("kind", "url", "proxy") if k in c} for c in todo]
    return f"python3 - {shlex.quote(json.dumps(asked))} <<'PROBE'\n{PI_PROBE}\nPROBE"


def judge(todo: list[dict], answers: list[dict]) -> list[str]:
    """One line per check that did not get its answer."""
    bad = []
    for c, a in zip(todo, answers):
        if a["status"] != c["want"] or ("reason" in c and c["reason"] not in (a["reason"] or "")):
            want = f"{c['want']} {c.get('reason', '')}".strip()
            bad.append(f"{c['kind']} {c['url']}: got {a['status']} {a['reason']}, want {want}")
    if len(answers) != len(todo):
        bad.append(f"{len(answers)} answers for {len(todo)} checks; not asked: "
                   + ", ".join(c["url"] for c in todo[len(answers):]))
    return bad


# `apt-get update` on the Pi, over every source of the root. --error-on=any
# makes any failed source end it with an error status; the output is read
# too, for warnings, which do not change the status. apt 2.6 (bookworm)
# prints W:, E: and Err:; later apt spells them out.
APT_UPDATE = "sudo env LC_ALL=C apt-get update --error-on=any"
_APT_PROBLEM = re.compile(r"^(?:W|E|Err|Warning|Error):", re.M)

# One small package that only the Raspberry Pi archive has (raspi.list:
# roles/apt_cache/templates/raspi.list.j2, the /raspberrypi remap).
DOWNLOAD_PACKAGE = "raspi-config"
DOWNLOAD_PATH = "/raspberrypi/"


# The one warning accepted, by its full text: the root keeps the Raspbian key
# in apt's legacy keyring (the raspbian-archive-keyring package's postinst
# puts it there) and its Raspbian source names no signed-by. Changing that
# changes the Pi root, which this check does not do.
KNOWN_WARNING = ("W: {base}/raspbian/dists/bookworm/InRelease: Key is stored in legacy trusted.gpg keyring "
                 "(/etc/apt/trusted.gpg), see the DEPRECATION section in apt-key(8) for details.")
KNOWN_WARNING_WHY = "the root keeps the Raspbian key in /etc/apt/trusted.gpg; not the cache"


def update_problems(out: str, base: str) -> tuple[list[str], list[str]]:
    """What is wrong with one `apt-get update` (pi_sh output: rc line first), and the known warning if it was seen."""
    rc, _, body = out.partition("\n")
    known = KNOWN_WARNING.format(base=base)
    lines = [l for l in body.splitlines() if _APT_PROBLEM.match(l)]
    bad = [l for l in lines if l != known]
    if rc != "rc=0":
        bad.insert(0, f"apt-get update ended with {rc}")
    return bad, [l for l in lines if l == known]


def download_command(package: str) -> str:
    """Print where apt fetches `package` from, then download it into a new directory and list it."""
    q = shlex.quote(package)
    return (f"d=$HOME/apt-cache-check && rm -rf \"$d\" && mkdir \"$d\" && cd \"$d\" && "
            f"LC_ALL=C apt-get --print-uris download {q} && LC_ALL=C apt-get download {q} && ls -l")


def download_problems(out: str, package: str, base: str) -> list[str]:
    """What is wrong with download_command's output: it must come from the cache's Raspberry Pi archive path."""
    rc, _, body = out.partition("\n")
    uris = re.findall(r"^'([^']+)' (\S+) (\d+) ", body, re.M)
    bad = [] if rc == "rc=0" else [f"the download of {package} ended with {rc}"]
    if len(uris) != 1:
        return bad + [f"apt names {len(uris)} files for {package}, want 1"]
    url, name, size = uris[0]
    if not url.startswith(base + DOWNLOAD_PATH):
        bad.append(f"{package} comes from {url}, not from {base}{DOWNLOAD_PATH}")
    if not re.search(rf"\s{size}\s.*\s{re.escape(name)}$", body, re.M):
        bad.append(f"no {name} of {size} bytes was downloaded")
    return bad


def run(pi_sh) -> bool:
    """Ask the cache from the Pi; print every answer; False on any wrong one."""
    out = pi_sh("cat /etc/apt/sources.list")
    if not out.startswith("rc=0"):
        print(f"ERROR: cannot read the Pi's sources.list: {out}")
        return False
    try:
        base = cache_base(out.split("\n", 1)[1])
    except ValueError as e:
        print(f"ERROR: {e}")
        return False
    todo = checks(yaml.safe_load(DEFAULTS.read_text()), base)
    out = pi_sh(command(todo), timeout=900, again=False)
    rc, _, body = out.partition("\n")
    lines = [l for l in body.splitlines() if l.startswith(MARK)]
    try:
        answers = json.loads(lines[-1][len(MARK):])
    except (ValueError, IndexError):
        print(f"ERROR: the Pi's apt cache probe printed no answers ({rc}):\n{body}")
        return False
    for c, a in zip(todo, answers):
        print(f"[apt cache from the Pi] {c['kind']:7} {c['url']}: {a['status']} {a['reason']}")
    bad = judge(todo, answers)
    for line in bad:
        print(f"ERROR: apt cache from the Pi: {line}")
    if rc != "rc=0":
        print(f"ERROR: the Pi's apt cache probe ended with {rc}")
        return False
    out = pi_sh(APT_UPDATE, timeout=1500)
    print(f"[apt cache from the Pi] {APT_UPDATE}:\n{out}")
    out_dl = pi_sh(download_command(DOWNLOAD_PACKAGE), timeout=600)
    print(f"[apt cache from the Pi] apt-get download {DOWNLOAD_PACKAGE}:\n{out_dl}")
    update_bad, accepted = update_problems(out, base)
    for line in accepted:
        print(f"[apt cache from the Pi] accepted known warning ({KNOWN_WARNING_WHY}): {line}")
    apt_bad = update_bad + download_problems(out_dl, DOWNLOAD_PACKAGE, base)
    for line in apt_bad:
        print(f"ERROR: apt cache from the Pi: {line}")
    return not bad and not apt_bad
