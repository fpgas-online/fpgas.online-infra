"""The image build names itself inside the root it publishes: /etc/fpgas-online/nfsroot-build.json.

Every Pi sends the file with its registration (fpgas.online-setup-pi, fleet-scripts/collect.py), so the site can show
which root image a board booted (fpgas.online-site issue 43).
"""
import datetime
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "ci"))
import nfsroot_publish  # noqa: E402

FILE = "root/etc/fpgas-online/nfsroot-build.json"


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A root in a directory of this test, with `sudo` dropped from the commands, and no push: so not the file's
    owner (root, through sudo) nor its way into a layer, which is plan_layers' (test_nfsroot_layers.py)."""
    umask = os.umask(0o022)  # the build runner's
    (tmp_path / "root" / "etc").mkdir(parents=True)
    monkeypatch.setattr(nfsroot_publish, "NFSROOT", str(tmp_path))
    monkeypatch.setenv("GITHUB_SHA", "14934402f0c0ffee14934402f0c0ffee14934402")
    monkeypatch.setenv("NFSROOT_INPUTS_KEY", "0123456789abcdef0123")  # the key step's (#210)
    real = nfsroot_publish.run
    monkeypatch.setattr(nfsroot_publish, "run", lambda cmd, **kw: real(cmd[1:] if cmd[0] == "sudo" else cmd, **kw))
    # This root has no apt sources or dpkg status: the package label is test_nfsroot_ours.py's.
    monkeypatch.setattr(nfsroot_publish.nfsroot_ours, "ours", lambda _root: [])
    monkeypatch.setattr(nfsroot_publish.nfsroot_ours, "newest", lambda _root, pairs: [])
    yield tmp_path
    os.umask(umask)


@pytest.fixture
def pushed(root, monkeypatch):
    """What build() pushes: the tags, and the file as it was in the root at that moment."""
    seen = []
    monkeypatch.setattr(nfsroot_publish, "push_tree",
                        lambda tags, labels, heading, created: seen.append((tags, json.loads((root / FILE).read_text()))))
    monkeypatch.setattr(nfsroot_publish, "write_outputs", lambda **values: seen.append(values))
    return seen


def test_the_file_is_in_the_root_before_the_push_and_names_the_pushed_image(pushed):
    before = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    nfsroot_publish.build()
    (tags, sent), outputs = pushed
    assert set(sent) == {"built", "commit", "image"}
    assert tags[0] == outputs["image"] == f"{nfsroot_publish.IMAGE}:{sent['image']}"
    assert sent["commit"] == "1493440" and sent["image"].endswith("-1493440")
    built = datetime.datetime.fromisoformat(sent["built"])
    assert built.utcoffset() == datetime.timedelta(0) and before <= built <= datetime.datetime.now(datetime.timezone.utc)


def test_the_file_of_the_image_the_build_started_from_is_replaced(root, pushed):
    """A warm build starts from main's last image, which holds that image's own file."""
    (root / FILE).parent.mkdir()
    (root / FILE).write_text('{"built": "2026-01-01T00:00:00+00:00", "commit": "0ldc0de", "image": "old"}')
    nfsroot_publish.build()
    assert pushed[0][1]["commit"] == "1493440"


def test_every_user_can_read_the_file(root, pushed):
    """collect.py reads it on the Pi."""
    nfsroot_publish.build()
    assert (root / FILE).stat().st_mode & 0o777 == 0o644
    assert (root / FILE).parent.stat().st_mode & 0o777 == 0o755


def test_nothing_is_pushed_when_the_file_cannot_be_written(root, pushed):
    shutil.rmtree(root / "root" / "etc")
    (root / "root" / "etc").write_text("not a directory")
    with pytest.raises(nfsroot_publish.subprocess.CalledProcessError):
        nfsroot_publish.build()
    assert pushed == []
