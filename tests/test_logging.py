import json
import logging

from staffd.logging import JsonFormatter


def test_json_formatter_includes_extra_fields():
    record = logging.LogRecord(
        "staffd.models", logging.WARNING, __file__, 1, "model_fallback", (), None
    )
    record.role = "supervisor"
    record.fallback = "supervisor-local"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["msg"] == "model_fallback"
    assert payload["level"] == "WARNING"
    assert payload["fields"] == {"role": "supervisor", "fallback": "supervisor-local"}


def test_json_formatter_omits_fields_when_no_extras():
    record = logging.LogRecord("staffd.api", logging.INFO, __file__, 1, "run", (), None)

    payload = json.loads(JsonFormatter().format(record))

    assert payload == {
        "ts": payload["ts"],
        "level": "INFO",
        "msg": "run",
    }
