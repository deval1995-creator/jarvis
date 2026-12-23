"""The Job Scout's store, duplicates and scan."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core import db, jobs
from tests.test_jobs_rules import SETTINGS as RULE_SETTINGS

FIX = Path(__file__).parent / "fixtures" / "jobs"
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
SOURCES = {
    "greenhouse": ["lyft"], "lever": [{"slug": "waveapps", "company": "Wave"}],
    "ashby": [{"slug": "cohere", "company": "Cohere"}],
    "simplify": {"enabled": True, "url": "https://example.test/listings.json"},
}
SETTINGS = {**RULE_SETTINGS, "sources": SOURCES}


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "j.db")


def _body(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def fake_get_json(fail=()):
    def get(url):
        for key in fail:
            if key in url:
                raise TimeoutError("timed out")
        for key, name in (("greenhouse", "greenhouse.json"), ("lever", "lever.json"),
                          ("ashby", "ashby.json"), ("listings", "simplify.json")):
            if key in url:
                return _body(name)
        raise AssertionError(url)
    return get


def no_text(url):
    raise AssertionError(f"no page should be fetched: {url}")


def _job(id, **kw):
    base = {"id": id, "source": id.split(":")[0], "company": "Lyft", "title": "Data Engineer Intern",
            "location": "Toronto, ON", "url": f"https://x.test/{id}", "description": "d", "terms": [],
            "posted_at": None, "open": True, "internship": False}
    base.update(kw)
    return base


def test_migration_creates_jobs(conn):
    cols = {r["name"] for r in conn.execute("pragma table_info(jobs)")}
    assert {"id", "first_seen", "open", "match", "dupe_of", "notified_at", "term_said", "place_said"} <= cols


def test_save_batch_insert_close_reopen(conn):
    scope = "greenhouse:lyft:"
    a, b = _job("greenhouse:lyft:1"), _job("greenhouse:lyft:2", description="kept text")
    other = _job("lever:wave:9")
    assert jobs.save_batch(conn, [other], "lever:wave:", "t0") == ["lever:wave:9"]
    assert jobs.save_batch(conn, [a, b], scope, "t1") == ["greenhouse:lyft:1", "greenhouse:lyft:2"]
    assert jobs.save_batch(conn, [a], scope, "t2") == []
    row = lambda i: conn.execute("select * from jobs where id = ?", (i,)).fetchone()  # noqa: E731
    assert row("greenhouse:lyft:2")["open"] == 0
    assert row("lever:wave:9")["open"] == 1  # another feed's rows are untouched
    assert jobs.save_batch(conn, [a, dict(b, description=None)], scope, "t3") == []
    again = row("greenhouse:lyft:2")
    assert (again["open"], again["first_seen"], again["last_seen"]) == (1, "t1", "t3")
    assert again["description"] == "kept text"


def test_dedupe_keeps_the_board_copy(conn):
    jobs.save_batch(conn, [_job("simplify:s-1", title="Data Engineer Intern", internship=True)], "simplify:", "t1")
    jobs.save_batch(conn, [_job("greenhouse:lyft:101", title="Data Engineer Intern (Summer 2027)",
                                company="Lyft, Inc.")], "greenhouse:lyft:", "t2")
    assert jobs.dedupe(conn) == 1
    dupe = conn.execute("select dupe_of from jobs where id = 'simplify:s-1'").fetchone()[0]
    assert dupe == "greenhouse:lyft:101"


def test_dedupe_needs_the_same_city(conn):
    jobs.save_batch(conn, [_job("greenhouse:lyft:1", location="Toronto, ON"),
                           _job("greenhouse:lyft:2", location="Seattle, WA")], "greenhouse:lyft:", "t1")
    assert jobs.dedupe(conn) == 0


def test_scan_finds_and_announces_once(conn):
    got = asyncio.run(jobs.scan(conn, SETTINGS, NOW, get_json=fake_get_json(), get_text=no_text))
    assert got["errors"] == {}
    assert sorted(r["id"] for r in got["new"]) == ["ashby:cohere:x9", "greenhouse:lyft:101", "lever:waveapps:a1"]
    assert got["matches"] == 3
    lyft = next(r for r in got["new"] if r["id"] == "greenhouse:lyft:101")
    assert (lyft["term"], lyft["place"]) == ("Summer 2027", "Ontario")
    again = asyncio.run(jobs.scan(conn, SETTINGS, NOW, get_json=fake_get_json(), get_text=no_text))
    assert again["new"] == [] and again["matches"] == 3
    assert [r["id"] for r in jobs.matches(conn)] == [r["id"] for r in jobs.matches(conn, limit=20)]
    assert jobs.status(conn)["errors"] == {}


def test_a_failing_feed_is_skipped_and_its_rows_stay_open(conn):
    asyncio.run(jobs.scan(conn, SETTINGS, NOW, get_json=fake_get_json(), get_text=no_text))
    got = asyncio.run(jobs.scan(conn, SETTINGS, NOW, get_json=fake_get_json(fail=("lever",)), get_text=no_text))
    assert list(got["errors"]) == ["lever:waveapps"]
    assert conn.execute("select open from jobs where id = 'lever:waveapps:a1'").fetchone()[0] == 1
    assert "lever:waveapps" in jobs.status(conn)["errors"]


def test_pages_are_fetched_only_when_undecided_and_at_most_ten(conn):
    listing = [{"id": f"n{i}", "company_name": f"Co {i}", "title": "Data Engineer Intern", "locations": ["Toronto, ON"],
                "url": f"https://x.test/n{i}", "terms": [], "active": True, "date_posted": 1797033600}
               for i in range(12)]
    listing.append({"id": "known", "company_name": "Known", "title": "Data Engineer Intern", "locations": ["Toronto, ON"],
                    "url": "https://x.test/known", "terms": ["Summer 2027"], "active": True, "date_posted": 1797033600})
    settings = {**RULE_SETTINGS, "sources": {"simplify": {"url": "https://example.test/listings.json"}}}
    calls = []

    def get_text(url):
        calls.append(url)
        if url.endswith("n0"):
            raise TimeoutError("slow page")
        return "A summer term, May to August 2027, in Toronto."

    asyncio.run(jobs.scan(conn, settings, NOW, get_json=lambda url: listing, get_text=get_text))
    assert len(calls) == 10 and "https://x.test/known" not in calls
    asyncio.run(jobs.scan(conn, settings, NOW, get_json=lambda url: listing, get_text=get_text))
    assert len(calls) == 12  # the other two; a page that failed isn't fetched again
    row = conn.execute("select term, term_said from jobs where id = 'simplify:n5'").fetchone()
    assert row["term"] == "Summer 2027"


def test_load_settings(tmp_path):
    assert jobs.load_settings(tmp_path / "missing.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert jobs.load_settings(bad) is None
    good = tmp_path / "jobs.json"
    good.write_text(json.dumps(SETTINGS), encoding="utf-8")
    assert jobs.load_settings(good)["province"] == "Ontario"


def test_settings_path_follows_the_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    assert jobs.settings_path() == tmp_path / "jobs.json"


from core.scheduler import ET  # noqa: E402


@pytest.mark.parametrize("now, last, want", [
    (datetime(2026, 12, 21, 7, 5, tzinfo=ET), "2026-12-21T06:59:00-05:00", True),     # Mon: first hourly slot
    (datetime(2026, 12, 21, 7, 40, tzinfo=ET), "2026-12-21T07:05:00-05:00", False),   # same hour
    (datetime(2026, 12, 19, 10, 0, tzinfo=ET), "2026-12-19T08:30:00-05:00", True),    # Sat: new 3-h block (09:00)
    (datetime(2026, 12, 19, 10, 0, tzinfo=ET), "2026-12-19T09:10:00-05:00", False),   # Sat: same block
    (datetime(2026, 12, 21, 21, 30, tzinfo=ET), "2026-12-21T20:05:00-05:00", True),   # Mon evening: 3-h blocks
    (datetime(2026, 12, 21, 21, 30, tzinfo=ET), None, True),
    (datetime(2026, 12, 21, 12, 30, tzinfo=ET), "2026-12-21T17:10:00+00:00", False),  # stored in UTC, same ET hour
])
def test_due(now, last, want):
    assert jobs.due(now, last) is want


def test_jobs_window():
    now = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
    rows = [
        {"company": "Lyft", "title": "Data Engineer Intern", "location": "Toronto, ON", "source": "greenhouse",
         "url": "https://x.test/1", "term": "Summer 2027", "term_said": "listed: Summer 2027", "place": "Ontario",
         "first_seen": "2026-12-20T09:00:00+00:00"},
        {"company": "e-STORAGE", "title": "Data Engineering Intern", "location": "Remote", "source": "simplify",
         "url": "https://x.test/2", "term": "not stated", "term_said": "", "place": "location unclear",
         "first_seen": "2026-12-11T14:00:00+00:00"},
    ]
    win = jobs.jobs_window(rows, now, province="Ontario", status={"at": "2026-12-20T14:55:00+00:00", "errors": {"lever:x": "boom"}})
    assert (win["title"], win["subtitle"]) == ("Jobs · data engineering", "2 open in Ontario")
    assert win["panels"][0]["items"] == [
        {"when": "new", "title": "Lyft · Data Engineer Intern",
         "detail": "Toronto, ON · Summer 2027 (listed: Summer 2027) · greenhouse", "url": "https://x.test/1"},
        {"when": "Dec 11", "title": "e-STORAGE · Data Engineering Intern",
         "detail": "Remote (location unclear) · term not stated · simplify", "url": "https://x.test/2"},
    ]
    assert win["note"] == "last scan 09:55 ET · 1 feed failed"
    assert jobs.jobs_window([], now)["subtitle"] == "No open matches yet"


# ---- final-review fixes ----

def _listing(n, start=0, title="Data Engineer Intern", terms=("Summer 2027",)):
    return [{"id": f"r{i}", "company_name": f"Co {i:05d}", "title": title, "locations": ["Toronto, ON"],
             "url": f"https://x.test/r{i}", "terms": list(terms), "active": True, "date_posted": 1797033600}
            for i in range(start, start + n)]


def test_a_big_scan_stores_only_wanted_roles_and_is_quick(conn):
    import time
    listing = _listing(3000) + _listing(3000, start=3000, title="Software Engineer Intern")
    settings = {**RULE_SETTINGS, "sources": {"simplify": {"url": "https://example.test/listings.json"}}}
    t = time.perf_counter()
    got = asyncio.run(jobs.scan(conn, settings, NOW, get_json=lambda url: listing, get_text=no_text))
    assert time.perf_counter() - t < 4  # the scan's database work runs on the Core's event loop
    assert conn.execute("select count(*) from jobs").fetchone()[0] == 3000
    assert got["matches"] == 3000


def _greenhouse(*postings):
    return {"jobs": [{"id": i, "title": t, "company_name": "Lyft", "location": {"name": "Toronto, ON"},
                      "absolute_url": f"https://x.test/gh{i}", "first_published": "2026-12-12T10:00:00Z",
                      "content": ""} for i, t in postings]}


def test_dedupe_keeps_different_terms_apart(conn):
    body = _greenhouse((1, "Data Engineer Co-op (Winter 2027)"), (2, "Data Engineer Co-op (Summer 2027)"))
    settings = {**RULE_SETTINGS, "sources": {"greenhouse": ["lyft"]}}
    got = asyncio.run(jobs.scan(conn, settings, NOW, get_json=lambda url: body, get_text=no_text))
    assert [r["id"] for r in got["new"]] == ["greenhouse:lyft:2"]


def test_a_copy_is_not_announced_again_when_the_other_copy_closes(conn):
    settings = {**RULE_SETTINGS, "sources": {"greenhouse": ["lyft"], "simplify": {"url": "https://example.test/listings.json"}}}
    listing = [{"id": "s1", "company_name": "Lyft", "title": "Data Engineer Intern", "locations": ["Toronto, ON"],
                "url": "https://x.test/s1", "terms": ["Summer 2027"], "active": True, "date_posted": 1797033600}]
    board = _greenhouse((1, "Data Engineer Intern (Summer 2027)"))
    get = lambda body: (lambda url: body if "greenhouse" in url else listing)  # noqa: E731
    first = asyncio.run(jobs.scan(conn, settings, NOW, get_json=get(board), get_text=no_text))
    assert [r["id"] for r in first["new"]] == ["greenhouse:lyft:1"]
    closed = asyncio.run(jobs.scan(conn, settings, NOW, get_json=get({"jobs": []}), get_text=no_text))
    assert closed["new"] == [] and closed["matches"] == 1  # the list's copy now stands in, already announced


def test_a_board_copy_found_later_is_not_announced_again(conn):
    settings = {**RULE_SETTINGS, "sources": {"greenhouse": ["lyft"], "simplify": {"url": "https://example.test/listings.json"}}}
    listing = [{"id": "s1", "company_name": "Lyft", "title": "Data Engineer Intern", "locations": ["Toronto, ON"],
                "url": "https://x.test/s1", "terms": ["Summer 2027"], "active": True, "date_posted": 1797033600}]
    get = lambda body: (lambda url: body if "greenhouse" in url else listing)  # noqa: E731
    first = asyncio.run(jobs.scan(conn, settings, NOW, get_json=get({"jobs": []}), get_text=no_text))
    assert [r["id"] for r in first["new"]] == ["simplify:s1"]
    later = asyncio.run(jobs.scan(conn, settings, NOW, get_json=get(_greenhouse((1, "Data Engineer Intern"))),
                                  get_text=no_text))
    assert later["new"] == []


# ---------- the slow sources: Workday and LinkedIn, at most once per window ----------
ET_ = jobs.ET
WINDOWS = [["07:30", "09:00"], ["16:30", "18:00"]]


def _et(d, hm):
    h, m = map(int, hm.split(":"))
    return datetime(2026, 12, d, h, m, tzinfo=ET_)


def test_slow_due_once_per_window_at_a_time_that_changes_daily(conn):
    cfg = {"windows": WINDOWS, "weekdays_only": True}
    start = jobs.slow_start(_et(21, "07:30"), "linkedin", 0, WINDOWS[0])  # Mon Dec 21
    assert _et(21, "07:30") <= start < _et(21, "09:00")
    before = start - jobs.timedelta(minutes=1)
    assert jobs.slow_due(conn, "linkedin", before, cfg) is None
    assert jobs.slow_due(conn, "linkedin", start, cfg) == 0
    jobs.mark_slow(conn, "linkedin", start, 0)
    assert jobs.slow_due(conn, "linkedin", start + jobs.timedelta(minutes=5), cfg) is None  # ran in this window
    assert jobs.slow_due(conn, "linkedin", _et(21, "09:00"), cfg) is None  # window over: no catch-up
    second = jobs.slow_start(_et(21, "16:30"), "linkedin", 1, WINDOWS[1])
    assert jobs.slow_due(conn, "linkedin", second, cfg) == 1
    assert jobs.slow_due(conn, "linkedin", _et(26, "08:59"), cfg) is None  # Saturday, weekdays only
    assert jobs.slow_due(conn, "workday", _et(26, "08:59"), {"windows": WINDOWS}) == 0  # Workday runs every day


def test_slow_start_differs_between_days():
    starts = {jobs.slow_start(_et(d, "07:30"), "linkedin", 0, WINDOWS[0]).time() for d in range(14, 26)}
    assert len(starts) > 3


def test_slow_due_off_when_disabled_or_blocked_today(conn):
    t = _et(21, "08:59")
    assert jobs.slow_due(conn, "linkedin", t, {"windows": WINDOWS, "enabled": False}) is None
    jobs.block_slow(conn, "linkedin", t, "LinkedIn wants a login")
    assert jobs.slow_due(conn, "linkedin", t, {"windows": WINDOWS}) is None
    assert jobs.slow_due(conn, "linkedin", _et(22, "08:59"), {"windows": WINDOWS}) == 0  # tomorrow it tries again


def _wd_settings():
    return {**RULE_SETTINGS, "sources": SOURCES,
            "workday": {"boards": [{"tenant": "acme", "wd": "wd3", "site": "Careers", "company": "Acme Bank"}],
                        "search": ["data engineer"], "pause_seconds": 0}}


def test_scan_of_workday_only_leaves_the_boards_alone(conn):
    asyncio.run(jobs.scan(conn, SETTINGS, NOW, get_json=fake_get_json(), get_text=no_text))
    posts = []

    def post_json(url, payload, headers=None):
        posts.append(url)
        return _body("workday_search.json")

    def get_json(url, headers=None):
        assert "myworkdayjobs" in url, url  # no board feed is read
        return _body("workday_detail.json") if url.endswith("_R100") else {}

    got = asyncio.run(jobs.scan(conn, _wd_settings(), NOW, get_json=get_json, get_text=no_text,
                                kinds=("workday",), post_json=post_json))
    assert got["errors"] == {} and len(posts) == 2  # the filter probe, then the word search
    ids = {r["id"] for r in got["new"]}
    assert "workday:acme:/job/Toronto-ON/Data-Engineer-Co-op_R100" in ids
    # the boards' rows stay open though no board was read this time
    assert conn.execute("select count(*) from jobs where source != 'workday' and open = 1").fetchone()[0] >= 3


def test_scan_of_linkedin_uses_the_session_and_counts_details(conn):
    settings = {**RULE_SETTINGS, "sources": {}, "linkedin": {"searches": ["data engineer intern"],
                                                             "details_per_day": 8, "pause_seconds": [0, 0]}}
    search = _body("linkedin_search.json")
    search["sections"]["search_results"] = search["sections"]["search_results"].replace(" - Summer 2027", "")
    calls = []

    class Session:
        async def __aenter__(self):
            async def call(name, args):
                calls.append(name)
                return search if name == "search_jobs" else _body("linkedin_details.json")
            return call

        async def __aexit__(self, *a):
            return False

    got = asyncio.run(jobs.scan(conn, settings, NOW, get_json=no_text, get_text=no_text, kinds=("linkedin",),
                                linkedin=lambda cfg: Session(), slow_index=0))
    assert got["errors"] == {}
    assert calls == ["search_jobs", "get_job_details"]
    assert [r["id"] for r in got["new"]] == ["linkedin:4000000001"]
    assert jobs.details_used(conn, NOW) == 1


def test_a_linkedin_login_wall_blocks_it_for_the_day(conn):
    from core.jobs_linkedin import Blocked
    settings = {**RULE_SETTINGS, "sources": {}, "linkedin": {"searches": ["x"], "windows": WINDOWS}}

    class Session:
        async def __aenter__(self):
            raise Blocked("LinkedIn wants a login")

        async def __aexit__(self, *a):
            return False

    got = asyncio.run(jobs.scan(conn, settings, NOW, get_json=no_text, get_text=no_text, kinds=("linkedin",),
                                linkedin=lambda cfg: Session(), slow_index=0))
    assert "linkedin" in got["errors"] and "login" in got["errors"]["linkedin"]
    assert jobs.slow_due(conn, "linkedin", NOW, settings["linkedin"]) is None


def test_page_fetch_never_opens_linkedin_or_workday_pages(conn):
    jobs.save_batch(conn, [_job("linkedin:1", description=None, url="https://www.linkedin.com/jobs/view/1/")],
                    "linkedin:", "2026-12-20T15:00:00+00:00")
    got = asyncio.run(jobs.scan(conn, {**RULE_SETTINGS, "sources": {}}, NOW, get_json=no_text, get_text=no_text))
    assert got["errors"] == {}


def test_a_slow_failure_stays_on_show_after_an_hourly_scan(conn):
    from core.jobs_linkedin import Blocked
    settings = {**RULE_SETTINGS, "sources": {}, "linkedin": {"searches": ["x"]}}

    class Session:
        async def __aenter__(self):
            raise Blocked("LinkedIn wants a login")

        async def __aexit__(self, *a):
            return False

    asyncio.run(jobs.scan(conn, settings, NOW, get_json=no_text, get_text=no_text, kinds=("linkedin",),
                          linkedin=lambda cfg: Session()))
    got = asyncio.run(jobs.scan(conn, settings, NOW, get_json=no_text, get_text=no_text))
    assert got["errors"] == {}
    assert "linkedin" in jobs.status(conn)["errors"]
