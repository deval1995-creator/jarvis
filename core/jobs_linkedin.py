"""The Job Scout's LinkedIn source: search only, through the LinkedIn MCP server and the saved LinkedIn session.

It never applies, messages, connects or saves: guarded() lets through only the search and the job details.
Volume stays human-sized: one search a window (two windows a day), one page, and a small daily budget of
job details, read only where the title and place leave the term or place open. If LinkedIn asks for a
login or a security check, the reader stops (Blocked) and the scan leaves LinkedIn alone for the day.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from core.jobs_rules import Rules, judge, title_ok

ALLOWED = {"search_jobs", "get_job_details"}
COMMAND = ["uvx", "mcp-server-linkedin==4.29.0", "--transport", "stdio"]
BLOCKED = re.compile(r"log ?in|sign ?in|session (has )?expired|captcha|security check|checkpoint|verify (that )?you",
                     re.I)
NOISE = [re.compile(p, re.I) for p in (
    r"^·$", r"^Be an early applicant$", r"^Easy Apply$", r"^Actively reviewing applicants$", r"^Promoted$",
    r"^Viewed$", r"^Applied$", r"^\d+\+? (second|minute|hour|day|week|month|year)s? ago$", r"^We found more results",
    r"^We had trouble finding", r"^No results found", r"^Try shortening", r"alumni works? here$",
    r"connections? works? here$", r"benefits?$", r"\b(CA|US)?\$\s?\d|\d+(\.\d+)?K?\s?(CAD|USD)|/yr\b|/hr\b",
    r"^Are these results helpful", r"^Your feedback helps", r"^\d+$", r"^Next$", r"^\d+ results?$",
)]
POSTED = re.compile(r"^(?:Re)?[Pp]osted (\d+)\+? (second|minute|hour|day|week|month|year)s? ago$")
UNIT = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400,
        "year": 365 * 86400}
TERM = re.compile(r"\b(spring|summer|fall|winter)\s*(20\d\d)\b", re.I)


class Blocked(RuntimeError):
    """LinkedIn wants a login or a security check: stop, and don't try again today."""


def parse_search(payload: dict, now: datetime) -> list[dict]:
    """search_jobs -> jobs. The cards come as text in the same order as job_ids, each ending "Posted ... ago"
    (or Viewed/Applied/Saved). If the counts differ, the pairing can't be trusted and this raises."""
    ids = [str(i) for i in payload.get("job_ids") or []]
    lines = [x.strip() for x in str((payload.get("sections") or {}).get("search_results") or "").split("\n")]
    cards, chunk = [], []
    for line in lines:
        posted = POSTED.match(line)
        if not posted and line not in ("Viewed", "Applied", "Saved"):
            chunk.append(line)
            continue
        if "How AI search works" in chunk:
            chunk = chunk[len(chunk) - chunk[::-1].index("How AI search works"):]
        body = [re.sub(r"\s*\(Verified job\)$", "", re.sub(r"^Selected,\s*", "", x)).strip() for x in chunk]
        body = [x for x in body if x and not any(n.search(x) for n in NOISE)]
        body = [x for k, x in enumerate(body) if k == 0 or x != body[k - 1]]
        when = None
        if posted:
            when = (now - timedelta(seconds=int(posted.group(1)) * UNIT[posted.group(2)])).isoformat()
        cards.append({"title": body[0] if body else "", "company": body[1] if len(body) > 1 else "",
                      "location": body[2] if len(body) > 2 else "", "posted_at": when})
        chunk = []
    if len(cards) != len(ids):
        raise ValueError(f"could not pair {len(cards)} result cards with {len(ids)} job ids")
    out = []
    for c, jid in zip(cards, ids):
        if not c["title"]:
            continue
        url = f"https://www.linkedin.com/jobs/view/{jid}/"
        out.append({"id": f"linkedin:{jid}", "source": "linkedin", "company": c["company"] or "Unknown",
                    "title": c["title"], "location": c["location"], "url": url, "description": None,
                    "terms": [f"{s.capitalize()} {y}" for s, y in TERM.findall(c["title"])],
                    "posted_at": c["posted_at"], "open": True, "internship": False})
    return out


def job_text(payload: dict) -> str:
    """The posting itself from get_job_details: from "About the job" to "… more", without the people block."""
    t = str((payload.get("sections") or {}).get("job_posting") or "")
    if "About the job" in t:
        t = t.split("About the job", 1)[1]
    for end in ("… more", "Set alert for similar jobs"):
        t = t.split(end, 1)[0]
    return re.sub(r"\s+", " ", t).strip()[:20000]


def payload_of(body: dict, is_error: bool = False) -> dict:
    text = json.dumps(body)[:4000]
    results = ""
    if isinstance(body, dict) and not body.get("job_ids"):  # a wall shows instead of results, never beside them
        results = str((body.get("sections") or {}).get("search_results") or "")
    if BLOCKED.search(results) or (is_error and BLOCKED.search(text)):
        raise Blocked(f"LinkedIn wants a login or a security check: {text[:200]}")
    if is_error:
        raise RuntimeError(f"LinkedIn: {text[:300]}")
    return body


def guarded(call):
    async def safe(name: str, args: dict) -> dict:
        if name not in ALLOWED:
            raise PermissionError(f"the Job Scout never calls LinkedIn's {name}")
        return await call(name, args)
    return safe


def _wait(cfg: dict) -> float:
    lo, hi = (list(cfg.get("pause_seconds") or [25, 70]) + [70])[:2]
    return random.uniform(float(lo), float(hi))


async def read_linkedin(cfg: dict, index: int, rules: Rules, now: datetime, call, described: set[str],
                        budget: int, pause=asyncio.sleep) -> tuple[list[dict], int]:
    """One search (the window's own words), then details for open questions within today's budget."""
    call = guarded(call)
    searches = cfg.get("searches") or ["data engineer intern"]
    args = {"keywords": searches[index % len(searches)], "location": cfg.get("location") or "Ontario, Canada",
            "date_posted": cfg.get("date_posted") or "past_week", "max_pages": 1}
    found = [j for j in parse_search(await call("search_jobs", args), now) if title_ok(j["title"], rules)]
    used = 0
    for j in found:
        if used >= budget or j["id"] in described:
            continue
        v = judge(j, rules, now)
        if not v["match"] or (v["term"] != "not stated" and v["place"] != "location unclear"):
            continue
        await pause(_wait(cfg))
        used += 1
        j["description"] = job_text(await call("get_job_details", {"job_id": j["id"].split(":", 1)[1]}))
    return found, used


def leaf(e: BaseException) -> BaseException:
    """The first real error inside (nested) task-group errors, so a login wall still reads as Blocked."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return e


def body_of(res) -> dict:
    """A tool result as a dict, from structuredContent where the mcp library has it, else from the text."""
    body = getattr(res, "structuredContent", None)
    if isinstance(body, dict) and "result" in body and len(body) == 1:
        body = body["result"]
    if not isinstance(body, dict):
        text = "".join(getattr(c, "text", "") or "" for c in getattr(res, "content", None) or [])  # one reply may come in pieces
        try:  # the first JSON value; the server may add a notice after it ("Update available: ...")
            body = json.JSONDecoder().raw_decode(text.strip())[0]
        except ValueError:
            body = {"error": text}
        if not isinstance(body, dict):
            body = {"error": text}
    return payload_of(body, is_error=bool(getattr(res, "isError", False)))


@asynccontextmanager
async def session(cfg: dict):
    """Start the LinkedIn MCP server (stdio) on the saved session; yields call(name, args) -> payload."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    cmd = list(cfg.get("command") or COMMAND)
    env = {**os.environ, "UV_HTTP_TIMEOUT": "300", **{str(k): str(v) for k, v in (cfg.get("env") or {}).items()}}
    try:
        async with stdio_client(StdioServerParameters(command=cmd[0], args=cmd[1:], env=env)) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()

                async def call(name: str, args: dict) -> dict:
                    return body_of(await s.call_tool(name, args))

                yield guarded(call)
    except BaseExceptionGroup as e:
        raise leaf(e) from e
