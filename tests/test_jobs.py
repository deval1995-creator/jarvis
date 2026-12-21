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
