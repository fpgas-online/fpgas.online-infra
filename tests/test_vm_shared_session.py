"""shared_session_fault (tests/vm/shared_session.py) with a Pi made of canned answers."""

import pytest

from tests.vm import shared_session


class Pi:
    """`groups`: the session groups tmux lists after each login. `reply`: what the typed line wrote."""

    def __init__(self, groups, reply):
        self.groups, self.reply, self.logins, self.typed = groups, reply, 0, []

    def invoke_shell(self, **_):
        self.logins += 1
        return self

    def send(self, line):
        self.typed.append(line)

    def close(self):
        pass


def fault(monkeypatch, groups=(["default"], ["default", "default"]), reply="5.2.15(1)-release /usr/sbin:/usr/bin:/sbin"):
    pi = Pi(groups, reply)

    def run_command(ssh, command, timeout):
        if command == shared_session.CLIENTS:
            return 0, "\n".join(ssh.groups[ssh.logins - 1]), ""
        return 0, ssh.reply if ssh.typed else "", ""

    monkeypatch.setattr(shared_session, "run_command", run_command)
    return shared_session.shared_session_fault(pi, 0.05, poll=0.01)


def test_two_logins_in_one_group_with_bash_are_right(monkeypatch):
    assert fault(monkeypatch) is None


@pytest.mark.parametrize("groups, says", [
    (([], []), "login 1 did not join"),  # plain bash: no tmux at all
    ((["default"], ["default"]), "login 2 did not join"),
    ((["default"], ["default", "other"]), "login 2 did not join"),
])
def test_a_login_outside_the_session_is_a_fault(monkeypatch, groups, says):
    assert says in fault(monkeypatch, groups=groups)


@pytest.mark.parametrize("reply", [
    "",  # nothing typed arrived
    " /usr/sbin:/usr/bin:/sbin",  # not bash
    "5.2.15(1)-release /usr/local/bin:/usr/bin:/bin:/usr/games",  # the PATH sshd gives
])
def test_a_window_without_a_useful_bash_is_a_fault(monkeypatch, reply):
    assert "no bash with /sbin" in fault(monkeypatch, reply=reply)
