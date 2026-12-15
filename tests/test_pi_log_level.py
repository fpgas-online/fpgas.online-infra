"""Every Pi's command line keeps systemd at its info level.

At debug, systemd's bus messages fill the journal and each service's own log is gone within about 15 hours (#318).
"""
import re
from pathlib import Path

import pytest

BOOT = Path(__file__).resolve().parents[1] / "ansible/roles/fixpi/templates/boot"


LINES = [(f.name, x) for f in sorted(BOOT.iterdir()) for x in f.read_text().splitlines() if "nfsroot=" in x]


def test_every_boot_path_is_covered():
    assert [name for name, _ in LINES] == ["cmdline-pi5.txt.j2", "cmdline.txt.j2", "default-arm-sunxi.j2"]


@pytest.mark.parametrize("name, line", LINES)
def test_systemd_logs_at_info(name, line):
    assert re.findall(r"systemd\.log_level=(\S+)", line) == ["info"]
    assert not {"debug", "systemd.debug"} & set(line.split())
