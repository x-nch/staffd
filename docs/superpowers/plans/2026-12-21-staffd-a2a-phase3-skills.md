# staffd A2A Phase 3 - Wider Skills Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose more staff roles over A2A one at a time (drafter next), with an at-most-once test matrix for approve, reject, cancel and restart.

**Architecture:** `A2aConfig.exposed_skills` drives the Agent Card; each newly exposed role only needs (a) its card entry, (b) confirmation that its tools are policy-classified under A2A origin, and (c) the operation matrix proven against the real graph. No new mechanism - this phase is exposure + proof.

**Tech Stack:** Python 3.13, pytest, FastAPI TestClient.

**Spec:** `docs/superpowers/plans/2026-12-21-staffd-a2a-adoption.md` (Phase 3) + A2A 1.0 (provisional)

## Global Constraints

- Worktree `~/xnchSystems/staffd/.worktrees/a2a-adapter`; no git commits (AGENTS.md).
- No new dependencies. Tests: `PYTHONPATH="$PWD/src" /Users/xnch/xnchSystems/staffd/.venv/bin/python -m pytest -q`.
- Exposing a role must not expand its tool ceiling for A2A callers (Phase 0 policy still applies).
- At-most-once means: a second resume/restart after the first decision never re-executes the approved tool.

---

### Task 1: Expose the drafter skill

**Files:** Modify `src/staffd/config.py` (default exposed_skills), `src/staffd/a2a/card.py` (static table entry); Test `tests/test_a2a_card.py`

- `A2aConfig.exposed_skills` default becomes `["researcher", "reviewer", "drafter"]`.
- `card._SKILLS` gains `drafter` (name "Draft", description "Writes drafts and briefings for approval.", tags ["drafting"]).
- [ ] Step 1: failing card test asserting the three skills and no leaks.
- [ ] Steps 2-4: red -> implement -> green + full suite.

---

### Task 2: At-most-once operation matrix

**Files:** Test `tests/test_a2a_at_most_once.py` (new)

For each operation, prove exactly-once / never against a counting fake MCP tool wired through the real graph:

```python
# approve:  run -> AUTH_REQUIRED -> operator resume yes -> tool executed once;
#           a second resume yes is a no-op (already done; receipt exists)
# reject:   run -> AUTH_REQUIRED -> resume no -> tool never executed
# cancel:   run -> AUTH_REQUIRED -> CancelTask -> resume yes afterwards -> never executed
# restart:  simulate a crash between execution and checkpoint by pre-writing the
#           execution receipt -> a fresh resume finds it and does not execute again
```

- [ ] Step 1: the four tests (red only where they reveal gaps).
- [ ] Step 2: fix any real gap the matrix reveals (e.g. a resume on a cancelled job must be refused).
- [ ] Step 3: full suite green.

---

### Task 3: Docs

**Files:** Modify `README.md`

- [ ] Step 1: A2A section: skills list, how a caller selects a skill (`message.metadata.skill`), what each exposed role can do under the A2A ceiling, and the at-most-once guarantees with the operation matrix.
- [ ] Step 2: full suite green.
