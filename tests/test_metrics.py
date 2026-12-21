"""Metrics registry: counter/gauge exposition and the /metrics endpoint."""

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd import metrics
from staffd.api import create_app


def test_counter_and_gauge_exposition():
    c = metrics.Counter("t_total", "help", labels=("k",))
    c.inc(k="a")
    c.inc(2, k="a")
    c.inc(k="b")
    g = metrics.Gauge("t_gauge", "help")
    g.set(3)
    text = metrics.render(extra=[c, g])
    assert 't_total{k="a"} 3' in text
    assert 't_total{k="b"} 1' in text
    assert "t_gauge 3" in text
    assert "# TYPE t_total counter" in text


def test_render_escapes_label_values():
    c = metrics.Counter("t_esc", "help", labels=("k",))
    c.inc(k='a"b\\c\nd')
    text = metrics.render(extra=[c])
    assert 't_esc{k="a\\"b\\\\c\\nd"} 1' in text


def test_metrics_endpoint_reports_requests():
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "staffd_http_requests_total" in r.text
    assert "# TYPE staffd_http_requests_total counter" in r.text


def test_metrics_endpoint_reports_request_duration():
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "# TYPE staffd_http_request_duration_seconds_total counter" in r.text
    values = [
        float(line.rsplit(" ", 1)[1])
        for line in r.text.splitlines()
        if line.startswith("staffd_http_request_duration_seconds_total{")
    ]
    assert values
    assert all(value >= 0 for value in values)


def test_metrics_endpoint_requires_token_when_configured(monkeypatch):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.get("/metrics").status_code == 401
    r = client.get("/metrics", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200
