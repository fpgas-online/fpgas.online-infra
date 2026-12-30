"""Our packages in a Pi root, by name and version, as the image's label and the promote job's summary (#492)."""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "ci"))
import nfsroot_ours  # noqa: E402
import nfsroot_publish  # noqa: E402

# Each source as roles/fpgas_apt/tasks/repo.yml writes it; one through a cache, as the CI build's are.
SOURCES = {
    "apt": "https://apt.fpgas.online/bookworm/",
    "fpgas.online-fpga-tools": "http://10.0.2.2:3142/fpgas-online-fpga-tools/bookworm/",
    "nfsroot-watchdog": "https://fpgas.online/nfsroot-watchdog/bookworm/",
    "rpi-hwid": "https://mith.ro/rpi-hwid/bookworm/",
}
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
    (lambda root: [p.unlink() for p in (root / "var/lib/apt/lists").glob("fpgas.online_nfsroot-watchdog_*")],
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


def test_the_summary_lists_name_and_version_and_claims_nothing_about_newest():
    lines = nfsroot_ours.summary_lines({nfsroot_ours.LABEL: nfsroot_ours.label_value(EXPECTED)})
    assert "| `fpgas-online-verify` | `0.0.post2280` |" in lines and len([x for x in lines if x.startswith("| `")]) == 5
    assert not any(word in " ".join(lines).lower() for word in ("newest", "latest", "behind", "out of date"))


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
    monkeypatch.setattr(nfsroot_publish, "write_build_file", lambda dated: None)
    monkeypatch.setattr(nfsroot_publish, "write_outputs", lambda **values: None)
    pushed = []
    monkeypatch.setattr(nfsroot_publish, "push_tree", lambda tags, labels, heading: pushed.append(labels))
    nfsroot_publish.build()
    (labels,) = pushed
    assert labels[nfsroot_ours.LABEL] == nfsroot_ours.label_value(EXPECTED)
    assert nfsroot_publish.nfsroot_inputs.BASE_LABEL in labels


def test_the_promote_summary_shows_the_image_s_label(tmp_path, monkeypatch):
    out = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(out))
    monkeypatch.setattr(nfsroot_publish, "assert_plain_manifest", lambda tag: None)
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)

        class Done:
            stdout = json.dumps({"Digest": "sha256:" + "a" * 64,
                                 "Labels": {nfsroot_ours.LABEL: nfsroot_ours.label_value(EXPECTED)}})
        return Done()

    monkeypatch.setattr(nfsroot_publish, "run", run)
    assert nfsroot_publish.promote("ghcr.io/fpgas-online/nfsroot:ci-1") == 0
    text = out.read_text()
    assert f"- digest `sha256:{'a' * 64}`" in text
    assert "| `python3-rpi-hwid` | `1.2.0` |" in text
    assert calls[0][:2] == ["skopeo", "copy"] and calls[1] == ["skopeo", "inspect",
                                                              "docker://ghcr.io/fpgas-online/nfsroot:bookworm-armhf"]
