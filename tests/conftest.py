import httpx
import pytest


@pytest.fixture
def mock_http(monkeypatch):
    def install(handler):
        real_client = httpx.Client

        def factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return real_client(*args, **kwargs)

        monkeypatch.setattr("staffd.models.httpx.Client", factory)

    return install


@pytest.fixture(autouse=True)
def _no_live_tokens(monkeypatch):
    """Tests must not inherit the operator's real API tokens from the shell."""
    monkeypatch.delenv("STAFFD_API_TOKEN", raising=False)
    monkeypatch.delenv("STAFFD_A2A_TOKEN", raising=False)
