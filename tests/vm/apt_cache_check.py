"""The gateway's apt cache as a board sees it, checked from the virtual Pi.

verify-server asks the cache on the gateway itself. This asks it the way a
board does, over the board's own network, at the address the Pi's
sources.list names:

1. every source the root uses still fetches: each remap's probe and the
   stock Debian ones (roles/apt_cache/defaults/main.yml), answered 200;
2. a host that no remap names is refused, as a path under the cache and as
   a proxy request, with the role's refusal status and reason;
3. a CONNECT tunnel is refused;
4. every action of the report page is refused without the credentials.
   The count, which changes nothing, is asked first; the probe stops there
   unless it was refused, so a cache without the credentials is never asked
   for the actions that delete.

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
    if "gate" in c and status != c["gate"]:
        break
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
    admin = {"want": defaults["apt_cache_admin_refused_status"], "reason": defaults["apt_cache_admin_refused_reason"]}
    for i, a in enumerate(defaults["apt_cache_report_actions"]):
        c = {"kind": "get", "url": f"{base}/acng-report.html?{a}", **admin}
        if i == 0:
            c["gate"] = admin["want"]
        out.append(c)
    return out


def command(todo: list[dict]) -> str:
    """The shell command that runs PI_PROBE on the Pi over these checks."""
    asked = [{k: c[k] for k in ("kind", "url", "proxy", "gate") if k in c} for c in todo]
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
    return not bad
