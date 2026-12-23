"""Export and prune CLI over the trace store."""

import json
import sqlite3

from staffd import traces
from staffd.config import ServiceConfig
from staffd.jobs import JobStore


def _seed(tmp_path):
    db = tmp_path / "jobs.db"
    job = JobStore(db).create("t1", "researcher", "hi")
    store = traces.TraceStore(db)
    store.record_turn(
        job.id, role="researcher", model="m", provider="llm-stack",
        messages=[{"role": "user", "content": "hi"}], completion="yo",
    )
    return db, job


def test_export_writes_jsonl_with_job_outcome(tmp_path):
    db, job = _seed(tmp_path)
    out = tmp_path / "out.jsonl"
    assert traces.main(["export", "--db", str(db), "--out", str(out)]) == 0
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert len(lines) == 1
    line = lines[0]
    assert line["job_id"] == job.id
    assert line["completion"] == "yo"
    assert line["messages"] == [{"role": "user", "content": "hi"}]
    assert line["job"]["status"] == "queued"
    assert line["job"]["agent"] == "researcher"


def test_export_without_jobs_table_still_works(tmp_path):
    db = tmp_path / "only-turns.db"
    traces.TraceStore(db).record_turn(
        "solo", role="r", model="m", provider=None, messages=[], completion="x"
    )
    out = tmp_path / "out.jsonl"
    assert traces.main(["export", "--db", str(db), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["job"] is None


def test_prune_cli(tmp_path):
    db, _ = _seed(tmp_path)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE turns SET created_at = '2000-01-01T00:00:00Z'")
    assert traces.main(["prune", "--db", str(db), "--days", "0"]) == 0
    assert traces.TraceStore(db).count() == 0


def test_retention_config_default():
    assert ServiceConfig().trace_retention_days == 30
