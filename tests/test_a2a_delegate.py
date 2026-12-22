"""a2a_delegate tool: URL allow-list (exact origin) and approval classification."""

import pytest

from staffd.approval_protocol import ApprovalRequired
from staffd.config import A2aConfig
from staffd.tools.a2a_delegate import a2a_delegate_tool

PEER = "https://a2a.test:4700/a2a"


def _invoke(tool, **kwargs):
    return tool.invoke(kwargs)


def test_non_allowlisted_url_returns_denial_text_without_raising():
    tool = a2a_delegate_tool([PEER])

    out = _invoke(tool, url="https://evil.test/a2a", message="hi")

    assert out == "delegation denied: https://evil.test/a2a is not allow-listed"


def test_allowlisted_url_raises_approval_required_with_exact_arguments():
    tool = a2a_delegate_tool([PEER])

    with pytest.raises(ApprovalRequired) as info:
        _invoke(tool, url=PEER, message="summarise this", skill="researcher")

    assert info.value.tool == "a2a_delegate"
    assert info.value.arguments == {
        "url": PEER,
        "message": "summarise this",
        "skill": "researcher",
    }


def test_skill_defaults_to_empty_string_in_arguments():
    tool = a2a_delegate_tool([PEER])

    with pytest.raises(ApprovalRequired) as info:
        _invoke(tool, url=PEER, message="hi")

    assert info.value.arguments == {"url": PEER, "message": "hi", "skill": ""}


def test_origin_match_ignores_path_but_not_scheme_or_port():
    tool = a2a_delegate_tool([PEER])

    with pytest.raises(ApprovalRequired):
        _invoke(tool, url="https://a2a.test:4700/other/path", message="hi")
    # scheme differs from the allow-listed origin -> denied
    assert "not allow-listed" in _invoke(tool, url="http://a2a.test:4700/a2a", message="hi")
    assert "not allow-listed" in _invoke(tool, url="https://a2a.test:9999/a2a", message="hi")


def test_default_port_is_normalised():
    tool = a2a_delegate_tool(["https://a2a.test/a2a"])

    with pytest.raises(ApprovalRequired):
        _invoke(tool, url="https://a2a.test:443/a2a", message="hi")


def test_host_and_scheme_case_do_not_matter():
    tool = a2a_delegate_tool(["HTTPS://A2A.test/a2a"])

    with pytest.raises(ApprovalRequired):
        _invoke(tool, url="https://a2a.TEST/a2a", message="hi")


def test_malformed_url_is_denied():
    tool = a2a_delegate_tool([PEER])

    assert "not allow-listed" in _invoke(tool, url="not a url", message="hi")


def test_empty_allow_list_disables_delegation():
    tool = a2a_delegate_tool([])

    assert "not allow-listed" in _invoke(tool, url=PEER, message="hi")


def test_tool_is_named_and_typed_for_the_agent():
    tool = a2a_delegate_tool([PEER])

    assert tool.name == "a2a_delegate"
    schema = tool.args_schema.model_json_schema()
    assert set(schema["properties"]) == {"url", "message", "skill"}
    assert set(schema["required"]) == {"url", "message"}


def test_a2a_config_delegate_urls_default_and_parse():
    assert A2aConfig().delegate_urls == []
    cfg = A2aConfig(delegate_urls=[PEER])
    assert cfg.delegate_urls == [PEER]


def test_origin_restricts_scheme_and_cleartext_off_loopback():
    from staffd.tools.a2a_delegate import url_origin

    assert url_origin("https://peer.example/a2a") == ("https", "peer.example", 443)
    assert url_origin("http://peer.example/a2a") is None       # cleartext off loopback
    assert url_origin("http://127.0.0.1:4700/a2a") == ("http", "127.0.0.1", 4700)
    assert url_origin("http://localhost:4700/a2a") == ("http", "localhost", 4700)
    assert url_origin("ftp://peer.example/a2a") is None
