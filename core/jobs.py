"""The Job Scout: stores postings from the public feeds, finds duplicates and runs a scan.

What is wanted lives only in the local jobs.json (settings_path()); with no jobs.json the Scout
does nothing. Rules are in core/jobs_rules.py, feeds in core/jobs_sources.py.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import jobs_linkedin
from core.jobs_rules import Rules, judge, title_ok
from core.jobs_sources import feeds, get_json, get_text, post_json
from core.jobs_workday import read_workday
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


def save_batch(conn: sqlite3.Connection, jobs: list[dict], scope: str | None, now: str) -> list[str]:
    """Upsert one feed's postings; that feed's postings no longer listed are marked closed.

    scope=None (LinkedIn: a search shows one page, not the whole list) closes nothing."""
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
        if scope is not None:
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


async def _read_slow(conn: sqlite3.Connection, settings: dict, kinds, rules: Rules, now: datetime, stamp: str,
                     get_json, post_json, linkedin, slow_index: int, pause) -> dict[str, str]:
    """Workday and LinkedIn, when the watcher says their window is due. Returns their errors."""
    errors: dict[str, str] = {}
    if "workday" in kinds:
        wd = settings.get("workday") or {}
        for board in wd.get("boards") or []:
            name = f"workday:{board.get('tenant')}"
            try:
                found = await read_workday(board, wd.get("search") or WORKDAY_SEARCH, rules, now, post_json, get_json,
                                           pause, float(wd.get("pause_seconds", 6)))
                save_batch(conn, found, f"{name}:", stamp)
            except Exception as e:  # one employer down never stops the others
                errors[name] = f"{type(e).__name__}: {e}"[:200]
                log.warning("job scout: %s failed: %s", name, errors[name])
    if "linkedin" in kinds:
        li = settings.get("linkedin") or {}
        described = {r[0] for r in conn.execute(
            "select id from jobs where source = 'linkedin' and description is not null")}
        budget = max(0, int(li.get("details_per_day", 8)) - details_used(conn, now))

        async def run() -> tuple[list[dict], int]:
            async with (linkedin or jobs_linkedin.session)(li) as call:
                return await jobs_linkedin.read_linkedin(li, slow_index, rules, now, call, described, budget, pause)
        try:
            found, used = await asyncio.wait_for(run(), timeout=float(li.get("timeout_seconds", 600)))
            save_batch(conn, found, None, stamp)
            _add_details(conn, now, used)
        except jobs_linkedin.Blocked as e:
            errors["linkedin"] = str(e)[:200]
            block_slow(conn, "linkedin", now, errors["linkedin"])
            log.warning("job scout: LinkedIn stopped for today: %s", e)
        except Exception as e:
            errors["linkedin"] = f"{type(e).__name__}: {e}"[:200]
            log.warning("job scout: LinkedIn failed: %s", errors["linkedin"])
        cutoff = (now - timedelta(days=int(li.get("keep_days", 14)))).astimezone(timezone.utc).isoformat(timespec="seconds")
        conn.execute("update jobs set open = 0 where source = 'linkedin' and open = 1 and last_seen < ?", (cutoff,))
    for kind in ("workday", "linkedin"):
        if kind in kinds:
            st = _slow_state(conn, kind)
            st["errors"] = {k: v for k, v in errors.items() if k.split(":")[0] == kind}
            st["errors_on"] = now.astimezone(ET).date().isoformat()
            _put(conn, SLOW_KEY + kind, st)
    return errors


async def scan(conn: sqlite3.Connection, settings: dict, now: datetime, get_json=get_json, get_text=get_text,
               notify: bool = True, kinds=("boards",), post_json=post_json, linkedin=None, slow_index: int = 0,
               pause=asyncio.sleep) -> dict:
    """Read the feeds named by kinds ("boards", "workday", "linkedin"), store, judge, find duplicates;
    returns the matches not yet announced.

    With notify=False (market hours) they stay unannounced and come back in a later scan's "new".
    """
    rules = Rules.from_settings(settings)
    stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    errors: dict[str, str] = {}
    for feed in feeds(settings.get("sources") or {}) if "boards" in kinds else []:
        try:
            body = await asyncio.to_thread(get_json, feed["url"])
            found = [j for j in feed["parse"](body) if title_ok(j["title"], rules, bool(j.get("internship")))]
            save_batch(conn, found, feed["scope"], stamp)
        except Exception as e:  # one feed down never stops the others
            errors[feed["name"]] = f"{type(e).__name__}: {e}"[:200]
            log.warning("job scout: %s failed: %s", feed["name"], errors[feed["name"]])
    errors.update(await _read_slow(conn, settings, kinds, rules, now, stamp, get_json, post_json, linkedin,
                                   slow_index, pause))
    _judge_all(conn, rules, now)
    dedupe(conn)
    fetched = 0
    # LinkedIn and Workday pages are never fetched here: Workday gave its details, LinkedIn needs the session
    for row in conn.execute("select * from jobs where open = 1 and dupe_of is null and description is null "
                            "and match = 1 and (term = 'not stated' or place = 'location unclear') "
                            "and source not in ('linkedin', 'workday') order by first_seen desc").fetchall():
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
    shown = dict(errors)
    today = now.astimezone(ET).date().isoformat()
    for kind in ("workday", "linkedin"):  # a slow source's failure today stays on show until it next runs
        st = _slow_state(conn, kind)
        if kind not in kinds and st.get("errors_on") == today:
            for k, v in (st.get("errors") or {}).items():
                shown.setdefault(k, v)
    conn.execute("insert into settings (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
                 (STATUS_KEY, json.dumps({"at": stamp, "errors": shown, "matches": count})))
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


# ---------- the slow sources (Workday, LinkedIn): once per window, at a time that changes daily ----------
SLOW_KEY = "job_scout_slow:"
DETAILS_KEY = "job_scout_linkedin_details"
WINDOWS = [["07:30", "09:00"], ["16:30", "18:00"]]  # outside market hours: never load the PC mid-trade
WORKDAY_SEARCH = ["data engineer", "data engineering", "ETL", "data pipeline", "data platform"]


def _get(conn: sqlite3.Connection, key: str) -> dict:
    row = conn.execute("select value from settings where key = ?", (key,)).fetchone()
    try:
        v = json.loads(row[0]) if row else {}
    except ValueError:
        v = {}
    return v if isinstance(v, dict) else {}


def _put(conn: sqlite3.Connection, key: str, value: dict) -> None:
    conn.execute("insert into settings (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
                 (key, json.dumps(value)))


def _slow_state(conn: sqlite3.Connection, kind: str) -> dict:
    return _get(conn, SLOW_KEY + kind)


def _hm(day: datetime, hm: str) -> datetime:
    h, m = (int(x) for x in str(hm).split(":"))
    return day.replace(hour=h, minute=m, second=0, microsecond=0)


def slow_start(now: datetime, kind: str, index: int, window) -> datetime:
    """The day's run time inside the window: fixed for that day, different from day to day."""
    t = now.astimezone(ET)
    start, end = _hm(t, window[0]), _hm(t, window[1])
    span = max(1, int((end - start).total_seconds() // 60) - 5)  # at least 5 minutes before the window shuts
    seed = hashlib.sha256(f"{t.date()}|{kind}|{index}".encode()).digest()
    return start + timedelta(minutes=int.from_bytes(seed[:4], "big") % span)


def slow_due(conn: sqlite3.Connection, kind: str, now: datetime, cfg: dict | None) -> int | None:
    """The window (0, 1 ...) whose run is due now, or None. A window missed (PC asleep) is not made up."""
    if not cfg or cfg.get("enabled", True) is False:
        return None
    t = now.astimezone(ET)
    if cfg.get("weekdays_only") and t.weekday() >= 5:
        return None
    st = _slow_state(conn, kind)
    if st.get("blocked") == t.date().isoformat():
        return None
    for i, w in enumerate(cfg.get("windows") or WINDOWS):
        if slow_start(t, kind, i, w) <= t < _hm(t, w[1]) and st.get("done") != f"{t.date()}#{i}":
            return i
    return None


def mark_slow(conn: sqlite3.Connection, kind: str, now: datetime, index: int) -> None:
    st = _slow_state(conn, kind)
    st["done"] = f"{now.astimezone(ET).date()}#{index}"
    _put(conn, SLOW_KEY + kind, st)


def block_slow(conn: sqlite3.Connection, kind: str, now: datetime, why: str) -> None:
    st = _slow_state(conn, kind)
    st.update(blocked=now.astimezone(ET).date().isoformat(), why=why)
    _put(conn, SLOW_KEY + kind, st)


def details_used(conn: sqlite3.Connection, now: datetime) -> int:
    d = _get(conn, DETAILS_KEY)
    return int(d.get("n") or 0) if d.get("date") == now.astimezone(ET).date().isoformat() else 0


def _add_details(conn: sqlite3.Connection, now: datetime, used: int) -> None:
    _put(conn, DETAILS_KEY, {"date": now.astimezone(ET).date().isoformat(), "n": details_used(conn, now) + used})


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
