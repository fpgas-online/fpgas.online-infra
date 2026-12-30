#!/usr/bin/env python3
"""Content key of everything that shapes the CI-built Pi NFS root image.

The image (ansible/ci-nfsroot.yml, published by nfsroot_publish.py) depends
only on the files listed in INPUTS plus whatever the package repositories
serve on the day. nfsroot-build.yml tags every image it pushes with
`inputs-<key>`; a later run whose key already exists reuses that image
(a registry-side retag, seconds) instead of rebuilding it (~15 min). So a
PR that touches no image input boots exactly the image main would, and one
that does touch an input always gets a fresh build of its own checkout.

The key includes the UTC hour, so an unchanged checkout still rebuilds at
least hourly and picks up new debs; the later runs of that hour reuse the
image. (vm-test.yml's schedule asks for hourly; GitHub starts it about
every 4-6 hours.)

It also includes our package indexes (#210): the Package, Version and
SHA256 of every deb in each repository roles/fpgas_apt adds, fetched from
the URL and suite the CI image build renders for it. A new version on one
of them therefore means a new key and a build, never a reuse of an image
that lacks it. A fetch that fails stops the run: it never falls back to a
reuse. In CI the key is worked out once per job (--ci, before the reuse
step) and handed to nfsroot_publish.py in NFSROOT_INPUTS_KEY, so the image
is tagged with the indexes read before it was built.

tests/test_nfsroot_inputs.py fails if ci-nfsroot.yml starts using a role,
or a role starts reading another role's files, that INPUTS does not cover.

usage: nfsroot_inputs.py            print the key
       nfsroot_inputs.py --list     print the files that feed it
       nfsroot_inputs.py --ci       print, per package index, its bytes,
                                    seconds and package count, then the key;
                                    and write NFSROOT_INPUTS_KEY to
                                    $GITHUB_ENV
"""
import hashlib
import http.client
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# Paths (files or directories) whose content can change the built image.
INPUTS = [
    "ansible/ci-nfsroot.yml",
    # the stages it builds on (nfsroot_stages.py)
    "ansible/ci-nfsroot-base.yml",
    "ansible/ci-nfsroot-upgrade.yml",
    "ansible/ci-nfsroot-runner.yml",
    "ansible/inventory-ci-nfsroot",
    # group_vars the CI inventory symlinks from the production inventory
    "ansible/inventory/group_vars/all/ci.yml",
    "ansible/inventory/group_vars/all/srv.yml",
    "ansible/inventory/group_vars/all/ssh_keys.yml",
    "ansible/filter_plugins",
    "ansible.cfg",
    # roles ci-nfsroot.yml runs, and files they read from other roles
    "ansible/roles/img",
    "ansible/roles/fixpi",
    "ansible/roles/nspawn_pi",
    "ansible/roles/fpgas_apt",
    "ansible/roles/cam_pi",
    "ansible/roles/onpi",
    # fixpi includes it (the keys layer, which the build skips)
    "ansible/roles/ssh_key_fetch",
    # the build and publish machinery itself
    ".github/workflows/nfsroot-build.yml",
    ".github/actions/nfsroot-setup",
    "tests/ci",
    "requirements.yml",
    "pyproject.toml",
    "uv.lock",
]


# What chooses the RasPiOS image a from-scratch build starts from: the
# image file (named by these variables, rendered from the group_vars below,
# later files winning) and the tasks that download and unpack it. A warm
# build (nfsroot_warm.py) may only converge a published image whose
# base_key label matches: a changed base must be built from scratch.
#
# Only the image's identity counts, not the whole of srv.yml: an edit to
# any other variable there (tftp_root, say) is an ordinary image input that
# a warm build converges, instead of a ~10 min from-scratch build. img_host
# is left out too: it names a mirror of the same file.
BASE_VARS = ["dist", "img_path", "img_name", "zip_name"]
BASE_VAR_FILES = [
    "ansible/inventory/group_vars/all/srv.yml",
    "ansible/inventory-ci-nfsroot/group_vars/all/zz-ci-overrides.yml",
]
BASE_FILES = [
    "ansible/ci-nfsroot-base.yml",
    "ansible/ci-nfsroot-runner.yml",
    "ansible/roles/img/tasks/build.yml",
    "ansible/roles/img/files/img2files.sh",
]
BASE_INPUTS = BASE_VAR_FILES + BASE_FILES
BASE_LABEL = "org.fpgas-online.nfsroot.base-key"

_TOP_LEVEL_VAR = re.compile(r"^([A-Za-z_]\w*):\s*(.*?)\s*$")
_JINJA_REF = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def base_vars() -> dict[str, str]:
    """BASE_VARS as the build sees them: the image file it downloads.

    The group_vars files hold flat `name: value` scalars with `{{ name }}`
    references (read without PyYAML: the workflow runs this with the
    runner's bare python3).
    """
    raw: dict[str, str] = {}
    for rel in BASE_VAR_FILES:
        for line in (REPO / rel).read_text().splitlines():
            if m := _TOP_LEVEL_VAR.match(line):
                raw[m.group(1)] = m.group(2).strip("\"'")

    def render(name: str, depth: int = 0) -> str:
        if name not in raw or depth > 10:
            raise KeyError(f"cannot resolve {name} from {BASE_VAR_FILES}")
        return _JINJA_REF.sub(lambda m: render(m.group(1), depth + 1), raw[name])

    return {name: render(name) for name in BASE_VARS}


def base_key() -> str:
    h = hashlib.sha256()
    for name, value in sorted(base_vars().items()):
        h.update(f"{name}={value}".encode() + b"\0")
    for rel in sorted(BASE_FILES):
        h.update(rel.encode() + b"\0" + (REPO / rel).read_bytes() + b"\0")
    return h.hexdigest()[:20]


# What else shapes the upgraded stage (ci-nfsroot-upgrade.yml) on top of
# the base: that playbook, the chroot session it runs apt in, and the
# inventory and Ansible it runs with. Its image tag carries upgraded_key(),
# so changing any of these builds a new stage instead of reusing a stale one.
UPGRADE_INPUTS = [
    "ansible/ci-nfsroot-upgrade.yml",
    "ansible/ci-nfsroot-runner.yml",
    "ansible/roles/nspawn_pi",
    "ansible/inventory-ci-nfsroot",
    "ansible/inventory/group_vars/all/ci.yml",
    "ansible/inventory/group_vars/all/srv.yml",
    "ansible/inventory/group_vars/all/ssh_keys.yml",
    "ansible.cfg",
    "requirements.yml",
]


def _hash_files(h, paths: list[str]) -> None:
    for rel in tracked_files(paths):
        path = REPO / rel
        h.update(rel.encode() + b"\0")
        # Hash what the build reads: a symlink's target content, not the link.
        h.update(path.read_bytes() if path.exists() else b"<missing>")
        h.update(b"\0")


def upgraded_key() -> str:
    h = hashlib.sha256()
    h.update(base_key().encode() + b"\0")
    _hash_files(h, UPGRADE_INPUTS)
    return h.hexdigest()[:20]


def tracked_files(paths: list[str]) -> list[str]:
    """Tracked files under paths, sorted (git's view: no stray build output)."""
    out = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z", "--", *paths],
        check=True, capture_output=True,
    ).stdout.decode()
    return sorted(p for p in out.split("\0") if p)


def input_files() -> list[str]:
    return tracked_files(INPUTS)


def period() -> str:
    """The current UTC hour: how long an image counts as fresh."""
    return time.strftime("%Y-%m-%dT%H", time.gmtime())


# Our apt repositories: the ones roles/fpgas_apt adds (each an include of its tasks/repo.yml), with the URL and
# suite the CI image build gives them: the role's defaults and the CI inventory's group_vars, rendered with that
# inventory's hosts and groups. Nothing about them is copied here.
APT_ROLE = "ansible/roles/fpgas_apt"
CI_INVENTORY = "ansible/inventory-ci-nfsroot"
INDEX_TIMEOUT = 30  # seconds for each index


class InputsError(Exception):
    pass


def _ci_hosts() -> tuple[dict[str, list[str]], dict[str, dict[str, str]]]:
    """groups and hostvars of the CI inventory's INI hosts file."""
    groups: dict[str, list[str]] = {}
    hostvars: dict[str, dict[str, str]] = {}
    section = "ungrouped"
    for line in (REPO / CI_INVENTORY / "hosts").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            section = line.strip("[]")
            groups.setdefault(section, [])
            continue
        host, *pairs = line.split()
        groups.setdefault(section, []).append(host)
        hostvars.setdefault(host, {}).update(pair.split("=", 1) for pair in pairs if "=" in pair)
    return groups, hostvars


def apt_sources() -> list[tuple[str, str, str]]:
    """(repo_name, URL, suite) of each repository roles/fpgas_apt adds, as the CI image build renders them."""
    # Imported here: the other functions run under the runner's bare python3 (base_vars), this one under uv.
    import jinja2
    import yaml

    raw: dict = dict(yaml.safe_load((REPO / APT_ROLE / "defaults/main.yml").read_text()) or {})
    for path in sorted((REPO / CI_INVENTORY / "group_vars/all").iterdir()):
        raw.update(yaml.safe_load(path.read_text()) or {})
    groups, inline = _ci_hosts()
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    values = dict(raw)
    # As Ansible gives them: each host sees the group_vars (every host is in `all`) and its own inline variables.
    group_vars: dict = {}
    for path in sorted((REPO / CI_INVENTORY / "group_vars/all").iterdir()):
        group_vars.update(yaml.safe_load(path.read_text()) or {})
    hostvars = {host: {**group_vars, **own} for host, own in inline.items()}
    # Render to a fixed point: a variable that refers to another sees its rendered value from the pass before.
    for _ in range(20):
        changed = False
        for name, value in raw.items():
            if isinstance(value, str) and "{{" in value:
                try:
                    rendered = env.from_string(value).render({**values, "groups": groups, "hostvars": hostvars})
                except jinja2.TemplateError:
                    continue  # a variable the build does not render here (it needs facts): not one of ours
                if rendered != values[name]:
                    values[name], changed = rendered, True
        if not changed:
            break

    def render(expr: str, what: str) -> str:
        try:
            out = env.from_string(str(expr)).render({**values, "groups": groups, "hostvars": hostvars}).strip()
        except jinja2.TemplateError as exc:
            raise InputsError(f"{APT_ROLE}: cannot render {what} {expr!r}: {exc}") from exc
        if not out or "{{" in out:
            raise InputsError(f"{APT_ROLE}: {what} {expr!r} renders to {out!r}")
        return out

    sources = []
    for path in sorted((REPO / APT_ROLE / "tasks").glob("*.yml")):
        for task in yaml.safe_load(path.read_text()) or []:
            if (task.get("ansible.builtin.include_tasks") or task.get("include_tasks")) != "repo.yml":
                continue
            v = task.get("vars") or {}
            where = f"{path.relative_to(REPO)} ({task.get('name')})"
            sources.append((render(v.get("repo_name", ""), f"repo_name in {where}"),
                            render(v.get("repo_url", ""), f"repo_url in {where}").rstrip("/"),
                            render(v.get("repo_suite", ""), f"repo_suite in {where}").strip("/")))
    if not sources:
        raise InputsError(f"{APT_ROLE}/tasks includes repo.yml nowhere")
    return sources


def index_lines(text: str) -> list[str]:
    """Package, Version and SHA256 of each deb in a Packages index, one line each, sorted: a new or replaced deb
    changes them, the index's other fields do not."""
    lines = []
    for block in re.split(r"\n\s*\n", text):
        fields = dict(line.split(":", 1) for line in block.splitlines() if line[:1] not in (" ", "\t") and ":" in line)
        fields = {k: v.strip() for k, v in fields.items()}
        if "Package" in fields:
            lines.append(f"{fields['Package']} {fields.get('Version', '')} {fields.get('SHA256', '')}")
    return sorted(lines)


def fetch_index(name: str, url: str, suite: str) -> tuple[bytes, float]:
    """The flat repository's Packages index and the seconds it took. Any failure stops the run."""
    index = f"{url}/{suite}/Packages"
    start = time.monotonic()
    try:
        with urllib.request.urlopen(urllib.request.Request(index, headers={"User-Agent": "fpgas.online-infra CI"}),
                                    timeout=INDEX_TIMEOUT) as answer:
            data = answer.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()[:200]
        raise InputsError(f"package index of {name}: {index} answered HTTP {exc.code}: {body!r}") from exc
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:  # a cut-off answer too
        raise InputsError(f"package index of {name}: {index}: {type(exc).__name__}: {exc}") from exc
    return data, time.monotonic() - start


def package_indexes(fetch=fetch_index, log=print) -> str:
    """Digest of our package indexes (#210), logging each index's bytes, seconds and package count."""
    h = hashlib.sha256()
    for name, url, suite in apt_sources():
        data, seconds = fetch(name, url, suite)
        lines = index_lines(data.decode(errors="replace"))
        if not lines:
            raise InputsError(f"package index of {name}: {url}/{suite}/Packages has no package in it "
                              f"({len(data)} bytes: {data[:200]!r})")
        log(f"{name}: {len(data)} bytes, {seconds:.2f} s, {len(lines)} packages")
        h.update(name.encode() + b"\0" + "\n".join(lines).encode() + b"\0")
    return h.hexdigest()


def key(period_: str | None = None, indexes: str | None = None) -> str:
    h = hashlib.sha256()
    h.update((period_ or period()).encode() + b"\0")
    h.update((indexes if indexes is not None else package_indexes()).encode() + b"\0")
    _hash_files(h, INPUTS)
    return h.hexdigest()[:20]


def main() -> int:
    if "--list" in sys.argv[1:]:
        print("\n".join(input_files()))
    elif "--ci" in sys.argv[1:]:
        k = key()
        print(f"key: {k}")
        if out := os.environ.get("GITHUB_ENV"):
            with open(out, "a") as f:
                f.write(f"NFSROOT_INPUTS_KEY={k}\n")
    else:
        print(key())
    return 0


if __name__ == "__main__":
    sys.exit(main())
