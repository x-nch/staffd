"""Cron parsing and next-run math: field forms, invalid expressions, OR rule, bounded search."""
import json
from datetime import datetime

import pytest

from staffd.config import ScheduleEntry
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


def test_parse_ranges_steps_and_lists():
    s = parse_cron("10-20/5 0,12 1-3 * *")
    assert s.minutes == frozenset({10, 15, 20})
    assert s.hours == frozenset({0, 12})
    assert s.days == frozenset({1, 2, 3})


def test_parse_rejects_reversed_range_and_bad_step():
    for bad in ("10-5 * * * *", "*/0 * * * *", "1-2-3 * * * *", "*/a * * * *"):
        with pytest.raises(CronError):
            parse_cron(bad)


def test_next_run_daily():
    s = parse_cron("30 7 * * *")
    assert next_run(s, datetime(2026, 12, 20, 8, 0)) == datetime(2026, 12, 21, 7, 30)
    assert next_run(s, datetime(2026, 12, 20, 7, 0)) == datetime(2026, 12, 20, 7, 30)


def test_next_run_strictly_after():
    s = parse_cron("30 7 * * *")
    assert next_run(s, datetime(2026, 12, 20, 7, 30)) == datetime(2026, 12, 21, 7, 30)
    assert next_run(s, datetime(2026, 12, 20, 7, 29, 59)) == datetime(2026, 12, 20, 7, 30)


def test_next_run_weekday():
    s = parse_cron("0 18 * * 0")   # Sunday 18:00
    assert next_run(s, datetime(2026, 12, 20, 19, 0)) == datetime(2026, 12, 27, 18, 0)


def test_dom_dow_or_rule():
    s = parse_cron("0 0 13 * 5")   # the 13th OR any Friday
    assert next_run(s, datetime(2026, 12, 20, 12, 0)) == datetime(2026, 12, 25)  # Friday wins
    assert next_run(s, datetime(2027, 1, 10)) == datetime(2027, 1, 13)          # 13th wins


def test_runs_between_bounded():
    s = parse_cron("0 * * * *")
    runs = runs_between(s, datetime(2026, 12, 19, 22, 30), datetime(2026, 12, 20, 2, 10))
    assert runs == [datetime(2026, 12, 19, 23, 0), datetime(2026, 12, 20, 0, 0),
                    datetime(2026, 12, 20, 1, 0), datetime(2026, 12, 20, 2, 0)]


def test_runs_between_respects_limit():
    s = parse_cron("0 * * * *")
    runs = runs_between(s, datetime(2026, 12, 20, 0, 0), datetime(2026, 12, 21, 0, 0), limit=3)
    assert runs == [datetime(2026, 12, 20, 1, 0), datetime(2026, 12, 20, 2, 0),
                    datetime(2026, 12, 20, 3, 0)]


def test_impossible_date_raises():
    with pytest.raises(CronError):
        next_run(parse_cron("0 0 31 2 *"), datetime(2026, 12, 20))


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
    NOW[0] = datetime(2026, 12, 20, 9, 0)
    got = []
    s = _sched(tmp_path, [_entry()], got)
    assert s.tick() == 0          # seeds at now, nothing due
    NOW[0] = datetime(2026, 12, 20, 10, 0, 5)
    assert s.tick() == 1
    assert got == [("e", datetime(2026, 12, 20, 10, 0))]


def test_misfire_policies(tmp_path):
    for policy, expected in (("skip", 0), ("run_once", 1), ("run_all", 3)):
        NOW[0] = datetime(2026, 12, 20, 9, 0)
        got = []
        s = _sched(tmp_path / policy, [_entry(misfire_policy=policy)], got)
        s.last_run["e"] = datetime(2026, 12, 20, 6, 0)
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


def test_backwards_clock_does_not_resubmit(tmp_path):
    NOW[0] = datetime(2026, 12, 20, 9, 0)
    got = []
    s = _sched(tmp_path, [_entry()], got)
    NOW[0] = datetime(2026, 12, 20, 10, 0, 5)
    assert s.tick() == 1
    NOW[0] = datetime(2026, 12, 20, 9, 0)   # clock regression
    assert s.tick() == 0
    assert s.last_run["e"] == datetime(2026, 12, 20, 10, 0, 5)
    NOW[0] = datetime(2026, 12, 20, 10, 0, 30)
    assert s.tick() == 0
    assert got == [("e", datetime(2026, 12, 20, 10, 0))]


def test_run_once_picks_latest_when_truncated(tmp_path):
    NOW[0] = datetime(2026, 12, 20, 9, 0)
    got = []
    s = _sched(tmp_path, [_entry(misfire_policy="run_once")], got)
    s.last_run["e"] = datetime(2026, 12, 19, 20, 0)   # 13 hourly runs missed
    assert s.tick() == 1
    assert got == [("e", datetime(2026, 12, 20, 9, 0))]


def test_bad_cron_does_not_abort_tick(tmp_path):
    NOW[0] = datetime(2026, 12, 20, 9, 0)
    got = []
    bad = ScheduleEntry(name="bad", cron="not a cron", prompt="p")
    s = _sched(tmp_path, [bad, _entry()], got)
    s.last_run["e"] = datetime(2026, 12, 20, 8, 0)
    assert s.tick() == 1
    assert [name for name, _ in got] == ["e"]


def test_impossible_cron_does_not_abort_tick_or_lose_state(tmp_path):
    NOW[0] = datetime(2026, 12, 20, 9, 0)
    got = []
    impossible = ScheduleEntry(name="impossible", cron="0 0 31 2 *", prompt="p")
    s = _sched(tmp_path, [impossible, _entry()], got)
    s.last_run["e"] = datetime(2026, 12, 20, 8, 0)
    assert s.tick() == 1
    assert [name for name, _ in got] == ["e"]
    data = json.loads((tmp_path / "sched.json").read_text())
    assert data["last_run"]["e"].startswith("2026-12-20T09:00")


@pytest.mark.parametrize("payload", ["{not json", '{"last_run": {"e": "not-a-date"}}'])
def test_corrupt_state_reseeds(tmp_path, payload):
    NOW[0] = datetime(2026, 12, 20, 9, 0)
    (tmp_path / "sched.json").write_text(payload)
    got = []
    s = _sched(tmp_path, [_entry()], got)
    assert s.last_run["e"] == NOW[0]
    assert s.tick() == 0


def test_restart_reads_persisted_state(tmp_path):
    NOW[0] = datetime(2026, 12, 20, 9, 0)
    s = _sched(tmp_path, [_entry()], [])
    NOW[0] = datetime(2026, 12, 20, 10, 0, 5)
    assert s.tick() == 1
    got = []
    s2 = _sched(tmp_path, [_entry()], got)   # fresh instance, same state file
    assert s2.last_run["e"] == datetime(2026, 12, 20, 10, 0, 5)
    NOW[0] = datetime(2026, 12, 20, 10, 30)
    assert s2.tick() == 0                      # 10:00 already delivered
    NOW[0] = datetime(2026, 12, 20, 11, 0, 5)
    assert s2.tick() == 1
    assert got == [("e", datetime(2026, 12, 20, 11, 0))]
