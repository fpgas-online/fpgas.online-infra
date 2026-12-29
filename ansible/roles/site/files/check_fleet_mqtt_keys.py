"""Check that the installed fleet consumer and switch poller log in to the broker (fpgas.online-site issue 258).

Run by roles/site with the site's own venv python, before FLEET_MQTT gets the login: each argument is
MODULE=CHANGE, a management command's module and the change that taught it the login. The module's FLEET_MQTT_KEYS
(the keys of FLEET_MQTT it reads) must hold "username". The module is not imported (that needs Django's settings):
its source is read and the one assignment evaluated. Exit status 1, with what is missing, otherwise.

The broker sends an anonymous client nothing and takes from it only Pi records, so an older consumer would run and
receive nothing, and an older poller would publish port records the broker drops, both without an error.
"""

import ast
import importlib.util
import sys


def keys(module):
    """FLEET_MQTT_KEYS of the installed module, or None when it has none."""
    try:
        spec = importlib.util.find_spec(module)
    except ModuleNotFoundError:
        spec = None
    if spec is None or spec.origin is None:
        raise SystemExit(f"{module} is not installed in this venv")
    with open(spec.origin, encoding="utf-8") as f:
        tree = ast.parse(f.read(), spec.origin)
    for node in tree.body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["FLEET_MQTT_KEYS"]:
            return ast.literal_eval(node.value)
    return None


def main(args):
    missing = []
    for arg in args:
        module, _, change = arg.partition("=")
        found = keys(module)
        if found is None or "username" not in found:
            missing.append(f"{module} does not log in to the broker (FLEET_MQTT_KEYS: {found}); it needs {change}")
    if missing:
        print("; ".join(missing) + ". Deploy them together with fpgas.online-infra's broker login (issue 258).",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
