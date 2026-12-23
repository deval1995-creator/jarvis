"""The Job Scout's feeds: public job boards (no login) turned into one job shape.

A job is {"id", "source", "company", "title", "location", "url", "description", "terms",
"posted_at", "open", "internship"}. Only internship-looking postings are kept; the rules
decide the rest. Network calls here are blocking; the scan runs them with asyncio.to_thread.
"""
from __future__ import annotations

import html
import json
import re
import urllib.request
from datetime import datetime, timezone

INTERNISH = re.compile(r"(^|[^a-z0-9])(intern|internship|interns|co-?op|co op|work term|student)([^a-z0-9]|$)", re.I)
USER_AGENT = "jarvis-job-scout/1"
MAX_TEXT = 20000
MAX_BYTES = 80_000_000  # the biggest feeds (Greenhouse with content, the SimplifyJobs list) run to tens of MB


def html_text(s: str | None) -> str | None:
    """Plain text from HTML that may be escaped once more (Greenhouse escapes its content)."""
    if s is None:
        return None
    t = html.unescape(html.unescape(str(s)))
    t = re.sub(r"<(script|style)\b.*?</\1>", " ", t, flags=re.I | re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t.replace("\xa0", " ")).strip()
    t = re.sub(r" ([.,;:!?)])", r"\1", t)  # "<b>2027</b>." -> "2027."
    return t[:MAX_TEXT]


def _clean(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _iso(v) -> str | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        secs = v / 1000 if v > 1e11 else v  # Lever gives milliseconds
        return datetime.fromtimestamp(secs, tz=timezone.utc).isoformat()
    return str(v)


def _places(*xs) -> str:
    seen: list[str] = []
    for x in xs:
        x = _clean(x)
        if x and x not in seen:
            seen.append(x)
    return "; ".join(seen)


def _job(**kw) -> dict:
    base = {"description": None, "terms": [], "posted_at": None, "open": True, "internship": False}
    base.update(kw)
    return base


def from_greenhouse(body: dict, slug: str) -> list[dict]:
    out = []
    for j in (body or {}).get("jobs") or []:
        title = _clean(j.get("title"))
        if not INTERNISH.search(title):
            continue
        out.append(_job(
            id=f"greenhouse:{slug}:{j.get('id')}", source="greenhouse", company=_clean(j.get("company_name")) or slug,
            title=title, location=_clean((j.get("location") or {}).get("name")), url=j.get("absolute_url") or "",
            description=html_text(j.get("content")), posted_at=_iso(j.get("first_published") or j.get("updated_at")),
        ))
    return out


def from_lever(body: list, board: dict) -> list[dict]:
    slug, company = board.get("slug"), board.get("company") or board.get("slug")
    out = []
    for j in body if isinstance(body, list) else []:
        title = _clean(j.get("text"))
        if not INTERNISH.search(title):
            continue
        cats = j.get("categories") or {}
        parts = [_clean(j.get("descriptionPlain"))]
        for item in j.get("lists") or []:
            parts += [_clean(item.get("text")), html_text(item.get("content")) or ""]
        parts.append(_clean(j.get("additionalPlain")))
        out.append(_job(
            id=f"lever:{slug}:{j.get('id')}", source="lever", company=company, title=title,
            location=_places(cats.get("location"), *(cats.get("allLocations") or [])), url=j.get("hostedUrl") or "",
            description=" ".join(p for p in parts if p)[:MAX_TEXT] or None, posted_at=_iso(j.get("createdAt")),
        ))
    return out


def from_ashby(body: dict, board: dict) -> list[dict]:
    slug, company = board.get("slug"), board.get("company") or board.get("slug")
    out = []
    for j in (body or {}).get("jobs") or []:
        title = _clean(j.get("title"))
        if j.get("isListed") is False or not (INTERNISH.search(title) or j.get("employmentType") == "Intern"):
            continue
        out.append(_job(
            id=f"ashby:{slug}:{j.get('id')}", source="ashby", company=company, title=title,
            location=_places(j.get("location"), *[s.get("location") for s in j.get("secondaryLocations") or []]),
            url=j.get("jobUrl") or "", description=_clean(j.get("descriptionPlain"))[:MAX_TEXT] or None,
            posted_at=_iso(j.get("publishedAt")), internship=j.get("employmentType") == "Intern",
        ))
    return out


def from_simplify(body: list) -> list[dict]:
    """The SimplifyJobs list carries only internships, so every visible entry counts as one."""
    out = []
    for x in body if isinstance(body, list) else []:
        if x.get("is_visible") is False:
            continue
        out.append(_job(
            id=f"simplify:{x.get('id')}", source="simplify", company=_clean(x.get("company_name")),
            title=_clean(x.get("title")), location=_places(*(x.get("locations") or [])), url=x.get("url") or "",
            terms=[_clean(t) for t in x.get("terms") or []], posted_at=_iso(x.get("date_posted")),
            open=x.get("active") is True, internship=True,
        ))
    return out


def feeds(sources: dict) -> list[dict]:
    """Every feed to read, boards first so a board's copy of a posting wins over the list's."""
    out = []
    for slug in sources.get("greenhouse") or []:
        out.append({"name": f"greenhouse:{slug}", "scope": f"greenhouse:{slug}:",
                    "url": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
                    "parse": lambda body, s=slug: from_greenhouse(body, s)})
    for b in sources.get("lever") or []:
        out.append({"name": f"lever:{b['slug']}", "scope": f"lever:{b['slug']}:",
                    "url": f"https://api.lever.co/v0/postings/{b['slug']}?mode=json",
                    "parse": lambda body, b=b: from_lever(body, b)})
    for b in sources.get("ashby") or []:
        out.append({"name": f"ashby:{b['slug']}", "scope": f"ashby:{b['slug']}:",
                    "url": f"https://api.ashbyhq.com/posting-api/job-board/{b['slug']}",
                    "parse": lambda body, b=b: from_ashby(body, b)})
    simplify = sources.get("simplify") or {}
    if simplify.get("enabled", True) and simplify.get("url"):
        out.append({"name": "simplify", "scope": "simplify:", "url": simplify["url"], "parse": from_simplify})
    return out


def _get(url: str, timeout: float, headers: dict | None = None, data: bytes | None = None) -> bytes:
    if not str(url or "").lower().startswith(("https://", "http://")):
        raise ValueError(f"not a web address: {str(url)[:80]!r}")  # never file:, ftp: ... from a feed
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Accept": "*/*", **(headers or {})})
    with urllib.request.urlopen(req, timeout=min(timeout, 30)) as resp:  # noqa: S310 (https feeds from settings)
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        return resp.read(MAX_BYTES)


def get_json(url: str, timeout: float = 30, headers: dict | None = None) -> object:
    return json.loads(_get(url, timeout, headers).decode("utf-8", "replace"))


def post_json(url: str, payload: dict, headers: dict | None = None, timeout: float = 30) -> object:
    body = json.dumps(payload).encode("utf-8")
    h = {"Content-Type": "application/json", "Accept": "application/json", **(headers or {})}
    return json.loads(_get(url, timeout, h, body).decode("utf-8", "replace"))


def get_text(url: str, timeout: float = 30) -> str:
    return html_text(_get(url, timeout).decode("utf-8", "replace")) or ""
