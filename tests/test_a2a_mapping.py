"""A2A task mapping: JobStatus -> TASK_STATE_*, status messages and done artifacts."""

import pytest

from staffd.a2a.mapping import STATE, to_task
from staffd.jobs import Job, JobStatus

_TS = "2026-12-21T10:00:00"


def _make_job(status: JobStatus, **overrides) -> Job:
    data = {
        "id": "abc123",
        "thread_id": "thread-1",
        "agent": "executor",
        "prompt": "do the thing",
        "origin": "cli",
        "status": status,
        "created_at": _TS,
        "updated_at": _TS,
    }
    data.update(overrides)
    return Job(**data)


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (JobStatus.queued, "TASK_STATE_SUBMITTED"),
        (JobStatus.running, "TASK_STATE_WORKING"),
        (JobStatus.awaiting_approval, "TASK_STATE_AUTH_REQUIRED"),
        (JobStatus.done, "TASK_STATE_COMPLETED"),
        (JobStatus.failed, "TASK_STATE_FAILED"),
        (JobStatus.cancelled, "TASK_STATE_CANCELED"),
    ],
)
def test_every_state_maps_to_its_task_state(status, state):
    assert STATE[status] == state
    task = to_task(_make_job(status))
    assert task["status"]["state"] == state


def test_task_identity_context_and_metadata():
    job = _make_job(JobStatus.running, origin="a2a")

    task = to_task(job)

    assert task["id"] == "abc123"
    assert task["contextId"] == "thread-1"
    assert task["metadata"] == {"origin": "a2a"}
    assert task["status"]["timestamp"] == _TS
    assert "message" not in task["status"]


def test_context_id_override():
    assert to_task(_make_job(JobStatus.running), context_id="ctx-9")["contextId"] == "ctx-9"


def test_non_terminal_states_have_no_artifacts():
    for status in JobStatus:
        task = to_task(_make_job(status), tool="gmail__send_email")
        if status is not JobStatus.done:
            assert "artifacts" not in task


def test_approval_message_names_tool_and_draft_never_arguments():
    job = _make_job(
        JobStatus.awaiting_approval, draft_slug="mcp-gmail-send-email-20261221-100000"
    )

    task = to_task(job, tool="gmail__send_email")

    message = task["status"]["message"]
    text = message["parts"][0]["text"]
    assert text == (
        "Approval required for gmail__send_email "
        "(draft: mcp-gmail-send-email-20261221-100000). "
        "A human must decide on the staffd host."
    )
    assert message["role"] == "agent"
    assert message["messageId"]
    assert "arguments" not in text


def test_approval_message_tolerates_missing_tool_and_slug():
    text = to_task(_make_job(JobStatus.awaiting_approval))["status"]["message"]["parts"][0]["text"]

    assert text == (
        "Approval required for a tool (draft: unknown). "
        "A human must decide on the staffd host."
    )


def test_done_artifact_reads_result_content(tmp_path):
    result = tmp_path / "result.md"
    result.write_text("# Result\n\nAll good.\n")
    job = _make_job(JobStatus.done, result_path=str(result))

    task = to_task(job)

    (artifact,) = task["artifacts"]
    assert artifact["artifactId"] == "abc123-result"
    (part,) = artifact["parts"]
    assert part["text"] == "# Result\n\nAll good.\n"
    assert part["metadata"] == {"mimeType": "text/markdown"}
    assert str(tmp_path) not in str(task)


def test_done_without_result_path_has_no_artifact():
    task = to_task(_make_job(JobStatus.done))

    assert task["artifacts"] == []


def test_done_with_missing_result_file_has_no_artifact(tmp_path):
    job = _make_job(JobStatus.done, result_path=str(tmp_path / "gone.md"))

    task = to_task(job)

    assert task["artifacts"] == []
    assert str(tmp_path) not in str(task)


def test_failed_message_carries_error_without_paths():
    job = _make_job(
        JobStatus.failed,
        result_path="/Users/xnch/secret/state/jobs/abc123/result.md",
        error="could not read /Users/xnch/secret/state/jobs/abc123/result.md",
    )

    task = to_task(job)

    text = task["status"]["message"]["parts"][0]["text"]
    assert "/Users" not in text
    assert "result.md" in text
    assert "/Users" not in str(task)


def test_failed_message_scrubs_file_url_paths():
    job = _make_job(
        JobStatus.failed,
        error="could not open file:///Users/xnch/secret/state/jobs/abc123/result.md",
    )

    text = to_task(job)["status"]["message"]["parts"][0]["text"]

    assert "/Users" not in text
    assert "result.md" in text


def test_failed_without_error_has_a_generic_message():
    text = to_task(_make_job(JobStatus.failed))["status"]["message"]["parts"][0]["text"]

    assert text == "Job failed."


def test_cancelled_message():
    assert (
        to_task(_make_job(JobStatus.cancelled))["status"]["message"]["parts"][0]["text"]
        == "Job cancelled."
    )
    assert (
        to_task(_make_job(JobStatus.cancelled, error="stopped by operator"))["status"][
            "message"
        ]["parts"][0]["text"]
        == "stopped by operator"
    )


def test_urls_survive_path_scrubbing():
    job = _make_job(JobStatus.failed, error="could not reach http://192.168.1.9:8000/health")

    text = to_task(job)["status"]["message"]["parts"][0]["text"]

    assert text == "could not reach http://192.168.1.9:8000/health"


def test_mapping_does_not_mutate_the_job():
    job = _make_job(JobStatus.done)
    before = job.model_dump()

    to_task(job)

    assert job.model_dump() == before
