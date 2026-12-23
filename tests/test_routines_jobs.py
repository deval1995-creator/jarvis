"""The Job Scout in the scheduler: a background scan when due, a silent pop-up, the Jobs window."""
import asyncio
from datetime import datetime

from core import db, jobs, routines
from core.scheduler import ET
from tests.test_jobs import SETTINGS, fake_get_json, no_text


class FakeBoard:
    def __init__(self):
        self.shown = []

    async def show(self, w):
        self.shown.append(w)
        return {"id": f"w{len(self.shown)}", **w}


def make(tmp_path, monkeypatch, settings=SETTINGS):
    sent, said = [], []

    async def broadcast(e):
        sent.append(e)

    async def say(text):
        said.append(text)
        return True

    monkeypatch.setattr(jobs, "load_settings", lambda path=None: settings)
    monkeypatch.setattr(jobs, "get_json", fake_get_json())
    monkeypatch.setattr(jobs, "get_text", no_text)
    ctx = routines.RoutineContext(board=FakeBoard(), broadcast=broadcast, conn=db.connect(tmp_path / "j.db"))
    ctx.say = say
    rs, watchers = routines.make_routines(ctx)
    return ctx, {r.name: r for r in rs}, watchers[-1], sent, said


async def tick(watch, now):
    await watch(now)
    if watch.task is not None:
        await watch.task


def test_watcher_scans_once_per_slot_and_never_speaks(tmp_path, monkeypatch):
    ctx, _, watch, sent, said = make(tmp_path, monkeypatch)
    now = datetime(2026, 12, 21, 9, 5, tzinfo=ET)
    asyncio.run(tick(watch, now))
    assert said == []
    assert [(e["title"], e["spoken"], e["say"]) for e in sent] == [("New jobs", False, None)]
    assert sent[0]["text"].startswith("3 new data engineering jobs: ")
    assert len(ctx.board.shown) == 1 and ctx.board.shown[0]["title"] == "Jobs · data engineering"
    watch.task = None
    asyncio.run(tick(watch, datetime(2026, 12, 21, 9, 40, tzinfo=ET)))  # same hour: nothing
    assert watch.task is None and len(sent) == 1


def test_a_restart_does_not_rerun_the_hour(tmp_path, monkeypatch):
    ctx, _, watch, sent, _ = make(tmp_path, monkeypatch)
    asyncio.run(tick(watch, datetime(2026, 12, 21, 9, 5, tzinfo=ET)))
    _, _, watch2, _, _ = make(tmp_path, monkeypatch)  # same database, new Core
    asyncio.run(tick(watch2, datetime(2026, 12, 21, 9, 30, tzinfo=ET)))
    assert watch2.task is None


def test_no_settings_means_no_scan(tmp_path, monkeypatch):
    _, _, watch, sent, _ = make(tmp_path, monkeypatch, settings=None)
    asyncio.run(tick(watch, datetime(2026, 12, 21, 9, 5, tzinfo=ET)))
    assert watch.task is None and sent == []


def test_a_scan_with_nothing_new_is_silent(tmp_path, monkeypatch):
    ctx, _, watch, sent, _ = make(tmp_path, monkeypatch)
    asyncio.run(tick(watch, datetime(2026, 12, 21, 9, 5, tzinfo=ET)))
    asyncio.run(tick(watch, datetime(2026, 12, 21, 10, 5, tzinfo=ET)))
    assert len(sent) == 1 and len(ctx.board.shown) == 1


def test_run_now_always_shows_the_window(tmp_path, monkeypatch):
    ctx, rs, _, sent, _ = make(tmp_path, monkeypatch)
    r = rs["job_scout"]
    assert (r.at, r.days, r.catch_up_minutes) == ("07:00", "daily", 50)
    first = asyncio.run(r.run())
    assert first["summary"] == "3 open matches, 3 new"
    again = asyncio.run(r.run())
    assert again["summary"] == "3 open matches, 0 new"
    assert len(ctx.board.shown) == 2
    assert len([e for e in sent if e["title"] == "New jobs"]) == 1


def test_pop_ups_wait_until_the_market_closes(tmp_path, monkeypatch):
    ctx, _, watch, sent, said = make(tmp_path, monkeypatch)
    asyncio.run(tick(watch, datetime(2026, 12, 21, 10, 5, tzinfo=ET)))  # Monday, market open
    assert sent == [] and ctx.board.shown == []
    watch.task = None
    asyncio.run(tick(watch, datetime(2026, 12, 21, 16, 5, tzinfo=ET)))  # after the close
    assert len(sent) == 1 and sent[0]["text"].startswith("3 new data engineering jobs: ")
    assert len(ctx.board.shown) == 1 and said == []


def test_the_watcher_runs_workday_and_linkedin_in_their_windows(tmp_path, monkeypatch):
    windows = [["07:30", "09:00"], ["16:30", "18:00"]]
    settings = {**SETTINGS, "workday": {"boards": [], "windows": windows},
                "linkedin": {"searches": ["a", "b"], "windows": windows, "weekdays_only": True}}
    ctx, _, watch, _, _ = make(tmp_path, monkeypatch, settings=settings)
    calls = []

    async def scan(conn, s, now, **kw):
        calls.append((now.strftime("%H:%M"), tuple(kw.get("kinds")), kw.get("slow_index")))
        return {"new": [], "errors": {}, "matches": 0}

    monkeypatch.setattr(jobs, "scan", scan)
    day = datetime(2026, 12, 21, 7, 0, tzinfo=ET)  # Monday
    asyncio.run(tick(watch, day))  # the hourly scan; neither window is open yet
    starts = {jobs.slow_start(day, k, i, w) for k in ("workday", "linkedin") for i, w in enumerate(windows)}
    for t in sorted(starts):
        asyncio.run(tick(watch, t))
        asyncio.run(tick(watch, t + jobs.timedelta(minutes=1)))  # once per window
    kinds = [k for _, k, _ in calls]
    assert kinds[0] == ("boards",)
    assert sum("workday" in k for k in kinds) == 2 and sum("linkedin" in k for k in kinds) == 2
    li = [i for _, k, i in calls if "linkedin" in k]
    assert li[-1] == 1  # the afternoon window uses the second search
