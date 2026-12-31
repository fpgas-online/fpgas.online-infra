"""Our packages in a Pi root, and their versions (#492).

"Ours" is a package that one of our apt repositories offers, installed at a version that repository offers: the
repositories roles/fpgas_apt adds, by their repo_name (nfsroot_inputs.apt_sources(); each is
/etc/apt/sources.list.d/<name>.list in the root).
A package that Debian or Raspberry Pi OS ships too (openocd, say) counts only when the installed version is one of
ours.

The build (nfsroot_publish.py) writes the list into the image's config as the label LABEL, so whoever has the image's
name can read it from the registry without pulling a layer; a reused image keeps its label, because --reuse copies
the manifest and config as they are. The promote job shows it in its summary. It says what the image holds.

Beside it, the label NEWEST_LABEL holds, for each of those packages, the newest version our repositories offered when
the image was built: from the same package indexes in the root, the ones the build's apt read, so it costs no
request, and it stays true for a reused image, since the inputs key covers those indexes (#210). The order of
versions is dpkg's own (`dpkg --compare-versions`), not a copy of it. It is NOT the newest the source repositories
have released: our apt repository can be behind them (#492's 30 Dec case), and the summary says so.

Nothing here falls back: a source file, a package index or the dpkg status that is missing stops the build.
"""

import re
import shutil
import subprocess
from pathlib import Path

import nfsroot_inputs

LABEL = "online.fpgas.nfsroot.packages"
NEWEST_LABEL = "online.fpgas.nfsroot.newest"


class OursError(Exception):
    pass


def stanzas(text: str):
    """The fields of each stanza of a deb control file (dpkg status, an apt Packages index)."""
    for block in re.split(r"\n\s*\n", text):
        fields = {}
        for line in block.splitlines():
            if line[:1] not in (" ", "\t") and ":" in line:
                key, _, value = line.partition(":")
                fields[key] = value.strip()
        if fields:
            yield fields


def source_uri(text: str, name: str) -> str:
    """The URI of the one `deb` line in sources.list.d/<name>.list."""
    lines = [line for line in text.splitlines() if line.strip().startswith("deb ")]
    if len(lines) != 1:
        raise OursError(f"sources.list.d/{name}.list has {len(lines)} deb lines, not one: {text!r}")
    words = re.sub(r"\[[^]]*\]", " ", lines[0]).split()
    # deb URI SUITE ./ for a flat repository, roles/fpgas_apt/tasks/repo.yml
    if len(words) < 3:
        raise OursError(f"sources.list.d/{name}.list: not a deb line apt reads: {lines[0]!r}")
    uri, suite = words[1], words[2]
    if suite != "./":
        raise OursError(f"sources.list.d/{name}.list is not a flat repository (`deb URI ./`), as "
                        f"roles/fpgas_apt/tasks/repo.yml writes: {lines[0]!r}")
    return uri.rstrip("/") + "/"


def list_prefix(uri: str) -> str:
    """The start of the file names apt gives this URI's indexes in /var/lib/apt/lists (its URItoFileName)."""
    rest = uri.split("://", 1)[-1]
    rest = rest.split("@", 1)[-1] if "@" in rest.split("/", 1)[0] else rest
    return rest.replace("_", "%5f").replace("/", "_")


def offered(root: Path) -> dict[str, set[str]]:
    """Package -> the versions our repositories offer, from the root's own apt indexes."""
    lists = root / "var/lib/apt/lists"
    versions: dict[str, set[str]] = {}
    for name in [name for name, _url, _suite in nfsroot_inputs.apt_sources()]:
        source = root / "etc/apt/sources.list.d" / f"{name}.list"
        if not source.is_file():
            raise OursError(f"the root has no {source.relative_to(root)}")
        prefix = list_prefix(source_uri(source.read_text(), name))
        indexes = sorted(p for p in lists.glob(f"{prefix}*Packages") if p.is_file())
        if not indexes:
            raise OursError(f"no package index for sources.list.d/{name}.list in {lists.relative_to(root)} "
                            f"(looked for {prefix}*Packages)")
        for index in indexes:
            for fields in stanzas(index.read_text(errors="replace")):
                if "Package" in fields and "Version" in fields:
                    versions.setdefault(fields["Package"], set()).add(fields["Version"])
    return versions


def installed(root: Path) -> dict[str, str]:
    """Package -> installed version, from the root's dpkg status."""
    status = root / "var/lib/dpkg/status"
    if not status.is_file():
        raise OursError(f"the root has no {status.relative_to(root)}")
    return {f["Package"]: f["Version"] for f in stanzas(status.read_text(errors="replace"))
            if f.get("Status", "").endswith(" installed") and "Package" in f and "Version" in f}


def ours(root: Path) -> list[tuple[str, str]]:
    """(package, version) of every installed package whose version one of our repositories offers, by name."""
    have = installed(root)
    ours_offered = offered(root)
    return sorted((name, version) for name, version in have.items() if version in ours_offered.get(name, ()))


def dpkg_newer(a: str, b: str) -> bool:
    """Whether version a is newer than b, by dpkg itself."""
    if shutil.which("dpkg") is None:
        raise OursError("dpkg is not on this machine: the newest version is ordered by `dpkg --compare-versions`")
    done = subprocess.run(["dpkg", "--compare-versions", a, "gt", b], capture_output=True, text=True)
    if done.returncode not in (0, 1):
        raise OursError(f"dpkg --compare-versions {a!r} gt {b!r} ended {done.returncode}: {done.stderr.strip()!r}")
    # dpkg still orders a version it warns about (one apt accepted): its answer stands, and the warning is shown
    for line in done.stderr.strip().splitlines():
        print(f"::warning::dpkg --compare-versions {a!r} gt {b!r}: {line}", flush=True)
    return done.returncode == 0


def newest(root: Path, pairs: list[tuple[str, str]], newer=dpkg_newer, log=print) -> list[tuple[str, str]]:
    """(package, newest version our repositories offered) for each of pairs, from the root's own indexes."""
    offers = offered(root)
    result, calls = [], 0
    for name, version in pairs:
        best = version  # the installed version is one they offer (ours())
        for candidate in sorted(offers[name] - {version}):
            calls += 1
            if newer(candidate, best):
                best = candidate
        result.append((name, best))
    log(f"newest offered: {len(pairs)} packages, {calls} calls of dpkg --compare-versions")
    return result


def label_value(pairs: list[tuple[str, str]]) -> str:
    return " ".join(f"{name}={version}" for name, version in pairs)


def parse_label(value: str) -> list[tuple[str, str]]:
    pairs = []
    for word in value.split():
        name, sep, version = word.partition("=")
        if not sep or not name or not version:
            raise OursError(f"not package=version in the {LABEL} label: {word!r}")
        pairs.append((name, version))
    return pairs


def summary_lines(labels: dict[str, str] | None, created: str | None = None) -> list[str]:
    """Markdown for a job summary: what the image's labels say, by name and version, and the newest offered.

    created: the image's build time (its config's `created`), which the newest-offered line names.
    """
    if labels is None or LABEL not in labels:
        return [f"- the image has no `{LABEL}` label (built before #492), so it does not say which of our "
                "packages it holds"]
    pairs = parse_label(labels[LABEL])
    if not pairs:
        return ["- the image holds none of our packages"]
    if NEWEST_LABEL not in labels:
        return ([f"Our packages in the image ({len(pairs)}):", "", "| Package | Version |", "|---|---|"]
                + [f"| `{name}` | `{version}` |" for name, version in pairs]
                + ["", f"- the image has no `{NEWEST_LABEL}` label (built before it), so it does not say which "
                       "versions our repositories offered"])
    best = dict(parse_label(labels[NEWEST_LABEL]))
    # Shown, never failing: a package the newest label lacks is said, in the table and as a warning.
    missing = [name for name, _ in pairs if name not in best]
    if missing:
        print(f"::warning::the {NEWEST_LABEL} label has no entry for {', '.join(missing)}", flush=True)
    older = [name for name, version in pairs if name in best and best[name] != version]
    when = created or "an unrecorded time"
    what = (f"the newest our package repositories offered when this image was built ({when}). That compares with "
            "our repositories at build time, not with the newest the source repositories have released")
    line = (f"All {len(pairs)} of our packages are {what}." if not older and not missing else
            f"{len(older)} of our {len(pairs)} packages are older than {what}: marked below." if older else
            f"Of our {len(pairs)} packages, those in the label are {what}.")
    lines = [f"Our packages in the image ({len(pairs)}):", "", line]
    if missing:
        lines.append(f"The `{NEWEST_LABEL}` label has no entry for {len(missing)} of them: marked below.")
    return (lines + ["", "| Package | In the image | Newest on our repositories |", "|---|---|---|"]
            + [f"| `{name}` | `{version}` | not in the label |" if name not in best else
               f"| `{name}` | `{version}`{' (older)' if best[name] != version else ''} | `{best[name]}` |"
               for name, version in pairs])
