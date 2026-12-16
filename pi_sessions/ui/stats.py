"""The Stats screen: usage over time, by project, model and tool, drawn in text."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import date, timedelta

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Vertical, VerticalScroll
from textual.geometry import Size
from textual.screen import ModalScreen
from textual.visual import visualize
from textual.widgets import Footer, Select, Static

from ..core.models import Project
from ..core.usage import ToolUse, Usage, collect

ALL = ""
VBLOCKS = " ▁▂▃▄▅▆▇█"
HBLOCKS = " ▏▎▍▌▋▊▉█"
SHADES = "░▒▓█"
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
TOKEN_TYPES = ("cache read", "input", "output", "cache write")
SIZES = ((100_000, "< 100k"), (500_000, "100k-500k"), (1_000_000, "500k-1M"))
SIZES += ((5_000_000, "1M-5M"), (10_000_000, "5M-10M"), (float("inf"), "> 10M"))
# below this many calls a failure rate says little: shown muted
MIN_CALLS = 20

MEASURES: dict[str, tuple[str, Callable[[Usage], float]]] = {
    "tokens": ("Tokens", lambda r: r.tokens),
    "uncached": ("Uncached tokens", lambda r: r.uncached),
    "cost": ("Cost", lambda r: r.cost),
    "replies": ("Model replies", lambda r: r.replies),
}
FILTERS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "period": ("Period", [("All time", ALL), ("Last 30 days", "30"), ("Last 7 days", "7")]),
    "project": ("Project", [("All projects", ALL)]),
    "model": ("Model", [("All models", ALL)]),
    "measure": ("Measure", [(label, key) for key, (label, _) in MEASURES.items()]),
    "grain": ("Bars", [("Per day", "day"), ("Per month", "month")]),
    "split": (
        "Split by",
        [("Project", "project"), ("Model", "model"), ("Token type", "type"), ("Nothing", ALL)],
    ),
}


def fmt_count(n: float) -> str:
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if n >= size:
            return f"{n / size:.{2 if unit == 'B' else 1}f}{unit}"
    return f"{n:.0f}"


def fmt_cost(n: float) -> str:
    return f"${n:.3f}" if 0 < n < 0.1 else f"${n:.2f}"


def short_model(model: str) -> str:
    """The model without its provider, which can itself hold slashes."""
    return model.rsplit("/", 1)[-1]


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def hbar(value: float, top: float, width: int) -> str:
    """A horizontal bar, to the eighth of a cell; never empty for a value above 0."""
    eighths = round(value / top * width * 8) if top else 0
    if value > 0:
        eighths = max(1, eighths)
    return "█" * (eighths // 8) + HBLOCKS[eighths % 8].strip()


def progress_bar(share: float, color: str) -> Text:
    return Text.assemble((f"{hbar(share, 1, 20):<20}", color), f" {share:.0%}")


def ranking(items: list[tuple[str, float, str]], width: int, colors: Iterable[str]) -> Text:
    """One line per (label, value, printed value): label, bar, value."""
    if not items:
        return Text("No data for these filters")
    label_w = min(max(len(label) for label, _, _ in items), max(8, width // 3))
    value_w = max(len(shown) for _, _, shown in items)
    bar_w = max(1, width - label_w - value_w - 2)
    top = max(value for _, value, _ in items)
    out = Text(no_wrap=True)
    for (label, value, shown), color in zip(items, colors, strict=False):
        out.append(f"{_clip(label, label_w):<{label_w}} ")
        out.append(f"{hbar(value, top, bar_w):<{bar_w}}", style=color)
        out.append(f" {shown:>{value_w}}\n")
    out.right_crop(1)
    return out


def columns(
    stacks: list[tuple[str, list[tuple[float, str]]]],
    width: int,
    height: int,
    fmt: Callable[[float], str],
    muted: str,
) -> Text:
    """Stacked vertical bars, oldest first; each is (label, [(value, color), ...]).

    When they do not all fit, the oldest are left out and the chart says so.
    """
    axis_w = 8
    room = max(1, width - axis_w)
    total = len(stacks)
    stacks = stacks[-room:]
    top = max((sum(v for v, _ in parts) for _, parts in stacks), default=0)
    if not top:
        return Text("No data for these filters")
    step = min(9, max(1, room // len(stacks)))
    bar_w = max(1, step - 1)
    out = Text(no_wrap=True)
    for row in range(height - 1, -1, -1):
        mark = {height - 1: top, height // 2: top * (height // 2 + 1) / height}.get(row)
        out.append(f"{fmt(mark) if mark else '':>{axis_w - 2}} │", style=muted)
        for _, parts in stacks:
            # the part under this cell's bottom edge, and the one that takes over above it
            edge, char, style = 0.0, " ", ""
            for value, color in parts:
                if value <= 0:
                    continue
                edge += value / top * height
                if char != " ":
                    if char != "█":
                        style += f" on {color}"
                    break
                if edge > row:
                    char = VBLOCKS[min(8, max(1, round((edge - row) * 8)))]
                    style = color
            out.append(char * bar_w, style=style)
            out.append(" " * (step - bar_w))
        out.append("\n")
    out.append(" " * (axis_w - 1) + "└" + "─" * (step * len(stacks)) + "\n", style=muted)
    every = -(-(max(len(label) for label, _ in stacks) + 1) // step)
    labels = "".join(
        f"{label:<{step * every}}" for i, (label, _) in enumerate(stacks) if i % every == 0
    )
    out.append(" " * axis_w + labels[:room].rstrip(), style=muted)
    if len(stacks) < total:
        out.append(
            f"\nLast {len(stacks)} of {total} bars: widen the terminal for more", style=muted
        )
    return out


def joined_points(heights: list[int], rows: int, step: int) -> list[str]:
    """Lines of text, top first: a point every `step` (2 or more) cells, joined by a line."""
    grid = [[" "] * (step * (len(heights) - 1) + 1) for _ in range(rows)]
    for i, (here, after) in enumerate(zip(heights, heights[1:], strict=False)):
        x, turn = i * step, i * step + step // 2
        for col in range(x + 1, x + step):
            grid[here if col < turn else after][col] = "─"
        if here != after:
            for row in range(min(here, after) + 1, max(here, after)):
                grid[row][turn] = "│"
            grid[here][turn], grid[after][turn] = "╯╭" if after > here else "╮╰"
    for i, height in enumerate(heights):
        grid[height][i * step] = "●"
    return ["".join(line) for line in reversed(grid)]


class Card(Static):
    """A bordered chart, drawn to its own width.

    Drawn when the layout asks for its height, not once resized: the screen would
    first show empty cards, then move everything as each one fills up.
    """

    def __init__(self, title: str, draw: Callable[[int], Text], **kwargs) -> None:
        super().__init__(markup=False, **kwargs)
        self.border_title = title
        self._draw = draw
        self._drawn: tuple[int, Text] | None = None

    def _drawing(self, width: int) -> Text:
        if self._drawn is None or self._drawn[0] != width:
            self._drawn = width, self._draw(width)
        return self._drawn[1]

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        if not width:
            return 0
        return visualize(self, self._drawing(width), markup=False).get_height(self.styles, width)

    def render(self) -> Text:
        return self._drawing(self.content_size.width)

    def redraw(self) -> None:
        self._drawn = None
        self.refresh(layout=True)


class StatsScreen(ModalScreen[None]):
    """Full-screen, yet modal: the app's archive and delete keys must not act from here."""

    DEFAULT_CSS = """
    StatsScreen { background: $surface; }
    StatsScreen #filters {
        grid-size: 3;
        grid-gutter: 0 2;
        grid-rows: 2;
        height: 4;
        padding: 0 1;
    }
    StatsScreen.-wide #filters { grid-size: 6; height: 2; }
    StatsScreen #filters Vertical { height: 2; }
    StatsScreen #progress { height: 1; padding: 0 1; color: $text-muted; }
    StatsScreen .filter-label { color: $text-muted; }
    /* stable: a scrollbar showing up would narrow the cards and redraw them all */
    StatsScreen #cards { height: 1fr; scrollbar-gutter: stable; }
    StatsScreen #halves { grid-size: 1; grid-rows: auto; height: auto; }
    StatsScreen.-wide #halves { grid-size: 2; }
    StatsScreen Card {
        height: auto;
        border: round $primary;
        border-title-color: $text-muted;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("escape,s,q", "dismiss", "Close", key_display="esc"),
        Binding("tab", "app.focus_next", "Next filter"),
        Binding("shift+tab", "app.focus_previous", "Previous filter", show=False),
        Binding("j,pagedown", "scroll(1)", "Scroll down", key_display="j"),
        Binding("k,pageup", "scroll(-1)", "Scroll up", key_display="k"),
    ]

    def __init__(
        self, projects: list[Project], palette: dict[str, str], scanned: float | None = None
    ) -> None:
        super().__init__()
        self._pal = palette
        self._scanned = scanned
        self._chosen = {key: options[0][1] for key, (_, options) in FILTERS.items()}
        hues = ("primary", "secondary", "accent", "warning", "success")
        # themes reuse a colour across roles, two series must not share one
        self._hues = list(dict.fromkeys([*(palette[h] for h in hues), "magenta"]))[:5]
        self._load(projects)

    def _load(self, projects: list[Project]) -> None:
        self._all_usage, self._all_tools = collect(projects)
        # biggest first, over all time: a colour stays with its name whatever the filters
        self._order = {"type": list(TOKEN_TYPES)}
        for dim in ("project", "model"):
            sums: Counter[str] = Counter()
            for r in self._all_usage:
                sums[getattr(r, dim)] += r.tokens
            self._order[dim] = [name for name, _ in sums.most_common()]
        self._filter()

    def on_mount(self) -> None:
        self.set_class(self.app.size.width >= 120, "-wide")  # before the first layout
        self.show_progress(self._scanned)

    def show_progress(self, scanned: float | None) -> None:
        """The share of session files read so far; None, once all are, hides the line."""
        self._scanned = scanned
        for line in self.query("#progress").results(Static):
            line.display = scanned is not None
            if scanned is not None:
                bar = progress_bar(scanned, self._hues[0])
                line.update(Text.assemble("Reading sessions ", bar, ", figures are partial"))

    def reload(self, projects: list[Project]) -> None:
        """Show the figures of a scan that ended while the screen was open."""
        self._load(projects)
        for key in ("project", "model"):
            for select in self.query(f"#filter-{key}").results(Select):
                chosen, options = self._chosen[key], self._options(key)
                if chosen not in [value for _, value in options]:
                    chosen = ALL  # a project's label changes when another shares its name
                with self.prevent(Select.Changed):
                    select.set_options(options)
                    select.value = self._chosen[key] = chosen
        self._filter()
        self._redraw()

    def _redraw(self) -> None:
        for card in self.query(Card):
            card.redraw()

    def _options(self, key: str) -> list[tuple[Text, str]]:
        options = FILTERS[key][1]
        if key in ("project", "model"):
            names = sorted(self._order[key], key=str.lower)
            show = short_model if key == "model" else str
            options = options + [(show(n), n) for n in names]
        # Text: a project name is never markup
        return [(Text(shown), value) for shown, value in options]

    def compose(self) -> ComposeResult:
        with Grid(id="filters"):
            for key, (label, _) in FILTERS.items():
                options = self._options(key)
                with Vertical():
                    yield Static(label, classes="filter-label")
                    yield Select(
                        options,
                        id=f"filter-{key}",
                        value=options[0][1],
                        allow_blank=False,
                        compact=True,
                    )
        yield Static(id="progress")
        with VerticalScroll(id="cards", can_focus=False):
            yield Card("Summary", self._draw_summary)
            yield Card("Over time", self._draw_time)
            yield Card("Tool failures by model", self._draw_tools, id="tools")
            with Grid(id="halves"):
                yield Card("Projects", lambda w: self._draw_rank("project", w))
                yield Card("Models", lambda w: self._draw_rank("model", w))
                yield Card("Weekday and hour", self._draw_heat)
                yield Card("Input read from cache, per week", self._draw_cache)
                yield Card("Session sizes, in tokens", self._draw_sizes)
        yield Footer()

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.width >= 120, "-wide")

    def on_select_changed(self, event: Select.Changed) -> None:
        key = (event.select.id or "").removeprefix("filter-")
        if self._chosen[key] == event.value:
            return
        self._chosen[key] = str(event.value)
        self._filter()
        self._redraw()

    def action_scroll(self, direction: int) -> None:
        self.query_one("#cards").scroll_relative(y=direction * 8, animate=False)

    def _filter(self) -> None:
        period, project, model = (self._chosen[k] for k in ("period", "project", "model"))
        start = date.today() - timedelta(days=int(period) - 1) if period else date.min

        def keep(r: Usage | ToolUse) -> bool:
            return (
                r.when.date() >= start and project in (ALL, r.project) and model in (ALL, r.model)
            )

        self._usage = [r for r in self._all_usage if keep(r)]
        self._tools = [r for r in self._all_tools if keep(r)]

    def _measure(self) -> tuple[Callable[[Usage], float], Callable[[float], str]]:
        key = self._chosen["measure"]
        return MEASURES[key][1], fmt_cost if key == "cost" else fmt_count

    def _color(self, dim: str, name: str) -> str:
        if dim == ALL:
            return self._hues[0]
        rank = self._order[dim].index(name)
        return self._hues[rank] if rank < len(self._hues) else self._pal["muted"]

    def _draw_summary(self, width: int) -> Text:
        rows = self._usage
        read = sum(r.cache_read for r in rows)
        entered = read + sum(r.input + r.cache_write for r in rows)
        sizes: Counter[str] = Counter()
        for r in rows:
            sizes[r.session] += r.tokens
        cost, tokens = sum(r.cost for r in rows), sum(sizes.values())
        heavy = sum(n for _, n in sizes.most_common(-(-len(sizes) // 10)))
        figures = [
            (fmt_count(tokens), "tokens"),
            (fmt_cost(cost), "cost"),
            (str(len(sizes)), "sessions"),
            (fmt_cost(cost / len(sizes)) if sizes else "-", "per session"),
            (f"{read / entered:.1%}" if entered else "-", "of input from cache"),
            (
                f"{heavy / tokens:.0%}" if tokens else "-",
                "of tokens in the largest 10% of sessions",
            ),
        ]
        out = Text()
        for value, label in figures:
            out.append(value, style=f"bold {self._hues[1]}")
            out.append(f" {label}   ")
        out.rstrip()
        return out

    def _draw_time(self, width: int) -> Text:
        measure, fmt = self._measure()
        monthly = self._chosen["grain"] == "month"
        dim = self._chosen["split"]
        bars: dict[date, Counter[str]] = {}
        days = [r.when.date() for r in self._usage]
        day, last = min(days, default=date.max), max(days, default=date.min)
        while day <= last:  # the idle days too
            bars.setdefault(day.replace(day=1) if monthly else day, Counter())
            day += timedelta(days=1)
        split_types = dim == "type" and self._chosen["measure"] in ("tokens", "uncached")
        for r in self._usage:
            bar = bars[r.when.date().replace(day=1) if monthly else r.when.date()]
            if split_types:
                parts = zip(
                    TOKEN_TYPES, (r.cache_read, r.input, r.output, r.cache_write), strict=True
                )
                for name, value in parts:
                    if name != "cache read" or self._chosen["measure"] == "tokens":
                        bar[name] += value
            elif dim == "type":  # pi's cost and replies are not split by token type here
                bar[ALL] += measure(r)
            else:
                bar[getattr(r, dim) if dim else ALL] += measure(r)
        used = {name for bar in bars.values() for name, value in bar.items() if value}
        dim = ALL if used <= {ALL} else dim
        names = [n for n in self._order[dim] if n in used] if dim else [ALL]
        label = "%b %Y" if monthly else "%d %b"
        stacks = [
            (d.strftime(label), [(bar[n], self._color(dim, n)) for n in names])
            for d, bar in bars.items()
        ]
        out = columns(stacks, width, 10, fmt, self._pal["muted"])
        if not used:
            return out
        out.append("\n")
        shown = [n for n in names if not dim or self._color(dim, n) != self._pal["muted"]]
        for n in shown if dim else []:
            out.append("■ ", style=self._color(dim, n))
            out.append(f"{short_model(n) if dim == 'model' else n}   ")
        if len(shown) < len(names):
            out.append("■ ", style=self._pal["muted"])
            out.append(f"+{len(names) - len(shown)} more   ")
        peak = max(bars, key=lambda d: sum(bars[d].values()))
        out.append(
            f"Peak: {peak.strftime(label)}, {fmt(sum(bars[peak].values()))}",
            style=self._pal["muted"],
        )
        return out

    def _draw_rank(self, dim: str, width: int) -> Text:
        measure, fmt = self._measure()
        sums: Counter[str] = Counter()
        for r in self._usage:
            sums[getattr(r, dim)] += measure(r)
        total = sum(sums.values()) or 1
        top = sums.most_common(10)
        items = [
            (short_model(n) if dim == "model" else n, v, f"{fmt(v)} {v / total:4.0%}")
            for n, v in top
        ]
        out = ranking(items, width, [self._color(dim, n) for n, _ in top])
        if len(sums) > len(top):
            out.append(f"\n+{len(sums) - len(top)} more", style=self._pal["muted"])
        return out

    def _draw_tools(self, width: int) -> Text:
        """Failure rate of each tool (rows) with each model (columns)."""
        cells: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
        by_tool: Counter[str] = Counter()
        by_model: Counter[str] = Counter()
        for r in self._tools:
            for model in (r.model, ALL):
                cell = cells[r.tool][model]
                cell[0] += r.calls
                cell[1] += r.failures
            by_tool[r.tool] += r.calls
            by_model[r.model] += r.calls
        if not by_tool:
            return Text("No tool calls for these filters")
        tools = [t for t, _ in by_tool.most_common(12)]
        tool_w = min(20, max(len(t) for t in tools))
        col_w = 19
        fit = max(1, (width - tool_w) // col_w - 1)
        models = [m for m, _ in by_model.most_common(fit)]
        muted = self._pal["muted"]
        out = Text(" " * tool_w, no_wrap=True)
        for name in ["all models", *map(short_model, models)]:
            out.append(f"{_clip(name, col_w - 2):>{col_w}}", style=f"bold {self._hues[1]}")
        for tool in tools:
            out.append(f"\n{_clip(tool, tool_w):<{tool_w}}")
            for model in [ALL, *models]:
                calls, failures = cells[tool].get(model, (0, 0))
                if not calls:
                    out.append(f"{'-':>8}{'':<{col_w - 8}}", style=muted)
                    continue
                rate = failures / calls
                style = self._pal["error"] if rate >= 0.1 else self._pal["warning"]
                style = muted if calls < MIN_CALLS else style if rate >= 0.05 else ""
                out.append(f"{rate:>8.1%}", style=style)
                out.append(f"{f' of {calls:,}':<{col_w - 8}}", style=muted)
        hidden = [
            f"{n} {what}"
            for n, what in (
                (len(by_tool) - len(tools), "less used tools"),
                (len(by_model) - len(models), "less used models"),
            )
            if n
        ]
        note = f"Grey: under {MIN_CALLS} calls, too few to judge. A call blocked by an extension counts as failed."
        out.append(
            "\n" + note + (f" Not shown: {', '.join(hidden)}." if hidden else ""), style=muted
        )
        return out

    def _draw_heat(self, width: int) -> Text:
        measure, fmt = self._measure()
        sums: Counter[tuple[int, int]] = Counter()
        for r in self._usage:
            sums[r.when.weekday(), r.when.hour] += measure(r)
        top = max(sums.values(), default=0)
        if not top:
            return Text("No data for these filters")
        cell = 2 if width >= 4 + 48 else 1
        out = Text(no_wrap=True)
        for day, name in enumerate(WEEKDAYS):
            out.append(f"{name} ")
            for hour in range(24):
                value = sums[day, hour]
                if value:
                    out.append(SHADES[min(3, int(value / top * 4))] * cell, style=self._hues[0])
                else:
                    out.append("·".ljust(cell), style=self._pal["muted"])
            out.append("\n")
        scale = "".join(f"{f'{h}h':<{4 * cell}}" for h in range(0, 24, 4))
        out.append(" " * 4 + scale + "\n", style=self._pal["muted"])
        (day, hour), value = sums.most_common(1)[0]
        out.append(
            f"{SHADES} low to high   Peak: {WEEKDAYS[day]} {hour}h, {fmt(value)}",
            style=self._pal["muted"],
        )
        return out

    def _draw_cache(self, width: int) -> Text:
        weeks: dict[date, list[int]] = defaultdict(lambda: [0, 0])
        for r in self._usage:
            day = r.when.date()
            week = weeks[day - timedelta(days=day.weekday())]
            week[0] += r.cache_read
            week[1] += r.cache_read + r.input + r.cache_write
        rates = [(w, read / total) for w, (read, total) in sorted(weeks.items()) if total]
        rates = rates[-max(1, (width - 8) // 3) :]
        if not rates:
            return Text("No data for these filters")
        low = min(rate for _, rate in rates)
        span = (1 - low) or 1
        rows, step = 7, min(6, max(1, (width - 8) // len(rates)))
        out = Text(no_wrap=True)
        heights = [round((rate - low) / span * (rows - 1)) for _, rate in rates]
        for i, line in enumerate(joined_points(heights, rows, step)):
            mark = {0: "100%", rows - 1: f"{low:.1%}"}.get(i, "")
            out.append(f"{mark:>6} │", style=self._pal["muted"])
            out.append(line + "\n", style=self._hues[0])
        first, last = rates[0], rates[-1]
        out.append(
            f"        {first[0]:%d %b} to {last[0]:%d %b}   Last week: {last[1]:.1%}",
            style=self._pal["muted"],
        )
        return out

    def _draw_sizes(self, width: int) -> Text:
        sizes: Counter[str] = Counter()
        for r in self._usage:
            sizes[r.session] += r.tokens
        counts = Counter(next(name for top, name in SIZES if n < top) for n in sizes.values())
        items = [(name, counts[name], str(counts[name])) for _, name in SIZES] if sizes else []
        return ranking(items, width, [self._hues[0]] * len(items))
