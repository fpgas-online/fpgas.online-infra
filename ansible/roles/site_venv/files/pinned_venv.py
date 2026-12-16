"""Make the virtualenv that this runs in hold exactly the packages of a list, each at the version or git commit that it names.

Run with the virtualenv's own python. Only what differs is installed, so a second run changes nothing. pip alone cannot
do that: it takes fpgas-online-poe 0.1.0 at one commit for fpgas-online-poe 0.1.0 at another, and reinstalls all or none.

The last line of output is `changed` or `unchanged`. Anything else that happens is an error, and the exit status is not 0.
"""

import argparse
import base64
import csv
import hashlib
import importlib
import json
import re
import shutil
import subprocess
import sys
import sysconfig
from importlib.metadata import distributions
from pathlib import Path

# pip is all that a new virtualenv has
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.utils import canonicalize_name
from pip._vendor.packaging.version import Version

COMMIT = re.compile(r"git\+(https://\S+)@([0-9a-f]{40})")


def pinned(line):
    """(name, version, None) or (name, None, (git address, commit)); stops at a line that leaves pip a choice."""
    req = Requirement(line)
    name = canonicalize_name(req.name)
    if req.url:
        git = COMMIT.fullmatch(req.url)
        if git:
            return name, None, git.groups()
    elif len(req.specifier) == 1:
        (only,) = req.specifier
        if only.operator == "==" and "*" not in only.version:
            return name, Version(only.version), None
    sys.exit(f"names neither one version nor one commit: {line}")


def read_list(path, extra, override):
    """{name: (line for pip, version, git)} of the list's lines for this python, of `extra` (the site), with `override` in place of
    the line of the same name."""
    if not path.is_file():
        sys.exit(f"{path} is not there: this commit of the site has no list of packages, so nothing is installed")
    wanted = {}
    lines = [line.strip() for line in path.read_text().splitlines()]
    for line in [line for line in lines if line and not line.startswith("#")] + [extra]:
        marker = Requirement(line).marker
        name, version, git = pinned(line)
        if marker is None or marker.evaluate():
            if name in wanted:
                sys.exit(f"{name} is in {path} twice")
            wanted[name] = (line.split(" ; ")[0], version, git)
    if len(wanted) < 2:
        sys.exit(f"{path} names no package")
    if override:
        name, version, git = pinned(override)
        if name not in wanted:
            sys.exit(f"{name} is not in {path}, so there is nothing to override")
        wanted[name] = (override, version, git)
    return wanted


def site_dirs():
    return [Path(path) for path in sorted({sysconfig.get_path("purelib"), sysconfig.get_path("platlib")})]


def clear_what_a_killed_pip_left():
    """pip renames what it replaces to `~...` until the new files are there, and writes RECORD last. Killed between the two, it leaves
    the old package under that name, or a new one that no pip can uninstall. Without these the package counts as not
    installed, and is installed again."""
    for directory in site_dirs():
        left = set(directory.glob("~*"))
        left |= {info for info in directory.glob("*.dist-info") if not all((info / name).is_file() for name in ("METADATA", "RECORD"))}
        for path in sorted(left):
            print(f"{path}: left by a pip that was killed, removed")
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()


def installed():
    """{name: [distributions]} of this virtualenv alone, without the pip that it was made with."""
    importlib.invalidate_caches()
    found = {}
    for dist in distributions(path=[str(path) for path in site_dirs()]):
        found.setdefault(canonicalize_name(dist.metadata["Name"]), []).append(dist)
    found.pop("pip", None)
    return found


def changed_file(dist):
    """The first file that is not as pip installed it, or None. pip keeps a hash of each file in RECORD, except of the .pyc files.
    (`dist.files` would not do: it leaves out the files that are gone.)"""
    record = dist.read_text("RECORD")
    if not record:
        return "its RECORD"
    for name, recorded, _ in csv.reader(record.splitlines()):
        if recorded:
            kind, _, value = recorded.partition("=")
            path = Path(dist.locate_file(name))
            if not path.is_file():
                return name
            if base64.urlsafe_b64encode(hashlib.new(kind, path.read_bytes()).digest()).rstrip(b"=").decode() != value:
                return name
    return None


def difference(dists, version, git):
    """What is wrong with what is installed under one name, or None."""
    if not dists:
        return "not installed"
    if len(dists) > 1:
        return f"installed {len(dists)} times"
    (dist,) = dists
    origin = json.loads(dist.read_text("direct_url.json") or "{}")
    if git:
        has = (origin.get("url"), origin.get("vcs_info", {}).get("commit_id"))
        if has != git:
            return f"has commit {has[1]} from {has[0]}" if has[1] else f"has {dist.version}, not from git"
    elif origin:
        return f"has {dist.version} from {origin.get('url')}, not from the package index"
    elif Version(dist.version) != version:
        return f"has {dist.version}"
    file = changed_file(dist)
    return f"{file} was changed after the install" if file else None


def differences(wanted):
    """({name: what is wrong}, [names that the list does not have])"""
    have = installed()
    wrong = {name: difference(have.get(name), version, git) for name, (_, version, git) in wanted.items()}
    return {name: what for name, what in wrong.items() if what}, sorted(set(have) - set(wanted))


def pip(*args):
    command = [sys.executable, "-m", "pip", "--disable-pip-version-check", "--no-input", *args]
    status = subprocess.run(command).returncode
    if status:
        sys.exit(f"pip {args[0]} failed with status {status}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", type=Path, required=True)
    parser.add_argument("--site", required=True, help="the site itself, as a pip requirement with its commit")
    parser.add_argument("--override", help="a requirement in place of the list's one of the same name (site_poe_package_override)")
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # in order with pip's own output

    wanted = read_list(args.list, args.site, args.override)
    clear_what_a_killed_pip_left()
    wrong, unlisted = differences(wanted)
    for name, what in wrong.items():
        print(f"{wanted[name][0]}: {what}")
    for name in unlisted:
        print(f"{name}: not in the list, removed")
    if wrong:
        # a package from the index without a wheel for this python would be compiled here: pip names it and stops
        wheels = [name for name in wrong if not wanted[name][2]]
        only = ["--only-binary", ",".join(wheels)] if wheels else []
        pip("install", "--no-deps", "--force-reinstall", *only, *(wanted[name][0] for name in wrong))
    if unlisted:
        pip("uninstall", "--yes", *unlisted)
    if wrong or unlisted:
        still = differences(wanted)
        if any(still):
            sys.exit(f"not what the list says, after the install: {still}")
    pip("check")
    print("changed" if wrong or unlisted else "unchanged")


if __name__ == "__main__":
    main()
