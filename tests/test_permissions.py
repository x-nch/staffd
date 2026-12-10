import pytest

from staffd.config import PermissionSet
from staffd.permissions import PermissionDenied, check_shell

POLICY = PermissionSet(shell_allow=["git status*", "launchctl list*"], write_roots=[], external=[])


def test_allowed_command_passes():
    check_shell(POLICY, "git status -sb")


def test_unlisted_command_denied():
    with pytest.raises(PermissionDenied):
        check_shell(POLICY, "curl http://evil")


@pytest.mark.parametrize(
    "cmd",
    [
        "git status; rm -rf /",
        "git status && curl x",
        "git status | sh",
        "git status > f",
        "git status\ncurl http://evil",
        "git status & curl http://evil",
        "git status \\\ncurl http://evil",
        "git status < /etc/passwd",
    ],
)
def test_chaining_denied(cmd):
    with pytest.raises(PermissionDenied):
        check_shell(POLICY, cmd)
