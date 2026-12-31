"""Our packages in a Pi root, by name and version, as the image's label and the promote job's summary (#492)."""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "ci"))
import nfsroot_inputs  # noqa: E402
import nfsroot_ours  # noqa: E402
import nfsroot_publish  # noqa: E402

# Each source as roles/fpgas_apt/tasks/repo.yml writes it, from the role itself (nfsroot_inputs.apt_sources()).
SOURCES = {name: f"{url}/{suite}/" for name, url, suite in nfsroot_inputs.apt_sources()}
INDEXES = {
    "apt": [("fpgas-online-verify", "0.0.post2306"), ("fpgas-online-verify", "0.0.post2280"),
            ("fpgas-online-cam", "0.0.post90"), ("fpgas-online-tt", "0.0.post12")],
    "fpgas.online-fpga-tools": [("openocd", "0.12.0+fpgas3"), ("openfpgaloader", "0.13.1+fpgas2")],
    "nfsroot-watchdog": [("nfsroot-watchdog", "0.3.post4")],
    "rpi-hwid": [("python3-rpi-hwid", "1.2.0")],
}
STATUS = [
    ("fpgas-online-verify", "0.0.post2280", "install ok installed"),  # an older one of ours
    ("fpgas-online-cam", "0.0.post90", "install ok installed"),
    ("fpgas-online-tt", "0.0.post12", "deinstall ok config-files"),  # removed: not in the image
    ("openocd", "0.12.0-1", "install ok installed"),  # Debian's, though ours offers one
    ("openfpgaloader", "0.13.1+fpgas2", "install ok installed"),
    ("nfsroot-watchdog", "0.3.post4", "install ok installed"),
    ("python3-rpi-hwid", "1.2.0", "install ok installed"),
    ("bash", "5.2.15-2+b7", "install ok installed"),  # not offered by any of ours
]
EXPECTED = [("fpgas-online-cam", "0.0.post90"), ("fpgas-online-verify", "0.0.post2280"),
            ("nfsroot-watchdog", "0.3.post4"), ("openfpgaloader", "0.13.1+fpgas2"),
            ("python3-rpi-hwid", "1.2.0")]


def _control(entries):
    return "\n".join(f"Package: {name}\nVersion: {version}\nArchitecture: armhf\nDescription: x\n wrapped line\n"
                     for name, version in entries)


def make_root(path: Path, sources=SOURCES, indexes=INDEXES, status=STATUS) -> Path:
    (path / "etc/apt/sources.list.d").mkdir(parents=True)
    (path / "var/lib/apt/lists/partial").mkdir(parents=True)
    (path / "var/lib/dpkg").mkdir(parents=True)
    for name, uri in sources.items():
        (path / f"etc/apt/sources.list.d/{name}.list").write_text(
            f"deb [signed-by=/etc/apt/keyrings/{name}.gpg] {uri} ./\n")
        if name in indexes:
            prefix = nfsroot_ours.list_prefix(uri)
            (path / f"var/lib/apt/lists/{prefix}Packages").write_text(_control(indexes[name]))
            (path / f"var/lib/apt/lists/{prefix}Release").write_text("Origin: not an index\n")
    # Raspberry Pi OS's own index, which offers bash and openocd too.
    (path / "var/lib/apt/lists/archive.raspberrypi.com_debian_dists_bookworm_main_binary-armhf_Packages").write_text(
        _control([("bash", "5.2.15-2+b7"), ("openocd", "0.12.0-1")]))
    (path / "var/lib/dpkg/status").write_text("\n".join(
        f"Package: {n}\nStatus: {s}\nVersion: {v}\nDescription: x\n" for n, v, s in status))
    return path


def test_ours_are_the_installed_versions_our_repositories_offer(tmp_path):
    assert nfsroot_ours.ours(make_root(tmp_path)) == EXPECTED


def test_apt_s_list_file_names(tmp_path):
    assert nfsroot_ours.list_prefix("https://apt.fpgas.online/bookworm/") == "apt.fpgas.online_bookworm_"
    assert nfsroot_ours.list_prefix("http://10.0.2.2:3142/a_b/bookworm/") == "10.0.2.2:3142_a%5fb_bookworm_"
    assert nfsroot_ours.list_prefix("https://user:pw@host/x/") == "host_x_"


@pytest.mark.parametrize("break_it, says", [
    (lambda root: (root / "etc/apt/sources.list.d/rpi-hwid.list").unlink(), "rpi-hwid.list"),
    (lambda root: [p.unlink() for p in (root / "var/lib/apt/lists").glob(
        nfsroot_ours.list_prefix(SOURCES["nfsroot-watchdog"]) + "*")],
     "no package index for sources.list.d/nfsroot-watchdog.list"),
    (lambda root: (root / "etc/apt/sources.list.d/apt.list").write_text(
        "deb https://apt.fpgas.online/debian bookworm main\n"), "not a flat repository"),
    (lambda root: (root / "etc/apt/sources.list.d/apt.list").write_text("# nothing\n"), "0 deb lines"),
    (lambda root: (root / "var/lib/dpkg/status").unlink(), "var/lib/dpkg/status"),
])
def test_anything_missing_stops_the_build(tmp_path, break_it, says):
    root = make_root(tmp_path)
    break_it(root)
    with pytest.raises(nfsroot_ours.OursError, match=says):
        nfsroot_ours.ours(root)


def test_the_label_goes_both_ways():
    value = nfsroot_ours.label_value(EXPECTED)
    assert value == ("fpgas-online-cam=0.0.post90 fpgas-online-verify=0.0.post2280 nfsroot-watchdog=0.3.post4 "
                     "openfpgaloader=0.13.1+fpgas2 python3-rpi-hwid=1.2.0")
    assert nfsroot_ours.parse_label(value) == EXPECTED
    with pytest.raises(nfsroot_ours.OursError):
        nfsroot_ours.parse_label("fpgas-online-cam")


def test_without_the_newest_label_the_summary_lists_name_and_version_and_claims_nothing_about_newest():
    lines = nfsroot_ours.summary_lines({nfsroot_ours.LABEL: nfsroot_ours.label_value(EXPECTED)})
    assert "| `fpgas-online-verify` | `0.0.post2280` |" in lines and len([x for x in lines if x.startswith("| `")]) == 5
    # the only "newest" is the missing label's name
    text = " ".join(lines).lower().replace(nfsroot_ours.NEWEST_LABEL, "")
    assert not any(word in text for word in ("newest", "latest", "behind", "out of date"))


def test_an_image_with_none_of_ours_says_so_in_a_line():
    assert nfsroot_ours.summary_lines({nfsroot_ours.LABEL: ""}) == ["- the image holds none of our packages"]


@pytest.mark.parametrize("labels", [None, {}, {"other": "x"}])
def test_an_image_built_before_the_label_says_so_in_a_line(labels):
    (line,) = nfsroot_ours.summary_lines(labels)
    assert "no `online.fpgas.nfsroot.packages` label" in line


def test_the_build_pushes_the_label(tmp_path, monkeypatch):
    make_root(tmp_path / "root")
    monkeypatch.setattr(nfsroot_publish, "NFSROOT", str(tmp_path))
    monkeypatch.setenv("GITHUB_SHA", "14934402f0c0ffee14934402f0c0ffee14934402")
    monkeypatch.setenv("NFSROOT_INPUTS_KEY", "0123456789abcdef0123")  # the key step's (#210)
    monkeypatch.setattr(nfsroot_publish, "write_build_file", lambda dated: "2026-12-31T02:30:00+00:00")
    monkeypatch.setattr(nfsroot_publish, "write_outputs", lambda **values: None)
    pushed = []
    monkeypatch.setattr(nfsroot_publish, "push_tree",
                        lambda tags, labels, heading, created: pushed.append((labels, created)))
    nfsroot_publish.build()
    ((labels, created),) = pushed
    assert labels[nfsroot_ours.LABEL] == nfsroot_ours.label_value(EXPECTED)
    assert labels[nfsroot_ours.NEWEST_LABEL] == nfsroot_ours.label_value(NEWEST)
    assert nfsroot_publish.nfsroot_inputs.BASE_LABEL in labels
    assert created == "2026-12-31T02:30:00+00:00"  # the root's build file's time, the config's `created`


def test_the_promote_summary_shows_the_image_s_label(tmp_path, monkeypatch):
    out = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(out))
    monkeypatch.setattr(nfsroot_publish, "assert_plain_manifest", lambda tag: None)
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)

        class Done:
            stdout = json.dumps({"Digest": "sha256:" + "a" * 64, "Created": "2026-12-31T02:30:00Z",
                                 "Labels": {nfsroot_ours.LABEL: nfsroot_ours.label_value(EXPECTED),
                                            nfsroot_ours.NEWEST_LABEL: nfsroot_ours.label_value(NEWEST)}})
        return Done()

    monkeypatch.setattr(nfsroot_publish, "run", run)
    assert nfsroot_publish.promote("ghcr.io/fpgas-online/nfsroot:ci-1") == 0
    text = out.read_text()
    assert f"- digest `sha256:{'a' * 64}`" in text
    assert "| `python3-rpi-hwid` | `1.2.0` | `1.2.0` |" in text
    assert "| `fpgas-online-verify` | `0.0.post2280` (older) | `0.0.post2306` |" in text
    assert "built (2026-12-31T02:30:00Z)" in text  # skopeo's Created
    assert calls[0][:2] == ["skopeo", "copy"] and calls[1] == ["skopeo", "inspect",
                                                              "docker://ghcr.io/fpgas-online/nfsroot:bookworm-armhf"]


# The newest our repositories offer of each of EXPECTED, by dpkg's order.
NEWEST = [("fpgas-online-cam", "0.0.post90"), ("fpgas-online-verify", "0.0.post2306"),
          ("nfsroot-watchdog", "0.3.post4"), ("openfpgaloader", "0.13.1+fpgas2"), ("python3-rpi-hwid", "1.2.0")]


def test_newest_is_the_highest_version_our_repositories_offer(tmp_path):
    logged = []
    assert nfsroot_ours.newest(make_root(tmp_path), EXPECTED, log=logged.append) == NEWEST
    # one dpkg call per offered version other than the installed one: only verify has another
    assert logged == ["newest offered: 5 packages, 1 calls of dpkg --compare-versions"]


def test_the_order_is_dpkg_s_not_the_strings(tmp_path):
    # As strings, "0.0.post99" > "0.0.post100" and "1.0~rc1" > "1.0"; dpkg says otherwise.
    indexes = {**INDEXES, "apt": [("fpgas-online-cam", v) for v in ("0.0.post90", "0.0.post99", "0.0.post100")]
               + [("fpgas-online-verify", v) for v in ("1.0~rc1", "1.0", "0.0.post2280")]}
    status = [("fpgas-online-cam", "0.0.post90", "install ok installed"),
              ("fpgas-online-verify", "0.0.post2280", "install ok installed")]
    root = make_root(tmp_path, indexes=indexes, status=status)
    pairs = nfsroot_ours.ours(root)
    assert nfsroot_ours.newest(root, pairs, log=lambda line: None) == [
        ("fpgas-online-cam", "0.0.post100"), ("fpgas-online-verify", "1.0")]


def test_without_dpkg_the_build_stops(monkeypatch):
    monkeypatch.setattr(nfsroot_ours.shutil, "which", lambda name: None)
    with pytest.raises(nfsroot_ours.OursError, match="dpkg is not on this machine"):
        nfsroot_ours.dpkg_newer("2", "1")


def test_a_version_dpkg_refuses_stops_the_build():
    with pytest.raises(nfsroot_ours.OursError, match="dpkg --compare-versions"):
        nfsroot_ours.dpkg_newer("1:", "1")


def summary(newest, created="2026-12-31T02:30:00Z"):
    return nfsroot_ours.summary_lines({nfsroot_ours.LABEL: nfsroot_ours.label_value(EXPECTED),
                                       nfsroot_ours.NEWEST_LABEL: nfsroot_ours.label_value(newest)}, created)


def test_all_current_is_one_line_that_names_its_time_and_what_it_compares_with():
    lines = summary(EXPECTED)
    (line,) = [x for x in lines if x.startswith("All ")]
    assert line == ("All 5 of our packages are the newest our package repositories offered when this image was "
                    "built (2026-12-31T02:30:00Z). That compares with our repositories at build time, not with "
                    "the newest the source repositories have released.")
    assert "| Package | In the image | Newest on our repositories |" in lines
    assert not any("(older)" in x for x in lines)


def test_an_older_package_is_counted_and_marked():
    lines = summary(NEWEST)
    assert any(x.startswith("1 of our 5 packages are older than the newest our package repositories offered") for x in lines)
    assert "| `fpgas-online-verify` | `0.0.post2280` (older) | `0.0.post2306` |" in lines
    assert "| `fpgas-online-cam` | `0.0.post90` | `0.0.post90` |" in lines


def test_an_image_without_the_newest_label_says_so():
    lines = nfsroot_ours.summary_lines({nfsroot_ours.LABEL: nfsroot_ours.label_value(EXPECTED)})
    assert lines[-1] == ("- the image has no `online.fpgas.nfsroot.newest` label (built before it), so it does not "
                         "say which versions our repositories offered")


def test_a_newest_label_that_misses_a_package_is_shown_and_warned_never_failing(capsys):
    lines = summary(NEWEST[1:])
    assert "| `fpgas-online-cam` | `0.0.post90` | not in the label |" in lines
    assert "The `online.fpgas.nfsroot.newest` label has no entry for 1 of them: marked below." in lines
    assert not any(x.startswith("All ") for x in lines)  # never a quiet "all current"
    assert "::warning::the online.fpgas.nfsroot.newest label has no entry for fpgas-online-cam" in capsys.readouterr().out


def test_missing_only_never_says_all_current():
    lines = summary(EXPECTED[1:])
    assert any(x.startswith("Of our 5 packages, those in the label are the newest") for x in lines)
    assert not any(x.startswith("All ") for x in lines)


def test_a_version_dpkg_warns_about_is_ordered_and_warned(capsys):
    # "a1" has bad syntax for dpkg, which warns and still answers (exit 0 or 1)
    assert nfsroot_ours.dpkg_newer("a1", "1") in (True, False)
    assert "::warning::dpkg --compare-versions 'a1' gt '1': dpkg: warning:" in capsys.readouterr().out
