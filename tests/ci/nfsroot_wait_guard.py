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
names the build job and its result. Once a build job has succeeded, it
stops looking and only waits for the child.

The build jobs are nfsroot-build.yml's `build` and `build_again` (which
runs the same steps on a fresh runner when `build` landed on one that
cannot run 32-bit ARM programs), called from vm-test.yml's `nfsroot` job,
so GitHub names them "nfsroot / <name>".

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
POLL_SECONDS = 30
STOP_GRACE_SECONDS = 30
# A job that ended without an image for the test: anything but success, and
# for build_again also anything but skipped (skipped is its normal state).
OK = {"success"}


def image_never_comes(jobs: list[dict]) -> str | None:
    """Why no build job of this run can push the image yet to come, or None.

    jobs: the run's jobs as the Actions API lists them (latest attempt of
    each): dicts with "name", "status", "conclusion" and "html_url".
    """
    by_name = {j["name"]: j for j in jobs}
    build, again = by_name.get(BUILD), by_name.get(BUILD_AGAIN)
    if build is None or build["status"] != "completed":
        return None
    if build["conclusion"] not in OK:
        return f'"{BUILD}" ended {build["conclusion"]}: {build["html_url"]}'
    if again is None or again["status"] != "completed":
        return None
    if again["conclusion"] not in OK | {"skipped"}:
        return f'"{BUILD_AGAIN}" ended {again["conclusion"]}: {again["html_url"]}'
    return None


def image_built(jobs: list[dict]) -> bool:
    """True once a build job has succeeded and no second build can follow."""
    by_name = {j["name"]: j for j in jobs}
    build, again = by_name.get(BUILD), by_name.get(BUILD_AGAIN)
    if again is not None and again["status"] == "completed":
        return again["conclusion"] == "success" or (
            again["conclusion"] == "skipped" and build is not None
            and build.get("conclusion") == "success")
    return False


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


def stop(child: subprocess.Popen) -> None:
    """SIGTERM the child's process group, then SIGKILL it after a grace period."""
    for sig, wait in ((signal.SIGTERM, STOP_GRACE_SECONDS), (signal.SIGKILL, None)):
        try:
            os.killpg(child.pid, sig)
        except ProcessLookupError:
            return
        try:
            child.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def guard(cmd: list[str], jobs=run_jobs, poll: float = POLL_SECONDS) -> int:
    child = subprocess.Popen(cmd, start_new_session=True)
    watching = True
    while True:
        try:
            return child.wait(timeout=poll)
        except subprocess.TimeoutExpired:
            pass
        if not watching:
            continue
        try:
            listed = jobs()
        except Exception as e:  # noqa: BLE001 -- any API trouble: look again next round
            print(f"::warning::Could not read this run's jobs (the test goes on): {e}", flush=True)
            continue
        if image_built(listed):
            print("nfsroot_wait_guard: the Pi root image is built; no longer watching the build", flush=True)
            watching = False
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
