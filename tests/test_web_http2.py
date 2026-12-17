"""The site's TLS vhosts speak HTTP/2 and log how long each request took (infra issue 406).

Over HTTP/1.1 a browser opens 6 connections to a host, and a board page's ~20 requests (its scripts, the web
terminal's files, HLS, WHEP) queued 1.6-1.9 s for one. And a 9 s page load could not be put on the server or the
network, because the access log had no request time. These tests render roles/site's and roles/ttsite's vhosts and
fail if:
  - a server block that listens on 443 does not turn HTTP/2 on;
  - a vhost's access log is not in the "timed" format, or that format lacks $request_time or $upstream_response_time;
  - a real nginx refuses the rendered files (`nginx -t`, in docker), e.g. because the format is not defined before a
    vhost names it, or the http2 directive is spelt for another nginx version.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import jinja2
import pytest
import yaml

from tests.web_nginx_conf import conf_d_templates, write_conf_d

REPO = Path(__file__).resolve().parent.parent
SITE = REPO / "ansible/roles/site"
TTSITE = REPO / "ansible/roles/ttsite"
IMAGE = "nginx:stable-alpine"
SITE_DOMAIN, TT_DOMAIN = "site.example", "tt.example"


def env():
    e = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    e.filters["bool"] = bool
    return e


def site_vhost(cert, options=False, dhparams=False):
    return env().from_string((SITE / "templates/vhost.conf.j2").read_text()).render(
        ansible_managed="Ansible managed", domain_name=SITE_DOMAIN, static_dir="/srv/static", conference_name="pib",
        site_cert_exists=cert, site_ssl_options_exists=options, site_ssl_dhparams_exists=dhparams)


def tt_vhost(cert):
    return env().from_string((TTSITE / "templates/vhost.conf.j2").read_text()).render(
        ansible_managed="Ansible managed", ttsite_domain=TT_DOMAIN, static_dir="/srv/static", conference_name="pib",
        ttsite_cert_exists=cert)


def log_format():
    return env().from_string((SITE / "templates/timed-log.conf.j2").read_text()).render(
        ansible_managed="Ansible managed")


def server_blocks(text):
    """The top-level server { ... } blocks of a rendered vhost, by brace counting."""
    blocks, depth, start = [], 0, None
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = text.rfind("server", 0, i)
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                blocks.append(text[start:i + 1])
    return blocks


def directives(block):
    return [line.split("#", 1)[0].strip() for line in block.splitlines() if line.split("#", 1)[0].strip()]


VHOSTS = {
    "site, certificate": site_vhost(True),
    "site, certificate and certbot's options": site_vhost(True, options=True, dhparams=True),
    "site, no certificate yet": site_vhost(False),
    "ttsite, certificate": tt_vhost(True),
    "ttsite, no certificate yet": tt_vhost(False),
}


@pytest.mark.parametrize("name", VHOSTS)
def test_every_tls_server_block_turns_http2_on(name):
    text = VHOSTS[name]
    tls = [b for b in server_blocks(text) if any(d.startswith("listen") and "443" in d for d in directives(b))]
    if "no certificate" in name:
        assert tls == [], "a vhost without its certificate has no TLS server block"
        return
    assert len(tls) == 1, f"{name}: expected one TLS server block, found {len(tls)}"
    ds = directives(tls[0])
    assert "http2 on;" in ds, f"{name}: the TLS server block has no `http2 on;`: {ds}"
    # nginx 1.26 (the gateway's) takes `http2 on;`; the old `listen ... http2` form is deprecated there.
    assert not [d for d in ds if d.startswith("listen") and "http2" in d], ds
    # the both-listens rule of the vhost's header comment still holds
    assert "listen 443 ssl;" in ds and "listen [::]:443 ssl;" in ds, ds


@pytest.mark.parametrize("name", VHOSTS)
def test_every_access_log_is_timed(name):
    logs = [d for d in directives(VHOSTS[name]) if d.startswith("access_log")]
    assert logs, f"{name}: no access_log"
    for d in logs:
        assert re.fullmatch(r"access_log /var/log/nginx/\S+-access\.log timed;", d), d


def test_the_timed_format_has_both_times():
    text = log_format()
    assert re.search(r"^log_format timed ", text, re.MULTILINE), text
    assert "$request_time" in text and "$upstream_response_time" in text, text


def test_the_format_is_written_before_any_vhost():
    """roles/site writes the log format in nginx.yml, which main.yml includes before certbot.yml writes the vhost;
    web.yml runs roles/site before roles/ttsite. A reload that saw a vhost naming an unknown format would fail."""
    main = (SITE / "tasks/main.yml").read_text()
    assert main.index("nginx.yml") < main.index("certbot.yml")
    assert (SITE / "templates/timed-log.conf.j2", "timed-log.conf") in conf_d_templates()
    (play,) = yaml.safe_load((REPO / "ansible/web.yml").read_text())
    names = [r["role"] if isinstance(r, dict) else r for r in play["roles"]]
    assert names.index("site") < names.index("ttsite"), names


def unavailable(why):
    """No real nginx to test against: a skip on a developer's machine, a failure in CI."""
    if os.environ.get("CI"):
        pytest.fail(f"cannot run nginx in CI: {why}")
    pytest.skip(why)


def test_a_real_nginx_accepts_the_rendered_files(tmp_path):
    if not shutil.which("docker"):
        unavailable("needs docker to run a real nginx")
    if not shutil.which("openssl"):
        unavailable("needs openssl for a stand-in certificate")
    conf = tmp_path / "conf"
    (conf / "includes").mkdir(parents=True)
    (conf / "conf.d").mkdir()
    (conf / "sites-enabled").mkdir()
    le = tmp_path / "letsencrypt"
    for domain in (SITE_DOMAIN, TT_DOMAIN):
        live = le / "live" / domain
        live.mkdir(parents=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={domain}",
                        "-keyout", str(live / "privkey.pem"), "-out", str(live / "fullchain.pem")],
                       check=True, capture_output=True)
    (le / "options-ssl-nginx.conf").write_text("ssl_session_cache shared:le_nginx_SSL:1m;\n")
    write_conf_d(conf / "conf.d")
    (conf / f"sites-enabled/{SITE_DOMAIN}.conf").write_text(site_vhost(True))
    (conf / f"sites-enabled/{TT_DOMAIN}.conf").write_text(tt_vhost(True))
    # what the other roles and Debian's nginx put beside them
    (conf / "includes/pib-live-hls.conf").write_text("")
    (conf / "proxy_params").write_text("proxy_set_header Host $http_host;\n")
    # Debian's nginx.conf includes conf.d before sites-enabled, in the http context
    (conf / "nginx.conf").write_text("""
events {}
pid /tmp/nginx.pid;
http {
    include conf.d/*.conf;
    include sites-enabled/*.conf;
}
""")
    run = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{conf}:/etc/nginx/test:ro", "-v", f"{le}:/etc/letsencrypt:ro",
         IMAGE, "nginx", "-t", "-c", "/etc/nginx/test/nginx.conf"],
        check=False, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "test is successful" in run.stderr, run.stderr
    assert "deprecated" not in run.stderr, run.stderr
