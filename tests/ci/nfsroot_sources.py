"""Our packages in a promoted image against what their source repositories have released (#492, step 3).

Step 2 (nfsroot_ours.NEWEST_LABEL) says whether the image holds the newest our package repositories offered when it
was built. Our apt repository can itself be behind the source repositories (#492's own case of 30 Dec 2026: the image
was current with apt.fpgas.online, and apt.fpgas.online had not yet pulled test-designs' newer releases). This step
reads, with the job's own token:

- apt's map of package -> source repository: tools/package_sources.toml of fpgas-online/apt at main;
- apt's last pull: the newest commit on apt's main that touches pool/ and whose subject starts "Pull ";
- each mapped source repository's releases, newest first, until every one of our packages it builds has been seen
  as a `<package>_<version>_<arch>.deb` asset, or PAGE_CAP pages have been read.

It shows the image's version beside the newest released one (dpkg's order, nfsroot_ours.dpkg_newer), and the time of
apt's last pull, so a gap reads as "apt has not pulled yet" or "apt pulled and still lacks it".

Shown, never failing: the promote job runs it after the tag has moved. Whatever cannot be read is said in the summary
and as a warning annotation, and the summary then never says "all"; the script always exits 0.
"""

import base64
import datetime
import http.client
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request

import nfsroot_ours

API = "https://api.github.com"
APT_REPO = "fpgas-online/apt"
MAP_PATH = "tools/package_sources.toml"
# The most pages of 100 releases read from one source repository. A repository that makes a release per build
# (test-designs) has many; past this, the packages not yet seen are named as not found, never as current.
PAGE_CAP = 10
TIMEOUT = 30
REPO_FORM = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ASSET_FORM = re.compile(r"^([a-z0-9.+-]+)_([A-Za-z0-9.+~:-]+)_(all|amd64|arm64|armhf)\.deb$")
LINK_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
# A package built for each Debian release carries it in its version, `0.0.post776~deb12` (bookworm) or `~deb13`
# (trixie), and GitHub stores a release asset's `~` as `.`: apt's tools/suite_debs.py, which reads the same marks.
SUITE_MARK = re.compile(r"~deb(\d+)(?=~|$)")
ASSET_SUITE_MARK = re.compile(r"\.deb(\d+)$")  # a trailing mark only: what SUITE_MARK reads back


class SourcesError(Exception):
    pass


class Calls:
    """Counts the API calls this run makes, by kind."""

    def __init__(self):
        self.kinds: dict[str, int] = {}

    def add(self, kind: str):
        self.kinds[kind] = self.kinds.get(kind, 0) + 1

    def total(self) -> int:
        return sum(self.kinds.values())


def fetch(url: str, token: str | None) -> tuple[object, str | None]:
    """GET one API URL: (the parsed JSON, the next page's URL or None). Raises SourcesError naming the status."""
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "X-GitHub-Api-Version": "2022-11-28"})
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = json.loads(response.read())
            match = LINK_NEXT.search(response.headers.get("Link") or "")
            return body, (match.group(1) if match else None)
    except urllib.error.HTTPError as e:
        raise SourcesError(f"{url}: HTTP {e.code}") from None
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        # URLError and TimeoutError are OSErrors; a connection that drops while the body is read is an OSError or
        # an HTTPException (IncompleteRead, RemoteDisconnected)
        raise SourcesError(f"{url}: {e}") from None


def read_map(text: str) -> dict[str, str]:
    """apt's map, entry -> owner/repo. An entry is a package name, or a prefix ending in `*` (apt's provides())."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SourcesError(f"{APT_REPO} {MAP_PATH} is not TOML: {e}") from None
    packages = data.get("packages")
    if not isinstance(packages, dict):
        raise SourcesError(f"{APT_REPO} {MAP_PATH} has no [packages] table")
    bad = [f"{k} = {v!r}" for k, v in packages.items() if not isinstance(v, str) or not REPO_FORM.match(v)]
    if bad:
        raise SourcesError(f"{APT_REPO} {MAP_PATH}: not owner/repo: {', '.join(bad)}")
    return packages


def source_of(package: str, mapping: dict[str, str]) -> str | None:
    """The source repository apt's map names for a package, as apt's pull_debs.provides() matches entries."""
    for entry, repo in mapping.items():
        if entry.endswith("*"):
            if package.startswith(entry[:-1]) and package != entry[:-1]:
                return repo
        elif package == entry:
            return repo
    return None


def asset_version(name_version: str) -> str:
    """The version an asset's file name stands for: GitHub's `.debN` back to the `~debN` it was."""
    return ASSET_SUITE_MARK.sub(r"~deb\1", name_version)


def release_of(version: str) -> str | None:
    """The Debian release a version was built for (`~deb12` -> "12"), or None for a version that names none."""
    match = SUITE_MARK.search(version)
    return match.group(1) if match else None


def last_pull(commits: list) -> tuple[str, str] | None:
    """(committer time, short hash) of the newest commit whose subject starts "Pull ", or None."""
    for commit in commits:
        if commit["commit"]["message"].startswith("Pull "):
            return commit["commit"]["committer"]["date"], commit["sha"][:7]
    return None


def released(repo: str, wanted: dict[str, str], get, newer) -> tuple[dict[str, str], set[str], bool]:
    """The newest released version of each wanted package (name -> the image's version) in repo's releases, drafts
    skipped and pre-releases kept, counting only builds for the image's own Debian release (or, for a version that
    names none, builds that name none), reading pages newest first until all are seen or PAGE_CAP pages are read:
    (found, not found, whether the page cap stopped the reading)."""
    found: dict[str, str] = {}
    url, pages = f"{API}/repos/{repo}/releases?per_page=100", 0
    while url and pages < PAGE_CAP and not wanted.keys() <= found.keys():
        body, url = get(url, "releases")
        pages += 1
        for release in body:
            if release.get("draft"):
                continue
            for asset in release.get("assets", []):
                match = ASSET_FORM.match(asset.get("name", ""))
                if match and match.group(1) in wanted:
                    name, version = match.group(1), asset_version(match.group(2))
                    if release_of(version) != release_of(wanted[name]):
                        continue
                    if name not in found or newer(version, found[name]):
                        found[name] = version
    capped = bool(url) and not wanted.keys() <= found.keys()
    if capped:
        print(f"{repo}: the page cap (PAGE_CAP) was reached with {len(wanted.keys() - found.keys())} package(s) "
              "not seen", flush=True)
    return found, wanted.keys() - found.keys(), capped


def compare(pairs: list[tuple[str, str]], token: str | None, now: str, get_url=fetch,
            newer=nfsroot_ours.dpkg_newer, log=print) -> list[str]:
    """Markdown for the summary; warnings are printed as annotations. A failed read or comparison is a warning and
    summary text; only a fault of this code itself can raise, and main() shows that too."""
    calls, warnings = Calls(), []

    def get(url: str, kind: str):
        calls.add(kind)
        return get_url(url, token)

    def warn(text: str):
        warnings.append(text)
        print(f"::warning::{text}", flush=True)

    lines = [f"Our packages in the image against what their source repositories have released ({len(pairs)}):", ""]
    try:
        body, _ = get(f"{API}/repos/{APT_REPO}/contents/{MAP_PATH}?ref=main", "contents")
        mapping = read_map(base64.b64decode(body["content"]).decode())
    except (SourcesError, KeyError, TypeError, ValueError) as e:
        warn(f"apt's source map could not be read: {e}")
        lines.append(f"- sources not shown: apt's source map ({APT_REPO} {MAP_PATH} at main) could not be read: {e}")
        log(f"API calls: {calls.total()} ({calls.kinds})")
        return lines

    try:
        body, _ = get(f"{API}/repos/{APT_REPO}/commits?sha=main&path=pool&per_page=30", "commits")
        pull = last_pull(body)
        lines.append(f"Apt last pulled at {pull[0]} ({pull[1]})." if pull else
                     "Apt's last pull is not among the newest 30 commits of its main that touch pool/.")
    except (SourcesError, KeyError, TypeError) as e:
        warn(f"apt's last pull could not be read: {e}")
        lines.append(f"Apt's last pull could not be read: {e}.")

    by_repo: dict[str, dict[str, str]] = {}
    for name, version in pairs:
        if (repo := source_of(name, mapping)) is not None:
            by_repo.setdefault(repo, {})[name] = version
    newest: dict[str, str] = {}
    missing: dict[str, str] = {}  # package -> why it has no released version shown
    for repo in sorted(by_repo):
        try:
            found, unseen, capped = released(repo, by_repo[repo], get, newer)
        except (SourcesError, nfsroot_ours.OursError, KeyError, TypeError, AttributeError) as e:
            warn(f"the releases of {repo} could not be read: {e}")
            missing.update({name: f"releases of {repo} not read" for name in by_repo[repo]})
            continue
        newest.update(found)
        if unseen:
            where = "within the page cap (PAGE_CAP)" if capped else "in all its releases"
            warn(f"{repo}: no release asset found for {', '.join(sorted(unseen))} {where}")
            why = "not found within the page cap" if capped else "not found in the releases read"
            missing.update({name: why for name in unseen})

    named = [(n, v) for n, v in pairs if source_of(n, mapping) is not None]
    behind = []
    for name, version in named:
        if name in newest:
            try:
                if newer(newest[name], version):
                    behind.append(name)
            except nfsroot_ours.OursError as e:
                warn(f"{name}: {newest[name]} and {version} could not be compared: {e}")
                missing[name] = "not compared (dpkg)"
    what = (f"the newest their source repositories have RELEASED, as of {now} (this read's clock). That compares "
            "with the source repositories' releases, not with what our package repositories offered when the image "
            "was built")
    lines.append("")
    if warnings:
        lines.append(f"Not every source could be read ({len(warnings)} warning(s)): so this does not say whether all "
                     "are current.")
    elif behind:
        lines.append(f"{len(behind)} of our {len(named)} packages that apt's map names are older than {what}: "
                     "marked below.")
    else:
        lines.append(f"All {len(named)} of our packages that apt's map names are {what}.")
    lines += ["", "| Package | In the image | Newest released | Source repository |", "|---|---|---|---|"]
    for name, version in pairs:
        repo = source_of(name, mapping)
        if repo is None:
            lines.append(f"| `{name}` | `{version}` | no source named | |")
        elif name in missing:
            lines.append(f"| `{name}` | `{version}` | {missing[name]} | `{repo}` |")
        else:
            mark = " (behind)" if name in behind else ""
            lines.append(f"| `{name}` | `{version}`{mark} | `{newest[name]}` | `{repo}` |")
    others = {k: v for k, v in calls.kinds.items() if k not in ("contents", "commits", "releases")}
    log(f"API calls: {calls.total()} (contents {calls.kinds.get('contents', 0)}, commits "
        f"{calls.kinds.get('commits', 0)}, releases {calls.kinds.get('releases', 0)} over {len(by_repo)} "
        f"repositories{', ' + str(others) if others else ''})")
    return lines


def summary(lines: list[str]) -> None:
    text = "\n".join(["## Our packages against their source repositories", ""] + lines)
    print(text, flush=True)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as f:
            f.write(text + "\n")


def main(image: str) -> int:
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    try:
        done = subprocess.run(["skopeo", "inspect", f"docker://{image}"], capture_output=True, text=True,
                              timeout=120)
        if done.returncode != 0:
            raise SourcesError(f"skopeo inspect {image}: exit status {done.returncode}: {done.stderr.strip()}")
        labels = json.loads(done.stdout).get("Labels") or {}
        if nfsroot_ours.LABEL not in labels:
            raise SourcesError(f"{image} has no {nfsroot_ours.LABEL} label")
        pairs = nfsroot_ours.parse_label(labels[nfsroot_ours.LABEL])
        summary(compare(pairs, os.environ.get("GH_TOKEN") or None, now))
    except Exception as e:  # shown, never failing: the tag has already moved
        print(f"::warning::our packages were not compared with their source repositories: {e}", flush=True)
        summary([f"- not compared with the source repositories: {e}"])
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: nfsroot_sources.py <image>", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
