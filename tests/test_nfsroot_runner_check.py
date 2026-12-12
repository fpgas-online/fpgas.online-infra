"""The Pi root build stops, and says why, on a runner that cannot run 32-bit ARM programs (#345)."""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ACTION = Path(__file__).resolve().parents[1] / ".github/actions/nfsroot-setup/action.yml"


@pytest.mark.parametrize("setarch_exit, stops", [(0, False), (1, True)])
def test_the_first_step_stops_on_a_runner_without_32_bit_support(tmp_path, setarch_exit, stops):
    step = yaml.safe_load(ACTION.read_text())["runs"]["steps"][0]
    for name, body in (("lscpu", "echo the CPU"), ("setarch", f'[ "$*" = "linux32 true" ] || exit 9; exit {setarch_exit}')):
        stub = tmp_path / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    # as GitHub runs `shell: bash`
    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]], capture_output=True, text=True,
                       env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert p.stdout.startswith("the CPU\n")
    assert p.returncode == (1 if stops else 0)
    assert ("::error::This runner cannot run 32-bit ARM programs" in p.stdout) == stops
