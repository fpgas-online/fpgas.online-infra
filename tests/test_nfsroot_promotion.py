"""The rolling Pi root tag only ever names an image that passed the VM test.

ghcr.io/fpgas-online/nfsroot:bookworm-armhf is what production pulls unless
a deploy pins another tag (ansible/roles/img/defaults/main.yml). No build
may publish it: only vm-test.yml's promote job moves it, on main, after the
virtual Pi has netbooted the image and registered with the server.
"""
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "ci"))
import nfsroot_promote_guard  # noqa: E402
import nfsroot_publish  # noqa: E402

WORKFLOWS = REPO / ".github" / "workflows"
ROLLING = f"{nfsroot_publish.IMAGE}:{nfsroot_publish.DIST}-armhf"


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def triggers(wf: dict) -> dict:
    # PyYAML reads the bare key `on` as the boolean True.
    return wf.get("on", wf.get(True))


def test_no_build_publishes_the_rolling_tag(monkeypatch):
    for ref in ("main", "some-pr-branch"):
        monkeypatch.setenv("GITHUB_REF_NAME", ref)
        monkeypatch.setenv("NFSROOT_EXTRA_TAG", "ci-1")
        dated, inputs, others = nfsroot_publish.tags()
        assert ROLLING not in [dated, inputs] + others


def test_the_rolling_tag_matches_the_production_default():
    defaults = yaml.safe_load(
        (REPO / "ansible" / "roles" / "img" / "defaults" / "main.yml").read_text())
    assert defaults["img_nfsroot_image"] == ROLLING


def test_the_build_workflow_runs_only_under_the_vm_test():
    assert set(triggers(workflow("nfsroot-build.yml"))) == {"workflow_call"}
    assert workflow("vm-test.yml")["jobs"]["nfsroot"]["uses"] == \
        "./.github/workflows/nfsroot-build.yml"


def test_scheduled_runs_decide_scratch_by_age_not_by_cron():
    # GitHub starts schedules late or not at all, so nothing may depend on
    # which cron fired: one schedule, and the stages job picks the mode.
    assert len(triggers(workflow("vm-test.yml"))["schedule"]) == 1
    build = workflow("nfsroot-build.yml")
    text = (WORKFLOWS / "nfsroot-build.yml").read_text()
    assert "github.event.schedule" not in text
    assert "'scheduled'" in str(build["jobs"]["stages"]["steps"])
    steps = {s.get("id"): s for s in build["jobs"]["build"]["steps"]}
    scratch = "(needs.stages.outputs.scratch || needs.stages_again.outputs.scratch) != 'true'"
    assert scratch in steps["reuse"]["if"]
    assert scratch in steps["warm"]["if"]


def test_promotion_needs_the_build_and_the_boot_test_on_main():
    wf = workflow("vm-test.yml")
    promote = wf["jobs"]["promote"]
    assert set(promote["needs"]) == {"nfsroot", "vm-test"}
    # Default `needs` semantics: skipped unless both succeeded. An
    # always()/failure()/!cancelled() in the condition would defeat that.
    assert "()" not in promote["if"]
    assert "refs/heads/main" in promote["if"]
    step = promote["steps"][-1]["run"]
    assert "--promote" in step
    # The tag the boot test pulled, not the dated tag every build of the
    # commit that day overwrites.
    assert "ci-${{ github.run_id }}" in step
    assert "ci-${{ github.run_id }}" in \
        str(wf["jobs"]["vm-test"]["steps"])


def test_main_runs_overlap_and_only_prs_supersede():
    # A group per PR (a new push cancels the old run), a group per run on
    # main: main runs never queue behind or cancel each other.
    concurrency = workflow("vm-test.yml")["concurrency"]
    assert concurrency["group"] == \
        "vm-test-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}"
    assert concurrency["cancel-in-progress"] is True


def test_promotions_run_one_at_a_time_behind_the_guard():
    promote = workflow("vm-test.yml")["jobs"]["promote"]
    assert promote["concurrency"] == {"group": "promote-bookworm-armhf",
                                      "cancel-in-progress": False}
    steps = promote["steps"]
    names = [s.get("name") for s in steps]
    guard = names.index("Check no newer image has been promoted")
    copy = names.index(nfsroot_promote_guard.PROMOTE_STEP)
    assert guard < copy
    assert "nfsroot_promote_guard.py" in steps[guard]["run"]
    assert steps[copy]["if"] == "steps.guard.outputs.promote == 'true'"
    # The guard finds earlier promotions by that step's name, and compares
    # commits with git, so it needs the Actions API and full history.
    assert promote["permissions"]["actions"] == "read"
    assert steps[0]["with"]["fetch-depth"] == 0


# --- #252: the guard's walk is bounded and logged, and a failed API call says why ---------------------------------

PROMOTED_JOBS = {"jobs": [{"steps": [{"name": nfsroot_promote_guard.PROMOTE_STEP, "conclusion": "success"}]}]}
NOT_PROMOTED_JOBS = {"jobs": [{"steps": [{"name": nfsroot_promote_guard.PROMOTE_STEP, "conclusion": "skipped"}]}]}


def _run(run_id: int, created: str, event: str = "push", sha: str = "a" * 40) -> dict:
    return {"id": run_id, "created_at": created, "event": event, "head_sha": sha}


class FakeApi:
    def __init__(self, runs: list[dict], promoted: set[int], per_page: int = 100):
        self.runs, self.promoted, self.per_page, self.calls = runs, promoted, per_page, []

    def __call__(self, path: str) -> dict:
        self.calls.append(path)
        if "/runs?" in path:
            page = int(path.rsplit("page=", 1)[1])
            return {"workflow_runs": self.runs[(page - 1) * self.per_page:page * self.per_page]}
        run_id = int(path.split("/runs/")[1].split("/")[0])
        return PROMOTED_JOBS if run_id in self.promoted else NOT_PROMOTED_JOBS


def test_the_window_is_seven_days_before_this_run():
    assert nfsroot_promote_guard.window_start("2026-12-30T05:00:00Z") == "2026-12-23T05:00:00Z"


def test_the_walk_asks_only_for_runs_inside_the_window_and_follows_pages(monkeypatch):
    monkeypatch.setattr(nfsroot_promote_guard, "PER_PAGE", 2)
    runs = [_run(i, f"2026-12-29T0{i}:00:00Z") for i in range(5, 0, -1)]
    api = FakeApi(runs, promoted={1}, per_page=2)
    got = nfsroot_promote_guard.last_promotion("o/r", 7, 99, "2026-12-22T05:00:00Z", api=api)
    assert got == ("a" * 40, "2026-12-29T01:00:00Z", 1)
    listing = [c for c in api.calls if "/runs?" in c]
    assert listing == [f"repos/o/r/actions/workflows/7/runs?branch=main&created=%3E%3D2026-12-22T05%3A00%3A00Z"
                       f"&per_page=2&page={n}" for n in (1, 2, 3)]


def test_the_walk_stops_at_the_newest_promotion_and_prints_every_run_it_visits(capsys):
    runs = [_run(3, "2026-12-29T03:00:00Z"), _run(2, "2026-12-29T02:00:00Z", event="pull_request"),
            _run(1, "2026-12-29T01:00:00Z"), _run(0, "2026-12-29T00:00:00Z")]
    api = FakeApi(runs, promoted={1, 0})
    got = nfsroot_promote_guard.last_promotion("o/r", 7, 3, "2026-12-22T00:00:00Z", api=api)
    assert got[2] == 1
    out = capsys.readouterr().out
    assert "run 1 (push, aaaaaaa, created 2026-12-29T01:00:00Z): promoted" in out
    assert "run 0" not in out and "run 3" not in out  # this run is skipped; the walk stops at the first promotion
    assert not any("/runs/2/" in c for c in api.calls)  # pull requests are not read


def test_no_promotion_in_the_window_promotes_and_says_why():
    """The case that happens without any error: main red, or no runs, for over a week. Today's guard also
    promoted then ("no earlier promotion found", after one page of 50 runs); now it says the bound."""
    go, why = nfsroot_promote_guard.should_promote(("b" * 40, "2026-12-30T05:00:00Z"), None,
                                                   since="2026-12-23T05:00:00Z")
    assert go
    assert why == ("no successful promotion by a run created since 2026-12-23T05:00:00Z (7 days before this run): "
                   "an older one cannot be of a newer build")


class Proc:
    def __init__(self, rc: int, out: str = "", err: str = ""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_gh_tries_again_and_then_succeeds(capsys):
    answers = iter([Proc(1, err="HTTP 502: Bad Gateway"), Proc(0, out='{"ok": 1}')])
    pauses = []
    got = nfsroot_promote_guard.gh("repos/o/r/x", run=lambda *a, **k: next(answers), sleep=pauses.append)
    assert got == {"ok": 1} and pauses == [nfsroot_promote_guard.PAUSE]
    assert "gh api repos/o/r/x: exit 1 (try 1 of 4): HTTP 502: Bad Gateway" in capsys.readouterr().out


def test_gh_that_keeps_failing_raises_with_its_own_error():
    import pytest

    with pytest.raises(nfsroot_promote_guard.GhError, match=r"failed 4 times; the last: exit 1: HTTP 404: Not Found"):
        nfsroot_promote_guard.gh("repos/o/r/x", run=lambda *a, **k: Proc(1, err="HTTP 404: Not Found"),
                                 sleep=lambda s: None)


def test_an_api_failure_fails_the_step_without_an_output_and_says_what_to_do(monkeypatch, tmp_path, capsys):
    summary, output = tmp_path / "summary", tmp_path / "output"
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_RUN_ID", "5")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    def failing(path):
        raise nfsroot_promote_guard.GhError("`gh api x` failed 4 times; the last: exit 1: HTTP 500")

    monkeypatch.setattr(nfsroot_promote_guard, "gh", failing)
    assert nfsroot_promote_guard.main() == 1
    assert not output.exists()  # no promote=... output: the promote step's `if` is false, the tag stays
    text = summary.read_text()
    assert "NOT promoted: the guard could not read the GitHub API" in text and "HTTP 500" in text
    assert "Re-running this Promote job tries again" in text


def test_an_api_failure_in_the_middle_of_the_walk_also_fails_without_an_output(monkeypatch, tmp_path):
    """The run's own record reads, then a jobs read fails: the same loud failure, no promote output."""
    summary, output = tmp_path / "summary", tmp_path / "output"
    for key, value in {"GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "5", "GITHUB_STEP_SUMMARY": str(summary),
                       "GITHUB_OUTPUT": str(output)}.items():
        monkeypatch.setenv(key, value)

    def api(path):
        if path == "repos/o/r/actions/runs/5":
            return {"workflow_id": 7, "head_sha": "b" * 40, "created_at": "2026-12-30T05:00:00Z"}
        if "/runs?" in path:
            return {"workflow_runs": [_run(4, "2026-12-30T04:00:00Z")]}
        raise nfsroot_promote_guard.GhError("`gh api repos/o/r/actions/runs/4/jobs` failed 4 times; the last: exit 1")

    monkeypatch.setattr(nfsroot_promote_guard, "gh", api)
    assert nfsroot_promote_guard.main() == 1
    assert not output.exists()
    assert "runs/4/jobs` failed 4 times" in summary.read_text()


def test_a_promotion_in_the_window_is_judged_and_the_output_written(monkeypatch, tmp_path):
    output = tmp_path / "output"
    for key, value in {"GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "5", "GITHUB_OUTPUT": str(output)}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    sha = "b" * 40
    later = _run(6, "2026-12-30T06:00:00Z", sha=sha)
    api = FakeApi([later], promoted={6})
    monkeypatch.setattr(nfsroot_promote_guard, "gh",
                        lambda path: {"workflow_id": 7, "head_sha": sha, "created_at": "2026-12-30T05:00:00Z"}
                        if path == "repos/o/r/actions/runs/5" else api(path))
    assert nfsroot_promote_guard.main() == 0
    assert output.read_text() == "promote=false\n"  # a later run of the same commit already promoted
