"""The Job Scout: stores postings from the public feeds, finds duplicates and runs a scan.

What is wanted lives only in the local jobs.json (settings_path()); with no jobs.json the Scout
does nothing. Rules are in core/jobs_rules.py, feeds in core/jobs_sources.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.jobs_rules import Rules, judge, title_ok
from core.jobs_sources import feeds, get_json, get_text
from core.scheduler import ET

log = logging.getLogger("jarvis.jobs")

MAX_PAGES = 10  # page fetches per scan, for postings whose feed gave no description
STATUS_KEY = "job_scout_status"
COMPANY_NOISE = {"inc", "ltd", "limited", "llc", "corp", "corporation", "co", "company", "group", "holdings",
                 "technologies", "canada", "usa"}
TITLE_NOISE = {"intern", "interns", "internship", "co", "op", "coop", "work", "term", "student", "summer", "winter",
               "fall", "spring", "autumn", "remote", "hybrid", "months", "month"}
FIELDS = ("source", "company", "title", "location", "url", "description", "terms", "internship", "posted_at")


def settings_path() -> Path:
    base = os.environ.get("JARVIS_DATA_DIR") or os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home())), "Jarvis")
    return Path(base) / "jobs.json"


def load_settings(path: Path | None = None) -> dict | None:
    path = path or settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.warning("job scout: can't read %s: %s", path, e)
        return None
    return data if isinstance(data, dict) else None


class _tx:
    """One transaction: a scan writes thousands of rows, and one commit per row held the event loop for a minute."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.outer = self.conn.in_transaction
        if not self.outer:
            self.conn.execute("begin")
        return self.conn

    def __exit__(self, kind, *_):
        if not self.outer:
            self.conn.execute("rollback" if kind else "commit")
        return False


def save_batch(conn: sqlite3.Connection, jobs: list[dict], scope: str, now: str) -> list[str]:
    """Upsert one feed's postings; that feed's postings no longer listed are marked closed."""
    new = []
    with _tx(conn):
        for j in jobs:
            row = conn.execute("select description from jobs where id = ?", (j["id"],)).fetchone()
            values = {**{k: j.get(k) for k in FIELDS}, "terms": json.dumps(j.get("terms") or []),
                      "internship": int(bool(j.get("internship"))), "open": int(bool(j.get("open", True)))}
            if row is None:
                conn.execute(
                    f"insert into jobs (id, {', '.join(FIELDS)}, open, first_seen, last_seen) "
                    f"values (?, {', '.join('?' * len(FIELDS))}, ?, ?, ?)",
                    (j["id"], *[values[k] for k in FIELDS], values["open"], now, now))
                new.append(j["id"])
            else:
                if values["description"] is None:
                    values["description"] = row["description"]  # keep a page fetched earlier
                conn.execute(
                    f"update jobs set {', '.join(f'{k} = ?' for k in FIELDS)}, open = ?, last_seen = ? where id = ?",
                    (*[values[k] for k in FIELDS], values["open"], now, j["id"]))
        # this feed's rows not in this batch are no longer listed (no per-id parameters: the list is long)
        conn.execute("update jobs set open = 0 where id like ? escape '\\' and open = 1 and last_seen != ?",
                     (scope.replace("_", "\\_").replace("%", "\\%") + "%", now))
    return new


def _words(s: str | None, noise: set[str]) -> str:
    return " ".join(w for w in re.findall(r"[a-z0-9]+", (s or "").lower())
                    if w not in noise and not re.fullmatch(r"20\d\d", w))


def _cities(location: str | None) -> set[str]:
    return {p.split(",")[0].strip().lower() for p in re.split(r";|\||•| / ", location or "") if p.strip()}


def _same_term(a: str | None, b: str | None) -> bool:
    unknown = (None, "", "not stated")
    return a in unknown or b in unknown or a == b


def dedupe(conn: sqlite3.Connection) -> int:
    """Mark copies of the same open posting: same company, title words and term, and a shared city.

    The copy kept is a match over a non-match, then a board's over the SimplifyJobs list's, then the first
    found. Copies share their announcement, so one closing doesn't bring the other back as "new".
    """
    rows = conn.execute("select id, source, company, title, location, first_seen, match, term, notified_at "
                        "from jobs where open = 1").fetchall()
    rows = sorted(rows, key=lambda r: (-(r["match"] or 0), r["source"] == "simplify", r["first_seen"], r["id"]))
    kept: dict[tuple[str, str], list[dict]] = {}
    marked = 0
    with _tx(conn):
        conn.execute("update jobs set dupe_of = null where open = 1")
        for r in rows:
            key = (_words(r["company"], COMPANY_NOISE), _words(r["title"], TITLE_NOISE))
            cities = _cities(r["location"])
            group = next((g for g in kept.get(key, []) if g["cities"] & cities and _same_term(g["term"], r["term"])),
                         None)
            if group is None:
                kept.setdefault(key, []).append({"id": r["id"], "cities": cities, "term": r["term"],
                                                 "members": [r]})
                continue
            group["members"].append(r)
            conn.execute("update jobs set dupe_of = ? where id = ?", (group["id"], r["id"]))
            marked += 1
        for groups in kept.values():
            for g in groups:
                said = sorted(m["notified_at"] for m in g["members"] if m["notified_at"])
                if said and len(g["members"]) > 1:
                    conn.execute(f"update jobs set notified_at = ? where notified_at is null and id in "
                                 f"({','.join('?' * len(g['members']))})", (said[0], *[m["id"] for m in g["members"]]))
    return marked


def _job(row: sqlite3.Row) -> dict:
    j = dict(row)
    j["terms"] = json.loads(j.get("terms") or "[]")
    return j


def _judge_all(conn: sqlite3.Connection, r: Rules, now: datetime) -> None:
    with _tx(conn):
        conn.execute("update jobs set match = 0, why = 'closed' where open = 0")
        for row in conn.execute("select * from jobs where open = 1").fetchall():
            v = judge(_job(row), r, now)
            conn.execute("update jobs set match = ?, why = ?, term = ?, term_said = ?, place = ?, place_said = ? "
                         "where id = ?", (int(v["match"]), v["why"], v["term"], v["term_said"], v["place"],
                                          v["place_said"], row["id"]))


async def scan(conn: sqlite3.Connection, settings: dict, now: datetime, get_json=get_json, get_text=get_text,
               notify: bool = True) -> dict:
    """Read every feed, store, judge, find duplicates; returns the matches not yet announced.

    With notify=False (market hours) they stay unannounced and come back in a later scan's "new".
    """
    rules = Rules.from_settings(settings)
    stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    errors: dict[str, str] = {}
    for feed in feeds(settings.get("sources") or {}):
        try:
            body = await asyncio.to_thread(get_json, feed["url"])
            found = [j for j in feed["parse"](body) if title_ok(j["title"], rules, bool(j.get("internship")))]
            save_batch(conn, found, feed["scope"], stamp)
        except Exception as e:  # one feed down never stops the others
            errors[feed["name"]] = f"{type(e).__name__}: {e}"[:200]
            log.warning("job scout: %s failed: %s", feed["name"], errors[feed["name"]])
    _judge_all(conn, rules, now)
    dedupe(conn)
    fetched = 0
    for row in conn.execute("select * from jobs where open = 1 and dupe_of is null and description is null "
                            "and match = 1 and (term = 'not stated' or place = 'location unclear') "
                            "order by first_seen desc").fetchall():
        if fetched >= MAX_PAGES:
            break
        fetched += 1
        try:
            text = await asyncio.to_thread(get_text, row["url"])
        except Exception as e:
            log.info("job scout: page %s failed: %s", row["url"], e)
            text = ""  # stored as tried, so a dead page doesn't take a slot every scan
        conn.execute("update jobs set description = ? where id = ?", (text or "", row["id"]))
    if fetched:
        _judge_all(conn, rules, now)
        dedupe(conn)
    new = [dict(r) for r in conn.execute(
        "select * from jobs where match = 1 and open = 1 and dupe_of is null and notified_at is null "
        "order by first_seen desc, id").fetchall()]
    if new and notify:
        ids = [r["id"] for r in new]
        marks = ",".join("?" * len(ids))
        conn.execute(f"update jobs set notified_at = ? where id in ({marks}) or dupe_of in ({marks})",
                     (stamp, *ids, *ids))
    count = conn.execute("select count(*) from jobs where match = 1 and open = 1 and dupe_of is null").fetchone()[0]
    conn.execute("insert into settings (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
                 (STATUS_KEY, json.dumps({"at": stamp, "errors": errors, "matches": count})))
    return {"new": new, "errors": errors, "matches": count}


def status(conn: sqlite3.Connection) -> dict:
    row = conn.execute("select value from settings where key = ?", (STATUS_KEY,)).fetchone()
    try:
        return json.loads(row[0]) if row else {"at": None, "errors": {}, "matches": 0}
    except ValueError:
        return {"at": None, "errors": {}, "matches": 0}


def matches(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    rows = conn.execute("select id, source, company, title, location, url, term, term_said, place, place_said, "
                        "posted_at, first_seen from jobs where match = 1 and open = 1 and dupe_of is null "
                        "order by first_seen desc, id limit ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


# ---- schedule and the Jobs window ----

LAST_KEY = "job_scout_last"


def _slot(t: datetime) -> tuple:
    """Weekdays 07:00-20:59 ET: each clock hour. Otherwise: 3-hour blocks (00, 03, 06, ...)."""
    t = t.astimezone(ET)
    if t.weekday() < 5 and 7 <= t.hour <= 20:
        return (t.date(), t.hour)
    return (t.date(), t.hour // 3 * 3)


def due(now: datetime, last_run: str | None) -> bool:
    if not last_run:
        return True
    try:
        last = datetime.fromisoformat(last_run)
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return _slot(now) != _slot(last)


def last_run(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("select value from settings where key = ?", (LAST_KEY,)).fetchone()
    return row[0] if row else None


def mark_run(conn: sqlite3.Connection, now: datetime) -> None:
    conn.execute("insert into settings (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
                 (LAST_KEY, now.astimezone(timezone.utc).isoformat(timespec="seconds")))


def _seen(s: str | None) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def jobs_window(rows: list[dict], now: datetime, province: str = "", status: dict | None = None) -> dict:
    items = []
    for r in rows:
        seen = _seen(r.get("first_seen"))
        if seen and now - seen < timedelta(hours=24):
            when = "new"
        elif seen:
            et = seen.astimezone(ET)
            when = f"{et:%b} {et.day}"
        else:
            when = ""
        where = r.get("location") or "location not given"
        if r.get("place") == "location unclear":
            where += " (location unclear)"
        said = (r.get("term_said") or "")[:60]
        term = "term not stated" if r.get("term") in (None, "", "not stated") else (
            f"{r['term']} ({said})" if said else r["term"])
        items.append({"when": when, "title": f"{r.get('company')} · {r.get('title')}",
                      "detail": " · ".join([where, term, r.get("source") or ""]), "url": r.get("url") or ""})
    win = {"title": "Jobs · data engineering", "size": "medium",
           "subtitle": (f"{len(rows)} open" + (f" in {province}" if province else "")) if rows else "No open matches yet",
           "panels": [{"type": "items", "items": items}] if items else [{"type": "text", "text": "Nothing yet."}]}
    if status and status.get("at"):
        at = _seen(status["at"]).astimezone(ET)
        failed = len(status.get("errors") or {})
        win["note"] = f"last scan {at:%H:%M} ET" + (f" · {failed} feed{'s' if failed != 1 else ''} failed" if failed else "")
    return win
