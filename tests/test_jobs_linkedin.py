"""The Job Scout's LinkedIn source: search only, through the LinkedIn MCP server and the saved session."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.jobs_linkedin import Blocked, guarded, job_text, parse_search, read_linkedin, payload_of
from core.jobs_rules import Rules
from tests.test_jobs_rules import SETTINGS

FIX = Path(__file__).parent / "fixtures" / "jobs"
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
RULES = Rules.from_settings(SETTINGS)
CFG = {"searches": ["data engineer intern", "data engineering co-op"], "location": "Ontario, Canada",
       "date_posted": "past_week"}


def _load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_parse_search_pairs_cards_with_ids():
    jobs = parse_search(_load("linkedin_search.json"), NOW)
    assert [j["id"] for j in jobs] == ["linkedin:4000000001", "linkedin:4000000002", "linkedin:4000000003"]
    assert [(j["title"], j["company"], j["location"]) for j in jobs] == [
        ("Data Engineering Co-op - Summer 2027", "Northwind Bank", "Toronto, ON (Hybrid)"),
        ("Data Analyst Intern", "Contoso Foods", "Etobicoke, ON"),
        ("ETL Developer Intern (8 months)", "Fabrikam", "Vancouver, BC"),
    ]
    assert jobs[0]["url"] == "https://www.linkedin.com/jobs/view/4000000001/"
    assert jobs[0]["source"] == "linkedin" and jobs[0]["description"] is None
    assert jobs[0]["terms"] == ["Summer 2027"]
    assert jobs[0]["posted_at"].startswith("2026-12-20T14:02")
    assert jobs[2]["posted_at"].startswith("2026-12-13")


def test_parse_search_refuses_to_guess_when_cards_and_ids_disagree():
    p = _load("linkedin_search.json")
    p["job_ids"] = p["job_ids"][:2]
    with pytest.raises(ValueError):
        parse_search(p, NOW)


def test_parse_search_with_no_results():
    assert parse_search({"sections": {"search_results": "No results found"}, "job_ids": []}, NOW) == []


def test_job_text_keeps_only_the_posting():
    t = job_text(_load("linkedin_details.json"))
    assert t.startswith("Our data engineering team builds pipelines.")
    assert "May to August 2027" in t
    assert "A Person" not in t and "Premium" not in t


def test_only_search_and_details_are_allowed():
    async def call(name, args):
        return {"ok": name}
    safe = guarded(call)
    assert asyncio.run(safe("search_jobs", {"keywords": "x"})) == {"ok": "search_jobs"}
    for name in ("send_message", "connect_with_person", "submit_easy_apply", "save_job"):
        with pytest.raises(PermissionError):
            asyncio.run(safe(name, {}))


def test_payload_of_spots_a_login_wall():
    with pytest.raises(Blocked):
        payload_of({"error": "Session expired: please log in again"}, is_error=True)
    with pytest.raises(Blocked):
        payload_of({"sections": {"search_results": "Let's do a quick security check"}, "job_ids": []})
    with pytest.raises(RuntimeError):
        payload_of({"error": "rate limited"}, is_error=True)
    assert payload_of({"job_ids": []}) == {"job_ids": []}


class FakeLinkedIn:
    def __init__(self):
        self.calls, self.pauses = [], []

    async def call(self, name, args):
        self.calls.append((name, args))
        return _load("linkedin_search.json") if name == "search_jobs" else _load("linkedin_details.json")

    async def pause(self, seconds):
        self.pauses.append(seconds)


def test_read_linkedin_runs_one_search_for_the_window_and_reads_details_within_budget():
    fake = FakeLinkedIn()
    jobs, used = asyncio.run(read_linkedin(CFG, 1, RULES, NOW, fake.call, described=set(), budget=8,
                                           pause=fake.pause))
    assert fake.calls[0] == ("search_jobs", {"keywords": "data engineering co-op", "location": "Ontario, Canada",
                                             "date_posted": "past_week", "max_pages": 1})
    # only the matching titles are kept: the analyst role isn't one of the six
    assert [j["id"] for j in jobs] == ["linkedin:4000000001", "linkedin:4000000003"]
    # details only where the term or place is still open: 0001 names Summer 2027 in Ontario, 0003 is in BC
    assert [c for c in fake.calls[1:]] == []
    assert used == 0


def test_read_linkedin_reads_details_when_the_term_is_not_stated():
    fake = FakeLinkedIn()
    p = _load("linkedin_search.json")
    p["sections"]["search_results"] = p["sections"]["search_results"].replace(" - Summer 2027", "")

    async def call(name, args):
        fake.calls.append((name, args))
        return p if name == "search_jobs" else _load("linkedin_details.json")

    jobs, used = asyncio.run(read_linkedin(CFG, 0, RULES, NOW, call, described=set(), budget=8, pause=fake.pause))
    assert fake.calls[0][1]["keywords"] == "data engineer intern"
    assert fake.calls[1:] == [("get_job_details", {"job_id": "4000000001"})]
    assert "May to August 2027" in jobs[0]["description"]
    assert used == 1
    assert fake.pauses  # a pause between the search and the details

    fake.calls.clear()
    jobs, used = asyncio.run(read_linkedin(CFG, 0, RULES, NOW, call, described={"linkedin:4000000001"}, budget=8,
                                           pause=fake.pause))
    assert fake.calls[1:] == [] and used == 0  # already read once
    jobs, used = asyncio.run(read_linkedin(CFG, 0, RULES, NOW, call, described=set(), budget=0, pause=fake.pause))
    assert used == 0 and jobs[0]["description"] is None  # no budget left today


def test_a_job_title_mentioning_login_is_not_a_wall():
    p = _load("linkedin_search.json")
    p["sections"]["search_results"] = p["sections"]["search_results"].replace("Data Analyst Intern", "Login Security Intern")
    assert payload_of(p) is p


def test_body_of_reads_old_and_new_mcp_results():
    from types import SimpleNamespace as NS
    from core.jobs_linkedin import body_of
    text = NS(text=json.dumps({"job_ids": ["1"]}))
    assert body_of(NS(content=[text], isError=False)) == {"job_ids": ["1"]}  # older mcp: no structuredContent
    assert body_of(NS(structuredContent={"result": {"job_ids": []}}, content=[], isError=False)) == {"job_ids": []}
    with pytest.raises(Blocked):
        body_of(NS(content=[NS(text="Please log in to continue")], isError=True))


def test_leaf_unwraps_task_group_errors():
    from core.jobs_linkedin import leaf
    e = ExceptionGroup("tg", [ExceptionGroup("tg", [Blocked("log in")])])
    assert isinstance(leaf(e), Blocked)
    plain = ValueError("x")
    assert leaf(plain) is plain


def test_body_of_joins_a_reply_split_into_pieces():
    from types import SimpleNamespace as NS
    from core.jobs_linkedin import body_of
    whole = json.dumps({"job_ids": ["1"], "sections": {"search_results": "a\nb"}})
    parts = [NS(text=whole[:20]), NS(text=whole[20:])]
    assert body_of(NS(content=parts, isError=False))["job_ids"] == ["1"]


def test_body_of_ignores_a_notice_after_the_reply():
    from types import SimpleNamespace as NS
    from core.jobs_linkedin import body_of
    parts = [NS(text=json.dumps({"job_ids": ["7"]})), NS(text="Update available: mcp-server-linkedin 4.33.0 is out")]
    assert body_of(NS(content=parts, isError=False)) == {"job_ids": ["7"]}
