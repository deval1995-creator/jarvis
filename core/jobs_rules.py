"""The Job Scout's rules: does a posting fit? Pure functions, no I/O.

Every value that says *what* is wanted (roles, term, province, cities) comes from the local
jobs.json through Rules.from_settings. The constants here are generic geography: other
provinces and states, and country names, used to tell "elsewhere" from "unclear".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

PROVINCES = {
    "ON": "ontario", "BC": "british columbia", "AB": "alberta", "QC": "quebec", "NS": "nova scotia",
    "NB": "new brunswick", "MB": "manitoba", "SK": "saskatchewan", "NL": "newfoundland",
    "PE": "prince edward island", "YT": "yukon", "NT": "northwest territories", "NU": "nunavut",
}
STATES = (
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM "
    "NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC"
).split()
COUNTRIES = [
    "usa", "us", "united states", "u.s.", "uk", "united kingdom", "england", "india", "ireland",
    "germany", "france", "australia", "new zealand", "singapore",
]
# Places a description may name that settle an unclear location as "elsewhere".
ELSEWHERE_CITIES = [
    "new york", "san francisco", "seattle", "boston", "chicago", "austin", "vancouver", "calgary",
    "montreal", "edmonton",
]
VAGUE = re.compile(r"^(remote|hybrid|on-?site|multiple locations?|various|n/?a|flexible|anywhere)$", re.I)
NOT_STATED = re.compile(r"^(n/?a|tbd|tba|none|)$", re.I)

_SEASON = r"(winter|spring|summer|fall|autumn)"
_YEAR = r"'?(20\d\d)"
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
          r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DAY = r"(?:\d{1,2}(?!\d)(?:st|nd|rd|th)?,?\s*)?"
SEASON_YEAR = re.compile(
    rf"\b{_SEASON}\s*(?:term|session|semester|internship|co-?op)?\s*(?:of\s*)?{_YEAR}\b", re.I)
YEAR_SEASON = re.compile(rf"\b(20\d\d)\s*{_SEASON}\b", re.I)
MONTH_RANGE = re.compile(
    rf"\b{_MONTH}\.?\s*{_DAY}(20\d\d)?\s*(?:-|–|—|to|through|until)\s*{_MONTH}\.?\s*{_DAY}(20\d\d)?", re.I)
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def words(ws, plural: bool = False) -> re.Pattern | None:
    """Whole-word, case-ignored match for any of ws (None when ws is empty)."""
    ws = [w for w in ws if w]
    if not ws:
        return None
    alt = "|".join(re.escape(w.lower()) + ("s?" if plural else "") for w in sorted(ws, key=len, reverse=True))
    return re.compile(rf"(^|[^a-z0-9])({alt})([^a-z0-9]|$)", re.I)


def _season(word: str) -> str:
    w = word.lower()
    return {"spring": "Winter", "autumn": "Fall"}.get(w, w.capitalize())


@dataclass
class Rules:
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    province: str = ""
    province_code: str = ""
    country: str = ""
    cities: list[str] = field(default_factory=list)
    shared_cities: list[str] = field(default_factory=list)
    max_age_days: int | None = None

    @classmethod
    def from_settings(cls, d: dict) -> "Rules":
        low = lambda k: [str(x).lower() for x in d.get(k) or []]  # noqa: E731
        return cls(
            include=low("include"), exclude=low("exclude"), roles=low("roles"),
            terms=[str(t) for t in d.get("terms") or []],
            province=str(d.get("province") or ""), province_code=str(d.get("province_code") or "").upper(),
            country=str(d.get("country") or ""), cities=low("cities"), shared_cities=low("shared_cities"),
            max_age_days=d.get("max_age_days"),
        )

    def __post_init__(self):
        self._include, self._exclude = words(self.include), words(self.exclude)
        self._roles = words(self.roles, plural=True)
        code = self.province_code.upper()
        here = [self.province.lower()] if self.province else []
        # codes are matched in capitals only: "New York, NY, on-site" is not Ontario
        self._here = re.compile(r"|".join([rf"\b{re.escape(p)}\b" for p in here]) or r"(?!)", re.I)
        self._here_code = re.compile(rf",\s*{code}\b") if code else None
        other_codes = [c for c in list(PROVINCES) + STATES if c != code]
        other_names = [n for c, n in PROVINCES.items() if c != code] + ["québec"]
        self._out_code = re.compile(rf",\s*({'|'.join(other_codes)})\b")
        self._out = re.compile(
            rf"(^|[^a-z0-9])({'|'.join(re.escape(n) for n in other_names + COUNTRIES)})([^a-z0-9]|$)", re.I)
        self._country = words([self.country]) if self.country else None
        self._cities = words(self.cities)
        self._shared = words(self.shared_cities)
        own = [c for c in self.cities if c not in self.shared_cities]
        self._desc_here = words(here + own)
        self._desc_out = re.compile(
            r"remote (?:in|within|across) the (?:us|united states)"
            rf"|(^|[^a-z0-9])({'|'.join(re.escape(n) for n in ELSEWHERE_CITIES + other_names + ['united states', 'u.s.', 'usa'])})([^a-z0-9]|$)",
            re.I)
        self._desc_codes = re.compile(rf",\s*({'|'.join(other_codes)})\b")  # capitals only in prose


def title_ok(title: str, r: Rules, internship: bool = False) -> bool:
    """The title names a wanted role, isn't senior, and says intern/co-op (unless the feed lists only internships)."""
    t = title or ""
    return bool((internship or (r._include and r._include.search(t))) and r._roles and r._roles.search(t)
                and not (r._exclude and r._exclude.search(t)))


def terms_of(text: str | None) -> list[tuple[str, str]]:
    """Every term the text names, as (term, the words it came from), in reading order."""
    t = re.sub(r"\s+", " ", text or "")
    found: list[tuple[int, str, str]] = []
    for m in SEASON_YEAR.finditer(t):
        found.append((m.start(), f"{_season(m.group(1))} {m.group(2)}", m.group(0)))
    for m in YEAR_SEASON.finditer(t):
        found.append((m.start(), f"{_season(m.group(2))} {m.group(1)}", m.group(0)))
    for m in MONTH_RANGE.finditer(t):
        year = m.group(2) or m.group(4)
        if not year:
            continue
        month = MONTHS.index(m.group(1)[:3].lower())
        season = "Winter" if month < 4 else "Summer" if month < 8 else "Fall"
        found.append((m.start(), f"{season} {year}", m.group(0).strip()))
    return [(term, said) for _, term, said in sorted(found)]


def read_term(title: str, description: str | None, listed: list[str] | None, r: Rules) -> dict:
    found: list[tuple[str, str]] = []
    for x in listed or []:
        x = str(x).strip()
        if NOT_STATED.match(x):
            continue
        named = terms_of(x)
        found += [(term, f"listed: {x}") for term, _ in named] or [(x, f"listed: {x}")]
    found += terms_of(title) + terms_of(description)
    if not found:
        return {"keep": True, "term": "not stated", "said": "" if description else "(no description)"}
    for term, said in found:
        if term in r.terms:
            return {"keep": True, "term": term, "said": said}
    seen = list(dict.fromkeys(term for term, _ in found))
    return {"keep": False, "term": " / ".join(seen), "said": found[0][1]}


def place(part: str, r: Rules) -> str:
    """One place from a location field: "in" the province, "out" of it, or "unclear"."""
    p = (part or "").strip()
    if not p or VAGUE.match(p):
        return "unclear"
    own = r._cities.search(p) if r._cities else None
    if own and not (r._shared and r._shared.fullmatch(own.group(2))) and r.country:
        p = re.sub(r",\s*CA\b", f", {r.country}", p)  # "Toronto, CA": the country, not California
    if r._here.search(p) or (r._here_code and r._here_code.search(p)):
        return "in"
    if r._out_code.search(p) or r._out.search(p):
        return "out"
    in_country = bool(r._country and r._country.search(p))
    if re.search(r"\bremote\b", p, re.I):
        return "in" if in_country else "unclear"
    city = r._cities.search(p) if r._cities else None
    if city:
        shared = r._shared and r._shared.fullmatch(city.group(2))
        return "unclear" if shared and not in_country else "in"
    return "unclear" if in_country else "out"


def _sentence(text: str, m: re.Match) -> str:
    start = text.rfind(".", 0, m.start()) + 1
    end = text.find(".", m.end())
    return text[start:end if end >= 0 else len(text)].strip()[:160]


def read_location(location: str | None, description: str | None, r: Rules) -> dict:
    parts = [p for p in re.split(r";|\||•| / |\s+or\s+", location or "") if p.strip()] or [""]
    seen = [(p.strip(), place(p, r)) for p in parts]
    for p, kind in seen:
        if kind == "in":
            return {"keep": True, "where": r.province, "said": p}
    if all(kind == "out" for _, kind in seen):
        return {"keep": False, "where": "elsewhere", "said": location or ""}
    d = re.sub(r"\s+", " ", description or "")
    if not d:
        return {"keep": True, "where": "location unclear", "said": "(no description)"}
    m = r._desc_here.search(d) if r._desc_here else None
    if m:
        return {"keep": True, "where": r.province, "said": "description: " + _sentence(d, m)}
    m = r._desc_out.search(d) or r._desc_codes.search(d)
    if m:
        return {"keep": False, "where": "elsewhere", "said": "description: " + _sentence(d, m)}
    return {"keep": True, "where": "location unclear", "said": "description says nothing"}


def _when(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def judge(job: dict, r: Rules, now: datetime) -> dict:
    loc = read_location(job.get("location"), job.get("description"), r)
    term = read_term(job.get("title") or "", job.get("description"), job.get("terms"), r)
    posted = _when(job.get("posted_at"))
    if not title_ok(job.get("title") or "", r, bool(job.get("internship"))):
        why = "not data engineering"
    elif not job.get("open"):
        why = "closed"
    elif r.max_age_days and posted and now - posted > timedelta(days=r.max_age_days):
        why = "too old"
    elif not loc["keep"]:
        why = f"not in {r.province}"
    elif not term["keep"]:
        why = f"term {term['term']}"
    else:
        why = "match"
    return {"match": why == "match", "why": why, "term": term["term"], "term_said": term["said"],
            "place": loc["where"], "place_said": loc["said"]}
