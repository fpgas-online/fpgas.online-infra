"""The http-context files roles/site installs into /etc/nginx/conf.d, rendered, for the tests that run a real nginx.

The site's and the TT site's vhosts name things defined there (the "timed" log format, infra issue 406; the
$fo_file_cache_control map, infra issue 409). A test that runs nginx on the rendered vhosts must give it all of
them, or nginx refuses the vhost; reading the list from the role's own task file means a new conf.d file reaches
every such test without editing each.
"""

from pathlib import Path

import jinja2
import yaml

REPO = Path(__file__).resolve().parent.parent
SITE = REPO / "ansible/roles/site"
CONF_D = "/etc/nginx/conf.d/"


def conf_d_templates():
    """(template path under roles/site, file name in conf.d) for each template task of nginx.yml that writes there."""
    found = []
    for task in yaml.safe_load((SITE / "tasks/nginx.yml").read_text()):
        args = task.get("ansible.builtin.template") or {}
        dest = str(args.get("dest", ""))
        if dest.startswith(CONF_D):
            found.append((SITE / args["src"], dest[len(CONF_D):]))
    return found


def write_conf_d(conf_d):
    """Render every such template into the directory conf_d (a stand-in for /etc/nginx/conf.d)."""
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    for src, name in conf_d_templates():
        (conf_d / name).write_text(env.from_string(src.read_text()).render(ansible_managed="Ansible managed"))
