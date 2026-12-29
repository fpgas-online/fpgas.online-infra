"""Reads the files that roles/gateway_api renders with the service's own code: run by tests/test_gateway_api_role.py in an
environment that has the package fpgas-online-gw.

    read_gw_yaml.py <directory with gw.yaml and switches.yml>

Paths of a gateway that this machine does not have become directories beside the files. Prints what was read as JSON."""

import json
import os
import pathlib
import sys

here = pathlib.Path(sys.argv[1])
os.environ["FPGAS_SWITCHES_CONFIG"] = str(here / "switches.yml")
os.environ["FPGAS_SWITCH_COMMUNITY"] = "test"

from fpgas_online_gw import ports  # noqa: E402  (the switches' package reads the environment)
from fpgas_online_gw.config import load_config  # noqa: E402

text = (here / "gw.yaml").read_text()
for path in ("/var/log/netconsole", "/var/lib/fpgas-gw"):
    assert text.count(f" {path}\n") == 1, f"{path} must be in gw.yaml once"
    (here / path.rpartition("/")[2]).mkdir()
    text = text.replace(f" {path}\n", f" {here / path.rpartition('/')[2]}\n")
for name in ("board-key", "boards-known-hosts"):
    text = text.replace(f" /etc/fpgas-online/{name}\n", f" {here / name}\n")
(here / "read.yaml").write_text(text)

config = load_config(here / "read.yaml")
ports.check(config.never_switch)
print(json.dumps({
    "port": config.port,
    "board_network": config.board_network,
    "never_switch": sorted(config.never_switch),
    "lease_release": config.lease_release,
    "tokens": {name: digest.hex() for name, digest in config.tokens.items()},
    "power": sorted(config.power_tokens),
    "upload": sorted(config.upload_tokens),
    "uploads": config.uploads and {
        "max_bytes": config.uploads.max_bytes,
        "host_keys": [(addresses, key.get_base64()) for addresses, key in config.uploads.host_keys],
    },
}))
