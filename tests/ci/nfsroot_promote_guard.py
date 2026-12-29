#!/usr/bin/env python3
"""Refuse to move bookworm-armhf backwards.

Runs of the VM test on main overlap (vm-test.yml's concurrency), so an
older run can finish after a newer one. Its Promote job runs this first:
the tag moves only if the last successful promotion was not of a newer
build. "Newer" is by main's history, not by finishing order:

  - the last promoted commit strictly descends from this run's commit, or
  - it is the same commit (e.g. a push and a scheduled run of one main
    head) and that run was created after this one, so its packages are
    fresher.

The last promotion is the newest run of this workflow on main whose
"Point bookworm-armhf at the tested image" step succeeded (the Promote
jobs themselves run one at a time: vm-test.yml's job-level concurrency).

The walk is bounded (#252): it visits only runs created at most WINDOW
before this run, and prints each one. A promotion older than that cannot be
of a newer build than this run's: a push or scheduled run builds main's head
at its creation, and a run lasts hours, not days. So when the window holds
no successful promotion, this run promotes, and says that is why.

A failed GitHub API call is tried again (ATTEMPTS, PAUSE apart); if it
still fails, the command, its exit status and gh's own error go to the log
and the job summary, and the step fails. No step output is written then, so
the tag stays where it is.

Writes the step output promote=true/false and says why in the job summary.
Needs GH_TOKEN (actions: read) and a full-history checkout.

usage: nfsroot_promote_guard.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

PROMOTE_STEP = "Point bookworm-armhf at the tested image"
WINDOW = timedelta(days=7)
ATTEMPTS = 4
PAUSE = 15  # seconds between attempts
PER_PAGE = 100


class GhError(RuntimeError):
    pass


def gh(path: str, run=subprocess.run, sleep=time.sleep) -> dict:
    """gh api `path`, parsed; tried ATTEMPTS times. GhError, with gh's own error text, when every try failed."""
    for attempt in range(1, ATTEMPTS + 1):
        r = run(["gh", "api", path], capture_output=True, text=True)
        if r.returncode == 0:
            return json.loads(r.stdout)
        err = (r.stderr or "").strip()
        print(f"gh api {path}: exit {r.returncode} (try {attempt} of {ATTEMPTS}): {err}", flush=True)
        if attempt < ATTEMPTS:
            sleep(PAUSE)
    raise GhError(f"`gh api {path}` failed {ATTEMPTS} times; the last: exit {r.returncode}: {err}")


def is_ancestor(a: str, b: str) -> bool:
    """True if commit a is b or an ancestor of it (False if either is unknown)."""
    return subprocess.run(["git", "merge-base", "--is-ancestor", a, b]).returncode == 0


def window_start(created_at: str) -> str:
    """The earliest creation time the walk visits: WINDOW before this run's own."""
    created = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (created - WINDOW).strftime("%Y-%m-%dT%H:%M:%SZ")


def runs_since(repo: str, workflow: int | str, since: str, api=None) -> list[dict]:
    """Every run of the workflow on main created at or after `since`, newest first."""
    api = api or gh  # looked up at the call, so a test that replaces gh replaces it here too
    runs, page = [], 1
    created = urllib.parse.quote(">=" + since)
    while True:
        got = api(f"repos/{repo}/actions/workflows/{workflow}/runs?branch=main&created={created}"
                  f"&per_page={PER_PAGE}&page={page}")["workflow_runs"]
        runs += got
        if len(got) < PER_PAGE:
            return sorted(runs, key=lambda r: r["created_at"], reverse=True)
        page += 1


def last_promotion(repo: str, workflow: int | str, this_run: int, since: str,
                   api=None) -> tuple[str, str, int] | None:
    """(head_sha, created_at, run id) of the newest successful promotion by a run created at or after `since`,
    other than this one; None if there is none. Prints every run it visits."""
    api = api or gh
    for run in runs_since(repo, workflow, since, api):
        if run["id"] == this_run or run["event"] == "pull_request":
            continue
        promoted = any(step["name"] == PROMOTE_STEP and step["conclusion"] == "success"
                       for job in api(f"repos/{repo}/actions/runs/{run['id']}/jobs")["jobs"]
                       for step in job.get("steps") or [])
        print(f"run {run['id']} ({run['event']}, {run['head_sha'][:7]}, created {run['created_at']}): "
              f"{'promoted' if promoted else 'did not promote'}", flush=True)
        if promoted:
            return run["head_sha"], run["created_at"], run["id"]
    return None


def should_promote(ours: tuple[str, str], last: tuple[str, str] | None,
                   ancestor=is_ancestor, since: str = "") -> tuple[bool, str]:
    """Decide from (sha, created_at) of this run and of the last promotion."""
    if last is None:
        return True, (f"no successful promotion by a run created since {since} ({WINDOW.days} days before this "
                      "run): an older one cannot be of a newer build")
    (sha, created), (last_sha, last_created) = ours, last
    if last_sha == sha:
        if last_created > created:
            return False, f"a later run of {sha[:7]} (created {last_created}) already promoted"
        return True, f"a newer build of {sha[:7]} than the last promotion"
    if ancestor(sha, last_sha):
        return False, f"{last_sha[:7]}, a newer commit than {sha[:7]}, is already promoted"
    return True, f"{sha[:7]} is newer than the promoted {last_sha[:7]}"


def summary(text: str) -> None:
    print(text, flush=True)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as f:
            f.write(text + "\n")


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    this_run = int(os.environ["GITHUB_RUN_ID"])
    try:
        run = gh(f"repos/{repo}/actions/runs/{this_run}")
        since = window_start(run["created_at"])
        last = last_promotion(repo, run["workflow_id"], this_run, since)
    except GhError as e:
        summary("\n".join([
            "## bookworm-armhf: NOT promoted: the guard could not read the GitHub API", "", f"- {e}",
            "- The tag has not moved. Re-running this Promote job tries again; a re-run that passes moves the tag,"
            " so it is a deploy decision for whoever holds the converge slot."]))
        return 1
    go, why = should_promote((run["head_sha"], run["created_at"]), last[:2] if last else None, since=since)
    lines = [f"## bookworm-armhf: {'promoting' if go else 'NOT promoting'} this run's image",
             "", f"- {why}"]
    if last:
        lines.append(f"- last promotion: run {last[2]} ({last[0][:7]}, created {last[1]})")
    summary("\n".join(lines))
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a") as f:
            f.write(f"promote={'true' if go else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
