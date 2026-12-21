"""Cron expression parsing, next-run computation, and the durable Scheduler (stdlib only)."""

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import BaseModel

from .config import MisfirePolicy, ScheduleEntry

logger = logging.getLogger(__name__)

_MAX_SEARCH_DAYS = 366 * 4
_ALL_DAYS = frozenset(range(1, 32))
_ALL_WEEKDAYS = frozenset(range(7))


class CronError(ValueError):
    """Malformed cron expression or unsatisfiable schedule."""


class CronSpec(BaseModel):
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]   # 0 = Sunday, as in cron


def _number(text: str, lo: int, hi: int, field: str) -> int:
    if not text.isdigit():
        raise CronError(f"invalid {field} value {text!r}")
    value = int(text)
    if not lo <= value <= hi:
        raise CronError(f"{field} value {value} out of range {lo}-{hi}")
    return value


def _field(expr: str, lo: int, hi: int, field: str) -> frozenset[int]:
    values: set[int] = set()
    for part in expr.split(","):
        if not part:
            raise CronError(f"empty element in {field} field {expr!r}")
        base, sep, step_text = part.partition("/")
        step = 1
        if sep:
            if not step_text.isdigit() or int(step_text) == 0:
                raise CronError(f"invalid step in {field} field {part!r}")
            step = int(step_text)
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            first, _, last = base.partition("-")
            start = _number(first, lo, hi, field)
            end = _number(last, lo, hi, field)
            if start > end:
                raise CronError(f"reversed range in {field} field {part!r}")
        else:
            start = _number(base, lo, hi, field)
            end = hi if sep else start
        values.update(range(start, end + 1, step))
    return frozenset(values)


def parse_cron(expr: str) -> CronSpec:
    parts = expr.split()
    if len(parts) != 5:
        raise CronError(f"expected 5 fields, got {len(parts)}: {expr!r}")
    minute, hour, day, month, weekday = parts
    return CronSpec(
        minutes=_field(minute, 0, 59, "minute"),
        hours=_field(hour, 0, 23, "hour"),
        days=_field(day, 1, 31, "day"),
        months=_field(month, 1, 12, "month"),
        weekdays=_field(weekday, 0, 6, "weekday"),
    )


def _day_matches(spec: CronSpec, day: datetime) -> bool:
    if day.month not in spec.months:
        return False
    day_ok = day.day in spec.days
    weekday_ok = (day.weekday() + 1) % 7 in spec.weekdays
    if spec.days == _ALL_DAYS or spec.weekdays == _ALL_WEEKDAYS:
        return day_ok and weekday_ok
    return day_ok or weekday_ok


def _search(spec: CronSpec, after: datetime, deadline: datetime) -> datetime | None:
    start = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if start > deadline:
        return None
    hours = sorted(spec.hours)
    minutes = sorted(spec.minutes)
    day = start.replace(hour=0, minute=0)
    while day <= deadline:
        if _day_matches(spec, day):
            for hour in hours:
                for minute in minutes:
                    candidate = day.replace(hour=hour, minute=minute)
                    if candidate < start:
                        continue
                    if candidate > deadline:
                        return None
                    return candidate
        day += timedelta(days=1)
    return None


def next_run(spec: CronSpec, after: datetime) -> datetime:
    found = _search(spec, after, after + timedelta(days=_MAX_SEARCH_DAYS))
    if found is None:
        raise CronError(f"no run within {_MAX_SEARCH_DAYS} days after {after.isoformat()}")
    return found


def runs_between(spec: CronSpec, start: datetime, end: datetime, limit: int = 10) -> list[datetime]:
    runs: list[datetime] = []
    cursor = start
    while len(runs) < limit:
        nxt = next_run(spec, cursor)
        if nxt > end:
            break
        runs.append(nxt)
        cursor = nxt
    return runs


Submitter = Callable[[ScheduleEntry, datetime], None]

_MAX_CATCH_UP = 10


def _latest_run(spec: CronSpec, start: datetime, end: datetime) -> datetime | None:
    """Latest run in (start, end], walking past the per-call limit if needed."""
    latest: datetime | None = None
    cursor = start
    while True:
        batch = runs_between(spec, cursor, end, limit=_MAX_CATCH_UP)
        if not batch:
            return latest
        latest = batch[-1]
        if len(batch) < _MAX_CATCH_UP:
            return latest
        cursor = latest


class Scheduler:
    """Ticks schedule entries and tracks last-run state in a JSON file."""

    def __init__(self, entries: list[ScheduleEntry], state_path: Path,
                 submit: Submitter, clock: Callable[[], datetime] = datetime.now) -> None:
        self.entries = entries
        self.state_path = state_path
        self.submit = submit
        self.clock = clock
        self.last_run: dict[str, datetime] = {}

    def load(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.last_run = {}
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text())
                self.last_run = {
                    name: datetime.fromisoformat(value)
                    for name, value in data.get("last_run", {}).items()
                }
            except (ValueError, TypeError, AttributeError) as exc:
                logger.warning("ignoring corrupt scheduler state %s: %s", self.state_path, exc)
                self.last_run = {}
        now = self.clock()
        for entry in self.entries:
            self.last_run.setdefault(entry.name, now)

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"last_run": {name: value.isoformat() for name, value in self.last_run.items()}}
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(self.state_path)

    def tick(self) -> int:
        now = self.clock()
        submitted = 0
        try:
            for entry in self.entries:
                if not entry.enabled:
                    continue
                try:
                    spec = parse_cron(entry.cron)
                    last = self.last_run.get(entry.name, now)
                    chosen: list[datetime] = []
                    if entry.misfire_policy is MisfirePolicy.run_once:
                        latest = _latest_run(spec, last, now)
                        if latest is not None:
                            chosen = [latest]
                    elif entry.misfire_policy is MisfirePolicy.run_all:
                        chosen = runs_between(spec, last, now, limit=_MAX_CATCH_UP)
                except CronError as exc:
                    logger.warning("skipping schedule entry %r: %s", entry.name, exc)
                    continue
                for scheduled_for in chosen:
                    self.submit(entry, scheduled_for)
                    submitted += 1
                self.last_run[entry.name] = max(now, last)
        finally:
            self._save()
        return submitted
