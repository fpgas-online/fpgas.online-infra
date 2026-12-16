"""The RTMP server is an nginx of its own, never reloaded (issue 203).

A reload of an nginx that carries RTMP leaves every connected publisher on the old worker, which keeps running while
they stay connected; every new connection goes to the new worker, where those streams do not exist. mediamtx's
on-demand pull for WebRTC then gets no data and times out, and the board page falls back to HLS. The web nginx is
reloaded by certificate renewals and deploys, so the RTMP server must not live in it, and must itself be restarted,
never reloaded, when its configuration changes.
"""

from pathlib import Path

import jinja2
import yaml

ROLES = Path(__file__).resolve().parents[1] / "ansible" / "roles"
ROLE = ROLES / "stream_server"


def tasks(role_dir):
    """Every task of a role, also those in a block."""
    def walk(items):
        for task in items or []:
            yield task
            for part in ("block", "rescue", "always"):
                yield from walk(task.get(part))
    for file in sorted((role_dir / "tasks").rglob("*.yml")):
        yield from walk(yaml.safe_load(file.read_text()))


def notifies(task):
    names = task.get("notify") or []
    return [names] if isinstance(names, str) else names


def render(name, **variables):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(ROLE / "templates"), undefined=jinja2.StrictUndefined)
    return env.get_template(name).render(ansible_managed="managed", **variables)


def defaults():
    return yaml.safe_load((ROLE / "defaults/main.yml").read_text())


def test_the_rtmp_server_config_is_a_whole_nginx_with_one_worker_and_no_web_side():
    text = render("rtmp-server.conf.j2", **defaults())
    lines = [line.split("#")[0].strip() for line in text.splitlines()]
    assert "worker_processes 1;" in lines
    assert "pid /run/nginx-rtmp.pid;" in lines, "a pid file of its own, apart from the web nginx's"
    assert "load_module modules/ngx_rtmp_module.so;" in lines
    assert "listen [::]:1935;" in lines
    assert "include rtmp/*.conf;" in lines
    assert not any(line.startswith("http") for line in lines), "the web side stays in the web nginx"
    assert not any(line.startswith("rtmp_auto_push") for line in lines), "one worker: nothing to push between"
    assert "access_log off;" in lines, "logrotate reopens only the web nginx's logs"
    assert "error_log stderr info;" in lines


def test_the_unit_runs_that_config_and_cannot_be_reloaded():
    text = render("nginx-rtmp.service.j2")
    keys = [line.split("=", 1)[0] for line in text.splitlines() if "=" in line and not line.startswith("#")]
    assert "ExecReload" not in keys, "a reload strands the connected cameras on the old worker"
    (start,) = [line for line in text.splitlines() if line.startswith("ExecStart=")]
    assert "-c /etc/nginx/rtmp-server.conf" in start and "daemon off;" in start


def test_the_web_nginx_no_longer_includes_the_rtmp_server():
    """No role puts the RTMP server back into the web nginx, and stream_server takes the old include out."""
    for role_dir in sorted(ROLES.iterdir()):
        for task in tasks(role_dir):
            line = (task.get("ansible.builtin.lineinfile") or {})
            if "nginx-rtmp.conf" in str(line.get("line", "")):
                assert line.get("state") == "absent", (role_dir.name, task["name"])
    # In the order tasks/main.yml includes them: base.yml, then back.yml.
    names = [task["name"] for file in ("base.yml", "back.yml")
             for task in yaml.safe_load((ROLE / "tasks" / file).read_text())]
    assert [list(step.values())[-1] for step in yaml.safe_load((ROLE / "tasks/main.yml").read_text())] == ["base.yml", "back.yml"]
    (removal,) = [task for task in tasks(ROLE) if "nginx-rtmp.conf" in str(task.get("ansible.builtin.lineinfile", ""))]
    (restart,) = [task for task in tasks(ROLE) if task.get("ansible.builtin.systemd") == {"name": "nginx", "state": "restarted"}]
    (start,) = [task for task in tasks(ROLE) if (task.get("ansible.builtin.systemd") or {}).get("name") == "nginx-rtmp"
                and (task.get("ansible.builtin.systemd") or {}).get("state") == "started"]
    # A restart, not a reload, whenever the web nginx still holds the RTMP port, and before nginx-rtmp starts.
    assert "stream_server_rtmp_port_owner" in restart["when"] and "stream_server_web_nginx.status.MainPID" in restart["when"]
    assert names.index(removal["name"]) < names.index(restart["name"]) < names.index(start["name"])


def test_the_first_converge_can_be_previewed_with_check():
    """A --check run of the first converge has no nginx-rtmp unit to start yet."""
    (start,) = [task for task in tasks(ROLE) if (task.get("ansible.builtin.systemd") or {}).get("name") == "nginx-rtmp"
                and (task.get("ansible.builtin.systemd") or {}).get("state") == "started"]
    assert start["when"] == "not (ansible_check_mode and stream_server_rtmp_unit_file is changed)"
    assert [task for task in tasks(ROLE) if task.get("register") == "stream_server_rtmp_unit_file"]
    handlers = yaml.safe_load((ROLE / "handlers/main.yml").read_text())
    (restart,) = [h for h in handlers if h["name"] == "Restart nginx-rtmp"]
    assert restart["when"] == start["when"], "nor a unit to restart"


def test_the_verify_counts_workers_not_children():
    """The RTMP server's children are its worker and, with hls_cleanup, a cache manager."""
    text = (ROLE / "tasks/verify/main.yml").read_text()
    assert "select('search', 'worker process') | list | length == 1" in text
    assert "'shutting down' not in stream_server_rtmp_workers.stdout" in text


def test_each_change_to_the_rtmp_server_restarts_it_and_none_reloads_nginx():
    """Its config, its unit, its applications (/etc/nginx/rtmp/) and its package restart nginx-rtmp."""
    rtmp_files = ("/etc/nginx/rtmp-server.conf", "/etc/systemd/system/nginx-rtmp.service", "/etc/nginx/rtmp/")
    changes = [task for task in tasks(ROLE)
               if str((task.get("ansible.builtin.template") or {}).get("dest", "")).startswith(rtmp_files)
               or "libnginx-mod-rtmp" in str(task.get("ansible.builtin.apt", ""))]
    assert len(changes) == 4, [task["name"] for task in changes]
    for task in changes:
        assert "Restart nginx-rtmp" in notifies(task), task["name"]
    assert [task["name"] for task in tasks(ROLE) if "Reload nginx" in notifies(task)] == []


def test_the_restart_handler_restarts():
    handlers = yaml.safe_load((ROLE / "handlers/main.yml").read_text())
    (handler,) = [handler for handler in handlers if handler["name"] == "Restart nginx-rtmp"]
    assert handler["ansible.builtin.systemd"]["name"] == "nginx-rtmp"
    assert handler["ansible.builtin.systemd"]["state"] == "restarted"


def test_mediamtx_pulls_from_the_rtmp_servers_port():
    webrtc = yaml.safe_load((ROLES / "webrtc/defaults/main.yml").read_text())
    assert webrtc["webrtc_rtmp_source_port"] == defaults()["stream_server_rtmp_port"]
