"""Minimal thread-safe metrics registry with Prometheus text exposition.

Hand-rolled so staffd needs no metrics dependency: counters and gauges keep
their samples in memory and :func:`render` emits the Prometheus text format
(version 0.0.4).
"""

from __future__ import annotations

import threading


def _escape(value: str) -> str:
    """Escape a Prometheus label value (backslash, quote, newline)."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_value(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return repr(value)


class _Metric:
    kind = "untyped"

    def __init__(self, name: str, help_text: str, labels: tuple[str, ...] = ()) -> None:
        self.name = name
        self.help_text = help_text
        self.labels = tuple(labels)
        self._values: dict[tuple[str, ...], float] = {}
        self._lock = threading.Lock()

    def _key(self, labels: dict[str, str]) -> tuple[str, ...]:
        return tuple(str(labels.get(name, "")) for name in self.labels)

    def _samples(self) -> list[tuple[str, float]]:
        with self._lock:
            items = list(self._values.items())
        samples: list[tuple[str, float]] = []
        for key, value in items:
            if self.labels:
                rendered = ",".join(
                    f'{name}="{_escape(label)}"'
                    for name, label in zip(self.labels, key)
                )
                samples.append((f"{{{rendered}}}", value))
            else:
                samples.append(("", value))
        return samples


class Counter(_Metric):
    kind = "counter"

    def inc(self, amount: float = 1, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount


class Gauge(_Metric):
    kind = "gauge"

    def __init__(self, name: str, help_text: str) -> None:
        super().__init__(name, help_text)
        self._values[()] = 0.0

    def set(self, value: float) -> None:
        with self._lock:
            self._values[()] = float(value)


REQUESTS = Counter(
    "staffd_http_requests_total", "HTTP requests", labels=("method", "path", "status")
)
REQUEST_DURATION = Counter(
    "staffd_http_request_duration_seconds_total",
    "HTTP request duration in seconds",
    labels=("method", "path"),
)
JOB_RESULTS = Counter("staffd_jobs_total", "Job outcomes", labels=("status",))
MODEL_FAILURES = Counter(
    "staffd_model_failures_total", "Model endpoint failures", labels=("endpoint",)
)
MODEL_COST_USD = Counter(
    "staffd_model_cost_usd_total", "Estimated model spend in USD", labels=("role", "model")
)
SCHEDULER_SUBMISSIONS = Counter(
    "staffd_scheduler_submissions_total", "Scheduled job submissions"
)
EVENT_SUBMISSIONS = Counter(
    "staffd_event_submissions_total", "Event submissions accepted", labels=("source",)
)
RUNNING_JOBS = Gauge("staffd_jobs_running", "Jobs currently running")

REGISTRY: list[Counter | Gauge] = [
    REQUESTS,
    REQUEST_DURATION,
    JOB_RESULTS,
    MODEL_FAILURES,
    MODEL_COST_USD,
    SCHEDULER_SUBMISSIONS,
    EVENT_SUBMISSIONS,
    RUNNING_JOBS,
]


def render(extra: list[Counter | Gauge] | None = None) -> str:
    """Render the registry (plus ``extra``) in Prometheus text exposition format."""
    lines: list[str] = []
    for metric in [*REGISTRY, *(extra or [])]:
        lines.append(f"# HELP {metric.name} {metric.help_text}")
        lines.append(f"# TYPE {metric.name} {metric.kind}")
        for suffix, value in metric._samples():
            lines.append(f"{metric.name}{suffix} {_format_value(value)}")
    return "\n".join(lines) + "\n"
