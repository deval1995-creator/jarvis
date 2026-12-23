"""The Job Scout's Workday source: an employer's public job list, searched by role, with each match's details."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.jobs_rules import Rules
from core.jobs_workday import from_workday, posted_on, read_workday, student_facet
from tests.test_jobs_rules import SETTINGS

FIX = Path(__file__).parent / "fixtures" / "jobs"
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
BOARD = {"tenant": "acme", "wd": "wd3", "site": "Careers", "company": "Acme Bank"}
RULES = Rules.from_settings(SETTINGS)


def _load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("text, want", [
    ("Posted Today", "2026-12-20"), ("Posted Yesterday", "2026-12-19"), ("Posted 3 Days Ago", "2026-12-17"),
    ("Posted 30+ Days Ago", "2026-11-20"), ("", None), ("Soon", None), (None, None),
])
def test_posted_on(text, want):
    got = posted_on(text, NOW)
    assert (got[:10] if got else None) == want


def test_from_workday_prefers_the_details():
    p = _load("workday_search.json")["jobPostings"][0]
    j = from_workday(BOARD, p, _load("workday_detail.json")["jobPostingInfo"], NOW)
    assert j["id"] == "workday:acme:/job/Toronto-ON/Data-Engineer-Co-op_R100"
    assert (j["source"], j["company"], j["title"]) == ("workday", "Acme Bank", "Data Engineer Co-op (Summer 2027)")
    assert j["location"] == "Toronto, ON; Waterloo, ON"
    assert j["url"] == "https://acme.wd3.myworkdayjobs.com/en-US/Careers/job/Toronto-ON/Data-Engineer-Co-op_R100"
    assert j["description"] == "Join us for the summer term (May to August 2027). Build ETL pipelines."
    assert j["posted_at"].startswith("2026-12-17")
    assert j["open"] is True


def test_from_workday_without_details_uses_the_list():
    p = _load("workday_search.json")["jobPostings"][0]
    j = from_workday(BOARD, p, {}, NOW)
    assert j["location"] == "Toronto, ON"
    assert j["url"] == "https://acme.wd3.myworkdayjobs.com/en-US/Careers/job/Toronto-ON/Data-Engineer-Co-op_R100"
    assert j["description"] is None
    assert j["posted_at"].startswith("2026-12-17")  # "Posted 3 Days Ago"


FACETS = [
    {"facetParameter": "timeType", "descriptor": "Full/Part-time", "values": [{"descriptor": "Part time", "id": "pt"}]},
    {"facetParameter": "workerSubType", "descriptor": "Job Type", "values": [
        {"descriptor": "Regular", "id": "reg"}, {"descriptor": "Student/Coop (Fixed Term)", "id": "stu", "count": 2}]},
    {"facetParameter": "locationMainGroup", "values": [{"facetParameter": "locations", "descriptor": "Locations",
                                                         "values": [{"descriptor": "Toronto", "id": "to"}]}]},
]


class FakeWorkday:
    def __init__(self, pages=None, shape_ok=True, facets=()):
        self.posts, self.gets, self.pauses = [], [], []
        self.pages = pages
        self.shape_ok = shape_ok
        self.facets = list(facets)

    def post_json(self, url, payload, headers=None):
        self.posts.append((url, payload, headers))
        if not self.shape_ok:
            return {"error": "maintenance"}
        if payload["limit"] == 1:  # the probe: what filters this employer has
            return {"total": 900, "facets": self.facets, "jobPostings": []}
        if payload["appliedFacets"]:
            return {"total": 2, "jobPostings": [
                {"title": "Data Engineering - Summer 2027 (4 months)", "externalPath": "/job/T/de", "locationsText": "Toronto, ON",
                 "postedOn": "Posted Today"},
                {"title": "Wealth Management Co-op", "externalPath": "/job/T/wm", "locationsText": "Toronto, ON",
                 "postedOn": "Posted Today"}]}
        if self.pages is not None:
            return self.pages[payload["offset"] // payload["limit"]]
        return _load("workday_search.json")

    def get_json(self, url, headers=None):
        self.gets.append((url, headers))
        return _load("workday_detail.json")

    async def pause(self, seconds):
        self.pauses.append(seconds)


def test_read_workday_searches_each_role_and_reads_only_matching_titles():
    fake = FakeWorkday()
    got = asyncio.run(read_workday(BOARD, ["data engineer", "data platform"], RULES, NOW, post_json=fake.post_json,
                                   get_json=fake.get_json, pause=fake.pause, pause_seconds=6))
    api = "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Careers"
    assert [u for u, _, _ in fake.posts] == [f"{api}/jobs"] * 3
    assert fake.posts[0][1] == {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""}  # no student filter
    assert [p["searchText"] for _, p, _ in fake.posts[1:]] == ["data engineer", "data platform"]
    assert fake.posts[1][1] == {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "data engineer"}
    h = fake.posts[0][2]
    assert h["Origin"] == "https://acme.wd3.myworkdayjobs.com"
    assert h["Referer"] == "https://acme.wd3.myworkdayjobs.com/en-US/Careers"
    assert "jarvis-job-scout" in h["User-Agent"]
    # the senior role is left out; each matching posting's details are read once, though both searches found it
    assert sorted(u for u, _ in fake.gets) == [f"{api}/job/Calgary-AB/Data-Platform-Intern_R102",
                                              f"{api}/job/Toronto-ON/Data-Engineer-Co-op_R100"]
    assert sorted(j["id"] for j in got) == ["workday:acme:/job/Calgary-AB/Data-Platform-Intern_R102",
                                           "workday:acme:/job/Toronto-ON/Data-Engineer-Co-op_R100"]
    assert len(fake.pauses) == len(fake.posts) + len(fake.gets) and set(fake.pauses) == {6}


def test_read_workday_pages_by_the_first_total():
    def page(n, start):
        return [{"title": f"Data Engineer Intern {i}", "externalPath": f"/job/T/{i}", "locationsText": "Toronto, ON",
                 "postedOn": "Posted Today"} for i in range(start, start + n)]
    # Workday gives the total on the first page only; later pages say 0
    fake = FakeWorkday(pages=[{"total": 21, "jobPostings": page(20, 0)}, {"total": 0, "jobPostings": page(1, 20)}])
    got = asyncio.run(read_workday(BOARD, ["data engineer"], RULES, NOW, post_json=fake.post_json,
                                   get_json=fake.get_json, pause=fake.pause, pause_seconds=0))
    assert [p["offset"] for _, p, _ in fake.posts[1:]] == [0, 20]
    assert len(got) == 21


def test_read_workday_wrong_shape_raises_so_the_board_is_not_closed():
    fake = FakeWorkday(shape_ok=False)
    with pytest.raises(ValueError):
        asyncio.run(read_workday(BOARD, ["data engineer"], RULES, NOW, post_json=fake.post_json,
                                 get_json=fake.get_json, pause=fake.pause, pause_seconds=0))


def test_student_facet_finds_the_student_job_type():
    assert student_facet(FACETS) == ("workerSubType", ["stu"])
    category = [{"facetParameter": "jobFamilyGroup", "values": [
        {"descriptor": "Technology", "id": "t"}, {"descriptor": "Internship and Rotational Program", "id": "irp"}]}]
    assert student_facet(category) == ("jobFamilyGroup", ["irp"])
    assert student_facet([{"facetParameter": "timeType", "values": [{"descriptor": "Full time", "id": "ft"}]}]) is None
    assert student_facet(None) is None


def test_read_workday_uses_the_student_filter_and_checks_the_role_itself():
    fake = FakeWorkday(facets=FACETS)
    got = asyncio.run(read_workday(BOARD, ["data engineer"], RULES, NOW, post_json=fake.post_json,
                                   get_json=fake.get_json, pause=fake.pause, pause_seconds=0))
    assert fake.posts[1][1] == {"appliedFacets": {"workerSubType": ["stu"]}, "limit": 20, "offset": 0, "searchText": ""}
    assert len(fake.posts) == 2  # no word searches when the filter exists
    # the title has no "intern"/"co-op", but the filter says it's a student posting; the wealth role isn't data
    assert [j["id"] for j in got] == ["workday:acme:/job/T/de"]
    assert got[0]["internship"] is True  # so the rules don't ask the title for "intern" again
