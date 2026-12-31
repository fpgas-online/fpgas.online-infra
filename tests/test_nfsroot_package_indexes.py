"""The reuse key covers our package indexes (#210): a new deb on one of our repositories means a build, not a reuse.

The repositories, their URLs and suites come from roles/fpgas_apt as the CI image build renders it
(nfsroot_inputs.apt_sources()); nothing here names one.
"""

import io
import re
import sys
import urllib.error
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "ci"))
import nfsroot_inputs  # noqa: E402
import nfsroot_publish  # noqa: E402

ROLE_TASKS = REPO / nfsroot_inputs.APT_ROLE / "tasks"


def _index(entries, extra=""):
    return "\n".join(f"Package: {name}\nVersion: {version}\nArchitecture: armhf\nSHA256: {sha}\n"
                     f"Description: x\n continued\n{extra}" for name, version, sha in entries).encode()


BASE = [("fpgas-online-verify", "0.0.post2306", "a" * 64), ("fpgas-online-cam", "0.0.post137", "b" * 64)]


def _fetcher(indexes):
    def fetch(name, url, suite):
        return indexes.get(name, _index(BASE)), 0.01
    return fetch


def test_every_repository_the_role_adds_is_a_source():
    # A fifth `include_tasks: repo.yml` in the role must show up here, or this fails.
    includes = sum(1 for path in ROLE_TASKS.glob("*.yml") for task in yaml.safe_load(path.read_text()) or []
                   if (task.get("ansible.builtin.include_tasks") or task.get("include_tasks")) == "repo.yml")
    text_includes = sum(len(re.findall(r"include_tasks:\s*repo\.yml", p.read_text())) for p in ROLE_TASKS.glob("*.yml"))
    sources = nfsroot_inputs.apt_sources()
    assert len(sources) == includes == text_includes >= 1
    assert len({name for name, _, _ in sources}) == len(sources)


def test_the_sources_are_rendered_as_the_ci_build_renders_them():
    for name, url, suite in nfsroot_inputs.apt_sources():
        assert "{{" not in name + url + suite
        assert re.fullmatch(r"https://[^\s/]+(/[^\s]*)?", url), url  # the CI inventory has no apt cache
        assert not url.endswith("/") and suite and "/" not in suite


def test_a_new_version_changes_the_key_and_index_metadata_does_not():
    name = nfsroot_inputs.apt_sources()[0][0]
    before = nfsroot_inputs.package_indexes(_fetcher({}), log=lambda line: None)
    same = nfsroot_inputs.package_indexes(_fetcher({name: _index(list(reversed(BASE)), "Size: 123\n")}),
                                          log=lambda line: None)
    newer = nfsroot_inputs.package_indexes(
        _fetcher({name: _index(BASE + [("fpgas-online-verify", "0.0.post2310", "c" * 64)])}), log=lambda line: None)
    rebuilt = nfsroot_inputs.package_indexes(
        _fetcher({name: _index([("fpgas-online-verify", "0.0.post2306", "d" * 64), BASE[1]])}), log=lambda line: None)
    assert before == same
    assert before != newer and before != rebuilt
    assert (nfsroot_inputs.key("2026-12-31T01", before) != nfsroot_inputs.key("2026-12-31T01", newer))


def test_the_log_has_bytes_seconds_and_package_count_per_source_and_nothing_more():
    lines = []
    nfsroot_inputs.package_indexes(_fetcher({}), log=lines.append)
    assert len(lines) == len(nfsroot_inputs.apt_sources())
    for line, (name, _, _) in zip(lines, nfsroot_inputs.apt_sources()):
        assert re.fullmatch(rf"{re.escape(name)}: {len(_index(BASE))} bytes, 0\.01 s, 2 packages", line)


def _urlopen_raising(exc):
    def urlopen(request, timeout):
        raise exc
    return urlopen


@pytest.mark.parametrize("exc, says", [
    (urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b"<html>gone</html>")), "answered HTTP 404: b'<html>gone</html>'"),
    (urllib.error.URLError("timed out"), "timed out"),
    (TimeoutError("read timed out"), "read timed out"),
    (nfsroot_inputs.http.client.IncompleteRead(b"Package: x", 900), "IncompleteRead"),
])
def test_a_failed_fetch_stops_the_run_and_names_the_source(monkeypatch, exc, says):
    monkeypatch.setattr(nfsroot_inputs.urllib.request, "urlopen", _urlopen_raising(exc))
    name, url, suite = nfsroot_inputs.apt_sources()[0]
    with pytest.raises(nfsroot_inputs.InputsError) as raised:
        nfsroot_inputs.package_indexes(log=lambda line: None)
    assert f"package index of {name}: {url}/{suite}/Packages" in str(raised.value)
    assert says in str(raised.value)


def test_an_empty_index_stops_the_run(monkeypatch):
    name = nfsroot_inputs.apt_sources()[1][0]
    with pytest.raises(nfsroot_inputs.InputsError, match=f"package index of {re.escape(name)}: .* has no package"):
        nfsroot_inputs.package_indexes(_fetcher({name: b"\n"}), log=lambda line: None)


def test_the_fetch_asks_for_the_flat_index_once_with_a_timeout(monkeypatch):
    asked = []

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout):
        asked.append((request.full_url, timeout))
        return Answer(_index(BASE))

    monkeypatch.setattr(nfsroot_inputs.urllib.request, "urlopen", urlopen)
    nfsroot_inputs.package_indexes(log=lambda line: None)
    assert asked == [(f"{url}/{suite}/Packages", nfsroot_inputs.INDEX_TIMEOUT)
                     for _, url, suite in nfsroot_inputs.apt_sources()]


def test_publish_tags_with_the_key_worked_out_before_the_build(monkeypatch):
    monkeypatch.setenv("NFSROOT_INPUTS_KEY", "0123456789abcdef0123")
    monkeypatch.setattr(nfsroot_inputs, "package_indexes", lambda *a, **k: pytest.fail("fetched again"))
    _dated, inputs, _others = nfsroot_publish.tags()
    assert inputs == f"{nfsroot_publish.IMAGE}:inputs-0123456789abcdef0123"


def test_in_ci_publish_refuses_to_work_out_a_key_of_its_own(monkeypatch):
    monkeypatch.delenv("NFSROOT_INPUTS_KEY", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(SystemExit, match="NFSROOT_INPUTS_KEY is not set"):
        nfsroot_publish.tags()


def test_the_key_step_runs_before_the_reuse_step_in_every_build_job():
    workflow = yaml.safe_load((REPO / ".github/workflows/nfsroot-build.yml").read_text())
    jobs = [job for job in workflow["jobs"] if job == "build" or job.startswith("build_again")]
    assert jobs == ["build", "build_again", "build_again_2"]  # every job that builds, the hand-overs included
    for job in jobs:
        steps = workflow["jobs"][job]["steps"]
        names = [step.get("name", "") for step in steps]
        key_step = names.index("Work out the inputs key (image inputs, the hour, our package indexes)")
        assert key_step < names.index("Reuse an image built from the same inputs")
        assert "if" not in steps[key_step]  # every run, scratch builds too: publish needs the key
        assert steps[key_step]["run"] == "uv run --frozen tests/ci/nfsroot_inputs.py --ci"
        setup = [step for step in steps[:key_step] if "setup-uv" in step.get("uses", "")]
        assert setup
        # With python-version, setup-uv makes and activates .venv, and nfsroot-setup's setup-uv (later in a real
        # build) then fails to make it again: run 52820323616, job 163504145275.
        assert all("python-version" not in (step.get("with") or {}) for step in setup)
        assert steps[key_step]["env"]["UV_PROJECT_ENVIRONMENT"] == "${{ runner.temp }}/nfsroot-inputs-venv"


def test_ci_mode_writes_the_key_for_the_later_steps(monkeypatch, tmp_path, capsys):
    env = tmp_path / "env"
    monkeypatch.setenv("GITHUB_ENV", str(env))
    monkeypatch.setattr(sys, "argv", ["nfsroot_inputs.py", "--ci"])
    monkeypatch.setattr(nfsroot_inputs, "package_indexes", lambda *a, **k: "digest")
    assert nfsroot_inputs.main() == 0
    k = nfsroot_inputs.key(indexes="digest")
    assert env.read_text() == f"NFSROOT_INPUTS_KEY={k}\n"
    assert capsys.readouterr().out == f"key: {k}\n"


def test_the_hosts_see_the_inventory_s_group_vars_as_ansible_gives_them(monkeypatch):
    # An apt cache set in the CI inventory's group_vars would reach the build through hostvars: the key must
    # then fetch through it too.
    real_load = yaml.safe_load

    def load(text):
        data = real_load(text)
        if isinstance(data, dict) and "img_path" in data:  # the CI overrides file
            data = {**data, "apt_cache_url": "http://cache.example:3142"}
        return data

    monkeypatch.setattr(yaml, "safe_load", load)
    urls = [url for _, url, _ in nfsroot_inputs.apt_sources()]
    assert urls and all(url.startswith("http://cache.example:3142/") for url in urls), urls
