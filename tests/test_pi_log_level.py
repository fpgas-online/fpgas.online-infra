"""Every Pi's command line keeps systemd at its info level.

At debug, systemd's bus messages fill the journal and each service's own log is gone within about 15 hours (#318).
"""
import re
from pathlib import Path

import pytest

BOOT = Path(__file__).resolve().parents[1] / "ansible/roles/fixpi/templates/boot"


@pytest.mark.parametrize("name", ["cmdline.txt.j2", "cmdline-pi5.txt.j2", "default-arm-sunxi.j2"])
def test_systemd_logs_at_info(name):
    (line,) = [x for x in (BOOT / name).read_text().splitlines() if "root=/dev/nfs" in x]
    assert re.findall(r"systemd\.log_level=(\S+)", line) == ["info"]
    assert not {"debug", "systemd.debug"} & set(line.split())
