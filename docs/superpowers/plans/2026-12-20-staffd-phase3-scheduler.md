# staffd Phase 3 - Durable Scheduler Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** staffd owns recurring jobs: a `schedule.yaml` of cron entries, a tick loop that submits jobs to the worker pool, persisted last-run state with catch-up/misfire policies - replacing the cos-* systemd timers and CoS launchd schedules.

**Architecture:** `src/staffd/scheduler.py` owns cron parsing (`CronSpec`), due-run computation, and a `Scheduler` class with an injectable clock and job submitter. `config.py` parses `schedule.yaml`. `api.py` starts/stops the scheduler in the FastAPI lifespan and exposes `GET /schedule`. State persists in `state/scheduler.json` (atomic write) so missed runs survive restarts.

**Tech Stack:** Python 3.13, pydantic, threading, datetime, pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-staffd-fleet-architecture-design.md` (section "Scheduler")

## Global Constraints

- Work in `~/xnchSystems/staffd` on the Mac; no git commits (AGENTS.md).
- No new dependencies (stdlib cron math - no croniter).
- Backward compatible: no `schedule.yaml` → no scheduler entries (scheduler idle, API returns empty).
- Misfire policy per entry: `skip` | `run_once` | `run_all` (run_all is bounded - at most 10 missed runs per tick).
- Times are local Mac time; cron fields are standard 5-field (minute hour dom month dow) with `*`, `*/N`, `N`, `N-M`, comma lists.
- The old systemd timers / launchd schedules are NOT disabled by this plan - migration is documented and applied later with approval (they live on node-b/Mac launchd).

---

### Task 1: Schedule config

**Files:**
- Modify: `src/staffd/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:

```python
class MisfirePolicy(StrEnum):
    skip = "skip"
    run_once = "run_once"
    run_all = "run_all"

class ScheduleEntry(BaseModel):
    name: str
    cron: str                          # "30 7 * * *"
    agent: str = "supervisor"           # staffd staff role or opencode agent name
    prompt: str
    enabled: bool = True
    misfire_policy: MisfirePolicy = MisfirePolicy.run_once
    catch_up: bool = True

class SchedulesConfig(BaseModel):
    entries: list[ScheduleEntry] = Field(default_factory=list)
```

- `AppConfig` gains `schedules: SchedulesConfig = Field(default_factory=SchedulesConfig)`; `load_config` reads `schedule.yaml` if present (`schedules: [...]` top-level key or a bare list).

- [ ] **Step 1: Failing tests** (append to `tests/test_config.py`)

```python
def test_schedule_entries_parse_and_default(tmp_path):
    _write_minimal(tmp_path)  # existing helper for staff/models/permissions
    (tmp_path / "schedule.yaml").write_text(
        "schedules:\n"
        "  - {name: morning, cron: '30 7 * * *', prompt: 'briefing'}\n"
        "  - {name: weekly, cron: '0 18 * * 0', prompt: 'review', misfire_policy: skip, enabled: false}\n"
    )
    cfg = load_config(tmp_path)
    assert [e.name for e in cfg.schedules.entries] == ["morning", "weekly"]
    assert cfg.schedules.entries[0].agent == "supervisor"
    assert cfg.schedules.entries[0].misfire_policy.value == "run_once"
    assert cfg.schedules.entries[1].misfire_policy.value == "skip"
    assert cfg.schedules.entries[1].enabled is False


def test_no_schedule_file_is_empty(tmp_path):
    _write_minimal(tmp_path)
    assert load_config(tmp_path).schedules.entries == []
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** in `config.py` (models above; in `load_config`):

```python
    schedule_path = config_dir / "schedule.yaml"
    schedules = SchedulesConfig()
    if schedule_path.exists():
        raw = _load_yaml(schedule_path)
        schedules = SchedulesConfig(**(raw if isinstance(raw, dict) else {"entries": raw}))
```

- [ ] **Step 4: Verify pass.**

---

### Task 2: Cron parsing and next-run math

**Files:**
- Create: `src/staffd/scheduler.py`
- Test: `tests/test_scheduler.py`

**Interfaces:**
- Produces:

```python
class CronError(ValueError): ...

class CronSpec(BaseModel):
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]   # 0 = Sunday, as in cron

def parse_cron(expr: str) -> CronSpec: ...
def next_run(spec: CronSpec, after: datetime) -> datetime: ...
def runs_between(spec: CronSpec, start: datetime, end: datetime, limit: int = 10) -> list[datetime]: ...
```

Field semantics: `*`, `*/N`, `N`, `N-M`, `N-M/S`, comma lists. `next_run` returns the first matching minute strictly after `after` (second=0, microsecond=0), searching at most 4 years ahead (raise `CronError` if impossible, e.g. Feb 31). DOM/DOW combine with cron's OR rule when both are restricted.

- [ ] **Step 1: Failing tests**

```python
from datetime import datetime
import pytest
from staffd.scheduler import CronError, next_run, parse_cron, runs_between


def test_parse_fields_and_stars():
    s = parse_cron("*/15 9-17 1,15 * 1-5")
    assert s.minutes == frozenset({0, 15, 30, 45})
    assert s.hours == frozenset(range(9, 18))
    assert s.days == frozenset({1, 15})
    assert s.weekdays == frozenset({1, 2, 3, 4, 5})


def test_parse_rejects_bad_expr():
    for bad in ("* * *", "60 * * * *", "a b c d e", "* * * * 7"):
        with pytest.raises(CronError):
            parse_cron(bad)


def test_next_run_daily():
    s = parse_cron("30 7 * * *")
    assert next_run(s, datetime(2026, 12, 20, 8, 0)) == datetime(2026, 12, 21, 7, 30)
    assert next_run(s, datetime(2026, 12, 20, 7, 0)) == datetime(2026, 12, 20, 7, 30)


def test_next_run_weekday():
    s = parse_cron("0 18 * * 0")   # Sunday 18:00
    assert next_run(s, datetime(2026, 12, 20, 19, 0)) == datetime(2026, 12, 27, 18, 0)


def test_runs_between_bounded():
    s = parse_cron("0 * * * *")
    runs = runs_between(s, datetime(2026, 12, 19, 22, 30), datetime(2026, 12, 20, 2, 10))
    assert runs == [datetime(2026, 12, 19, 23, 0), datetime(2026, 12, 20, 0, 0),
                    datetime(2026, 12, 20, 1, 0), datetime(2026, 12, 20, 2, 0)]


def test_impossible_date_raises():
    with pytest.raises(CronError):
        next_run(parse_cron("0 0 31 2 *"), datetime(2026, 12, 20))
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** - parse each field via a helper `_field(expr, lo, hi)`; `next_run` iterates minute-wise from `after` rounded up to the next minute (bounded to 60*24*366*4 iterations) checking `_matches`; `runs_between` loops `next_run` until `end` or `limit`.
- [ ] **Step 4: Verify pass.**

---

### Task 3: Scheduler core with persistence

**Files:**
- Modify: `src/staffd/scheduler.py`
- Test: `tests/test_scheduler.py`

**Interfaces:**
- Consumes: `CronSpec`, `next_run`, `runs_between`, `ScheduleEntry`, `JobStore`.
- Produces:

```python
Submitter = Callable[[ScheduleEntry, datetime], None]   # (entry, scheduled_for)

class Scheduler:
    def __init__(self, entries: list[ScheduleEntry], state_path: Path,
                 submit: Submitter, clock: Callable[[], datetime] = datetime.now) -> None: ...
    def load(self) -> None: ...        # read last-run state; seed missing entries to now (no backfill on first start)
    def _save(self) -> None: ...       # atomic write (tmp + replace)
    def tick(self) -> int: ...         # returns number of jobs submitted this tick
```

`tick()`: for each enabled entry, compute `runs_between(spec, last_run[name] or now, now)`; apply the misfire policy (skip → none; run_once → only the latest; run_all → all, capped at 10); call `submit(entry, scheduled_for)` for each chosen run; set `last_run[name] = now`; save.

- [ ] **Step 1: Failing tests**

```python
import json
from staffd.config import ScheduleEntry

NOW = [datetime(2026, 12, 20, 9, 0)]


def _entry(**kw):
    return ScheduleEntry(name="e", cron="0 * * * *", prompt="p", **kw)


def _sched(tmp_path, entries, submitted):
    from staffd.scheduler import Scheduler
    s = Scheduler(entries, tmp_path / "sched.json",
                  submit=lambda e, t: submitted.append((e.name, t)), clock=lambda: NOW[0])
    s.load()
    return s


def test_first_start_seeds_without_backfill(tmp_path):
    got = []
    s = _sched(tmp_path, [_entry()], got)
    assert s.tick() == 0          # seeds at now, nothing due
    NOW[0] = datetime(2026, 12, 20, 10, 0, 5)
    assert s.tick() == 1
    assert got == [("e", datetime(2026, 12, 20, 10, 0))]


def test_misfire_policies(tmp_path):
    for policy, expected in (("skip", 0), ("run_once", 1), ("run_all", 3)):
        got = []
        s = _sched(tmp_path / policy, [_entry(misfire_policy=policy)], got)
        s._last["e"] = datetime(2026, 12, 20, 6, 0)
        assert s.tick() == expected
        assert [t.hour for _, t in got] == {"skip": [], "run_once": [9], "run_all": [7, 8, 9]}[policy]


def test_state_persists_across_instances(tmp_path):
    got = []
    s = _sched(tmp_path, [_entry()], got)
    NOW[0] = datetime(2026, 12, 20, 10, 0, 5)
    s.tick()
    data = json.loads((tmp_path / "sched.json").read_text())
    assert data["last_run"]["e"].startswith("2026-12-20T10:00")


def test_disabled_entries_skipped(tmp_path):
    got = []
    s = _sched(tmp_path, [_entry(enabled=False)], got)
    NOW[0] = datetime(2026, 12, 20, 10, 0, 5)
    assert s.tick() == 0
```

(Careful: `test_misfire_policies` reuses NOW - set NOW[0] back at the start of each loop iteration to `datetime(2026,12,20,9,0)`.)

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** per the interface; state file `{"last_run": {"<name>": "<iso datetime>"}}`.
- [ ] **Step 4: Verify pass.**

---

### Task 4: API integration - lifespan start/stop + GET /schedule

**Files:**
- Modify: `src/staffd/api.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `Scheduler`, `AppConfig.schedules`.
- Produces: the scheduler thread starts in the FastAPI lifespan when there are enabled entries and stops on shutdown; `GET /schedule` returns each entry's name, cron, enabled, and last-run ISO time (or null).

- [ ] **Step 1: Failing test** (in `tests/test_api.py`, using the existing app factory pattern)

```python
def test_schedule_endpoint_lists_entries(app_client):
    resp = app_client.get("/schedule")
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["entries"], list)
```

(Use the file's existing client fixture name; if it is async, await it.)

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** in `api.py`:

```python
    scheduler: Scheduler | None = None
    if any(e.enabled for e in cfg.schedules.entries):
        def _submit(entry: ScheduleEntry, when: datetime) -> None:
            job = store.create(thread_id=f"sched-{entry.name}-{when:%Y%m%d%H%M}",
                               agent=entry.agent, prompt=entry.prompt, origin=f"schedule:{entry.name}")
            pool.submit(job)

        scheduler = Scheduler(cfg.schedules.entries,
                              cfg.staff["ops"].workspace / "state/scheduler.json",
                              submit=_submit)
        scheduler.load()

    @app.get("/schedule", dependencies=[Depends(check_auth)])
    def schedule() -> dict:
        entries = [
            {"name": e.name, "cron": e.cron, "enabled": e.enabled,
             "last_run": scheduler.last_run.get(e.name) if scheduler else None}
            for e in cfg.schedules.entries
        ]
        return {"entries": entries}
```

and in the lifespan startup: start a daemon thread running `while not stop.is_set(): scheduler.tick(); stop.wait(30)`; shutdown sets the event and joins (timeout 5 s).

- [ ] **Step 4: Full suite green.**

---

### Task 5: Real schedule.yaml + migration docs

**Files:**
- Create: `config/schedule.yaml`
- Modify: `README.md`

- [ ] **Step 1:** Mirror today's recurring CoS work (all disabled=false but `enabled: true` only where the user has confirmed; default to `enabled: false` until the old timers are retired with approval):

```yaml
schedules:
  - {name: morning-briefing, cron: "30 7 * * *", agent: chief-of-staff, prompt: "Run the daily briefing workflow from the chief-of-staff skill. Write it to briefings/ and update the journal.", misfire_policy: run_once, enabled: false}
  - {name: inbox-scan, cron: "30 12 * * *", agent: chief-of-staff, prompt: "Run the inbox triage workflow.", misfire_policy: run_once, enabled: false}
  - {name: weekly-review, cron: "0 18 * * 0", agent: chief-of-staff, prompt: "Run the weekly review workflow.", misfire_policy: skip, enabled: false}
  - {name: session-consolidate, cron: "0 */9 * * *", agent: chief-of-staff, prompt: "Consolidate recent opencode sessions into the session digest.", misfire_policy: run_once, enabled: false}
```

- [ ] **Step 2:** Load-check: `python3 -c "from pathlib import Path; from staffd.config import load_config; print(len(load_config(Path('config')).schedules.entries))"` → 4.
- [ ] **Step 3:** README "Scheduler" section: schedule.yaml format, misfire policies, state file, how to migrate a launchd/systemd timer (disable the old unit only after the entry is enabled and verified), and the catch-up caveat after Mac sleep.
- [ ] **Step 4:** Full suite green.
