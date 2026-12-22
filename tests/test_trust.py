"""Trust context: origin helpers and per-origin tool ceiling."""

import pytest

from staffd import trust
from staffd.permissions import PermissionDenied


def test_a2a_origin_prefixes_client_id():
    from staffd.trust import a2a_origin

    assert a2a_origin("alpha") == "a2a:alpha"


def test_a2a_origin_restricts_tools():
    trust.set_origin("a2a:alpha")
    try:
        trust.ensure_mcp_allowed("ddg__search")  # allowed
        with pytest.raises(PermissionDenied):
            trust.ensure_mcp_allowed("gmail__read_email")
        with pytest.raises(PermissionDenied):
            trust.ensure_local_action("shell")
        with pytest.raises(PermissionDenied):
            trust.ensure_local_action("fleet")
    finally:
        trust.set_origin("")


def test_local_origin_unrestricted():
    trust.set_origin("")
    trust.ensure_mcp_allowed("gmail__read_email")
    trust.ensure_local_action("shell")


def test_ensure_active_raises_when_cancelled():
    from staffd.trust import JobCancelled, ensure_active, set_cancel_check

    set_cancel_check(lambda: True)
    try:
        with pytest.raises(JobCancelled):
            ensure_active()
    finally:
        set_cancel_check(None)


def test_ensure_active_passes_without_check_or_when_not_cancelled():
    from staffd.trust import ensure_active, set_cancel_check

    ensure_active()  # no check installed
    set_cancel_check(lambda: False)
    try:
        ensure_active()
    finally:
        set_cancel_check(None)


def test_cancel_check_token_restores_outer_check():
    from staffd.trust import (
        JobCancelled,
        ensure_active,
        reset_cancel_check,
        set_cancel_check,
    )

    outer = set_cancel_check(lambda: False)
    inner = set_cancel_check(lambda: True)
    try:
        with pytest.raises(JobCancelled):
            ensure_active()
    finally:
        reset_cancel_check(inner)
    try:
        ensure_active()  # the outer (inactive) check is back, not None
    finally:
        reset_cancel_check(outer)
