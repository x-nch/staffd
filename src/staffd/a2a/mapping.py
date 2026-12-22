"""Map staffd jobs onto A2A task snapshots.

The ``Job`` is the single source of truth: id, thread (context), status, error,
draft slug and result file. Nothing else from the run (prompt, tool arguments,
workspace paths) is ever placed in a task.

Two staffd details shape the mapping:

- ``Job`` has no attempt counter, so a ``queued`` job is always reported as
  ``TASK_STATE_SUBMITTED``. A job re-queued after a crash or failure therefore
  looks submitted again rather than working; add an attempt field to ``Job`` if
  that distinction matters.
- ``Job`` does not record which tool asked for approval, so the caller that
  knows it passes ``tool`` to ``to_task``. The approval message names the tool
  and the draft slug, never the tool arguments.

Provisional: the ``TASK_STATE_*`` names and the message/artifact shapes are
re-validated against the official A2A 1.0 specification while the adapter is
built.
"""

import re
from pathlib import Path

from ..jobs import Job, JobStatus

TASK_STATE_SUBMITTED = "TASK_STATE_SUBMITTED"
TASK_STATE_WORKING = "TASK_STATE_WORKING"
TASK_STATE_AUTH_REQUIRED = "TASK_STATE_AUTH_REQUIRED"
TASK_STATE_COMPLETED = "TASK_STATE_COMPLETED"
TASK_STATE_FAILED = "TASK_STATE_FAILED"
TASK_STATE_CANCELED = "TASK_STATE_CANCELED"

STATE: dict[JobStatus, str] = {
    JobStatus.queued: TASK_STATE_SUBMITTED,
    JobStatus.running: TASK_STATE_WORKING,
    JobStatus.awaiting_approval: TASK_STATE_AUTH_REQUIRED,
    JobStatus.done: TASK_STATE_COMPLETED,
    JobStatus.failed: TASK_STATE_FAILED,
    JobStatus.cancelled: TASK_STATE_CANCELED,
}

# An absolute path (two or more segments, or a bare top-level one) in free
# text. The lookbehind keeps relative paths and URL path components intact.
_ABSOLUTE_PATH = re.compile(r"(?<![\w:/])/(?:[^\s/'\"]+/)*([^\s/'\"]+)")

# A file URL's scheme is dropped first: after ``file://`` the path starts with
# ``/``, which the lookbehind above would otherwise refuse to match.
_FILE_SCHEME = re.compile(r"file://(?=/)", re.IGNORECASE)


def _without_paths(text: str) -> str:
    """Reduce absolute paths to their basename so local layout never leaks."""
    return _ABSOLUTE_PATH.sub(r"\1", _FILE_SCHEME.sub("", text))


def _message(job: Job, text: str) -> dict:
    return {"messageId": f"{job.id}-status", "role": "agent", "parts": [{"text": text}]}


def _approval_text(job: Job, tool: str | None) -> str:
    return (
        f"Approval required for {tool or 'a tool'} "
        f"(draft: {job.draft_slug or 'unknown'}). "
        "A human must decide on the staffd host."
    )


def _status_text(job: Job, tool: str | None) -> str | None:
    if job.status is JobStatus.awaiting_approval:
        return _approval_text(job, tool)
    if job.status is JobStatus.failed:
        return _without_paths(job.error) if job.error else "Job failed."
    if job.status is JobStatus.cancelled:
        return _without_paths(job.error) if job.error else "Job cancelled."
    return None


def _artifacts(job: Job) -> list[dict]:
    """The result artifact, read only from the result path recorded on the job."""
    if not job.result_path:
        return []
    try:
        text = Path(job.result_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [
        {
            "artifactId": f"{job.id}-result",
            "parts": [{"text": text, "metadata": {"mimeType": "text/markdown"}}],
        }
    ]


def to_task(job: Job, *, context_id: str | None = None, tool: str | None = None) -> dict:
    """Render one job as an A2A task snapshot."""
    status: dict = {"state": STATE[job.status], "timestamp": job.updated_at}
    text = _status_text(job, tool)
    if text is not None:
        status["message"] = _message(job, text)
    task: dict = {
        "id": job.id,
        "contextId": context_id or job.thread_id,
        "status": status,
        "metadata": {"origin": job.origin},
    }
    if job.status is JobStatus.done:
        task["artifacts"] = _artifacts(job)
    return task
