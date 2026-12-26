"""Every CI job that installs the pinned Ansible collections restores them from one shared cache first (issue 462).

With the pinned versions already in ~/.ansible/collections, `ansible-galaxy collection install -r requirements.yml`
is a local no-op, so a job with the cache does not need galaxy.ansible.com; a job without it fails while galaxy is
down. The three jobs share one key, so whichever saves the cache serves the others.
"""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"

# (workflow, job) that install the collections on an x86 runner: by a step (lint.yml) or through
# tests/vm/run_tests.py's ensure_ansible_collections (vm-test.yml).
JOBS = [("lint.yml", "ansible-lint"), ("lint.yml", "pytest"), ("vm-test.yml", "vm-test")]

CACHE = {
    "name": "Cache Ansible collections",
    "uses": "actions/cache@v5",
    "with": {"path": "~/.ansible/collections", "key": "ansible-collections-${{ hashFiles('requirements.yml') }}"},
}


def _steps(workflow: str, job: str) -> list[dict]:
    return yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"][job]["steps"]


def _install_steps(steps: list[dict]) -> list[int]:
    return [i for i, s in enumerate(steps) if "ansible-galaxy collection install" in str(s.get("run", ""))]


def test_every_job_that_installs_collections_is_listed():
    """A new job with an install step must be added to JOBS, so it gets the cache too."""
    found = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job, body in yaml.safe_load(path.read_text())["jobs"].items():
            if _install_steps(body.get("steps", [])):
                found.add((path.name, job))
    assert found <= set(JOBS), f"jobs that install the collections without being checked here: {found - set(JOBS)}"


def test_each_job_has_the_same_cache_step():
    for workflow, job in JOBS:
        caches = [s for s in _steps(workflow, job) if s.get("uses", "").startswith("actions/cache")
                  and "ansible" in str(s.get("with", {}).get("path", ""))]
        assert caches == [CACHE], f"{workflow} {job}: {caches}"


def test_the_cache_comes_before_the_install():
    for workflow, job in JOBS:
        steps = _steps(workflow, job)
        cache = steps.index(CACHE)
        assert all(cache < i for i in _install_steps(steps)), f"{workflow} {job}: cache after the install"
