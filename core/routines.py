"""Jarvis's routines (see core/scheduler.py for how they're run).

Pre-market, every NYSE market day (ET):
  08:00              red-folder news brief: HUD window, spoken, pop-up
  10 min before each release   heads-up: spoken, pop-up (a watcher, checked every tick)
  09:27              QQQ zones on Main's QQQ chart, then the nearest levels and the
                     releases still to come, spoken
Speaking needs the voice to be connected (mic on); otherwise it's the HUD and pop-ups.

Job Scout (core/jobs.py), only when the local jobs.json exists: a background scan every hour on
weekdays 07:00-20:00 ET, else every 3 hours; new matches give a silent pop-up and the Jobs window.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from core import db, jobs, news, tradingview
from core.scheduler import ET, Routine, is_market_day

log = logging.getLogger(__name__)
VOICE_SAY = "http://127.0.0.1:8766/api/say"
HEADS_UP_MINUTES = 10


@dataclass
class RoutineContext:
    board: object | None = None                              # WindowBoard: windows on the HUD
    broadcast: Callable[[dict], Awaitable[None]] | None = None  # events to the page
    token: str | None = None                                 # to make the voice service speak
    conn: object | None = None

    async def say(self, text: str) -> bool:
        """Speak through the voice service, if a client is connected. Never fails the routine."""
        if not self.token:
            return False

        def post():
            req = urllib.request.Request(VOICE_SAY, data=json.dumps({"text": text}).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "X-Jarvis-Token": self.token})
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.load(r).get("spoken", False)

        try:
            return await asyncio.to_thread(post)
        except Exception:
            return False  # voice service down or no one connected

    async def announce(self, title: str, text: str, level: str = "info", speak: str | None = None) -> None:
        spoken = await self.say(speak or text) if speak is not False else False
        if self.broadcast:
            await self.broadcast({"type": "announce", "title": title, "text": text, "level": level, "spoken": spoken,
                                  "say": None if speak is False else (speak or text)})


def _fmt_event(e: dict) -> str:
    extra = ", ".join(x for x in (f"forecast {e['forecast']}" if e["forecast"] else "",
                                  f"previous {e['previous']}" if e["previous"] else "") if x)
    return f"{news.ampm(e['hm'])} {e['title']}" + (f" ({extra})" if extra else "")


def _say_event(e: dict) -> str:
    fc = f", forecast {e['forecast']}" if e["forecast"] else ""
    return f"{e['title']} at {news.spoken_time(e['hm'])}{fc}"


def make_routines(ctx: RoutineContext) -> tuple[list[Routine], list]:
    async def premarket_news() -> dict:
        n = await news.today(fresh=True)
        events = [e for e in n["events"] if not e["holiday"]]
        holidays = [e for e in n["events"] if e["holiday"]]
        if not events:
            msg = "No red-folder news today." + (f" Bank holiday: {holidays[0]['title']}." if holidays else "")
            await ctx.announce("Red-folder news", msg, speak=False)
            return {"summary": msg, **n}
        if ctx.board:
            await ctx.board.show({
                "title": "Red-folder news · today", "subtitle": "high impact, USD · times ET", "size": "small",
                "panels": [{"type": "items", "items": [
                    {"when": news.ampm(e["hm"]), "title": e["title"],
                     "detail": " · ".join(x for x in (f"forecast {e['forecast']}" if e["forecast"] else "",
                                                       f"previous {e['previous']}" if e["previous"] else "") if x)}
                    for e in events]}],
                "note": f"{n['source']} · fetched {n['fetched_at'][11:16]} ET",
            })
        spoken = "Good morning, sir. Red-folder news today: " + "; ".join(_say_event(e) for e in events) + "."
        await ctx.announce("Red-folder news", " · ".join(_fmt_event(e) for e in events), speak=spoken)
        return {"summary": f"{len(events)} release(s): " + " · ".join(_fmt_event(e) for e in events), **n}

    async def premarket_zones() -> dict:
        r = await tradingview.mark_zones()
        near = lambda zs: f"{zs[0]['lo']:.2f} to {zs[0]['hi']:.2f}" if zs else "none"
        nearest = lambda zs: f"{zs[0]['name']} {zs[0]['lo']:.2f}–{zs[0]['hi']:.2f}" if zs else "none"
        later = []
        try:
            later = news.later_today((await news.today())["events"], datetime.now(ET))
        except Exception:
            pass
        text = (f"QQQ {r['price']}: {nearest(r['resistance'])} above, {nearest(r['support'])} below"
                + (f" · red folder later: {', '.join(_fmt_event(e) for e in later)}" if later else ""))
        spoken = (f"Zones are marked, sir. Nearest resistance {near(r['resistance'])}, support {near(r['support'])}."
                  + (" Still to come: " + "; ".join(_say_event(e) for e in later) + "." if later else ""))
        await ctx.announce("QQQ zones", text, speak=spoken)
        return {"summary": text + f" ({r['drawn']} zones on {r.get('layout') or 'the chart'})", **r}

    # ---- heads-up before each release (checked every scheduler tick) ----
    def _alerted_load(day: str) -> list[str]:
        if ctx.conn is None:
            return []
        row = ctx.conn.execute("select value from settings where key = 'news_alerted'").fetchone()
        try:
            d = json.loads(row[0]) if row else {}
        except ValueError:
            d = {}
        return d.get("ids", []) if d.get("date") == day else []

    def _alerted_save(day: str, ids: list[str]) -> None:
        if ctx.conn is not None:
            ctx.conn.execute("insert into settings (key, value) values ('news_alerted', ?) "
                             "on conflict(key) do update set value = excluded.value",
                             (json.dumps({"date": day, "ids": ids}),))

    async def heads_up_watcher(now: datetime) -> None:
        if not is_market_day(now.date()) or not ("07:00" <= now.strftime("%H:%M") <= "17:00"):
            return
        try:
            events = (await news.today(now=now))["events"]
        except Exception:
            return  # the 08:00 brief reports feed trouble
        day = now.date().isoformat()
        alerted = _alerted_load(day)
        for group in news.due_heads_ups(events, alerted, now, HEADS_UP_MINUTES):
            mins = max(1, round((datetime.fromisoformat(group[0]["at"]) - now).total_seconds() / 60))
            text = f"in {mins} min ({news.ampm(group[0]['hm'])} ET): " + " · ".join(_fmt_event(e) for e in group)
            spoken = f"Heads up, sir: {' and '.join(e['title'] for e in group)} in {mins} minutes."
            await ctx.announce("Red-folder news soon", text, level="warn", speak=spoken)
            alerted += [e["id"] for e in group]
            _alerted_save(day, alerted)

    # ---- job scout: a background scan when due (never spoken), and a run-now routine ----
    scout = {"window": None}

    def _job_text(new: list[dict]) -> str:
        names = list(dict.fromkeys(r["company"] for r in new))
        n = len(new)
        return (f"{n} new data engineering job{'s' if n != 1 else ''}: " + ", ".join(names[:3])
                + ("…" if len(names) > 3 else ""))

    async def _show_jobs(now: datetime, settings: dict) -> None:
        if ctx.board is None:
            return
        win = jobs.jobs_window(jobs.matches(ctx.conn), now, province=settings.get("province", ""),
                               status=jobs.status(ctx.conn))
        if scout["window"]:
            win["replace"] = scout["window"]
        scout["window"] = (await ctx.board.show(win)).get("id")

    def _market_open(now: datetime) -> bool:
        t = now.astimezone(ET)
        return is_market_day(t.date()) and "09:30" <= t.strftime("%H:%M") < "16:00"

    async def _scan(now: datetime, settings: dict, always_show: bool, kinds=("boards",), slow_index: int = 0) -> dict:
        if "boards" in kinds:
            jobs.mark_run(ctx.conn, now)  # before the scan, so a restart mid-scan doesn't run it twice
        quiet = not always_show and _market_open(now)  # never interrupt trading: new jobs wait for the close
        result = await jobs.scan(ctx.conn, settings, now, get_json=jobs.get_json, get_text=jobs.get_text,
                                 notify=not quiet, kinds=tuple(kinds), post_json=jobs.post_json,
                                 slow_index=slow_index)
        if quiet:
            return result
        if result["new"]:
            await ctx.announce("New jobs", _job_text(result["new"]), speak=False)
        if result["new"] or always_show:
            await _show_jobs(now, settings)
        return result

    async def job_scout_watcher(now: datetime) -> None:
        running = job_scout_watcher.task
        if ctx.conn is None or (running is not None and not running.done()):
            return
        settings = jobs.load_settings()
        if settings is None:
            return
        kinds = ["boards"] if jobs.due(now, jobs.last_run(ctx.conn)) else []
        # Workday and LinkedIn run once in each of their windows (outside market hours), not hourly
        slow = {k: jobs.slow_due(ctx.conn, k, now, settings.get(k)) for k in ("workday", "linkedin")}
        for k, i in slow.items():
            if i is not None:
                kinds.append(k)
                jobs.mark_slow(ctx.conn, k, now, i)  # before the scan, so a restart doesn't run the window twice
        if not kinds:
            return
        if "boards" in kinds:
            jobs.mark_run(ctx.conn, now)
        # in the background: a scan reads ~45 feeds and must not hold up the scheduler's tick
        job_scout_watcher.task = asyncio.create_task(
            _scan(now, settings, always_show=False, kinds=kinds, slow_index=slow["linkedin"] or 0))

    job_scout_watcher.task = None

    async def job_scout() -> dict:
        running = job_scout_watcher.task
        if running is not None and not running.done():
            result = await running  # a scan already under way: use it rather than start another
            settings = jobs.load_settings() or {}
            await _show_jobs(datetime.now(ET), settings)
        else:
            settings = jobs.load_settings()
            if settings is None:
                return {"summary": f"No job settings: add {jobs.settings_path()} to turn the Job Scout on."}
            result = await _scan(datetime.now(ET), settings, always_show=True)
        failed = f", {len(result['errors'])} feed(s) failed" if result["errors"] else ""
        return {"summary": f"{result['matches']} open matches, {len(result['new'])} new{failed}",
                "errors": result["errors"]}

    routines = [
        Routine(name="premarket_news", title="Red-folder news brief", at="08:00", days="market",
                catch_up_minutes=55, retries=4, retry_minutes=5, run=premarket_news,
                description="Today's high-impact USD releases (ForexFactory) on the HUD, spoken; a heads-up "
                            f"{HEADS_UP_MINUTES} min before each."),
        Routine(name="premarket_zones", title="QQQ zones in TradingView", at="09:27", days="market",
                catch_up_minutes=60, retries=2, retry_minutes=3, run=premarket_zones,
                description="Fresh QQQ 15-min zones on Main's QQQ chart, then the nearest levels and the releases "
                            "still to come, spoken."),
        Routine(name="job_scout", title="Job scout", at="07:00", days="daily", catch_up_minutes=50,
                run=job_scout,
                description="Data engineering internships and co-ops from the public job boards, in the Jobs "
                            "window; never spoken, and held until the close during market hours. Also scans hourly on weekdays "
                            "07:00-20:00 ET, else every 3 h."),
    ]
    return routines, [heads_up_watcher, job_scout_watcher]
