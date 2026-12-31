"""Our packages in a promoted image against their source repositories' releases (#492, step 3). No network: a fake
fetcher serves the API's answers."""

import base64
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "ci"))
import nfsroot_ours  # noqa: E402
import nfsroot_sources  # noqa: E402

API = nfsroot_sources.API
NOW = "2026-12-31T05:00:00+00:00"
MAP = """
[packages]
"fpgas-online-verify" = "fpgas-online/fpgas.online-test-designs"
"fpgas-online-acorn-litepcie-modules-*" = "fpgas-online/fpgas.online-test-designs"
"fpgas-online-cam" = "fpgas-online/fpgas.online-cam"
"""
PAIRS = [("fpgas-online-cam", "0.0.post90"), ("fpgas-online-verify", "0.0.post2280"),
         ("fpgas-online-acorn-litepcie-modules-6.12.47", "0.0.post2280"), ("python3-rpi-hwid", "1.2.0")]
MAP_URL = f"{API}/repos/fpgas-online/apt/contents/tools/package_sources.toml?ref=main"
PULL_URL = f"{API}/repos/fpgas-online/apt/commits?sha=main&path=pool&per_page=30"
TD = f"{API}/repos/fpgas-online/fpgas.online-test-designs/releases?per_page=100"
CAM = f"{API}/repos/fpgas-online/fpgas.online-cam/releases?per_page=100"


def asset(name, version, arch="armhf"):
    return {"name": f"{name}_{version}_{arch}.deb"}


def release(*assets, draft=False):
    return {"draft": draft, "assets": list(assets)}


def commits(*subjects):
    return [{"sha": f"{i:07d}abcdef", "commit": {"message": s, "committer": {"date": f"2026-12-31T0{i}:00:00Z"}}}
            for i, s in enumerate(subjects)]


def pages(**overrides):
    """URL -> (body, next URL). Test-designs has a newer release than the image of verify only."""
    served = {
        MAP_URL: ({"content": base64.b64encode(MAP.encode()).decode()}, None),
        PULL_URL: (commits("Merge pull request #31", "Pull 154 new deb(s) from source repos"), None),
        TD: ([release(asset("fpgas-online-verify", "0.0.post2306"), asset("other-pkg", "9")),
              release(asset("fpgas-online-verify", "0.0.post2280"),
                      asset("fpgas-online-acorn-litepcie-modules-6.12.47", "0.0.post2280"))], None),
        CAM: ([release(asset("fpgas-online-cam", "0.0.post99"), draft=True),
               release(asset("fpgas-online-cam", "0.0.post90", "all"))], None),
    }
    served.update(overrides)
    return served


def run(served, pairs=PAIRS):
    seen, logged = [], []

    def get(url, token):
        seen.append(url)
        if url not in served:
            raise nfsroot_sources.SourcesError(f"{url}: HTTP 404")
        answer = served[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    lines = nfsroot_sources.compare(pairs, None, NOW, get_url=get, log=logged.append)
    return lines, seen, logged


def test_a_newer_release_is_counted_and_marked_with_apt_s_last_pull(capsys):
    lines, seen, logged = run(pages())
    assert "Apt last pulled at 2026-12-31T01:00:00Z (0000001)." in lines
    assert any(x.startswith("1 of our 3 packages that apt's map names are older than the newest their source "
                            "repositories have RELEASED, as of 2026-12-31T05:00:00+00:00 (this read's clock)")
               for x in lines)
    assert ("| `fpgas-online-verify` | `0.0.post2280` (behind) | `0.0.post2306` | "
            "`fpgas-online/fpgas.online-test-designs` |") in lines
    # the prefix entry names the modules package's source; the draft cam release is skipped
    assert ("| `fpgas-online-acorn-litepcie-modules-6.12.47` | `0.0.post2280` | `0.0.post2280` | "
            "`fpgas-online/fpgas.online-test-designs` |") in lines
    assert "| `fpgas-online-cam` | `0.0.post90` | `0.0.post90` | `fpgas-online/fpgas.online-cam` |" in lines
    assert "| `python3-rpi-hwid` | `1.2.0` | no source named | |" in lines
    assert logged == ["API calls: 4 (contents 1, commits 1, releases 2 over 2 repositories)"]
    assert "::warning::" not in capsys.readouterr().out


def test_all_current_names_its_clock_and_says_it_compares_with_releases():
    lines, _, _ = run(pages(), pairs=[("fpgas-online-cam", "0.0.post90")])
    (line,) = [x for x in lines if x.startswith("All ")]
    assert line == ("All 1 of our packages that apt's map names are the newest their source repositories have "
                    "RELEASED, as of 2026-12-31T05:00:00+00:00 (this read's clock). That compares with the source "
                    "repositories' releases, not with what our package repositories offered when the image was "
                    "built.")


def test_the_order_is_dpkg_s():
    served = pages(**{CAM: ([release(asset("fpgas-online-cam", "0.0.post99")),
                             release(asset("fpgas-online-cam", "0.0.post100"))], None)})
    lines, _, _ = run(served, pairs=[("fpgas-online-cam", "0.0.post99")])
    assert "| `fpgas-online-cam` | `0.0.post99` (behind) | `0.0.post100` | `fpgas-online/fpgas.online-cam` |" in lines


def test_paging_stops_when_every_package_is_seen():
    page2 = f"{TD}&page=2"
    served = pages(**{TD: ([release(asset("fpgas-online-verify", "0.0.post2306"))], page2),
                      page2: ([release(asset("fpgas-online-acorn-litepcie-modules-6.12.47", "0.0.post2280"))],
                              f"{TD}&page=3")})
    _, seen, _ = run(served)
    assert page2 in seen and f"{TD}&page=3" not in seen


def test_the_page_cap_names_what_was_not_found_and_never_says_all(capsys, monkeypatch):
    monkeypatch.setattr(nfsroot_sources, "PAGE_CAP", 2)
    served = pages(**{TD: ([release(asset("fpgas-online-verify", "0.0.post2306"))], f"{TD}&page=2"),
                      f"{TD}&page=2": ([release(asset("other-pkg", "1"))], f"{TD}&page=3")})
    lines, seen, _ = run(served)
    assert f"{TD}&page=3" not in seen
    assert ("| `fpgas-online-acorn-litepcie-modules-6.12.47` | `0.0.post2280` | not found within the page cap | "
            "`fpgas-online/fpgas.online-test-designs` |") in lines
    assert not any(x.startswith("All ") for x in lines)
    out = capsys.readouterr().out
    assert "the page cap (PAGE_CAP) was reached" in out
    assert "::warning::fpgas-online/fpgas.online-test-designs: no release asset found for " in out


def test_a_failed_releases_read_is_a_warning_and_the_summary_never_says_all(capsys):
    lines, _, _ = run(pages(**{CAM: nfsroot_sources.SourcesError(f"{CAM}: HTTP 403")}),
                      pairs=[("fpgas-online-cam", "0.0.post90")])
    assert "| `fpgas-online-cam` | `0.0.post90` | releases of fpgas-online/fpgas.online-cam not read | " \
           "`fpgas-online/fpgas.online-cam` |" in lines
    assert any(x.startswith("Not every source could be read (1 warning(s))") for x in lines)
    assert not any(x.startswith("All ") for x in lines)
    assert "::warning::the releases of fpgas-online/fpgas.online-cam could not be read: " in capsys.readouterr().out


@pytest.mark.parametrize("text, why", [
    (None, "HTTP 404"),
    ("not = [toml", "is not TOML"),
    ("[other]\na = 1\n", "has no [packages] table"),
    ('[packages]\n"fpgas-online-cam" = "not a repo"\n', "not owner/repo"),
])
def test_a_map_that_cannot_be_read_shows_no_sources_and_warns(capsys, text, why):
    served = pages()
    if text is None:
        del served[MAP_URL]
    else:
        served[MAP_URL] = ({"content": base64.b64encode(text.encode()).decode()}, None)
    lines, seen, logged = run(served)
    assert lines[-1].startswith("- sources not shown: apt's source map") and why in lines[-1]
    assert seen == [MAP_URL]
    assert why in capsys.readouterr().out
    assert logged == ["API calls: 1 ({'contents': 1})"]


def test_no_pull_commit_on_the_first_page_is_said():
    lines, _, _ = run(pages(**{PULL_URL: (commits("Merge pull request #31"), None)}))
    assert "Apt's last pull is not among the newest 30 commits of its main that touch pool/." in lines


def test_a_failed_pull_read_is_a_warning(capsys):
    lines, _, _ = run(pages(**{PULL_URL: nfsroot_sources.SourcesError(f"{PULL_URL}: HTTP 500")}))
    assert any(x.startswith("Apt's last pull could not be read: ") for x in lines)
    assert not any(x.startswith("All ") for x in lines)
    assert "::warning::apt's last pull could not be read" in capsys.readouterr().out


def test_main_never_fails(monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise OSError("skopeo is not here")
    monkeypatch.setattr(nfsroot_sources.subprocess, "run", boom)
    assert nfsroot_sources.main("ghcr.io/fpgas-online/nfsroot:ci-1") == 0
    out = capsys.readouterr().out
    assert "::warning::our packages were not compared with their source repositories: skopeo is not here" in out


def test_main_reads_the_image_s_label(monkeypatch):
    class Done:
        returncode = 0
        stderr = ""
        stdout = json.dumps({"Labels": {nfsroot_ours.LABEL: nfsroot_ours.label_value(PAIRS)}})
    monkeypatch.setattr(nfsroot_sources.subprocess, "run", lambda *a, **k: Done())
    got = []
    monkeypatch.setattr(nfsroot_sources, "compare", lambda pairs, token, now: got.append(pairs) or [])
    assert nfsroot_sources.main("ghcr.io/fpgas-online/nfsroot:ci-1") == 0
    assert got == [PAIRS]


def test_the_promote_job_runs_it_with_the_job_s_token_and_no_new_permission():
    workflow = (REPO / ".github/workflows/vm-test.yml").read_text()
    step = workflow[workflow.index("- name: Compare our packages with their source repositories' releases"):]
    step = step.split("\n\n", 1)[0]
    assert "GH_TOKEN: ${{ github.token }}" in step
    assert "python3 tests/ci/nfsroot_sources.py ghcr.io/fpgas-online/nfsroot:ci-${{ github.run_id }}" in step
    promote = workflow[workflow.index("  promote:"):]
    assert "    permissions:\n      actions: read\n      contents: read\n      packages: write\n" in promote


def test_a_per_release_build_counts_only_for_the_image_s_own_debian_release():
    # GitHub stores the asset's `~` as `.` (apt's tools/suite_debs.py): `.deb12` is bookworm's `~deb12` build and
    # `.deb13` trixie's, which a bookworm image must not be compared with.
    served = pages(**{TD: ([release(asset("fpgas-online-verify", "0.0.post2280"),
                                    asset("fpgas-online-acorn-litepcie-modules-6.12.47", "0.0.post2262.deb13"),
                                    asset("fpgas-online-acorn-litepcie-modules-6.12.47", "0.0.post2262.deb12"))],
                           None)})
    pairs = [("fpgas-online-verify", "0.0.post2280"), ("fpgas-online-acorn-litepcie-modules-6.12.47", "0.0.post2262~deb12")]
    lines, _, _ = run(served, pairs=pairs)
    assert ("| `fpgas-online-acorn-litepcie-modules-6.12.47` | `0.0.post2262~deb12` | `0.0.post2262~deb12` | "
            "`fpgas-online/fpgas.online-test-designs` |") in lines
    assert any(x.startswith("All 2 of our packages") for x in lines)


def test_a_version_naming_no_release_ignores_per_release_builds():
    served = pages(**{CAM: ([release(asset("fpgas-online-cam", "0.0.post99.deb12")),
                             release(asset("fpgas-online-cam", "0.0.post90", "all"))], None)})
    lines, _, _ = run(served, pairs=[("fpgas-online-cam", "0.0.post90")])
    assert "| `fpgas-online-cam` | `0.0.post90` | `0.0.post90` | `fpgas-online/fpgas.online-cam` |" in lines


def test_releases_that_end_before_the_cap_say_so(capsys):
    served = pages(**{TD: ([release(asset("fpgas-online-verify", "0.0.post2306"))], None)})
    lines, _, _ = run(served)
    assert ("| `fpgas-online-acorn-litepcie-modules-6.12.47` | `0.0.post2280` | not found in the releases read | "
            "`fpgas-online/fpgas.online-test-designs` |") in lines
    assert "in all its releases" in capsys.readouterr().out


def test_a_connection_dropped_mid_read_is_a_warning(monkeypatch, capsys):
    import http.client

    class Response:
        headers = {}
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            raise http.client.IncompleteRead(b"")
    monkeypatch.setattr(nfsroot_sources.urllib.request, "urlopen", lambda *a, **k: Response())
    with pytest.raises(nfsroot_sources.SourcesError, match="IncompleteRead"):
        nfsroot_sources.fetch(CAM, None)


def test_a_dpkg_failure_is_a_warning_and_the_table_stays(capsys):
    def refuse(a, b):
        raise nfsroot_ours.OursError("dpkg --compare-versions ended 2")
    logged = []
    served = pages()
    lines = nfsroot_sources.compare(PAIRS, None, NOW, get_url=lambda url, token: served[url], newer=refuse,
                                    log=logged.append)
    assert any(x.startswith("| `fpgas-online-cam` |") for x in lines)
    assert any(x.startswith("Not every source could be read") for x in lines)
    assert logged and logged[0].startswith("API calls: 4 ")
    assert "dpkg --compare-versions ended 2" in capsys.readouterr().out


def test_only_a_trailing_asset_mark_names_a_release():
    assert nfsroot_sources.asset_version("0.0.post776.deb12") == "0.0.post776~deb12"
    assert nfsroot_sources.asset_version("1.0.deb12.1") == "1.0.deb12.1"
    assert nfsroot_sources.release_of(nfsroot_sources.asset_version("1.0.deb12.1")) is None
