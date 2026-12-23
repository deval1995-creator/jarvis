"""The Job Scout's Workday source: an employer's public Workday job list (no login).

Each employer is searched for each role word; the postings whose titles pass are then read one by one
for their description, place and date. Workday turns away requests that don't come from its own career
page, so every request names it (Origin and Referer), and the reader pauses between requests.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta

from core.jobs_rules import Rules, title_ok
from core.jobs_sources import _clean, _job, _places, html_text

PAGE = 20
MAX_PAGES = 3  # per search word: 60 postings (word search is a fallback; it ranks poorly)
MAX_STUDENT_PAGES = 10  # the student filter: 200 postings, more than any employer lists at once
STUDENT = re.compile(r"(^|[^a-z])(intern|internship|interns|co-?op|student)", re.I)
PREFER = ("workerSubType", "jobFamilyGroup")
USER_AGENT = "jarvis-job-scout/1 (personal job search)"
_AGO = re.compile(r"posted\s+(today|yesterday|(\d+)\+?\s+days?\s+ago)", re.I)


def posted_on(text: str | None, now: datetime) -> str | None:
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / 'Posted 30+ Days Ago' -> an ISO time."""
    m = _AGO.search(str(text or ""))
    if not m:
        return None
    word = m.group(1).lower()
    days = 0 if word == "today" else 1 if word == "yesterday" else int(m.group(2))
    return (now - timedelta(days=days)).isoformat()


def student_facet(facets) -> tuple[str, list[str]] | None:
    """The employer's own student filter, e.g. Job Type "Student/Coop (Fixed Term)", as (parameter, ids)."""
    found: dict[str, list[str]] = {}

    def walk(fs):
        for f in fs or []:
            for v in f.get("values") or []:
                if "facetParameter" in v:
                    walk([v])
                elif STUDENT.search(str(v.get("descriptor") or "")) and v.get("id"):
                    found.setdefault(str(f.get("facetParameter")), []).append(str(v["id"]))
    walk(facets if isinstance(facets, list) else [])
    for name in PREFER + tuple(found):
        if name in found:
            return name, found[name]
    return None


def base_url(board: dict) -> str:
    return f"https://{board['tenant']}.{board['wd']}.myworkdayjobs.com"


def from_workday(board: dict, posting: dict, info: dict, now: datetime, internship: bool = False) -> dict:
    base = base_url(board)
    path = posting["externalPath"]
    where = _places(info.get("location"), *(info.get("additionalLocations") or [])) if info.get("location") else ""
    start = _clean(info.get("startDate"))
    return _job(
        id=f"workday:{board['tenant']}:{path}", source="workday", company=board.get("company") or board["tenant"],
        title=_clean(info.get("title") or posting.get("title")),
        location=where or _clean(posting.get("locationsText")),
        url=info.get("externalUrl") or f"{base}/en-US/{board['site']}{path}",
        description=html_text(info.get("jobDescription")),
        posted_at=start or posted_on(posting.get("postedOn"), now), internship=internship,
    )


async def read_workday(board: dict, search: list[str], rules: Rules, now: datetime, post_json, get_json,
                       pause=asyncio.sleep, pause_seconds: float = 6) -> list[dict]:
    """Every matching-title posting on one employer's list, with its details. Raises if the list looks wrong,
    so the scan keeps the employer's stored postings open rather than closing them."""
    base = base_url(board)
    api = f"{base}/wday/cxs/{board['tenant']}/{board['site']}"
    headers = {"Origin": base, "Referer": f"{base}/en-US/{board['site']}", "Accept-Language": "en-US",
               "User-Agent": USER_AGENT}

    async def ask(facets: dict, word: str, offset: int, limit: int = PAGE) -> dict:
        body = await asyncio.to_thread(post_json, f"{api}/jobs", {"appliedFacets": facets, "limit": limit,
                                                                  "offset": offset, "searchText": word}, headers)
        await pause(pause_seconds)
        if not isinstance(body, dict) or not isinstance(body.get("jobPostings"), list):
            raise ValueError(f"Workday {board['tenant']}: unexpected reply")
        return body

    probe = await ask({}, "", 0, limit=1)
    facet = student_facet(probe.get("facets"))
    # with the employer's student filter every posting is a student one: the title need only name the role
    queries = [({facet[0]: facet[1]}, "", MAX_STUDENT_PAGES)] if facet else [({}, w, MAX_PAGES) for w in search]
    found: dict[str, dict] = {}
    for facets, word, pages in queries:
        total = None
        for n in range(pages):
            body = await ask(facets, word, n * PAGE)
            if total is None:
                total = int(body.get("total") or 0)  # only the first page carries the total
            for p in body["jobPostings"]:
                if p.get("externalPath") and title_ok(_clean(p.get("title")), rules, internship=bool(facet)):
                    found.setdefault(p["externalPath"], p)
            if (n + 1) * PAGE >= total or not body["jobPostings"]:
                break
    out = []
    for path, p in found.items():
        try:
            info = (await asyncio.to_thread(get_json, f"{api}{path}", headers=headers) or {}).get("jobPostingInfo") or {}
        except Exception:  # a posting's details failing still keeps the posting, from the list
            info = {}
        await pause(pause_seconds)
        out.append(from_workday(board, p, info, now, internship=bool(facet)))
    return out
