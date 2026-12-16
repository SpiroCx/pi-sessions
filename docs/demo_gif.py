"""Regenerate the docs/demo*.gif files from the fake sessions: python docs/demo_gif.py

Needs Google Chrome (SVG -> PNG) and ImageMagick (pointer overlay, GIF).
"""

import asyncio  # noqa: I001 — screenshots must fake HOME before the app is imported
import json
import os
import random
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import screenshots  # builds the fake sessions and isolates HOME
from pi_sessions.core import discovery
from pi_sessions.ui.app import PiSessionsApp

DOCS = Path(__file__).resolve().parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
SIZE = (110, 36)  # half a screen: the narrow layout
out = Path(tempfile.mkdtemp())
frames: list[tuple[Path, float, tuple[int, int] | None]] = []  # svg, seconds, pointer cell


def keys(text: str) -> list[str]:
    return ["space" if c == " " else c for c in text]


async def panes_and_settings(app, pilot, shot) -> None:
    await pilot.press("tab")  # focus the sessions pane
    await pilot.pause(0.3)
    shot(1.5)

    # drag the Projects | Sessions border right, then left, then back
    projects = app.query_one("#projects-table").region
    x, y = projects.right - 1, projects.y + projects.height // 2
    shot(0.4, (x, y))
    await pilot.mouse_down(offset=(x, y))
    for nx in [*range(x, 70, 3), *range(70, 25, -3), *range(25, x + 1, 3), x]:
        await pilot.hover(offset=(nx, y))
        await pilot.pause(0.05)
        shot(0.08, (nx, y))
    await pilot.mouse_up(offset=(x, y))
    await pilot.pause(0.2)
    shot(0.8)

    # settings: untick two sessions columns, then tick them back so the loop is seamless
    app.action_show_settings()
    await pilot.pause(0.5)
    shot(1.2)
    for ids in (["#show_tokens", "#show_modified"], ["#show_tokens", "#show_modified"]):
        for selector in ids:
            box = app.query_one(selector).region
            at = (box.x + 3, box.y + 1)  # inside the border, on the box
            shot(0.6, at)
            await pilot.click(offset=at)
            await pilot.pause(0.3)
            shot(1.2, at)
    app.action_hide_help_panel()
    await pilot.pause(0.3)
    shot(0.6)


async def themes(app, pilot, shot) -> None:
    shot(1.2)
    app.search_themes()
    await pilot.pause(0.5)
    shot(0.8)
    for _ in range(30):  # each highlighted theme is previewed live, down to foxberry
        await pilot.press("down")
        await pilot.pause(0.3)
        shot(0.6)
        if app.theme == "foxberry":
            break
    await pilot.press("enter")  # keep it; the loop restarts on the default theme
    await pilot.pause(0.8)
    shot(3.0)


async def find_and_resume(app, pilot, shot) -> None:
    shot(1.2)
    # sort Projects by Tokens: descending, ascending, default
    table = app.query_one("#projects-table")
    x = table.region.x + 1
    for key, column in table.columns.items():
        if key.value == "tokens":
            break
        x += column.get_render_width(table)
    at = (x + 2, table.region.y + 1)
    for _ in range(3):
        shot(0.5, at)
        await pilot.click(offset=at)
        await pilot.pause(0.3)
        shot(1.0, at)

    # filter projects, then rename the session
    await pilot.press("slash")
    await pilot.pause(0.2)
    shot(0.5)
    for k in keys("quant"):
        await pilot.press(k)
        await pilot.pause(0.1)
        shot(0.25)
    await pilot.press("enter")
    await pilot.pause(0.3)
    shot(1.0)
    await pilot.press("tab")
    await pilot.pause(0.3)
    shot(0.8)
    await pilot.press("n")
    await pilot.pause(0.3)
    shot(0.8)
    for k in keys("quant shootout"):
        await pilot.press(k)
        await pilot.pause(0.05)
        shot(0.1)
    shot(0.6)
    await pilot.press("enter")
    await pilot.pause(0.8)
    shot(3.0)  # no `c`: the copied command would show the temp HOME path


def fake_history() -> Path:
    """12 weeks of sessions up to yesterday, in a root of their own: the other GIFs keep theirs."""
    rng = random.Random(7)
    root = screenshots.tmp / "history"
    # provider, model, $ per million tokens: input, output, cache read, cache write
    qwen = ("llama.cpp", screenshots.QWEN, (0, 0, 0, 0))
    gemma = ("llama.cpp", screenshots.GEMMA, (0, 0, 0, 0))
    sonnet = ("anthropic", "claude-sonnet-5-5", (3, 15, 0.3, 3.75))
    haiku = ("anthropic", "claude-haiku-5-5", (1, 5, 0.1, 1.25))
    work = [  # project, share of the sessions, models, first prompt
        ("llama-server", 8, (qwen, qwen, sonnet), "Tune the KV cache for long contexts"),
        ("obsidian-rag", 6, (gemma, sonnet), "Re-rank the search results"),
        ("quant-bench", 4, (gemma, qwen), "Plot perplexity against speed"),
        ("home-assistant", 3, (haiku, sonnet), "Turn the heating off when a window is open"),
        ("dotfiles", 2, (haiku, gemma), "Clean up my zsh startup"),
    ]
    tools = {"bash": (10, 0.06), "read": (9, 0.01), "edit": (6, 0.05), "write": (2, 0.01)}
    tools["grep"] = (3, 0.02)  # tool: share of the calls, failure rate
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    for n in range(84 * 3):
        day = midnight - timedelta(days=84 - n // 3)
        if rng.random() > (0.25 if day.weekday() >= 5 else 0.65):
            continue
        project, _, models, prompt = rng.choices(work, [w[1] for w in work])[0]
        provider, model, price = rng.choice(models)
        when = day + timedelta(hours=rng.choice([9, 10, 10, 11, 14, 14, 15, 16, 17, 21]))
        stamp = lambda: when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")  # noqa: B023
        cwd = screenshots.tmp / "code" / project
        cwd.mkdir(parents=True, exist_ok=True)
        head = {"type": "session", "version": 3, "id": f"{n:08d}-demo", "cwd": str(cwd)}
        rows = [
            head | {"timestamp": stamp()},
            screenshots.U("u", None, prompt, stamp()),
        ]
        parent, context = "u", 8000
        name = f"{stamp().replace(':', '-').replace('.', '-')}_{n}.jsonl"
        for k in range(int(rng.lognormvariate(3.2, 0.8)) + 2):
            new, output = rng.randint(500, 4000), rng.randint(150, 1500)
            # the cache is lost less and less often as the weeks go by
            hit = rng.random() > 0.22 - n / 1400
            fresh, read = (new, context) if hit else (context + new, 0)
            context += new + output
            fill = (0, fresh) if provider == "anthropic" else (fresh, 0)  # input, cache write
            counts = (fill[0], output, read, fill[1])
            reply = screenshots.A(f"a{k}", parent, [], stamp(), 0, model)
            reply["message"]["provider"] = provider
            reply["message"]["usage"] = dict(
                zip(("input", "output", "cacheRead", "cacheWrite"), counts, strict=True),
                cost={"total": sum(c * p for c, p in zip(counts, price, strict=True)) / 1e6},
            )
            tool = rng.choices(list(tools), [share for share, _ in tools.values()])[0]
            # local models miss their edits more often
            failure = tools[tool][1] * (2.5 if provider == "llama.cpp" and tool == "edit" else 1)
            result = {"role": "toolResult", "toolCallId": f"c{k}", "toolName": tool}
            result |= {"content": [], "isError": rng.random() < failure}
            rows += [
                reply,
                {"type": "message", "id": f"t{k}", "parentId": f"a{k}", "timestamp": stamp()}
                | {"message": result},
            ]
            parent = f"t{k}"
            when += timedelta(minutes=rng.randint(1, 4))
        folder = root / f"--{str(cwd).strip('/').replace('/', '-')}--"
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / name
        file.write_text("\n".join(map(json.dumps, rows)) + "\n")
        os.utime(file, (when.timestamp(), when.timestamp()))
    return root


async def stats(app, pilot, shot) -> None:
    shot(1.2)
    await pilot.press("s")
    await pilot.pause(0.8)
    shot(3.0)

    async def choose(key: str, option: int) -> None:
        """Click a filter, then walk down to one of its options."""
        box = app.screen.query_one(f"#filter-{key}").region
        at = (box.x + 4, box.y)
        shot(0.5, at)
        await pilot.click(offset=at)
        await pilot.pause(0.3)
        shot(0.6, at)
        for _ in range(option):
            await pilot.press("down")
            await pilot.pause(0.1)
            shot(0.4, at)
        await pilot.press("enter")
        await pilot.pause(0.5)
        shot(2.2, at)

    await choose("split", 1)  # by model
    await choose("measure", 2)  # cost
    await choose("period", 1)  # last 30 days
    cards = app.screen.query_one("#cards")
    while cards.scroll_offset.y < cards.max_scroll_y:
        await pilot.press("j")
        await pilot.pause(0.3)
        shot(1.6)
    shot(1.5)


SCENARIOS = {
    "demo": panes_and_settings,
    "demo-themes": themes,
    "demo-resume": find_and_resume,
    "demo-stats": stats,
}


async def record(name: str) -> None:
    # the app reads PI_SESSIONS_ROOT once, at import
    discovery.SESSIONS_DIR = fake_history() if name == "demo-stats" else screenshots.root
    app = PiSessionsApp()
    async with app.run_test(size=SIZE) as pilot:

        def shot(seconds: float, pointer: tuple[int, int] | None = None) -> None:
            path = out / f"{name}-{len(frames):03d}.svg"
            path.write_text(app.export_screenshot())
            frames.append((path, seconds, pointer))

        await pilot.pause(1.5)
        await SCENARIOS[name](app, pilot, shot)


def to_png(svg: Path, pointer: tuple[int, int] | None) -> Path:
    w, h = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg.read_text()).groups()  # type: ignore[union-attr]
    png = svg.with_suffix(".png")
    subprocess.run(
        [CHROME, "--headless", "--disable-gpu", "--hide-scrollbars", f"--screenshot={png}",
         f"--user-data-dir={out / png.stem}", "--use-mock-keychain",  # fresh profile, no keychain prompt
         f"--window-size={round(float(w))},{round(float(h))}", svg.as_uri()],
        check=True, capture_output=True,
    )  # fmt: skip
    if pointer:
        # Rich's SVG export: terminal at translate(9, 41), cells 12.2 x 24.4 px
        px, py = 9 + 12.2 * (pointer[0] + 0.5), 41 + 24.4 * (pointer[1] + 0.5)
        arrow = [(0, 0), (0, 26), (7, 20), (12, 31), (17, 29), (12, 18), (21, 18)]
        points = " ".join(f"{px + ax:.0f},{py + ay:.0f}" for ax, ay in arrow)
        subprocess.run(
            ["magick", png, "-fill", "white", "-stroke", "black", "-strokewidth", "2",
             "-draw", f"polygon {points}", png],
            check=True,
        )  # fmt: skip
    return png


for name in sys.argv[1:] or SCENARIOS:  # python docs/demo_gif.py [demo-themes ...]
    frames.clear()
    asyncio.run(record(name))
    args = [
        a for svg, sec, at in frames for a in ("-delay", str(round(sec * 100)), to_png(svg, at))
    ]
    subprocess.run(
        ["magick", *args, "-resize", "880x", "-dither", "None", "-colors", "128",
         "-layers", "Optimize", "-loop", "0", DOCS / f"{name}.gif"],
        check=True,
    )  # fmt: skip
    print(DOCS / f"{name}.gif")
