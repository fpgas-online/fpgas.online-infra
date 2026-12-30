#!/usr/bin/env python3
"""Run the VM test, and stop it at once if this run's Pi root build fails (#403).

vm-test.yml starts the VM test beside the image build, without `needs`, so
the server phase gets going while the root builds; the img role's pull then
waits for ghcr.io/fpgas-online/nfsroot:ci-<run_id> (about 50 minutes at most,
tests/inventory/host_vars/test-vm.yml). When the build fails or is
cancelled, nothing will ever push that tag, and the test used to sit out
the whole wait and then fail on a pull timeout.

This runs the test command as a child and, while it runs, reads this run's
jobs from the Actions API. Once the build jobs show that no image can come
(`image_never_comes`), it stops the child and exits 1 with an error that
names the build job and its result. It keeps looking until the child
ends: a build that succeeded cannot turn into a failure, so the cost is
one API call every POLL_SECONDS, and there is no "built" state to get
wrong (a cancelled hand-over also leaves the next job skipped).

A SIGTERM or SIGINT to the guard (the runner cancelling the job) is passed
on to the child's whole process group, so the test can clean up.

The build jobs are nfsroot-build.yml's `build`, `build_again` (which
runs the same steps on a fresh runner when `build` landed on one that
cannot run 32-bit ARM programs) and `build_again_2` (a third runner, when
`build_again` landed on such a runner too, #420), called from vm-test.yml's
`nfsroot` job, so GitHub names them "nfsroot / <name>". A job that hands
over ends success. When the stage rebuild fails (`stages`, or a stages job
it handed over to), `build` is skipped, and the guard stops the test on
that.

An API error does not stop the test: it is reported as a warning and the
guard looks again on the next round. The child's own exit status is the
result in every other case.

Needs GITHUB_TOKEN (actions: read), GITHUB_REPOSITORY, GITHUB_RUN_ID.

usage: nfsroot_wait_guard.py COMMAND [ARG ...]
"""
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request

BUILD = "nfsroot / build"
BUILD_AGAIN = "nfsroot / build again"
BUILD_AGAIN_2 = "nfsroot / build again 2"
POLL_SECONDS = 30
STOP_GRACE_SECONDS = 30
# A job that ended without an image for the test: anything but success, and
# for the two hand-over jobs also anything but skipped (their normal state).
OK = {"success"}


def image_never_comes(jobs: list[dict]) -> str | None:
    """Why no build job of this run can push the image yet to come, or None.

    jobs: the run's jobs as the Actions API lists them (latest attempt of
    each): dicts with "name", "status", "conclusion" and "html_url".
    """
    by_name = {j["name"]: j for j in jobs}
    # Each job runs only after the one before it has ended, so read them in
    # order and stop at the first that has not ended.
    for name, ok in ((BUILD, OK), (BUILD_AGAIN, OK | {"skipped"}), (BUILD_AGAIN_2, OK | {"skipped"})):
        job = by_name.get(name)
        if job is None or job["status"] != "completed":
            return None
        if job["conclusion"] not in ok:
            return f'"{name}" ended {job["conclusion"]}: {job["html_url"]}'
    return None


def run_jobs() -> list[dict]:
    """This run's jobs, the latest attempt of each (all pages)."""
    repo, run = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"]
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    jobs, page = [], 1
    while True:
        req = urllib.request.Request(
            f"{api}/repos/{repo}/actions/runs/{run}/jobs?filter=latest&per_page=100&page={page}",
            headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                     "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.load(resp)
        jobs += body["jobs"]
        if len(jobs) >= body["total_count"] or not body["jobs"]:
            return jobs
        page += 1


def signal_group(child: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(child.pid, sig)
    except ProcessLookupError:
        pass  # the whole group has already gone


def stop(child: subprocess.Popen) -> None:
    """SIGTERM the child's process group; SIGKILL whatever of it is left after a grace period.

    The SIGKILL goes to the group even when the child itself has exited, so
    a grandchild that ignored SIGTERM does not outlive the test.
    """
    signal_group(child, signal.SIGTERM)
    try:
        child.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    signal_group(child, signal.SIGKILL)
    child.wait()


def guard(cmd: list[str], jobs=run_jobs, poll: float = POLL_SECONDS) -> int:
    child = subprocess.Popen(cmd, start_new_session=True)
    before = {sig: signal.signal(sig, lambda signum, _frame: signal_group(child, signum))
              for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        return _watch(child, jobs, poll)
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler)


def _watch(child: subprocess.Popen, jobs, poll: float) -> int:
    while True:
        try:
            return child.wait(timeout=poll)
        except subprocess.TimeoutExpired:
            pass
        try:
            listed = jobs()
        except Exception as e:  # noqa: BLE001 -- any API trouble: look again next round
            print(f"::warning::Could not read this run's jobs (the test goes on): {e}", flush=True)
            continue
        why = image_never_comes(listed)
        if why:
            print(f"::error::The Pi root build failed, so the image this test waits for will never be pushed. "
                  f"Stopping the VM test. {why}", flush=True)
            stop(child)
            return 1


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    return guard(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
