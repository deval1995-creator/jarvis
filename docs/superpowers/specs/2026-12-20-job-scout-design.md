# Job Scout in Jarvis: design

## Why

Deval is looking for a data engineering internship or co-op for the program's work term. A job search already exists in the old desk (`Tempo_Automation\desk`, Node), but it is a separate app that has been stopped since 11 Dec, and its search is wider than wanted. Deval wants the search inside the Jarvis Deval uses every day, and narrowed to data engineering only. This is the first step: finding jobs. Ranking against the resume and applying are later steps.

## Goals

- Jarvis finds new **data engineering** internship and co-op postings on its own, on a schedule.
- New matches show in a **Jobs window in the HUD**, with a link to each posting, and a **silent pop-up** when new ones appear.
- The same job found twice (two boards, or a re-post) shows once.

## Non-goals (for this step)

- Ranking against the resume, and applying (later steps).
- LinkedIn search: added later, see "Added sources" below.
- Retiring or changing the old desk. It stays as it is (stopped). My call: it is not touched, so nothing relied on breaks; it can be retired it later.

## Anti-goals

- Never speak about jobs, and never interrupt during market hours. A job pop-up must never cover or delay anything trading-related.
- No personal details in the repo (public): the home area, target terms, company list and filters live in `%LOCALAPPDATA%\Jarvis\jobs.json`, not in code, tests or docs.
- A job board that is down or slow must never slow or break the Core: every fetch has a timeout, runs off the event loop, and a failure is logged and skipped.

## Approaches considered

1. **A Jobs window in the HUD plus a silent pop-up** (picked by Deval). Quiet; Deval looks when convenient.
2. The same, but spoken. Rejected: it can interrupt a trade.
3. One morning summary at a set time. Rejected: jobs found later in the day wait until tomorrow, and early applicants are screened first.

How it's built: **a port of the desk's Scout to Python inside the Core** (my call). The alternatives were calling the old Node desk from Jarvis (two apps to keep running, the setup this moves away from) or reading the desk's database (same problem). The desk's Scout is ~700 lines, and the part needed (boards, filters, duplicates) is about half of it.

## What it does

**Sources** (public JSON, no login), as in the desk: the SimplifyJobs Summer 2027 list, and company boards on Greenhouse, Lever and Ashby. The list of companies is in `jobs.json`, seeded from the desk's list.

**Filter.** A posting matches when all of these hold:
- the title says intern, internship, co-op, work term or student, and not senior, staff, principal, manager, director, new grad or PhD;
- the title names one of these roles: data engineer, data engineering, ETL, ELT, data pipeline, data platform (Deval's list; nothing wider);
- the term is the one wanted (Summer 2027 today), or the posting doesn't say. The term is read from the board's term field, the title **and the description** (see "Reading the term" below). "N/A", "TBD" and an empty list count as not saying (the desk wrongly dropped "N/A");
- the location is in the wanted province, anywhere in it (Deval's choice); see "Reading the location" below;
- it is still open on its board;
- it was posted within `max_age_days`.
Every word is matched as a whole word, case ignored ("intern" doesn't match "internal", "ON" doesn't match "Boston"). All of these values live in `jobs.json`.

**Reading the term.** Titles and term fields often don't say, or say wrongly; descriptions usually do ("Winter Term: January 4 – April 30, 2027", "a summer term position (May to August 2027)"). So, for every posting that passes the other rules:
- **Where the text comes from:** Greenhouse, Lever and Ashby return the description with the posting. SimplifyJobs postings link out, so the Scout fetches that page's text once (a few a day). The text is stored with the job, never fetched twice.
- **What counts as a term:** a season with a year in either order ("Summer 2027", "Winter Term 2027", "2027 Winter"; spring counts as winter, autumn as fall), or a month range with a year ("May to August 2027", "January 4 – April 30, 2027", "May 17, 2027 - December 17, 2027"), whose start month gives the season: January–April winter, May–August summer, September–December fall. A lone month ("returning to school in September 2027") is not a term.
- **Decision:** the wanted term found anywhere → keep (a May–December 8-month term starts in May, so it's kept). Only other terms found → drop. Nothing found → keep, shown as "term not stated" so Deval can check.
- The window shows the term and the words it came from.

Tried on the 16 Ontario data engineering postings the desk saved (20 Dec): every decision right, including Super.com (Winter, dropped), General Motors ("2027 Winter", dropped), Saputo ("May 10 to August 13, 2027", kept) and Rivian/VW ("May 17, 2027 - December 17, 2027", kept). These become the tests.

**Reading the location.** A location field may list several places (split on `;`, `|`, `•`, ` / ` and " or "); the posting matches if any one is in Ontario. Each place is one of three:
- **Ontario:** it says "Ontario", or "ON" after a comma ("Oshawa, ON", "ON, Canada"); or it names a city on the Ontario city list (in `jobs.json`) and no other state, province or country ("Toronto, Canada"); or it is remote in Canada ("Remote in Canada").
- **Elsewhere:** it names another state or province code after a comma ("Cambridge, MA", "Vancouver, BC"), or another country ("London, UK", "Remote in USA", "United States"), or a city not on the list. This is fix 2: a city name alone no longer wins over the state after it, so "Cambridge, MA" is not Cambridge, Ontario.
- **Unclear:** empty, or "Remote", "Hybrid", "Multiple locations" and the like with no country; "Canada" alone; or a city whose name is shared with a better-known place elsewhere (London, Cambridge, Waterloo, Hamilton, Windsor, Kingston, Burlington, Milton, Concord, Richmond Hill, Peterborough, Belleville) with no province or country.

Any Ontario place → match. Only "elsewhere" → no match. Otherwise (Deval's ask, 20 Dec) the **description** decides: it names Ontario or an Ontario city whose name isn't shared → match; it names only places elsewhere (US remote, a US or other Canadian city) → no match; it says nothing → kept, shown as "location unclear" so Deval can check. The window shows where the location came from.

Tried on the 153 data engineering internship titles the desk saved (20 Dec): 16 kept as Ontario, 137 dropped, all correctly, including Cambridge, MA; London, UK; Vancouver and Calgary; and "Remote in USA". None of those needed the description, so the unclear cases are tested with written examples.

**Schedule.** Weekdays every hour 07:00–20:00 ET, otherwise every 3 hours. A run that's due while one is running waits. It runs on weekends too (boards post then), but quietly as always.

**Store.** A `jobs` table in `jarvis.db`: id (source + its id), source, company, title, location, url, posted_at, first_seen, last_seen, open, match, dupe_of. A job no longer on its board is marked closed.

**Duplicates.** Same company (normalised) and the same title words in the same city = one job; the first one found is kept.

**Showing it.**
- After a run that found new matches: a pop-up, never spoken: "2 new data engineering jobs: Stripe, Databricks." It opens or refreshes the Jobs window.
- The Jobs window lists open matches, newest first (up to 20): company · title, location · term · source, "new" for the last 24 h, and the posting's link. It can be opened any time from the HUD's routines list ("Job scout: run now") and by asking Jarvis.
- `GET /api/jobs` returns the same list, for the HUD and later steps.

**Links in windows.** HUD window items don't carry links yet. Items get an optional `url` (http/https only, anything else dropped) shown as a link that opens in the browser. Other windows are unaffected.

Not filtered on, for now: AWS. Deval's choice: first see what the six roles find; an AWS filter or tag can come later.

## Left to the builder

The exact layout of `jobs.json`, the module split, and the fetch library (the Core already uses `urllib`); the wording of the window and the pop-up, within the above.

## Added sources: Workday and LinkedIn (2026-12-23)

The public boards and the SimplifyJobs list are mostly US jobs, and on their own they find about two
Ontario matches. Most Canadian employers post on their own Workday sites or on LinkedIn, so the Scout
reads both. Both feed the same store, rules, duplicate finder and Jobs tab.

**Workday** (`core/jobs_workday.py`): each employer's public job list, no login. For each role word,
the list is searched (`POST /wday/cxs/{tenant}/{site}/jobs`, 20 a page, up to 3 pages). Each posting
whose title passes is then read for its description, places and date. Workday turns away requests
that don't name its own career page, so each request sends Origin and Referer, an honest User-Agent,
and a pause (6 s by default). A reply in the wrong shape raises, so that employer's stored postings
stay open.

**LinkedIn** (`core/jobs_linkedin.py`): search only. It uses the LinkedIn MCP server over stdio with
the saved session, and only `search_jobs` and `get_job_details` get through (`guarded`).
- **Each window:** one search with that window's words, one page. A posting's details are read
  only when its term or place is still open, within a daily budget (8 by default).
- **Login wall:** if LinkedIn asks for a login or a security check, it stops for the day and the
  Jobs tab shows why.
- **Closing:** a search shows only one page, so LinkedIn rows are never closed by a scan. They close
  once they haven't been seen for 14 days.

**When:** both run once in each of two windows a day, 07:30–09:00 and 16:30–18:00 ET, outside market
hours, so the PC isn't loaded mid-trade. The run time inside a window changes from day to day. A
missed window isn't made up. LinkedIn runs on weekdays only, Workday every day. Pressing Run reads
the boards only.

**Settings** (local `jobs.json`; the values here are examples):

```json
"workday": {"boards": [{"tenant": "example", "wd": "wd3", "site": "Careers", "company": "Example Bank"}],
            "search": ["data engineer", "ETL"], "pause_seconds": 6},
"linkedin": {"searches": ["data engineer intern", "data engineering co-op"], "location": "Ontario, Canada",
             "date_posted": "past_week", "weekdays_only": true, "details_per_day": 8,
             "command": ["uvx", "mcp-server-linkedin==4.29.0", "--transport", "stdio"]}
```
