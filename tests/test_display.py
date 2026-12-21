import asyncio

from fastapi.testclient import TestClient

from core import connectors, db
from core.api import create_app
from core.display_mcp import MAX_WINDOWS, WindowBoard, clean_window
from tests.fakes import FakeBackend

PORTFOLIO = {
    "title": "IBKR Portfolio", "subtitle": "as of 14:32 ET",
    "stats": [{"label": "Net liq", "value": "$30,000"}, {"label": "Day P&L", "value": "+$412", "tone": "up"}],
    "table": {"columns": ["Symbol", "Qty", "P&L"], "rows": [["AAPL", "10", "+$120"], ["TSLA", "5", "-$40"]]},
    "note": "Account U123",
}


def test_window_is_cleaned_to_known_plain_fields():
    w = clean_window({**PORTFOLIO, "html": "<script>x</script>", "stats": [{"label": "a", "value": 5, "tone": "evil"}]})
    assert "html" not in w
    kinds = [p["type"] for p in w["panels"]]
    assert kinds == ["stats", "table"]  # old single-section fields become panels
    assert w["panels"][0]["stats"] == [{"label": "a", "value": "5", "tone": "neutral"}]
    assert w["panels"][1]["table"]["rows"][1] == ["TSLA", "5", "-$40"]
    assert w["size"] == "medium" and w["columns"] == 1


def test_panels_charts_and_sizes():
    w = clean_window({"title": "P&L", "size": "full", "columns": 9, "panels": [
        {"type": "chart", "title": "Daily P&L", "span": 2,
         "chart": {"kind": "bar", "x": ["Mon", "Tue"], "series": [{"name": "P&L", "values": [120, "-$40", "oops"]}], "unit": "$"}},
        {"type": "chart", "chart": {"kind": "pie", "series": [{"values": [60, 40]}]}},
        {"type": "chart", "chart": {"kind": "radar", "series": [{"values": [1]}]}},   # unknown kind: dropped
        {"type": "chart", "chart": {"kind": "line", "series": [{"values": ["x", None]}]}},  # no numbers: dropped
        {"type": "text", "text": "Mostly flat."},
        {"type": "nope"},
    ]})
    assert w["size"] == "full" and w["columns"] == 3
    assert [p["type"] for p in w["panels"]] == ["chart", "chart", "text"]
    bar = w["panels"][0]
    assert bar["span"] == 2 and bar["title"] == "Daily P&L"
    assert bar["chart"]["series"][0]["values"] == [120.0, -40.0, None]
    assert bar["chart"]["x"] == ["Mon", "Tue", "3"]  # labels padded to the values
    assert w["panels"][1]["chart"]["x"] == ["1", "2"]


def test_graph_or_chart_defaults_to_large():
    assert clean_window({"title": "g", "graph": {"nodes": [{"id": "a", "label": "A"}]}})["size"] == "large"


def test_board_opens_replaces_closes_and_caps():
    events = []

    async def on_change(e):
        events.append(e["type"])

    async def run():
        b = WindowBoard(on_change)
        w = await b.show(PORTFOLIO)
        again = await b.show({"title": "IBKR Portfolio", "replace": w["id"]})
        assert again["id"] == w["id"] and len(b.list()) == 1
        for i in range(MAX_WINDOWS + 2):
            await b.show({"title": f"w{i}"})
        assert len(b.list()) == MAX_WINDOWS
        assert await b.close("all") and b.list() == []

    asyncio.run(run())
    assert events[0] == "window" and "window_closed" in events


def test_windows_api(tmp_path):
    async def no_review(*a):
        return {"memories": [], "summary": ""}, None

    app = create_app(conn=db.connect(tmp_path / "j.db"), backend_factory=FakeBackend, token="t", review_runner=no_review)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        w = asyncio.run(app.state.board.show(PORTFOLIO))
        h = {"X-Jarvis-Token": "t"}
        assert [x["id"] for x in c.get("/api/windows", headers=h).json()] == [w["id"]]
        assert c.delete(f"/api/windows/{w['id']}", headers=h).json() == {"closed": [w["id"]]}
        assert c.get("/api/windows", headers=h).json() == []
        assert c.get("/api/windows").status_code == 401


def test_ibkr_is_read_only():
    p = "mcp__claude_ai_Interactive_Brokers_IBKR__"
    assert p + "get_account_positions" in connectors.ALLOWED_TOOLS
    assert p + "create_order_instruction" in connectors.DISALLOWED_TOOLS
    assert p + "create_order_instruction" not in connectors.NEEDS_APPROVAL
    assert not connectors.reads_outside_content(p + "get_account_positions")
    assert connectors.reads_outside_content("mcp__claude_ai_Gmail__get_thread")


def test_diagram_is_cleaned_and_rows_kept():
    w = clean_window({"title": "d", "panels": [{"type": "diagram", "diagram": {
        "lanes": [{"id": "a", "label": "A", "onclick": "x"}, {"id": "b", "label": "B"}, {"id": "empty", "label": "E"}],
        "nodes": [{"id": "1", "lane": "a", "row": 2, "label": "One", "detail": "d"},
                  {"id": "2", "lane": "a", "row": 2, "label": "Two"},      # same row: moved to a free one
                  {"id": "3", "lane": "b", "label": "<b>Three</b>"},       # no row: the first free
                  {"id": "4", "lane": "nowhere", "label": "Lost"}],        # unknown lane: dropped
        "edges": [{"from": "1", "to": "3", "label": "go"}, {"from": "1", "to": "4"}, {"from": "2", "to": "2"}],
    }}]})
    assert w["size"] == "large"
    d = w["panels"][0]["diagram"]
    assert [ln["id"] for ln in d["lanes"]] == ["a", "b"] and "onclick" not in d["lanes"][0]
    assert [(n["id"], n["row"]) for n in d["nodes"]] == [("1", 2), ("2", 0), ("3", 0)]
    assert d["nodes"][2]["label"] == "<b>Three</b>"  # plain text; the page sets it with textContent
    assert d["edges"] == [{"from": "1", "to": "3", "label": "go"}]


def test_architecture_views_survive_cleaning():
    from core import architecture
    for view in architecture.VIEWS:
        src = architecture.window(view)["panels"][0]["diagram"]
        d = clean_window(architecture.window(view))["panels"][0]["diagram"]
        assert len(d["nodes"]) == len(src["nodes"]) and len(d["edges"]) == len(src["edges"])
        assert [(n["id"], n["row"]) for n in d["nodes"]] == [(n["id"], n["row"]) for n in src["nodes"]]
    assert architecture.window("nope")["title"] == architecture.window("overview")["title"]


def test_show_architecture_opens_a_diagram_window():
    from core import architecture, display_mcp
    assert "mcp__display__show_architecture" in display_mcp.ALLOWED_TOOLS
    board = WindowBoard()
    asyncio.run(board.show(architecture.window("trades")))
    (w,) = board.list()
    assert w["title"] == "Trade watching and rules" and w["size"] == "full" and w["panels"][0]["type"] == "diagram"


def test_items_keep_only_web_links():
    w = clean_window({"title": "Jobs", "items": [
        {"title": "ok", "url": "https://x.io/j/1"},
        {"title": "script", "url": "javascript:alert(1)"},
        {"title": "ftp", "url": "ftp://x"},
        {"title": "too long", "url": "https://x.io/" + "a" * 600},
        {"title": "none"},
    ]})
    items = w["panels"][0]["items"]
    assert items[0]["url"] == "https://x.io/j/1"
    assert all("url" not in i for i in items[1:])
