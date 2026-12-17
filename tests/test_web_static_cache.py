"""The site's vhosts compress what the pages load and say how long a browser may keep it (infra issue 409).

video.min.js went out as 562 KB, uncompressed and with no cache headers, where the CDN had sent 162 KB gzipped, and a
browser guessed for itself how long it could keep any of the site's scripts. These tests render roles/site's and
roles/ttsite's vhosts, serve stand-in static files from a real nginx (in docker) and fail if:
  - a script, stylesheet, SVG or JSON file is not gzipped for a browser that asks for it;
  - a file without a version in its path may be kept without revalidation (it must carry "no-cache"), wherever it is
    served from: /static/, /js/ or the root;
  - the versioned video.js directory is not cached for a year, immutable;
  - a location's own add_header drops the Strict-Transport-Security header the vhost sends everywhere else;
  - a proxied response (Django's) gets a Cache-Control it did not send, or a second one beside its own: the
    Commander's library index is "private, max-age=60" on purpose, and an added "no-cache" would override it;
  - an unchanged file asked for again with its ETag is sent again instead of a 304;
  - a real nginx refuses the rendered files with their TLS server blocks (nginx -t).
"""

import gzip
import http.client
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import jinja2
import pytest

from tests.web_nginx_conf import conf_d_templates, write_conf_d

REPO = Path(__file__).resolve().parent.parent
SITE = REPO / "ansible/roles/site"
TTSITE = REPO / "ansible/roles/ttsite"
IMAGE = "nginx:stable-alpine"
SITE_DOMAIN, TT_DOMAIN = "site.example", "tt.example"
HSTS = 'add_header Strict-Transport-Security "max-age=15552000";'
# Large enough to be worth compressing, and compressible like real minified JS.
SCRIPT = ("function f(a,b){return a+b}var x=" + ",".join(str(i) for i in range(4000)) + ";\n").encode()


def env():
    e = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    e.filters["bool"] = bool
    return e


def site_vhost(cert):
    return env().from_string((SITE / "templates/vhost.conf.j2").read_text()).render(
        ansible_managed="Ansible managed", domain_name=SITE_DOMAIN, static_dir="/srv/static", conference_name="pib",
        site_cert_exists=cert, site_ssl_options_exists=False, site_ssl_dhparams_exists=False)


def tt_vhost(cert):
    return env().from_string((TTSITE / "templates/vhost.conf.j2").read_text()).render(
        ansible_managed="Ansible managed", ttsite_domain=TT_DOMAIN, static_dir="/srv/static", conference_name="pib",
        ttsite_cert_exists=cert)


def unavailable(why):
    """No real nginx to test against: a skip on a developer's machine, a failure in CI."""
    if os.environ.get("CI"):
        pytest.fail(f"cannot run nginx in CI: {why}")
    pytest.skip(why)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Stand-ins for Django behind each vhost: one response with a Cache-Control of its own, one without.
UPSTREAM_LOCATIONS = """
  location /django-cached/ { proxy_pass http://127.0.0.1:8081/cached; }
  location /django-plain/ { proxy_pass http://127.0.0.1:8081/plain; }
"""


def write_tree(root, vhosts):
    """An /etc/nginx and a static_dir like the gateway's, with stand-ins for what other roles and Debian provide."""
    conf, static = root / "conf", root / "static"
    for d in (conf / "includes", conf / "sites-enabled", conf / "conf.d", static / "videojs/8.4.0", static / "js",
              static / "ttsite"):
        d.mkdir(parents=True)
    write_conf_d(conf / "conf.d")
    # picked up by the site vhost's includes/pib-*.conf and the TT vhost's includes/<domain>-*.conf
    (conf / "includes/pib-upstream-stub.conf").write_text(UPSTREAM_LOCATIONS)
    (conf / f"includes/{TT_DOMAIN}-upstream-stub.conf").write_text(UPSTREAM_LOCATIONS)
    for name, text in vhosts.items():
        (conf / f"sites-enabled/{name}.conf").write_text(text)
    # roles/stream_server's include: it carries the server-level HSTS header of the site vhost
    (conf / "includes/pib-live-hls.conf").write_text(f"  {HSTS}\n")
    (conf / "proxy_params").write_text("proxy_set_header Host $http_host;\n")
    (conf / "nginx.conf").write_text("""
events {}
pid /tmp/nginx.pid;
http {
    include /etc/nginx/mime.types;
    access_log off;
    include conf.d/*.conf;
    include sites-enabled/*.conf;
    server {
        listen 127.0.0.1:8081;
        location = /cached {
            add_header Cache-Control "private, max-age=60";
            default_type application/json;
            return 200 '{"library": []}';
        }
        location = /plain {
            default_type text/html;
            return 200 '<p>a Django page</p>';
        }
    }
}
""")
    for path in ("videojs/8.4.0/video.min.js", "js/whep-live.js", "dcws.js", "ttsite/board.js"):
        (static / path).write_bytes(SCRIPT)
    (static / "videojs/8.4.0/video-js.min.css").write_bytes(b".vjs{color:red}\n" * 400)
    (static / "ttsite/ttsite.css").write_bytes(b".tt{color:blue}\n" * 400)
    (static / "logo.svg").write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'>" + b"<g/>" * 400 + b"</svg>\n")
    return conf, static


@pytest.fixture(scope="module")
def nginx(tmp_path_factory):
    """The plain-http renders (no certificate yet): the same locations as the TLS block, reachable without TLS."""
    if not shutil.which("docker"):
        unavailable("needs docker to run a real nginx")
    root = tmp_path_factory.mktemp("static-cache")
    conf, static = write_tree(root, {SITE_DOMAIN: site_vhost(False), TT_DOMAIN: tt_vhost(False)})
    port = free_port()
    name = f"static-cache-{os.getpid()}"
    started = subprocess.run(
        ["docker", "run", "-d", "--name", name, "-p", f"127.0.0.1:{port}:80",
         "-v", f"{conf}:/etc/nginx/test:ro", "-v", f"{static}:/srv/static:ro",
         IMAGE, "nginx", "-c", "/etc/nginx/test/nginx.conf", "-g", "daemon off;"],
        check=False, capture_output=True, text=True)
    if started.returncode != 0:
        unavailable(f"docker could not start {IMAGE}: {started.stderr.strip()}")
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                get(port, SITE_DOMAIN, "/dcws.js")
                break
            except OSError:
                if time.monotonic() > deadline:
                    logs = subprocess.run(["docker", "logs", name], check=False, capture_output=True, text=True)
                    raise AssertionError(f"nginx did not start: {logs.stdout}{logs.stderr}") from None
                time.sleep(0.2)
        yield port
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True, text=True)


def get(port, host, path, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path, headers={"Host": host, "Accept-Encoding": "gzip", **(headers or {})})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, r.msg.get_all, body


UNVERSIONED = [(SITE_DOMAIN, "/js/whep-live.js"), (SITE_DOMAIN, "/static/js/whep-live.js"), (SITE_DOMAIN, "/dcws.js"),
               (SITE_DOMAIN, "/logo.svg"), (TT_DOMAIN, "/static/ttsite/board.js"), (TT_DOMAIN, "/static/ttsite/ttsite.css")]
VERSIONED = [(host, path) for host in (SITE_DOMAIN, TT_DOMAIN)
             for path in ("/static/videojs/8.4.0/video.min.js", "/static/videojs/8.4.0/video-js.min.css")]


@pytest.mark.parametrize(("host", "path"), UNVERSIONED + VERSIONED)
def test_compressed_for_a_browser_that_asks(nginx, host, path):
    status, headers, _, body = get(nginx, host, path)
    assert status == 200, (host, path, status)
    assert headers.get("content-encoding") == "gzip", (host, path, headers)
    assert "accept-encoding" in headers.get("vary", "").lower(), headers
    assert len(gzip.decompress(body)) > len(body), "gzip made it no smaller"


@pytest.mark.parametrize(("host", "path"), UNVERSIONED)
def test_an_unversioned_file_is_revalidated(nginx, host, path):
    _, headers, _, _ = get(nginx, host, path)
    assert headers.get("cache-control") == "no-cache", (host, path, headers)
    assert "expires" not in headers, headers


@pytest.mark.parametrize(("host", "path"), VERSIONED)
def test_the_versioned_player_is_kept_a_year(nginx, host, path):
    _, headers, _, _ = get(nginx, host, path)
    assert headers.get("cache-control") == "public, max-age=31536000, immutable", (host, path, headers)


@pytest.mark.parametrize(("host", "path"), [(SITE_DOMAIN, "/js/whep-live.js"), (SITE_DOMAIN, "/dcws.js")] + VERSIONED)
def test_hsts_is_not_lost(nginx, host, path):
    """add_header in a location replaces the server-level set: the videojs location must repeat HSTS. The TT
    vhost's own server-level HSTS is in its TLS block only, so its plain-http render carries the include's alone."""
    _, headers, _, _ = get(nginx, host, path)
    assert headers.get("strict-transport-security") == "max-age=15552000", (host, path, headers)


@pytest.mark.parametrize("host", [SITE_DOMAIN, TT_DOMAIN])
def test_a_proxied_response_keeps_its_own_cache_control(nginx, host):
    status, _, all_of, _ = get(nginx, host, "/django-cached/")
    assert status == 200
    assert all_of("Cache-Control") == ["private, max-age=60"], all_of("Cache-Control")


@pytest.mark.parametrize("host", [SITE_DOMAIN, TT_DOMAIN])
def test_a_proxied_response_gets_no_cache_control_added(nginx, host):
    status, _, all_of, _ = get(nginx, host, "/django-plain/")
    assert status == 200
    assert all_of("Cache-Control") is None, all_of("Cache-Control")


def test_the_role_installs_the_cache_map_into_conf_d():
    """The vhosts name $fo_file_cache_control; nginx.yml must write its map into conf.d (and so into this test)."""
    assert (SITE / "templates/static-cache.conf.j2", "static-cache.conf") in conf_d_templates()


def test_an_unchanged_file_is_a_304(nginx):
    _, headers, _, _ = get(nginx, SITE_DOMAIN, "/js/whep-live.js")
    status, _, _, body = get(nginx, SITE_DOMAIN, "/js/whep-live.js", {"If-None-Match": headers["etag"]})
    assert status == 304 and body == b""


def test_a_real_nginx_accepts_the_tls_renders(tmp_path):
    if not shutil.which("docker"):
        unavailable("needs docker to run a real nginx")
    if not shutil.which("openssl"):
        unavailable("needs openssl for a stand-in certificate")
    conf, static = write_tree(tmp_path, {SITE_DOMAIN: site_vhost(True), TT_DOMAIN: tt_vhost(True)})
    le = tmp_path / "letsencrypt"
    for domain in (SITE_DOMAIN, TT_DOMAIN):
        live = le / "live" / domain
        live.mkdir(parents=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={domain}",
                        "-keyout", str(live / "privkey.pem"), "-out", str(live / "fullchain.pem")],
                       check=True, capture_output=True)
    (le / "options-ssl-nginx.conf").write_text("ssl_session_cache shared:le_nginx_SSL:1m;\n")
    run = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{conf}:/etc/nginx/test:ro", "-v", f"{le}:/etc/letsencrypt:ro",
         "-v", f"{static}:/srv/static:ro", IMAGE, "nginx", "-t", "-c", "/etc/nginx/test/nginx.conf"],
        check=False, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "test is successful" in run.stderr, run.stderr
