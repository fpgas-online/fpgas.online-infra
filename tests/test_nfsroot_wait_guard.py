"""A failed Pi root build stops the VM test at once, and a runner without 32-bit ARM hands the build to a fresh one (#403)."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "ci"))
import nfsroot_wait_guard as g  # noqa: E402

WORKFLOWS = REPO / ".github" / "workflows"


def job(name, status="completed", conclusion=None):
    return {"name": name, "status": status, "conclusion": conclusion, "html_url": f"https://example.invalid/{name}"}


RUNNING = job(g.BUILD, "in_progress")
BUILT = job(g.BUILD, conclusion="success")
AGAIN_SKIPPED = job(g.BUILD_AGAIN, conclusion="skipped")
AGAIN_RUNNING = job(g.BUILD_AGAIN, "in_progress")
AGAIN_HANDED_OVER = job(g.BUILD_AGAIN, conclusion="success")  # or built: the guard cannot tell, and need not


@pytest.mark.parametrize("jobs, never", [
    ([], False),                                              # nothing listed yet
    ([RUNNING, job(g.BUILD_AGAIN, "pending")], False),
    ([job(g.BUILD, conclusion="failure"), AGAIN_SKIPPED], True),
    ([job(g.BUILD, conclusion="cancelled")], True),
    ([job(g.BUILD, conclusion="skipped"), AGAIN_SKIPPED], True),  # the stages job failed
    ([BUILT, AGAIN_RUNNING], False),                         # handed over: wait for build again
    ([BUILT, job(g.BUILD_AGAIN, conclusion="failure")], True),
    ([BUILT, job(g.BUILD_AGAIN, conclusion="timed_out")], True),
    ([BUILT, job(g.BUILD_AGAIN, conclusion="success")], False),
    ([BUILT, AGAIN_SKIPPED], False),                          # built (or reused) first time
    ([BUILT], False),                                        # build again not listed yet
    # the third runner (#420): build again handed over too
    ([BUILT, AGAIN_HANDED_OVER, job(g.BUILD_AGAIN_2, "in_progress")], False),
    ([BUILT, AGAIN_HANDED_OVER, job(g.BUILD_AGAIN_2, conclusion="failure")], True),
    ([BUILT, AGAIN_HANDED_OVER, job(g.BUILD_AGAIN_2, conclusion="cancelled")], True),
    ([BUILT, AGAIN_HANDED_OVER, job(g.BUILD_AGAIN_2, conclusion="success")], False),
    ([BUILT, AGAIN_HANDED_OVER, job(g.BUILD_AGAIN_2, conclusion="skipped")], False),
    ([BUILT, AGAIN_SKIPPED, job(g.BUILD_AGAIN_2, conclusion="skipped")], False),
    ([BUILT, AGAIN_RUNNING, job(g.BUILD_AGAIN_2, "pending")], False),
    ([BUILT, job(g.BUILD_AGAIN, conclusion="failure"), job(g.BUILD_AGAIN_2, conclusion="skipped")], True),
])
def test_the_guard_reads_the_build_jobs(jobs, never):
    why = g.image_never_comes(jobs + [job("Server + Pi PXE Boot", "in_progress")])
    assert (why is not None) == never
    if never:
        # the reason names the job that ended without an image, with its link
        failed = jobs[0] if jobs[0]["conclusion"] != "success" else next(
            j for j in jobs[1:] if j["conclusion"] not in ("success", "skipped"))
        assert f'"{failed["name"]}" ended {failed["conclusion"]}: {failed["html_url"]}' == why


def child_cmd(tmp_path, seconds, code=0):
    # a child that starts a grandchild, so the guard must stop the whole group
    script = tmp_path / "child.sh"
    script.write_text(f"#!/bin/sh\nsleep {seconds} &\necho $! > {tmp_path}/grandchild\nsleep {seconds}\nexit {code}\n")
    script.chmod(0o755)
    return [str(script)]


def read_stat(pid):
    return Path(f"/proc/{pid}/stat").read_text()


# The states in /proc/<pid>/stat of a process that no longer runs, from the
# kernel's list in proc_pid_stat(5): Z zombie (exited, its parent has not
# reaped it), X dead (being reaped, its /proc entry about to go; seen on
# infra PR 416), x dead (Linux 2.6.33 to 3.13). Every other state is a
# process that still runs, sleeps or is stopped.
GONE_STATES = {"Z", "X", "x"}


def alive(pid, read=read_stat):
    """True while the process exists and still runs (any state but GONE_STATES).

    One read of /proc/<pid>/stat decides. A process that has gone, or goes
    while it is read, is not alive: the open fails with FileNotFoundError, or
    the read with ProcessLookupError when it is reaped between open and read
    (seen on infra PR 416's CI). The state is the first field after the
    command name, which may itself hold spaces and parentheses.
    """
    try:
        stat = read(pid)
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rsplit(")", 1)[1].split()[0] not in GONE_STATES


def wait_for(condition, seconds=5):
    """Poll condition() until it is true or `seconds` pass; return its last result.

    Callers assert on this result, never on a fresh look: a process seen
    gone or a file seen written stays so, but a second look at /proc can
    catch a process in a later state of its exit.
    """
    deadline = time.monotonic() + seconds
    while not (done := condition()) and time.monotonic() < deadline:
        time.sleep(0.05)
    return done


def pid_written(path):
    """The pid the child script wrote to `path`, once the whole line is there; else None."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    return int(text) if text.endswith("\n") else None


def test_a_failed_build_stops_the_test_and_its_children(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(g, "STOP_GRACE_SECONDS", 2)
    calls = []

    def jobs():
        # the build fails on the second look, and not before the child has started its grandchild
        calls.append(1)
        if len(calls) < 2 or pid_written(tmp_path / "grandchild") is None:
            return [RUNNING]
        return [job(g.BUILD, conclusion="failure"), AGAIN_SKIPPED]

    start = time.monotonic()
    assert g.guard(child_cmd(tmp_path, 60), jobs=jobs, poll=0.2) == 1
    assert time.monotonic() - start < 10
    out = capsys.readouterr().out
    assert "::error::The Pi root build failed" in out and g.BUILD in out
    grandchild = pid_written(tmp_path / "grandchild")
    assert wait_for(lambda: not alive(grandchild))


def test_the_test_result_stands_when_the_build_is_fine(tmp_path):
    assert g.guard(child_cmd(tmp_path, 1, code=3), jobs=lambda: [BUILT, AGAIN_SKIPPED], poll=0.2) == 3


def test_a_grandchild_that_ignores_sigterm_is_killed_after_the_child_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "STOP_GRACE_SECONDS", 1)
    script = tmp_path / "child.sh"
    # the grandchild ignores SIGTERM; the child itself exits on it
    script.write_text(f"#!/bin/sh\nsh -c 'trap \"\" TERM; sleep 60' &\necho $! > {tmp_path}/grandchild\nsleep 60\n")
    script.chmod(0o755)

    def jobs():
        # the build fails once the child has started its grandchild
        return [job(g.BUILD, conclusion="failure")] if pid_written(tmp_path / "grandchild") else [RUNNING]

    assert g.guard([str(script)], jobs=jobs, poll=0.2) == 1
    grandchild = pid_written(tmp_path / "grandchild")
    assert wait_for(lambda: not alive(grandchild))


def test_a_sigterm_to_the_guard_reaches_the_test(tmp_path):
    # as when the runner cancels the job: the test gets the signal and its exit status is the result
    script = tmp_path / "child.sh"
    # the child says when its trap is set; the signal goes only after that
    script.write_text(f"#!/bin/sh\ntrap 'echo got TERM > {tmp_path}/got; exit 7' TERM\n"
                      f"echo $$ > {tmp_path}/ready\nwhile :; do sleep 0.1; done\n")
    script.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
    guard = subprocess.Popen([sys.executable, str(REPO / "tests/ci/nfsroot_wait_guard.py"), str(script)],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert wait_for(lambda: pid_written(tmp_path / "ready"), seconds=10)
    guard.send_signal(signal.SIGTERM)
    assert guard.wait(timeout=10) == 7
    assert (tmp_path / "got").read_text() == "got TERM\n"


def test_api_trouble_does_not_stop_the_test(tmp_path, capsys):
    def jobs():
        raise OSError("api down")

    assert g.guard(child_cmd(tmp_path, 1, code=0), jobs=jobs, poll=0.2) == 0
    assert "::warning::Could not read this run's jobs (the test goes on): api down" in capsys.readouterr().out


def build_workflow():
    return yaml.safe_load((WORKFLOWS / "nfsroot-build.yml").read_text())


def test_the_guard_watches_the_jobs_the_build_workflow_has():
    jobs = build_workflow()["jobs"]
    caller = yaml.safe_load((WORKFLOWS / "vm-test.yml").read_text())["jobs"]
    assert caller["nfsroot"]["uses"] == "./.github/workflows/nfsroot-build.yml"
    # GitHub names a called job "<caller job id> / <name, else id>"
    assert g.BUILD == f"nfsroot / {jobs['build'].get('name', 'build')}"
    assert g.BUILD_AGAIN == f"nfsroot / {jobs['build_again']['name']}"
    assert g.BUILD_AGAIN_2 == f"nfsroot / {jobs['build_again_2']['name']}"


def test_build_again_is_the_same_build_on_a_fresh_runner_only_when_needed():
    wf = build_workflow()
    build, again = wf["jobs"]["build"], wf["jobs"]["build_again"]
    assert again["steps"] == build["steps"]  # the YAML alias
    assert again["runs-on"] == build["runs-on"]
    assert set(again["needs"]) == {"stages", "stages_again", "stages_again_2", "build"}
    assert "needs.build.outputs.retry == 'true'" in again["if"]
    assert build["outputs"]["retry"] == "${{ steps.aarch32.outputs.ok == 'false' }}"
    assert again["outputs"]["image"] == build["outputs"]["image"]
    out = (wf.get("on") or wf[True])["workflow_call"]["outputs"]["image"]["value"]
    assert out == ("${{ jobs.build.outputs.image || jobs.build_again.outputs.image"
                   " || jobs.build_again_2.outputs.image }}")


def test_build_again_2_is_a_third_runner_only_when_build_again_could_not():
    jobs = build_workflow()["jobs"]
    build, again, third = jobs["build"], jobs["build_again"], jobs["build_again_2"]
    assert third["name"] == "build again 2"
    assert third["steps"] == build["steps"]  # the YAML alias
    assert third["runs-on"] == build["runs-on"]
    assert set(third["needs"]) == {"stages", "stages_again", "stages_again_2", "build", "build_again"}
    # only on the second runner's own report of the fault, never on another failure of it
    assert third["if"] == "${{ !cancelled() && needs.build_again.outputs.retry == 'true' }}"
    assert again["outputs"]["retry"] == build["outputs"]["retry"]
    assert third["outputs"]["image"] == build["outputs"]["image"]
    assert "retry" not in third["outputs"]  # no fourth


def test_stages_again_is_the_same_stage_rebuild_on_a_fresh_runner_only_when_needed():
    jobs = build_workflow()["jobs"]
    stages, again, build = jobs["stages"], jobs["stages_again"], jobs["build"]
    assert again["steps"] == stages["steps"]  # the YAML alias
    assert again["runs-on"] == stages["runs-on"]
    assert again["needs"] == "stages"
    assert "needs.stages.outputs.retry == 'true'" in again["if"]
    assert stages["outputs"]["retry"] == "${{ steps.aarch32.outputs.ok == 'false' }}"
    assert again["outputs"]["scratch"] == stages["outputs"]["scratch"]
    # build waits for whichever ran, and does not run after any of them failed
    assert set(build["needs"]) == {"stages", "stages_again", "stages_again_2"}
    for job in ("stages", "stages_again", "stages_again_2"):
        assert f"needs.{job}.result != 'failure'" in build["if"]


def test_stages_again_2_is_a_third_runner_only_when_stages_again_could_not():
    jobs = build_workflow()["jobs"]
    stages, again, third = jobs["stages"], jobs["stages_again"], jobs["stages_again_2"]
    assert third["name"] == "stages again 2"
    assert third["steps"] == stages["steps"]  # the YAML alias
    assert third["runs-on"] == stages["runs-on"]
    assert set(third["needs"]) == {"stages", "stages_again"}
    assert third["if"] == "${{ !cancelled() && needs.stages_again.outputs.retry == 'true' }}"
    assert again["outputs"]["retry"] == stages["outputs"]["retry"]
    assert third["outputs"] == {"scratch": stages["outputs"]["scratch"]}  # no retry: no fourth
    # every build step that reads the stages' scratch output reads all three
    for job in ("build", "build_again", "build_again_2"):
        for step in jobs[job]["steps"]:
            if "outputs.scratch" in step.get("if", ""):
                assert all(f"needs.{j}.outputs.scratch" in step["if"] for j in ("stages", "stages_again", "stages_again_2"))


def test_the_stage_and_build_jobs_run_the_same_check():
    jobs = build_workflow()["jobs"]
    run = {j: next(s for s in jobs[j]["steps"] if s.get("id") == "aarch32")["run"] for j in ("stages", "build")}
    assert run["stages"] == run["build"]  # the YAML alias


@pytest.mark.parametrize("job", ["build", "stages"])
def test_no_step_runs_on_a_runner_without_32_bit_arm(job):
    steps = build_workflow()["jobs"][job]["steps"]
    ids = [s.get("id") for s in steps]
    check = ids.index("aarch32")
    if job == "build":
        assert ids.index("reuse") < check < ids.index("setup")
    else:
        assert check < ids.index("stages")
    for step in steps[check + 1:]:
        assert step["if"].startswith("steps.aarch32.outputs.ok == 'true'"), step.get("name")


@pytest.mark.parametrize("setarch_exit, job_id, code, ok", [
    (0, "build", 0, "true"),
    (0, "build_again", 0, "true"),
    (0, "build_again_2", 0, "true"),
    (1, "build", 0, "false"),          # hands over, does not fail
    (1, "build_again", 0, "false"),    # the second runner cannot either: hands over to a third (#420)
    (1, "build_again_2", 1, None),     # the third cannot either: fail loud
    (0, "stages", 0, "true"),
    (0, "stages_again", 0, "true"),
    (0, "stages_again_2", 0, "true"),
    (1, "stages", 0, "false"),
    (1, "stages_again", 0, "false"),
    (1, "stages_again_2", 1, None),
])
def test_the_check_hands_over_twice_then_fails(tmp_path, setarch_exit, job_id, code, ok):
    step = next(s for s in build_workflow()["jobs"]["build"]["steps"] if s.get("id") == "aarch32")
    for name, body in (("lscpu", "echo the CPU"), ("setarch", f'[ "$*" = "linux32 true" ] || exit 9; exit {setarch_exit}')):
        stub = tmp_path / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    output = tmp_path / "output"
    output.write_text("")
    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]], capture_output=True, text=True,
                       env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_JOB": job_id,
                            "GITHUB_OUTPUT": str(output)})
    assert p.returncode == code
    assert output.read_text() == (f"ok={ok}\n" if ok else "")
    if code:
        assert "::error::This runner cannot run 32-bit ARM programs either (the two runners before it" in p.stdout
    elif ok == "false":
        # names the job that takes over, as GitHub shows it
        nxt = build_workflow()["jobs"][{"build": "build_again", "stages": "stages_again", "build_again": "build_again_2",
                                         "stages_again": "stages_again_2"}[job_id]]["name"]
        assert "::warning::" in p.stdout and f"'{nxt}'" in p.stdout


def test_the_vm_test_runs_under_the_guard_with_the_token_it_needs():
    vm = yaml.safe_load((WORKFLOWS / "vm-test.yml").read_text())["jobs"]["vm-test"]
    step = next(s for s in vm["steps"] if s.get("name") == "Run VM integration tests (server + Pi PXE boot)")
    assert step["run"].startswith("uv run tests/ci/nfsroot_wait_guard.py uv run tests/vm/run_tests.py ")
    assert step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert vm["permissions"] == {"actions": "read", "contents": "read"}


def raises(exc):
    def read(_pid):
        raise exc(3, "No such process")
    return read


@pytest.mark.parametrize("read, expected", [
    (raises(FileNotFoundError), False),       # gone before the open
    (raises(ProcessLookupError), False),      # reaped between open and read
    # every state in proc_pid_stat(5): only Z, X and x are a process that no longer runs
    *[(lambda _pid, s=s: f"42 (sleep) {s} 1 42 42 0 -1", s not in "ZXx") for s in "RSDZTtWXxKPI"],
    # names with a space and with ") Z (": a split on spaces would take "b)" or "Z" as the state
    (lambda _pid: "42 (a b) Z 1 42 42 0 -1", False),
    (lambda _pid: "42 (a ) Z (b) R 1 42 42 0 -1", True),
])
def test_alive_takes_a_vanished_process_as_gone(read, expected):
    assert alive(42, read=read) is expected


def test_alive_on_a_real_process_before_and_after_it_is_reaped():
    p = subprocess.Popen(["sleep", "60"])
    assert alive(p.pid)
    p.kill()
    p.wait()
    assert not alive(p.pid)

