from __future__ import annotations

import asyncio
import json
from collections import Counter
from unittest.mock import patch

import pytest
from conftest import PROJECT_DIR, USAGE, assistant, header, session_file, text, user
from textual.widgets import Select

import pi_sessions.core.parser as parser_mod
import pi_sessions.ui.app as appmod
from pi_sessions.core.cache import TokenCache
from pi_sessions.core.discovery import discover_projects
from pi_sessions.core.parser import get_token_stats
from pi_sessions.core.usage import collect
from pi_sessions.ui.app import PiSessionsApp
from pi_sessions.ui.stats import Card, StatsScreen, columns, hbar, joined_points


def tool_result(eid: str, parent: str, tool: str, failed: bool, output: str = "ok") -> dict:
    return {
        "type": "message",
        "id": eid,
        "parentId": parent,
        "timestamp": "2026-10-15T09:00:00.000Z",
        "message": {
            "role": "toolResult",
            "toolCallId": "t",
            "toolName": tool,
            "content": [text(output)],
            "isError": failed,
            "timestamp": 0,
        },
    }


OBJS = [
    header(),
    user("u0", None, "hi"),
    assistant("a0", "u0", [text("x")], USAGE),
    tool_result("r0", "a0", "bash", True),
    # output quoting the key itself must not count as a failure
    tool_result("r1", "r0", "read", False, '"isError":true'),
    assistant("a1", "r1", [text("y")], USAGE, ts="2026-10-15T09:00:00.000Z"),
    tool_result("r2", "a1", "bash", False),
]


def lines(objs: list[dict], separators=(",", ":")) -> list[str]:
    return [json.dumps(o, separators=separators) + "\n" for o in objs]


@pytest.fixture
def base(tmp_path):
    proj = tmp_path / "sessions" / PROJECT_DIR
    proj.mkdir(parents=True)
    session_file(proj).write_text("".join(lines(OBJS)), encoding="utf-8")
    return tmp_path / "sessions"


# compact lines take the unparsed fast path, spaced ones the full parse
@pytest.mark.parametrize("separators", [(",", ":"), (", ", ": ")])
def test_usage_and_tools_per_hour_and_model(tmp_path, separators):
    f = tmp_path / "s.jsonl"
    f.write_text("".join(lines(OBJS, separators)), encoding="utf-8")
    stats = parser_mod.compute_token_stats(f)
    model = "deepseek/deepseek-flash"
    assert stats.usage == {
        f"2026-10-14T14\t{model}": [10, 5, 0, 0, pytest.approx(0.001), 1],
        f"2026-10-15T09\t{model}": [10, 5, 0, 0, pytest.approx(0.001), 1],
    }
    assert stats.tools == {
        f"2026-10-15T09\t{model}\tbash": [2, 1],
        f"2026-10-15T09\t{model}\tread": [1, 0],
    }


@pytest.mark.parametrize("separators", [(",", ":"), (", ", ": ")])
def test_usage_of_a_tool_that_called_a_model_counts(tmp_path, separators):
    result = tool_result("r3", "r2", "codemode", False)
    result["message"]["usage"] = USAGE
    # usage inside the details is the tool's own business: pi does not count it
    other = tool_result("r4", "r3", "read", False)
    other["message"]["details"] = {"usage": USAGE}
    f = tmp_path / "s.jsonl"
    f.write_text("".join(lines([*OBJS, result, other], separators)), encoding="utf-8")
    stats = parser_mod.compute_token_stats(f)
    assert (stats.total, stats.cost) == (45, pytest.approx(0.003))
    key = "2026-10-15T09\tdeepseek/deepseek-flash"
    assert stats.usage[key] == [20, 10, 0, 0, pytest.approx(0.002), 1]  # no extra reply
    assert stats.tools[f"{key}\tcodemode"] == [1, 0]
    assert stats.branches == 1


def test_usage_entry_counts_under_its_own_model(tmp_path):
    # pi.appendUsage(), e.g. a subagent on another model
    sub = {
        "type": "usage",
        "id": "g1",
        "parentId": OBJS[-1]["id"],
        "timestamp": "2026-10-15T09:30:00.000Z",
        "kind": "subagent",
        "provider": "openai",
        "model": "gpt-x",
        "usage": USAGE,
    }
    f = tmp_path / "s.jsonl"
    f.write_text("".join(lines([*OBJS, sub])), encoding="utf-8")
    stats = parser_mod.compute_token_stats(f)
    assert stats.usage["2026-10-15T09\topenai/gpt-x"] == [10, 5, 0, 0, pytest.approx(0.001), 0]
    assert stats.usage["2026-10-15T09\tdeepseek/deepseek-flash"][0] == 10  # main model unchanged
    assert stats.model == "deepseek/deepseek-flash"


def test_incremental_read_counts_each_entry_once(tmp_path):
    f, cache = tmp_path / "s.jsonl", TokenCache(tmp_path / "c.json")
    f.write_text("".join(lines(OBJS[:4])), encoding="utf-8")
    first = get_token_stats(f, cache)
    f.write_text("".join(lines(OBJS)), encoding="utf-8")
    # two scans may extend the same cache entry: neither may change it in place
    partial = cache.get_partial(f)
    parser_mod._read_token_stats(f, partial[1], partial[0], partial[2])
    assert get_token_stats(f, cache) == parser_mod.compute_token_stats(f)
    assert sum(calls for calls, _ in first.tools.values()) == 1
    cache.save()
    assert TokenCache(cache.path).get(f) == parser_mod.compute_token_stats(f)


def test_collect_matches_the_session_totals_and_skips_bad_dates(base):
    projects = discover_projects(base)
    stats = projects[0].sessions[0].tokens
    stats.usage["not a date\tm"] = [1, 1, 1, 1, 1.0, 1]
    usage, tools = collect(projects)
    assert sum(r.tokens for r in usage) == stats.total == 30
    assert Counter({r.tool: r.failures for r in tools}) == {"bash": 1, "read": 0}


def test_bars():
    assert hbar(0, 10, 8) == "" and hbar(0.001, 10, 8) == "▏" and hbar(10, 10, 8) == "█" * 8
    chart = columns([("a", [(1, "red"), (1, "blue")]), ("b", [])], 30, 4, str, "white")
    assert all(len(line) <= 30 for line in chart.plain.splitlines())
    # more bars than columns: the newest stay, and the chart says so
    many = columns([(str(i), [(1, "red")]) for i in range(50)], 18, 4, str, "white")
    assert "Last 10 of 50 bars" in many.plain


def test_joined_points():
    assert joined_points([0, 2, 2, 1], 3, 4) == [
        "  ╭─●───●─╮  ",
        "  │       ╰─●",
        "●─╯          ",
    ]
    assert joined_points([1], 2, 6) == ["●", " "]


def run(base, scenario, size=(150, 60)):
    async def go():
        app = PiSessionsApp()
        scan = lambda **_kw: discover_projects(base)
        with patch.object(appmod, "discover_projects", scan):
            async with app.run_test(size=size) as pilot:
                await app.workers.wait_for_complete()
                await pilot.press("s")
                await pilot.pause()
                assert isinstance(app.screen, StatsScreen)
                await scenario(app, pilot)

    asyncio.run(go())


def drawn(app) -> str:
    return "\n".join(str(card.render()) for card in app.screen.query(Card))


def test_filters_redraw_and_keys_stay_in_the_open_list(base):
    async def scenario(app, pilot):
        assert "50.0% of 2" in drawn(app) and "fake-project" in drawn(app)
        app.screen.query_one("#filter-measure", Select).value = "cost"
        app.screen.query_one("#filter-split", Select).value = "type"  # no such split of a cost
        app.screen.query_one("#filter-grain", Select).value = "month"
        await pilot.pause()
        assert "Peak: Oct 2026, $0.002" in drawn(app)

        # typing in an open list searches it, and escape closes the list first
        model = app.screen.query_one("#filter-model", Select)
        model.focus()
        await pilot.press("enter", "s", "q", "j")
        await pilot.pause()
        assert isinstance(app.screen, StatsScreen) and model.expanded
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, StatsScreen) and not model.expanded
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, StatsScreen)

    run(base, scenario)


def test_opens_at_its_final_layout(base):
    widths: list[int] = []
    draw = StatsScreen._draw_time

    def counted(self, width):
        widths.append(width)
        return draw(self, width)

    async def scenario(app, pilot):
        await pilot.pause()
        assert app.screen.query_one("#cards").show_vertical_scrollbar
        assert len(widths) == 1  # drawn again, the cards would visibly jump

    with patch.object(StatsScreen, "_draw_time", counted):
        run(base, scenario, size=(150, 30))


def test_app_keys_do_not_act_from_the_stats(base):
    async def scenario(app, pilot):
        await pilot.press("d", "a")
        await pilot.pause()
        assert isinstance(app.screen, StatsScreen)
        assert list(base.rglob("*.jsonl"))[0].parent.name == PROJECT_DIR

    run(base, scenario)


def test_panes_follow_a_resize_made_while_open(base):
    async def scenario(app, pilot):
        await pilot.resize_terminal(60, 30)
        await pilot.pause()
        widest = max(len(line) for line in drawn(app).splitlines() if "│" in line)
        assert widest <= 60
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen.has_class("-narrow") and not app.screen.has_class("-wide")

    run(base, scenario)


def test_no_data(tmp_path):
    (tmp_path / "empty").mkdir()

    async def scenario(app, pilot):
        assert "No data for these filters" in drawn(app)

    run(tmp_path / "empty", scenario)


def test_a_scan_ending_while_open_updates_the_figures_and_keeps_the_filters(base):
    async def scenario(app, pilot):
        model = app.screen.query_one("#filter-model", Select)
        model.value = "deepseek/deepseek-flash"
        await pilot.pause()
        other = base / "--other--"
        other.mkdir()
        objs = [header(cwd="/x/other-project"), *OBJS[1:]]
        session_file(other).write_text("".join(lines(objs)), encoding="utf-8")
        assert "other-project" not in drawn(app)
        app._scan()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "other-project" in drawn(app)
        assert model.value == "deepseek/deepseek-flash"
        app.screen.query_one("#filter-project", Select).value = "other-project"
        await pilot.pause()
        assert "fake-project" not in drawn(app)

    run(base, scenario)


def test_progress_line_shows_only_while_the_first_scan_runs(base):
    async def scenario(app, pilot):
        line = app.screen.query_one("#progress")
        assert not line.display
        app._apply_projects(app.projects, 4)  # 1 session read out of 4
        await pilot.pause()
        assert line.display and "█████ " in str(line.render()) and "25%" in str(line.render())
        await pilot.press("escape", "s")  # reopened during the scan: still there
        await pilot.pause()
        line = app.screen.query_one("#progress")
        assert line.display and "25%" in str(line.render())
        app._apply_projects(app.projects)
        await pilot.pause()
        assert not line.display
        await pilot.press("escape")  # the status bar below followed the scan too
        await pilot.pause()
        status = str(app.screen.query_one("#status").render())
        assert "Scanning" not in status and "1 session" in status

    run(base, scenario)
