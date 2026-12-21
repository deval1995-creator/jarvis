"""The Job Scout's rules: role, term (title, term field, description) and location (with a description fallback).

These cases come from real postings the old desk saved, plus written examples for the unclear cases.
The settings here are test values; the real ones live only in the local jobs.json.
"""
from datetime import datetime, timedelta, timezone

import pytest

from core.jobs_rules import Rules, judge, read_location, read_term, title_ok

SETTINGS = {
    "include": ["intern", "internship", "interns", "co-op", "coop", "co op", "work term", "student"],
    "exclude": ["senior", "staff", "principal", "manager", "director", "new grad", "phd"],
    "roles": ["data engineer", "data engineering", "etl", "elt", "data pipeline", "data platform"],
    "terms": ["Summer 2027"],
    "province": "Ontario",
    "province_code": "ON",
    "country": "Canada",
    "cities": [
        "toronto", "ottawa", "mississauga", "brampton", "hamilton", "london", "markham", "vaughan",
        "kitchener", "waterloo", "cambridge", "guelph", "windsor", "oakville", "burlington", "oshawa",
        "richmond hill", "barrie", "kingston", "sudbury", "thunder bay", "st. catharines", "niagara falls",
        "kanata", "milton", "newmarket", "peterborough", "belleville", "north york", "scarborough",
        "etobicoke", "concord", "woodbridge", "thornhill",
    ],
    "shared_cities": [
        "london", "cambridge", "waterloo", "hamilton", "windsor", "kingston", "burlington", "milton",
        "concord", "richmond hill", "peterborough", "belleville",
    ],
    "max_age_days": 150,
}
RULES = Rules.from_settings(SETTINGS)

TERM_CASES = [  # (title, description, listed, keep, term)
    ("Data Engineer Intern (Summer 2027)", None, ["Summer 2027"], True, "Summer 2027"),
    ("Data Engineering Intern", "Term: This internship is for the Winter Term: January 4 - April 30, 2027", [], False, "Winter 2027"),
    ("2027 Winter Co-op Data Engineering Software Developer", None, [], False, "Winter 2027"),
    ("Intern, Data Engineer Enterprise Analytics", "runs May 10 to August 13, 2027.", [], True, "Summer 2027"),
    ("Data Engineering Intern - AI & Analytics", "May 17, 2027 - December 17, 2027", [], True, "Summer 2027"),
    ("Data Engineer Intern", "a summer term position (May to August 2027) ... returning to school in September 2027", ["Summer 2027"], True, "Summer 2027"),
    ("Data Engineer Intern", None, ["N/A"], True, "not stated"),
    ("Co-op, Data Engineer", "a 4 months co-op", [], True, "not stated"),
    ("Data Engineering Co-op", None, ["Winter 2027"], False, "Winter 2027"),
]


@pytest.mark.parametrize("title, description, listed, keep, term", TERM_CASES)
def test_read_term(title, description, listed, keep, term):
    got = read_term(title, description, listed, RULES)
    assert (got["keep"], got["term"]) == (keep, term)


def test_a_lone_month_is_not_a_term():
    got = read_term("Data Engineer Intern", "You return to school in September 2027.", [], RULES)
    assert (got["keep"], got["term"]) == (True, "not stated")


def test_the_term_says_where_it_came_from():
    got = read_term("Data Engineer Intern", "runs May 10 to August 13, 2027.", [], RULES)
    assert "May 10 to August 13, 2027" in got["said"]


def test_read_term_from_escaped_html():
    from core.jobs_sources import html_text
    got = read_term("Data Engineer Intern", html_text("&lt;p&gt;Summer&amp;nbsp;2027&lt;/p&gt;"), [], RULES)
    assert (got["keep"], got["term"]) == (True, "Summer 2027")


LOCATION_CASES = [  # (location, description, keep, where)
    ("Toronto, ON, Canada", None, True, "Ontario"),
    ("Toronto, Canada", None, True, "Ontario"),
    ("Oshawa, ON (On-site)", None, True, "Ontario"),
    ("Remote in Canada", None, True, "Ontario"),
    ("Cambridge, MA; Princeton, NJ", None, False, "elsewhere"),
    ("London, UK; Paris, France", None, False, "elsewhere"),
    ("Vancouver, BC, Canada", None, False, "elsewhere"),
    ("Remote in USA", None, False, "elsewhere"),
    ("Boston, MA; Toronto, ON", None, True, "Ontario"),
    ("San Francisco, CA • New York, NY", None, False, "elsewhere"),
    ("Remote", "You'll work with our Toronto office.", True, "Ontario"),
    ("Remote", "Open to candidates anywhere in the United States.", False, "elsewhere"),
    ("Remote", "Join a great team.", True, "location unclear"),
    ("London", None, True, "location unclear"),
    ("Canada", "Based in our Vancouver office.", False, "elsewhere"),
]


@pytest.mark.parametrize("location, description, keep, where", LOCATION_CASES)
def test_read_location(location, description, keep, where):
    got = read_location(location, description, RULES)
    assert (got["keep"], got["where"]) == (keep, where)


def test_on_does_not_match_inside_a_word():
    assert read_location("Boston, MA", None, RULES)["keep"] is False


@pytest.mark.parametrize("title", ["Data Engineer Intern", "ETL Co-op", "Co-op, Data Engineer"])
def test_title_ok(title):
    assert title_ok(title, RULES) is True


@pytest.mark.parametrize("title", [
    "Senior Data Engineer Intern", "Data Scientist Intern", "Data Engineer", "Internal Data Engineer",
])
def test_title_not_ok(title):
    assert title_ok(title, RULES) is False


NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def _job(**kw):
    job = {
        "title": "Data Engineer Intern, Pod Data Enablement", "location": "Toronto, ON",
        "description": "This is a summer term position (May to August 2027).", "terms": [],
        "open": True, "posted_at": (NOW - timedelta(days=9)).isoformat(),
    }
    job.update(kw)
    return job


def test_judge_matches_the_mackenzie_posting():
    got = judge(_job(), RULES, NOW)
    assert got["match"] is True
    assert (got["term"], got["place"]) == ("Summer 2027", "Ontario")


def test_judge_closed():
    assert judge(_job(open=0), RULES, NOW)["why"] == "closed"


def test_judge_too_old():
    got = judge(_job(posted_at=(NOW - timedelta(days=200)).isoformat()), RULES, NOW)
    assert (got["match"], got["why"]) == (False, "too old")


def test_judge_names_the_failing_rule():
    assert judge(_job(title="Data Scientist Intern"), RULES, NOW)["why"] == "not data engineering"
    assert judge(_job(location="Seattle, WA"), RULES, NOW)["why"] == "not in Ontario"
    got = judge(_job(description="Winter Term: January 4 - April 30, 2027"), RULES, NOW)
    assert (got["match"], got["why"]) == (False, "term Winter 2027")


@pytest.mark.parametrize("location, keep", [
    ("New York, NY, on-site", False),   # "on" in prose isn't the province code
    ("Toronto, CA", True),              # CA after a non-shared Ontario city means Canada
    ("Hamilton, CA", False),            # a shared name with CA is California's
])
def test_codes_are_capitals(location, keep):
    assert read_location(location, None, RULES)["keep"] is keep
