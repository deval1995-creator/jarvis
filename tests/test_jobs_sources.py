"""The Job Scout's feeds: each public board's JSON turned into one job shape."""
import json
from pathlib import Path

from core.jobs_rules import Rules, title_ok
from core.jobs_sources import feeds, from_ashby, from_greenhouse, from_lever, from_simplify, html_text

FIX = Path(__file__).parent / "fixtures" / "jobs"


def _load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_html_text_unescapes_twice_and_strips_tags():
    assert html_text("&lt;p&gt;Summer&amp;nbsp;2027&lt;/p&gt;") == "Summer 2027"
    assert html_text("<ul><li>One</li><li>Two</li></ul>") == "One Two"
    assert html_text(None) is None
    assert len(html_text("x " * 20000)) == 20000


def test_greenhouse():
    jobs = from_greenhouse(_load("greenhouse.json"), "lyft")
    assert [j["id"] for j in jobs] == ["greenhouse:lyft:101"]
    j = jobs[0]
    assert (j["source"], j["company"], j["title"], j["location"]) == (
        "greenhouse", "Lyft", "Data Engineer Intern (Summer 2027)", "Toronto, ON")
    assert j["url"] == "https://www.lyft.com/careers/101"
    assert j["description"] == "Join us for Summer 2027."
    assert j["posted_at"] == "2026-12-08T14:00:00-05:00"
    assert j["open"] is True


def test_lever():
    jobs = from_lever(_load("lever.json"), {"slug": "waveapps", "company": "Wave"})
    assert [j["id"] for j in jobs] == ["lever:waveapps:a1"]
    j = jobs[0]
    assert (j["company"], j["title"], j["location"]) == ("Wave", "Data Platform Co-op", "Toronto, ON; Remote in Canada")
    assert j["description"] == "Work on our data platform. Term May to August 2027 Apply by January."
    assert j["posted_at"].startswith("2026-12-12T")
    assert j["url"] == "https://jobs.lever.co/wave/a1"


def test_ashby():
    jobs = from_ashby(_load("ashby.json"), {"slug": "cohere", "company": "Cohere"})
    assert [j["id"] for j in jobs] == ["ashby:cohere:x9"]
    j = jobs[0]
    assert (j["company"], j["location"], j["url"]) == ("Cohere", "Toronto; Remote - Canada", "https://jobs.ashbyhq.com/cohere/x9")
    assert j["description"] == "A 4 month internship starting May 2027."


def test_simplify():
    jobs = from_simplify(_load("simplify.json"))
    assert [j["id"] for j in jobs] == ["simplify:s-1", "simplify:s-2"]  # s-3 is hidden
    assert [j["open"] for j in jobs] == [True, False]
    assert jobs[0]["description"] is None
    assert jobs[0]["terms"] == ["Summer 2027"]
    assert jobs[0]["posted_at"].startswith("2026-12-12T")


def test_a_simplify_title_without_intern_still_counts():
    # The SimplifyJobs list carries only internships, so its titles needn't say "intern".
    j = from_simplify(_load("simplify.json"))[1]
    rules = Rules.from_settings({"include": ["intern"], "roles": ["data engineering"]})
    assert j["internship"] is True
    assert title_ok(j["title"], rules, internship=True) is True
    assert title_ok(j["title"], rules) is False


def test_feeds_boards_first_then_simplify():
    got = feeds({
        "greenhouse": ["lyft"], "lever": [{"slug": "waveapps", "company": "Wave"}],
        "ashby": [{"slug": "cohere", "company": "Cohere"}],
        "simplify": {"enabled": True, "url": "https://example.test/listings.json"},
    })
    assert [(f["name"], f["scope"], f["url"]) for f in got] == [
        ("greenhouse:lyft", "greenhouse:lyft:", "https://boards-api.greenhouse.io/v1/boards/lyft/jobs?content=true"),
        ("lever:waveapps", "lever:waveapps:", "https://api.lever.co/v0/postings/waveapps?mode=json"),
        ("ashby:cohere", "ashby:cohere:", "https://api.ashbyhq.com/posting-api/job-board/cohere"),
        ("simplify", "simplify:", "https://example.test/listings.json"),
    ]
    assert got[0]["parse"](_load("greenhouse.json"))[0]["id"] == "greenhouse:lyft:101"


def test_feeds_skips_a_disabled_simplify():
    assert feeds({"simplify": {"enabled": False, "url": "https://x"}}) == []


def test_get_json_reads_a_large_feed_whole(monkeypatch):
    # Real feeds run past 8 MB (Greenhouse with content, the SimplifyJobs list); a cut-off body won't parse.
    import io
    import urllib.request

    from core import jobs_sources

    body = json.dumps([{"id": i, "pad": "x" * 1000} for i in range(12000)]).encode()  # ~12 MB

    class Resp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: Resp(body))
    assert len(jobs_sources.get_json("https://example.test/big.json")) == 12000


def test_only_web_pages_are_fetched():
    import pytest as _pytest

    from core import jobs_sources
    for url in ("file:///C:/Windows/win.ini", "ftp://x.test/a", ""):
        with _pytest.raises(ValueError):
            jobs_sources.get_text(url)
