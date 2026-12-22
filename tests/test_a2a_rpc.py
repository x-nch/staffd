"""A2A JSON-RPC envelope: validation, version gate, dispatch and error mapping."""

import logging

import pytest

from staffd.a2a import errors
from staffd.a2a.errors import A2aError
from staffd.a2a.rpc import handle_rpc


def _dispatch(methods):
    """A dispatcher over a method table; unknown methods are A2aError(-32601)."""

    def dispatch(method, params):
        handler = methods.get(method)
        if handler is None:
            raise A2aError(errors.METHOD_NOT_FOUND, f"Method not found: {method}")
        return handler(params)

    return dispatch


def _echo(params):
    return {"echo": params}


def _request(**overrides):
    body = {"jsonrpc": "2.0", "method": "SendMessage", "params": {"text": "hi"}, "id": 7}
    body.update(overrides)
    return body


def test_error_codes_match_wire_contract():
    assert errors.PARSE_ERROR == -32700
    assert errors.INVALID_REQUEST == -32600
    assert errors.METHOD_NOT_FOUND == -32601
    assert errors.INVALID_PARAMS == -32602
    assert errors.INTERNAL == -32603
    assert errors.TASK_NOT_FOUND == -32001
    assert errors.TASK_NOT_CANCELABLE == -32002
    assert errors.PUSH_NOT_SUPPORTED == -32003
    assert errors.UNSUPPORTED_OPERATION == -32004
    assert errors.CONTENT_TYPE_NOT_SUPPORTED == -32005
    assert errors.VERSION_NOT_SUPPORTED == -32009


def test_a2a_error_carries_code_and_message():
    exc = A2aError(errors.INVALID_PARAMS, "bad params")
    assert exc.code == errors.INVALID_PARAMS
    assert exc.message == "bad params"
    assert str(exc) == "bad params"


def test_success_envelope_shape():
    seen = []

    def dispatch(method, params):
        seen.append((method, params))
        return {"task": {"id": "t-1"}}

    reply = handle_rpc(_request(), dispatch, version="1.0")

    assert reply == {"jsonrpc": "2.0", "id": 7, "result": {"task": {"id": "t-1"}}}
    assert seen == [("SendMessage", {"text": "hi"})]


def test_missing_params_dispatches_empty_dict():
    seen = {}

    def dispatch(method, params):
        seen["params"] = params
        return {}

    handle_rpc({"jsonrpc": "2.0", "method": "SendMessage", "id": "abc"}, dispatch, version="1.0")

    assert seen["params"] == {}


@pytest.mark.parametrize(
    ("body", "expected_id"),
    [
        ([], None),
        ("not an object", None),
        (42, None),
        (_request(jsonrpc="1.0"), 7),
        (_request(jsonrpc=None), 7),
        ({"method": "SendMessage", "id": 7}, 7),
        (_request(method=123), 7),
        (_request(method=None), 7),
        (_request(params=[]), 7),
        (_request(params="x"), 7),
        ({"jsonrpc": "2.0", "method": "SendMessage", "params": {}}, None),
    ],
)
def test_bad_envelope_is_invalid_request(body, expected_id):
    reply = handle_rpc(body, _dispatch({"SendMessage": _echo}), version="1.0")

    assert reply["jsonrpc"] == "2.0"
    assert reply["error"]["code"] == errors.INVALID_REQUEST
    assert reply["id"] == expected_id


@pytest.mark.parametrize("version", [None, "", "2.0", "1"])
def test_version_gate_rejects_anything_but_1_0(version):
    called = []

    def dispatch(method, params):
        called.append(method)
        return {}

    reply = handle_rpc(_request(), dispatch, version=version)

    assert reply["jsonrpc"] == "2.0"
    assert reply["id"] == 7
    assert reply["error"]["code"] == errors.VERSION_NOT_SUPPORTED
    assert called == []


def test_version_is_checked_before_envelope_validation():
    reply = handle_rpc([], _dispatch({}), version=None)

    assert reply["error"]["code"] == errors.VERSION_NOT_SUPPORTED
    assert reply["id"] is None


def test_unknown_method_reports_method_not_found():
    reply = handle_rpc(
        _request(method="Bogus"), _dispatch({"SendMessage": _echo}), version="1.0"
    )

    assert reply == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {"code": errors.METHOD_NOT_FOUND, "message": "Method not found: Bogus"},
    }


def test_a2a_error_maps_to_its_own_code_and_message():
    def dispatch(method, params):
        raise A2aError(errors.INVALID_PARAMS, "contextId does not exist")

    reply = handle_rpc(_request(), dispatch, version="1.0")

    assert reply == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {"code": errors.INVALID_PARAMS, "message": "contextId does not exist"},
    }


def test_internal_error_is_masked_but_logged(caplog):
    def dispatch(method, params):
        raise RuntimeError("secret detail /Users/xnch/private")

    with caplog.at_level(logging.ERROR, logger="staffd.a2a.rpc"):
        reply = handle_rpc(_request(), dispatch, version="1.0")

    assert reply["jsonrpc"] == "2.0"
    assert reply["id"] == 7
    assert reply["error"] == {"code": errors.INTERNAL, "message": "Internal error"}
    assert "secret detail" not in str(reply)
    assert "Traceback" not in str(reply)
    assert "RuntimeError" in caplog.text
    assert "secret detail" in caplog.text
