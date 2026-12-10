import pytest

from staffd.config import PermissionSet, PermissionsConfig
from staffd.permissions import PermissionDenied
from staffd.tools import shell


@pytest.fixture(autouse=True)
def perms():
    shell.configure_permissions(PermissionsConfig(roles={"ops": PermissionSet(shell_allow=["echo *"])}))


def test_runs_allowed_command():
    assert "hello" in shell.run_shell.invoke({"command": "echo hello", "role": "ops"})


def test_denies_unlisted():
    with pytest.raises(PermissionDenied):
        shell.run_shell.invoke({"command": "whoami", "role": "ops"})


def test_unknown_role_denied():
    with pytest.raises(PermissionDenied):
        shell.run_shell.invoke({"command": "echo hello", "role": "nobody"})


def test_output_truncated_to_8000_chars():
    out = shell.run_shell.invoke({"command": "echo " + "a" * 9000, "role": "ops"})
    assert len(out) == 8000
