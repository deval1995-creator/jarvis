"""The HUD's read-only feeds (Today, Zones), the old page kept at /classic, and the new static files."""

from tests.test_api import AUTH, TOKEN, client  # noqa: F401  (client is a fixture)


def _today_fakes(monkeypatch, weather=None, news=None):
    from core import news as news_mod, weather as weather_mod

    async def fake_weather(*a, **k):
        if isinstance(weather, Exception):
            raise weather
        return weather or {"now": {"temperature": 4, "conditions": "Overcast"},
                           "days": [{"high": 7, "precip_chance_pct": 80}]}

    async def fake_news(*a, **k):
        return news or {"events": [{"title": "CPI m/m", "hm": "08:30", "at": "2026-12-08T08:30:00-05:00",
                                    "holiday": False}]}

    monkeypatch.setattr(weather_mod, "get_weather", fake_weather)
    monkeypatch.setattr(news_mod, "today", fake_news)
    monkeypatch.setattr(news_mod, "week_feed", lambda *a, **k: ([], None))


def test_today_combines_weather_news_and_market_close(client, monkeypatch):
    _today_fakes(monkeypatch)
    r = client.get("/api/today", headers=AUTH)
    assert r.status_code == 200
    d = r.json()
    assert d["weather"]["now"]["temperature"] == 4 and d["weather"]["today"]["high"] == 7
    assert d["events"][0]["title"] == "CPI m/m"
    assert "market_day" in d and "market_close" in d and "next_event" in d
    assert d["weather_error"] is None and d["news_error"] is None


def test_today_survives_a_weather_failure(client, monkeypatch):
    _today_fakes(monkeypatch, weather=RuntimeError("down"))
    d = client.get("/api/today", headers=AUTH).json()
    assert d["weather"] is None and "down" in d["weather_error"]
    assert d["events"][0]["title"] == "CPI m/m"


def test_today_needs_the_token(client):
    assert client.get("/api/today").status_code == 401


def test_next_event_comes_from_later_in_the_week(client, monkeypatch):
    _today_fakes(monkeypatch, news={"events": []})
    from core import news as news_mod
    feed = [{"date": "2099-01-06T14:00:00-05:00", "country": "USD", "impact": "High", "title": "FOMC Statement"}]
    monkeypatch.setattr(news_mod, "week_feed", lambda *a, **k: (feed, None))
    d = client.get("/api/today", headers=AUTH).json()
    assert d["next_event"]["title"] == "FOMC Statement"


def test_zones_returns_last_zones_or_empty(client, monkeypatch):
    from core import tradingview
    monkeypatch.setattr(tradingview, "last_zones", lambda: None)
    assert client.get("/api/zones", headers=AUTH).json() == {}
    z = {"price": 647.6, "resistance": [], "support": []}
    monkeypatch.setattr(tradingview, "last_zones", lambda: z)
    assert client.get("/api/zones", headers=AUTH).json() == z


def test_classic_page_carries_token(client):
    r = client.get("/classic")
    assert r.status_code == 200 and TOKEN in r.text


def test_new_page_has_swarm_and_classic_keeps_old(client):
    new = client.get("/").text
    assert 'id="swarm"' in new and "/static/swarm.js" in new and "/static/hud.js" in new and TOKEN in new
    assert 'id="transcript"' in client.get("/classic").text
    for name in ("swarm.js", "hudlogic.js", "hud.js"):
        r = client.get(f"/static/{name}")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript"), name


def test_panel_scripts_are_served_and_loaded(client):
    page = client.get("/").text
    for name in ("panels.js", "widgets.js", "market.js", "windows.js", "drawer.js"):
        assert f"/static/{name}" in page, name
        assert client.get(f"/static/{name}").status_code == 200, name


def test_hud_css_is_served_as_css(client):
    r = client.get("/static/hud.css")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/css")


def test_ticket_logic_is_served_and_loaded_by_both_pages(client):
    r = client.get("/static/ticketlogic.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    for page in ("/", "/ticket", "/classic"):  # every page that uses ticket.js
        html = client.get(page).text
        assert "/static/ticketlogic.js" in html, page
        assert html.index("/static/ticketlogic.js") < html.index("/static/ticket.js"), page


def _jobs_client(tmp_path, monkeypatch, with_settings):
    from fastapi.testclient import TestClient

    from core import db, jobs
    from core.api import create_app
    from tests.test_api import FakeBackend, no_claude_review

    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    if with_settings:
        (tmp_path / "jobs.json").write_text('{"province": "Ontario"}', encoding="utf-8")
    conn = db.connect(tmp_path / "j.db")
    jobs.save_batch(conn, [{"id": "greenhouse:lyft:1", "source": "greenhouse", "company": "Lyft",
                            "title": "Data Engineer Intern", "location": "Toronto, ON", "url": "https://x.test/1",
                            "description": "d", "terms": [], "open": True}], "greenhouse:lyft:", "2026-12-20T10:00:00+00:00")
    conn.execute("update jobs set match = 1, term = 'Summer 2027', place = 'Ontario'")
    app = create_app(conn=conn, backend_factory=FakeBackend, token=TOKEN, review_runner=no_claude_review)
    return TestClient(app, base_url="http://127.0.0.1:8765")


def test_api_jobs_off_without_settings(tmp_path, monkeypatch):
    with _jobs_client(tmp_path, monkeypatch, with_settings=False) as c:
        assert c.get("/api/jobs").status_code == 401
        d = c.get("/api/jobs", headers=AUTH).json()
    assert d == {"enabled": False, "last_scan": None, "errors": {}, "jobs": []}


def test_api_jobs_lists_matches(tmp_path, monkeypatch):
    with _jobs_client(tmp_path, monkeypatch, with_settings=True) as c:
        d = c.get("/api/jobs", headers=AUTH).json()
    assert d["enabled"] is True
    assert [(j["company"], j["url"], j["term"]) for j in d["jobs"]] == [("Lyft", "https://x.test/1", "Summer 2027")]


def test_show_jobs_is_an_allowed_tool():
    from core import tools_mcp
    assert "mcp__tools__show_jobs" in tools_mcp.ALLOWED_TOOLS


def test_jobs_tab_is_served_and_loaded(client):
    assert client.get("/static/jobs.js").status_code == 200
    html = client.get("/").text
    assert 'data-layout="jobs"' in html
    assert html.index("/static/hudlogic.js") < html.index("/static/jobs.js") < html.index("/static/drawer.js")
