"""nfsroot_promote_guard.should_promote: bookworm-armhf never moves backwards.

main's VM test runs overlap, so they can finish in any order; the tag must
still end on the newest build: of the newest commit, and of that commit,
the latest run (its packages are fresher).
"""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "ci"))
import nfsroot_promote_guard as guard  # noqa: E402
from nfsroot_promote_guard import should_promote  # noqa: E402

# main's history, oldest first: a -> b -> c
HISTORY = ["a" * 40, "b" * 40, "c" * 40]
A, B, C = HISTORY


def ancestor(x: str, y: str) -> bool:
    return HISTORY.index(x) <= HISTORY.index(y)


def test_first_promotion():
    assert should_promote((A, "2026-09-27T01:00:00Z"), None, ancestor)[0]


def test_a_newer_commit_is_promoted():
    assert should_promote((C, "2026-09-27T01:00:00Z"), (B, "2026-09-27T02:00:00Z"), ancestor)[0]


def test_an_older_commit_finishing_late_is_not():
    # b's run started first but c's finished and promoted first.
    go, why = should_promote((B, "2026-09-27T01:00:00Z"), (C, "2026-09-27T01:05:00Z"), ancestor)
    assert not go and C[:7] in why


def test_a_later_run_of_the_same_commit_is_promoted():
    # e.g. a scheduled run of the unchanged main head: fresher packages.
    assert should_promote((C, "2026-09-27T05:00:00Z"), (C, "2026-09-27T01:00:00Z"), ancestor)[0]


def test_an_earlier_run_of_the_same_commit_finishing_late_is_not():
    assert not should_promote((C, "2026-09-27T01:00:00Z"), (C, "2026-09-27T05:00:00Z"), ancestor)[0]


def test_an_unknown_promoted_commit_does_not_block():
    # A commit no longer in main's history (never happens without a force
    # push): promote rather than freeze the tag.
    assert should_promote((C, "2026-09-27T01:00:00Z"), ("f" * 40, "2026-09-27T02:00:00Z"),
                          lambda x, y: False)[0]


# The walk back to the last promotion (issue #252).

def a_run(number: int, conclusion: str | None = "success", event: str = "push") -> dict:
    return {"id": number, "conclusion": conclusion, "event": event, "head_sha": f"{number:040d}",
            "created_at": f"2026-12-12T00:{number % 60:02d}:00Z"}


def promote_job(conclusion: str | None = "success", status: str = "completed") -> dict:
    return {"jobs": [{"name": "Server + Pi PXE Boot", "steps": []},
                     {"name": guard.PROMOTE_JOB, "status": status,
                      "steps": [{"name": guard.PROMOTE_STEP, "conclusion": conclusion}]}]}


def github(monkeypatch, pages: list[list[dict]], jobs: dict[int, dict], total: int | None = None) -> list[int]:
    """Answer the guard's calls from pages and jobs; the returned list gets every run whose jobs it reads.

    total is GitHub's total_count: by default, every run on the pages.
    """
    asked = []
    total = sum(len(page) for page in pages) if total is None else total

    def gh(path: str) -> dict:
        if "/workflows/" in path:
            number = int(path.split("&page=")[1])
            return {"workflow_runs": pages[number - 1] if number <= len(pages) else [], "total_count": total}
        assert "filter=all" in path  # the jobs of every attempt
        asked.append(int(path.split("/runs/")[1].split("/")[0]))
        return jobs.get(asked[-1], {"jobs": []})

    monkeypatch.setattr(guard, "gh", gh)
    return asked


def test_the_walk_stops_at_the_newest_run_that_promoted(monkeypatch):
    asked = github(monkeypatch,
                   [[a_run(9, None), a_run(8, "failure"), a_run(7), a_run(6), a_run(5)]],
                   {7: promote_job("skipped"), 6: promote_job()})
    assert guard.last_promotion("o/r", 1, 9)[2] == 6
    assert asked == [8, 7, 6]


def test_the_walk_says_what_it_saw(monkeypatch, capsys):
    github(monkeypatch, [[a_run(9, None), a_run(7), a_run(6)]],
           {7: promote_job("skipped"), 6: promote_job()})
    guard.last_promotion("o/r", 1, 9)
    out = capsys.readouterr().out
    assert "run 7" in out and "did not promote" in out
    assert "run 6" in out and "promoted" in out


def test_the_walk_goes_on_to_the_next_page(monkeypatch):
    first = [a_run(n, None if n == 200 else "failure") for n in range(200, 100, -1)]
    github(monkeypatch, [first, [a_run(6)]], {6: promote_job()})
    assert guard.last_promotion("o/r", 1, 200)[2] == 6


def test_no_run_has_promoted_yet(monkeypatch):
    github(monkeypatch, [[a_run(9, None), a_run(8, "failure")]], {})
    assert guard.last_promotion("o/r", 1, 9) is None


def test_a_list_without_this_run_is_refused(monkeypatch):
    # An old list would lead to an old promotion, and the tag could go back.
    github(monkeypatch, [[a_run(7), a_run(6)]], {7: promote_job()})
    with pytest.raises(guard.GuardError, match="does not list this run") as refused:
        guard.last_promotion("o/r", 1, 9)
    # A re-run of an old run can never pass: say so, and when the tag moves.
    assert "no re-run of it can pass" in refused.value.next_step
    assert "next run on main that passes" in refused.value.next_step


def test_the_end_of_a_shortened_list_is_not_no_promotion(monkeypatch):
    # GitHub lists at most 1,000 runs for a branch: past that, an older
    # promotion may exist, and promoting could move the tag backwards.
    github(monkeypatch, [[a_run(9, None), a_run(8, "failure")]], {}, total=1500)
    with pytest.raises(guard.GuardError, match="listed 2 of the 1500 runs") as refused:
        guard.last_promotion("o/r", 1, 9)
    assert "No re-run can pass" in refused.value.next_step


def test_a_list_as_long_as_githubs_limit_is_not_no_promotion(monkeypatch):
    # GitHub's total_count may itself stop at the limit.
    pages = [[a_run(n, None if n == 1999 else "failure") for n in range(1999 - 100 * k, 1899 - 100 * k, -1)]
             for k in range(10)]
    github(monkeypatch, pages, {})
    with pytest.raises(guard.GuardError, match="listed 1000 of the 1000 runs"):
        guard.last_promotion("o/r", 1, 1999)


def test_jobs_past_githubs_first_page_are_not_read_as_no_promotion(monkeypatch):
    github(monkeypatch, [[a_run(9, None), a_run(8, "failure")]], {8: {"jobs": [], "total_count": 120}})
    with pytest.raises(guard.GuardError, match="run 8 has 120 jobs"):
        guard.last_promotion("o/r", 1, 9)


def test_a_promotion_in_an_earlier_attempt_counts(monkeypatch):
    # Attempt 2 re-ran a failed job and failed before its promote job ran;
    # attempt 1 had promoted.
    attempts = {"jobs": [{"name": guard.PROMOTE_JOB, "status": "completed", "steps": []},
                         *promote_job()["jobs"]]}
    github(monkeypatch, [[a_run(9, None), a_run(8, "failure"), a_run(7)]], {8: attempts, 7: promote_job()})
    assert guard.last_promotion("o/r", 1, 9)[2] == 8


def test_a_successful_run_without_a_promote_job_is_refused(monkeypatch):
    github(monkeypatch, [[a_run(9, None), a_run(7)]], {7: {"jobs": []}})
    with pytest.raises(guard.GuardError, match="run 7"):
        guard.last_promotion("o/r", 1, 9)


def test_a_run_that_promoted_counts_before_github_calls_it_finished(monkeypatch):
    github(monkeypatch, [[a_run(9, None), a_run(8, None), a_run(7)]], {8: promote_job(), 7: promote_job()})
    assert guard.last_promotion("o/r", 1, 9)[2] == 8


@pytest.mark.parametrize("conclusion", ["cancelled", "failure", "timed_out"])
def test_a_run_that_ended_badly_after_promoting_counts(monkeypatch, conclusion):
    github(monkeypatch, [[a_run(9, None), a_run(8, conclusion), a_run(7)]], {8: promote_job(), 7: promote_job()})
    assert guard.last_promotion("o/r", 1, 9)[2] == 8


@pytest.mark.parametrize("jobs", [{"jobs": []}, promote_job(None, "queued")])
def test_a_run_that_has_not_reached_its_promotion_is_passed(monkeypatch, jobs):
    github(monkeypatch, [[a_run(9, None), a_run(8, None), a_run(7)]], {8: jobs, 7: promote_job()})
    assert guard.last_promotion("o/r", 1, 9)[2] == 7


def test_two_promote_jobs_at_once_is_refused(monkeypatch):
    github(monkeypatch, [[a_run(9, None), a_run(8, None)]], {8: promote_job(None, "in_progress")})
    with pytest.raises(guard.GuardError, match="run 8 is still running"):
        guard.last_promotion("o/r", 1, 9)


def test_this_run_and_pull_requests_are_not_earlier_promotions(monkeypatch):
    # This run promoted before, if its job is being run again.
    github(monkeypatch, [[a_run(9), a_run(8, event="pull_request"), a_run(7)]],
           {n: promote_job() for n in (9, 8, 7)})
    assert guard.last_promotion("o/r", 1, 9)[2] == 7


def test_the_newest_run_wins_whatever_the_order(monkeypatch):
    github(monkeypatch, [[a_run(6), a_run(9, None), a_run(7)]], {7: promote_job(), 6: promote_job()})
    assert guard.last_promotion("o/r", 1, 9)[2] == 7


def gh_results(monkeypatch, *results: tuple[int, str, str] | None) -> list[float]:
    """Each call gets the next result; None is a call that does not answer in time."""
    left, pauses = list(results), []

    def run(cmd, **kwargs):
        result = left.pop(0)
        if result is None:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, *result)

    monkeypatch.setattr(guard.subprocess, "run", run)
    monkeypatch.setattr(guard.time, "sleep", pauses.append)
    return pauses


@pytest.mark.parametrize("result, reason", [
    ((1, "", "gh: HTTP 502"), "HTTP 502"), ((0, "<html>", ""), "not JSON"), (None, "no answer in")])
def test_a_failed_call_is_tried_again(monkeypatch, capsys, result, reason):
    pauses = gh_results(monkeypatch, result, (0, '{"a": 1}', ""))
    assert guard.gh("some/path") == {"a": 1}
    assert len(pauses) == 1
    assert reason in capsys.readouterr().out


RATE_LIMITED = (1, "", "gh: API rate limit exceeded for installation ID 1. (HTTP 403)")


def guard_env(monkeypatch, tmp_path) -> None:
    for name, value in {"GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "9",
                        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
                        "GITHUB_OUTPUT": str(tmp_path / "output")}.items():
        monkeypatch.setenv(name, value)


def test_a_used_up_api_limit_is_not_tried_again_and_says_when_to(monkeypatch, tmp_path):
    reset = 1767052800  # 2025-12-30T00:00:00Z
    pauses = gh_results(monkeypatch, RATE_LIMITED, (0, f"{reset}\n", ""))
    guard_env(monkeypatch, tmp_path)
    assert guard.main() == 1
    assert pauses == []  # the limit lasts to the end of its hour: no tries in between
    text = (tmp_path / "summary").read_text()
    assert "rate limit exceeded" in text
    assert "bookworm-armhf has not moved" in text
    assert "used up until 00:00 UTC. Re-run this Promote job after that" in text
    assert not (tmp_path / "output").exists()


def test_a_used_up_api_limit_without_its_reset_time_still_says_what_to_do(monkeypatch, tmp_path):
    gh_results(monkeypatch, RATE_LIMITED, (1, "", "gh: HTTP 500"))
    guard_env(monkeypatch, tmp_path)
    assert guard.main() == 1
    assert "used up until the end of its hour" in (tmp_path / "summary").read_text()
    assert not (tmp_path / "output").exists()


def test_a_call_that_keeps_failing_gives_githubs_reason(monkeypatch):
    tries = len(guard.RETRY_PAUSES) + 1
    gh_results(monkeypatch, *[(1, "", "gh: Not Found (HTTP 404)")] * tries)
    with pytest.raises(guard.GuardError, match=r"some/path.*exit status 1.*HTTP 404"):
        guard.gh("some/path")


def test_a_guard_that_cannot_decide_fails_and_says_so_in_the_summary(monkeypatch, tmp_path):
    def refuse(path: str) -> dict:
        raise guard.GuardError("gh api x: exit status 1: HTTP 502")

    monkeypatch.setattr(guard, "gh", refuse)
    for name, value in {"GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "9",
                        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
                        "GITHUB_OUTPUT": str(tmp_path / "output")}.items():
        monkeypatch.setenv(name, value)
    assert guard.main() == 1
    assert "HTTP 502" in (tmp_path / "summary").read_text()
    assert not (tmp_path / "output").exists()
    # It says what a person does next (#252).
    text = (tmp_path / "summary").read_text()
    assert "bookworm-armhf has not moved" in text
    assert "re-run of this Promote job tries again" in text
    assert "converge slot" in text


def test_the_job_name_is_the_workflows():
    wf = yaml.safe_load((REPO / ".github" / "workflows" / "vm-test.yml").read_text())
    assert wf["jobs"]["promote"]["name"] == guard.PROMOTE_JOB
