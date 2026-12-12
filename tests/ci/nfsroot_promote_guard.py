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

Writes the step output promote=true/false and says why in the job summary.
If GitHub does not answer, or what it says cannot be right, the guard fails
with the reason and the tag stays where it is.
Needs GH_TOKEN (actions: read) and a full-history checkout.

usage: nfsroot_promote_guard.py
"""
import json
import os
import subprocess
import sys
import time

PROMOTE_JOB = "Promote to bookworm-armhf"
PROMOTE_STEP = "Point bookworm-armhf at the tested image"


# Pauses between tries of a GitHub call, in seconds.
RETRY_PAUSES = (5, 15, 30)

# A call that takes longer than this has failed, in seconds.
CALL_TIMEOUT = 60

PER_PAGE = 100

# Runs that ended like this did not get through their Promote job.
NOT_PROMOTED = ("failure", "timed_out", "startup_failure", "skipped", "action_required")


class GuardError(Exception):
    """The guard cannot tell what was promoted last, so nothing may be promoted."""


def call(path: str) -> dict:
    try:
        done = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=CALL_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise GuardError(f"gh api {path}: no answer in {CALL_TIMEOUT} s") from None
    if done.returncode != 0:
        raise GuardError(f"gh api {path}: exit status {done.returncode}: {done.stderr.strip()}")
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise GuardError(f"gh api {path}: not JSON: {done.stdout[:200]!r}") from None


def gh(path: str) -> dict:
    for pause in RETRY_PAUSES:
        try:
            return call(path)
        except GuardError as e:
            print(f"{e}; trying again in {pause} s", flush=True)
            time.sleep(pause)
    return call(path)


def is_ancestor(a: str, b: str) -> bool:
    """True if commit a is b or an ancestor of it (False if either is unknown)."""
    return subprocess.run(["git", "merge-base", "--is-ancestor", a, b]).returncode == 0


def promoted(repo: str, run: dict) -> bool:
    jobs = gh(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
    job = next((j for j in jobs if j["name"] == PROMOTE_JOB), None)
    if job is None:
        if run["conclusion"] == "success":
            raise GuardError(f"run {run['id']} succeeded, but GitHub lists no job {PROMOTE_JOB!r} for it")
        return False
    if any(step["name"] == PROMOTE_STEP and step["conclusion"] == "success" for step in job.get("steps") or []):
        return True
    if job["status"] == "in_progress":
        # Promote jobs run one at a time, and this one is running.
        raise GuardError(f"GitHub says the promote job of run {run['id']} is still running: its answer is out of date")
    return False


def last_promotion(repo: str, workflow: int | str, this_run: int) -> tuple[str, str, int] | None:
    """(head_sha, created_at, run id) of the newest earlier successful promotion.

    A run that has just promoted can still show no conclusion, and one can
    be cancelled after promoting, so only failed runs are passed over
    without reading their jobs.
    """
    page = 0
    while True:
        page += 1
        runs = gh(f"repos/{repo}/actions/workflows/{workflow}/runs"
                  f"?branch=main&per_page={PER_PAGE}&page={page}")["workflow_runs"]
        if page == 1 and this_run not in [run["id"] for run in runs]:
            raise GuardError(f"GitHub does not list this run ({this_run}) among the {len(runs)} newest on main: "
                             "the list is out of date, or this is a re-run of an old run")
        for run in sorted(runs, key=lambda r: r["created_at"], reverse=True):
            if run["id"] == this_run or run["event"] == "pull_request" or run["conclusion"] in NOT_PROMOTED:
                continue
            found = promoted(repo, run)
            print(f"run {run['id']} ({run['event']}, {run['head_sha'][:7]}, created {run['created_at']}) "
                  f"{'promoted' if found else 'did not promote'}", flush=True)
            if found:
                return run["head_sha"], run["created_at"], run["id"]
        if len(runs) < PER_PAGE:
            return None


def should_promote(ours: tuple[str, str], last: tuple[str, str] | None,
                   ancestor=is_ancestor) -> tuple[bool, str]:
    """Decide from (sha, created_at) of this run and of the last promotion."""
    if last is None:
        return True, "no earlier promotion found"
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
    try:
        return decide()
    except GuardError as e:
        summary(f"## bookworm-armhf: cannot tell what was promoted last\n\n- {e}")
        return 1


def decide() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    this_run = int(os.environ["GITHUB_RUN_ID"])
    run = gh(f"repos/{repo}/actions/runs/{this_run}")
    workflow = run["workflow_id"]
    last = last_promotion(repo, workflow, this_run)
    go, why = should_promote((run["head_sha"], run["created_at"]),
                             last[:2] if last else None)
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
