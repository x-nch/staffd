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


@pytest.fixture(autouse=True)
def _isolate_spend():
    """Tests must not leak spend config/rows into the live workspace ledger."""
    from staffd import spend

    spend.reset()
    yield
    spend.reset()


@pytest.fixture(autouse=True)
def _trace_store(tmp_path):
    """Give every test a private trace store; never the real state/jobs.db."""
    from staffd import traces

    traces.configure(tmp_path / "traces.db")
    yield
    traces.configure(None)
