from __future__ import annotations

import math
import os
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from pygments.style import Style as PygmentsStyle
from pygments.token import Comment, Error, Generic, Keyword, Name, Number, Operator, String, Token
from rich.console import Group
from rich.markdown import Markdown
from rich.markup import escape
from rich.padding import Padding
from rich.syntax import PygmentsSyntaxTheme, SyntaxTheme
from rich.table import Table
from rich.text import Text
from rich.theme import Theme as RichTheme
from textual import events, work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.color import Color as TextualColor
from textual.command import CommandInput, CommandPalette
from textual.containers import Container, Horizontal, VerticalScroll
from textual.coordinate import Coordinate
from textual.errors import NoWidget
from textual.geometry import Region, Size
from textual.message import Message
from textual.screen import ModalScreen, Screen
from textual.theme import Theme, ThemeProvider
from textual.widget import Widget
from textual.widgets import Button, Checkbox, DataTable, Footer, Header, HelpPanel, Input, Static
from textual.widgets._footer import FooterKey
from textual.worker import WorkerCancelled, get_current_worker

from .. import __version__
from ..core.aliases import ProjectAliases
from ..core.cache import TokenCache
from ..core.discovery import count_session_files, discover_projects, newest_first
from ..core.export import MARKDOWN, RAW, ExportError, export_session
from ..core.live import is_recent
from ..core.manage import (
    ManageError,
    archive_project,
    archive_session,
    delete_project,
    delete_session,
    rename_session,
    restore_project,
    restore_session,
)
from ..core.models import Project, Session, TokenStats
from ..core.parser import read_conversation_tail
from ..core.resume import ResumeRequest, build_resume_command
from ..core.settings import load_settings, save_settings
from ..core.update import is_newer, latest_version, upgrade_command
from ..core.watch import LiveDoc, WatchError, gitignore_hint, has_live_doc, live_doc_path
from .stats import StatsScreen, fmt_count, progress_bar

# explicit pygments style for fenced code blocks (empty = follow the app
# theme); any name from `pygments.styles.get_all_styles()` works
CODE_THEME_OVERRIDE = os.environ.get("PI_SESSIONS_CODE_THEME", "")

# explicit Textual theme (empty = last theme saved from the palette (p), or ansi-dark)
APP_THEME_OVERRIDE = os.environ.get("PI_SESSIONS_THEME", "")


_default_footer_key_render = FooterKey.render


def _footer_key_render(self: FooterKey) -> Text:
    """Lowercase footer label with its key letter coloured, keys joined by
    " - " (quit - resume - ...).

    Keys absent from their label (/, ctrl+r ...) stay in
    front of it, as Textual draws them.
    """
    if not self.description:
        return _default_footer_key_render(self)
    key = self.key_display
    key_style = self.get_component_rich_style("footer-key--key")
    description_style = self.get_component_rich_style("footer-key--description")
    padding = self.get_component_styles("footer-key--description").padding
    description = self.description.lower()
    label = Text(
        " " * padding.left + description + " " * padding.right,
        style=description_style,
    )
    index = description.find(key.lower()) if len(key) == 1 else -1
    if index >= 0:
        start = padding.left + index
        label.stylize(key_style, start, start + 1)
    else:
        label = Text.assemble((key + " ", key_style), label)
    if (
        self.parent is not None
        and self.parent.children.index(self) > 0
        and not self.has_class("-command-palette")  # docked apart, on the right
    ):
        label = Text.assemble(("- ", description_style), label)
    label.stylize_before(self.rich_style)
    return label


# Footer builds FooterKey itself with no hook, so the render is
# patched; recheck when upgrading Textual (written against 8.2.8)
FooterKey.render = _footer_key_render


def _eye_glyphs() -> tuple[str, str]:
    """Glyphs for the live-document column: (following, file only).

    Plain Unicode by default so the app looks right in any terminal;
    PI_SESSIONS_NERD_FONT=1 switches to the Nerd Fonts eye, and either glyph
    can be overridden outright.
    """
    nerd = os.environ.get("PI_SESSIONS_NERD_FONT", "").lower() not in ("", "0", "false", "no")
    on = os.environ.get("PI_SESSIONS_EYE") or ("\U000f06d0" if nerd else "◉")
    off = os.environ.get("PI_SESSIONS_EYE_OFF") or ("\U000f06d0" if nerd else "◌")
    return on, off


EYE_ON, EYE_OFF = _eye_glyphs()


def _auto_refresh_seconds() -> float:
    """Rescan interval in seconds; 0 disables auto-refresh."""
    try:
        value = float(os.environ.get("PI_SESSIONS_REFRESH_SECONDS", "10"))
    except ValueError:
        return 10.0
    return max(0.0, value)


# app theme -> closest built-in pygments style for fenced code blocks
PYGMENTS_FOR_THEME: dict[str, str | SyntaxTheme] = {
    "nord": "nord",
    "gruvbox": "gruvbox-dark",
    "dracula": "dracula",
    "monokai": "monokai",
    "tokyo-night": "one-dark",
    "catppuccin-mocha": "one-dark",
    "catppuccin-latte": "default",
    "solarized-light": "solarized-light",
    "textual-dark": "one-dark",
    "textual-light": "default",
    "flexoki": "one-dark",
}


# Foxberry: light Nord (MIT) — https://github.com/miskiewiczm/foxberry
FOXBERRY_THEME = Theme(
    name="foxberry",
    primary="#287F92",  # nord8 text
    secondary="#5374B3",  # nord9 text
    accent="#A35E75",  # foxberry
    foreground="#3B4252",
    background="#E5E9F0",
    surface="#EFF2F6",
    panel="#D8DEE9",
    success="#4E8044",
    warning="#967044",
    error="#BE525A",
    dark=False,
)


class FoxberryStyle(PygmentsStyle):
    """Code blocks for foxberry, from the palette's syntax roles."""

    background_color = "#EFF2F6"
    styles = {
        Token: "#3B4252",
        Comment: "italic #6A7488",
        Keyword: "#5374B3",  # nord9
        Operator: "#5374B3",
        Name.Builtin: "#287F92",
        Name.Function: "#287F92",  # nord8
        Name.Class: "#36816F",  # nord7
        Keyword.Type: "#36816F",
        Name.Decorator: "#B15E37",  # nord12
        Name.Tag: "#5374B3",
        Name.Attribute: "#36816F",
        Name.Constant: "#986393",  # nord15
        String: "#4E8044",  # nord14
        Number: "#986393",
        Error: "#BE525A",  # nord11
        Generic.Inserted: "#4E8044",
        Generic.Deleted: "#BE525A",
        Generic.Heading: "bold #2E3440",
    }


PYGMENTS_FOR_THEME["foxberry"] = PygmentsSyntaxTheme(FoxberryStyle)


def code_theme_for(theme_name: str, dark: bool, override: str = "") -> str | SyntaxTheme:
    """Pick a pygments style: explicit override wins, then a per-theme match,
    then a dark/light fallback."""
    if override:
        return override
    mapped = PYGMENTS_FOR_THEME.get(theme_name)
    if mapped:
        return mapped
    return "nord" if dark else "default"


def fmt_tokens(t: TokenStats) -> str:
    return fmt_count(t.total)


def plural(n: int, noun: str) -> str:
    """'1 session', '2 sessions'."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def fmt_date(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    try:
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return "-"


def rich_color(theme_color: str | None, fallback: str) -> str:
    """Translate a Textual theme color into a Rich-parsable style color.

    Theme colors are either hex strings (pass through) or "ansi_*" names,
    which Rich spells without the prefix (ansi_green -> green).
    """
    if not theme_color:
        return fallback
    if theme_color.startswith("ansi_"):
        return theme_color[len("ansi_") :]
    return theme_color


def stamp_label(local: datetime) -> str:
    """Time alone for today's entries, date and time for older ones.

    The preview scrolls to the newest entry, so a day separator at the top of
    the block is easy to miss — an entry from another day has to carry its
    own date to be readable where the eye actually lands.
    """
    if local.date() == datetime.now().astimezone().date():
        return f"{local:%H:%M}"
    return f"{local:%Y-%m-%d %H:%M}"


def short_path(path: str) -> str:
    home = str(Path.home())
    if path == home:
        return "~"
    if path.startswith(home + "/"):
        return "~/" + path[len(home) + 1 :]
    return path


def _resume_request(session: Session) -> ResumeRequest:
    return ResumeRequest(
        session_id=session.session_id, cwd=session.project_path, file=str(session.jsonl_path)
    )


class ClosableHelpPanel(HelpPanel):
    """Keys panel with an ✕ on top, so it closes without reopening the palette."""

    DEFAULT_CSS = """
    ClosableHelpPanel #help-close {
        dock: top;
        width: 100%;
        height: 1;
        content-align: right middle;
    }
    ClosableHelpPanel #help-close:hover {
        color: $error;
    }
    """

    def compose(self) -> ComposeResult:
        yield Static("✕", id="help-close")
        yield from super().compose()

    def on_click(self, event: events.Click) -> None:
        if event.widget is not None and event.widget.id == "help-close":
            self.app.action_hide_help_panel()


class Panes(Container):
    """#main: drag the border between two panes to resize the pane before it.

    No widget of its own between the panes: the borders already there are the
    handles, so the panes keep touching. Double-click a border to put the pane
    back to its CSS default size. Sizes are a % of the pane's parent.
    """

    # smallest pane, in cells on either side of the border (border + one line)
    MIN_CELLS = 3

    class Resized(Message):
        # percent None = back to the CSS default
        def __init__(self, pane_id: str, dimension: str, percent: float | None) -> None:
            super().__init__()
            self.pane_id = pane_id
            self.dimension = dimension
            self.percent = percent

    _grab: tuple[Widget, str] | None = None
    _keep: int | None = None
    _moved = False

    def _seam_at(self, x: int, y: int) -> tuple[Widget, str] | None:
        """The pane the border under (x, y) resizes, and along which dimension."""
        try:
            widget, _ = self.screen.get_widget_at(x, y)
        except NoWidget:
            return None
        while widget is not self and widget.parent is not None:
            siblings = widget.parent.children
            i = siblings.index(widget)
            r = widget.region
            if widget.parent.styles.layout.name == "horizontal":
                dimension, pos, first, last = "width", x, r.x, r.right - 1
            else:
                dimension, pos, first, last = "height", y, r.y, r.bottom - 1
            # either side of the seam: this pane's far border or the next one's near border
            if pos == last and i + 1 < len(siblings) and widget.id in RESIZABLE_PANES:
                return widget, dimension
            if pos == first and i > 0 and siblings[i - 1].id in RESIZABLE_PANES:
                return siblings[i - 1], dimension
            widget = widget.parent
        return None

    def _drag(self, screen_x: int, screen_y: int) -> list[tuple[Widget, str, float]]:
        """Resize the pane to the pointer; return every (widget, dimension, %) set."""
        pane, dimension = self._grab
        area = pane.parent.content_region
        if dimension == "width":
            size, total = screen_x - pane.region.x + 1, area.width
        else:
            size, total = screen_y - pane.region.y + 1, area.height
        size = max(self.MIN_CELLS, min(size, total - self.MIN_CELLS))
        resized = [(pane, dimension, self._set_cells(pane, dimension, size, total))]
        # the border only moves the pane's far edge: a first child stacked on the
        # same axis keeps its cells, the children after it absorb the change
        if self._keep is not None:
            first = pane.children[0]
            gutter = getattr(pane.region, dimension) - getattr(pane.content_region, dimension)
            inner = size - gutter
            cells = max(self.MIN_CELLS, min(self._keep, inner - self.MIN_CELLS))
            resized.append((first, dimension, self._set_cells(first, dimension, cells, inner)))
        return resized

    @staticmethod
    def _set_cells(widget: Widget, dimension: str, cells: int, total: int) -> float:
        # round up: a % rounded down can resolve to one cell less than dragged
        percent = math.ceil(cells * 10000 / max(total, 1)) / 100
        setattr(widget.styles, dimension, f"{percent}%")
        return percent

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._grab = self._seam_at(event.screen_x, event.screen_y)
        if self._grab is None:
            return
        self.capture_mouse()
        # the press landed in a pane: drop the text selection the screen started
        self.screen.clear_selection()
        self._moved = False
        pane = self._grab[0]
        self._keep = None
        if pane.styles.layout.name == pane.parent.styles.layout.name and pane.children:
            first = pane.children[0].region
            self._keep = first.width if pane.styles.layout.name == "horizontal" else first.height
        event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._grab is not None:
            self._moved = True
            self._drag(event.screen_x, event.screen_y)
            event.stop()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._grab is None:
            return
        self.release_mouse()
        # a plain click (no move) must leave the size alone
        if self._moved:
            for widget, dimension, percent in self._drag(event.screen_x, event.screen_y):
                self.post_message(self.Resized(widget.id, dimension, percent))
        self._grab = None
        event.stop()

    def on_click(self, event: events.Click) -> None:
        # quick repeated double-clicks keep counting up (3, 4…), all reset
        seam = self._seam_at(event.screen_x, event.screen_y)
        if event.chain >= 2 and seam is not None:
            pane = seam[0]
            pane.styles.width = None
            pane.styles.height = None
            self.post_message(self.Resized(pane.id, "", None))
            event.stop()


class ConfirmScreen(ModalScreen[bool]):
    """Modal confirmation for destructive operations (y/n)."""

    DEFAULT_CSS = """
    ConfirmScreen {
        align: center middle;
    }

    #dialog {
        width: 70;
        height: auto;
        padding: 1 2;
        border: round $error;
        background: $surface;
    }

    #dialog-message {
        margin-bottom: 1;
    }

    #dialog-buttons {
        height: auto;
        align-horizontal: center;
    }

    #dialog-buttons Button {
        margin: 0 2;
    }
    """

    BINDINGS = [
        Binding("y", "confirm", "Yes"),
        Binding("n,escape", "cancel", "No"),
    ]

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Container(id="dialog"):
            yield Static(self._message, id="dialog-message", markup=False)
            with Horizontal(id="dialog-buttons"):
                yield Button("Yes (y)", variant="error", id="yes")
                yield Button("No (n)", id="no")

    def on_mount(self) -> None:
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class Tick(Checkbox):
    """Checkbox that is empty when off; the stock one greys an X, which reads as ticked."""

    @property
    def BUTTON_INNER(self) -> str:  # noqa: N802 — overrides Textual's class attribute
        return "X" if self.value else " "

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        # ToggleButton pins this to 1; measure the wrapped label like any widget
        return Widget.get_content_height(self, container, viewport, width)


class SettingsPanel(VerticalScroll, can_focus=False):
    """User preferences, docked right like the keys panel; each change applies and saves immediately."""

    DEFAULT_CSS = """
    SettingsPanel {
        split: right;
        width: 33%;
        min-width: 30;
        max-width: 60;
        height: 100%;
        border-left: vkey $foreground 30%;
        padding: 0 1;
    }
    SettingsPanel #settings-close {
        dock: top;
        width: 100%;
        height: 1;
        content-align: right middle;
    }
    SettingsPanel #settings-close:hover {
        color: $error;
    }
    SettingsPanel Tick {
        width: 100%;
        height: auto;
        text-wrap: wrap;
    }
    SettingsPanel .section {
        text-style: bold;
        margin-top: 1;
    }
    """

    def compose(self) -> ComposeResult:
        settings = load_settings()
        yield Static("✕", id="settings-close")
        yield Static("Projects columns", classes="section")
        for setting, (table_id, key) in COLUMN_SETTINGS.items():
            if table_id == "sessions-table" and key == "msgs":
                yield Static("Sessions columns", classes="section")
            label = SORTABLE[table_id][key][0]
            yield Tick(f"Show {label}", settings.get(setting, True), id=setting)
        yield Static("Details", classes="section")
        yield Tick(
            "Show resume command",
            settings.get("show_resume_command", False),
            id="show_resume_command",
        )
        yield Static("Updates", classes="section")
        yield Tick(
            "Check for new versions at startup",
            settings.get("check_updates", True),
            id="check_updates",
        )
        yield Button("Check now", id="check-now")

    def on_click(self, event: events.Click) -> None:
        if event.widget is not None and event.widget.id == "settings-close":
            self.remove()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.app.check_updates_now()  # type: ignore[attr-defined]

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "show_resume_command":
            self.app.set_show_resume_command(event.value)  # type: ignore[attr-defined]
        elif event.checkbox.id == "check_updates":
            self.app.set_check_updates(event.value)  # type: ignore[attr-defined]
        else:
            self.app.set_show_column(event.checkbox.id, event.value)  # type: ignore[attr-defined]


class FilterInput(Input):
    """Filter bar input; Escape clears the filter and hides the bar."""

    class Cancelled(Message):
        pass

    BINDINGS = [Binding("escape", "cancel", "Clear filter", show=False)]

    def action_cancel(self) -> None:
        self.post_message(self.Cancelled())


class RenameScreen(ModalScreen[str | None]):
    """Prompt for a name. Empty input restores the default name."""

    DEFAULT_CSS = """
    RenameScreen {
        align: center middle;
    }

    #rename-dialog {
        width: 70;
        height: auto;
        padding: 1 2;
        border: round $accent;
        background: $surface;
    }

    #rename-hint {
        color: $text-muted;
        margin-bottom: 1;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, default_name: str, current_alias: str, label: str = "Alias") -> None:
        super().__init__()
        self._label = label
        self._default_name = default_name
        self._current_alias = current_alias

    def compose(self) -> ComposeResult:
        with Container(id="rename-dialog"):
            yield Static(
                f"{self._label} for “{self._default_name}”", id="rename-title", markup=False
            )
            yield Static(
                "Enter = save · Escape = cancel · empty = restore default name",
                id="rename-hint",
            )
            yield Input(value=self._current_alias, placeholder=self._default_name)

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ExportScreen(ModalScreen[tuple[str, str] | None]):
    """Ask for a destination path and a format; returns (path, format)."""

    DEFAULT_CSS = """
    ExportScreen {
        align: center middle;
    }

    #export-dialog {
        width: 76;
        height: auto;
        padding: 1 2;
        border: round $accent;
        background: $surface;
    }

    #export-hint {
        color: $text-muted;
        margin-bottom: 1;
    }

    #export-buttons {
        height: auto;
        margin-top: 1;
        align-horizontal: center;
    }

    #export-buttons Button {
        margin: 0 2;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str) -> None:
        super().__init__()
        self._title = title

    def compose(self) -> ComposeResult:
        with Container(id="export-dialog"):
            yield Static(f"Export “{self._title}”", id="export-title", markup=False)
            yield Static(
                "Enter = export as Markdown · Tab → buttons to pick a format · Esc = cancel\n"
                "A directory (or “.”) gets an auto-generated filename",
                id="export-hint",
            )
            yield Input(value=".", placeholder="destination path", id="export-path")
            with Horizontal(id="export-buttons"):
                yield Button("Markdown", variant="primary", id="fmt-md")
                yield Button("Raw JSONL", id="fmt-raw")

    def on_mount(self) -> None:
        self.query_one("#export-path", Input).focus()

    @property
    def _path(self) -> str:
        return self.query_one("#export-path", Input).value

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss((self._path, MARKDOWN))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss((self._path, RAW if event.button.id == "fmt-raw" else MARKDOWN))

    def action_cancel(self) -> None:
        self.dismiss(None)


RESIZABLE_PANES = ("group", "projects-table", "sub")


def _load_layout(raw: object) -> dict[str, dict[str, dict[str, float]]]:
    """Saved pane sizes, keeping only well-formed entries (the file is hand-editable)."""
    layout: dict[str, dict[str, dict[str, float]]] = {"wide": {}, "narrow": {}}
    if not isinstance(raw, dict):
        return layout
    for mode, panes in layout.items():
        saved = raw.get(mode)
        if not isinstance(saved, dict):
            continue
        for pane_id in RESIZABLE_PANES:
            entry = saved.get(pane_id)
            if not isinstance(entry, dict):
                continue
            for dimension in ("width", "height"):
                value = entry.get(dimension)
                if isinstance(value, (int, float)) and 0 < value < 100:
                    panes[pane_id] = {dimension: float(value)}
    return layout


class FitTable(DataTable):
    """The column keyed "fit" takes the width the other columns leave, elided."""

    FIT_MIN = 15

    # ponytail: hooks DataTable's private sizing pass (Textual 8.x); recheck on upgrade
    def _update_dimensions(self, new_rows: Iterable) -> None:
        super()._update_dimensions(new_rows)  # measures the other columns first
        fit = self.columns.get("fit")
        if fit is None:
            return
        others = sum(c.get_render_width(self) for k, c in self.columns.items() if k != "fit")
        # reserve the vertical scrollbar only when the rows overflow (row height 1)
        # self.size is the content box already: border/padding are excluded
        bar = self.styles.scrollbar_size_vertical
        if self.row_count <= self.size.height - self.header_height:
            bar = 0
        room = self.size.width - bar
        width = max(self.FIT_MIN, room - others - 2 * self.cell_padding)
        if fit.auto_width or fit.width != width:
            fit.auto_width, fit.width = False, width
            self._clear_caches()
            # recompute virtual_size now: a deferred rerun waits for an idle that
            # may never come after the last resize, leaving a stale h-scrollbar
            super()._update_dimensions(())

    def on_resize(self, _: events.Resize) -> None:
        self._require_update_dimensions = True


# table id -> column key -> (label, sort key); other columns are not sortable
SORTABLE = {
    "projects-table": {
        "sessions": ("Sessions", lambda p: sum(not s.is_archived for s in p.sessions)),
        "tokens": ("Tokens", lambda p: p.total_tokens.total),
    },
    "sessions-table": {
        "msgs": ("Msgs", lambda s: s.message_count),
        "tokens": ("Tokens", lambda s: s.tokens.total),
        "modified": ("Modified", lambda s: s.modified or datetime.min),
    },
}

# settings key -> (table id, column key) of a column the user can hide
COLUMN_SETTINGS = {
    "show_project_sessions": ("projects-table", "sessions"),
    "show_project_tokens": ("projects-table", "tokens"),
    "show_msgs": ("sessions-table", "msgs"),
    "show_tokens": ("sessions-table", "tokens"),
    "show_modified": ("sessions-table", "modified"),
}


class SortTable(FitTable):
    """Hovering the header lights only a sortable (clickable) column label."""

    # ponytail: overrides DataTable private hooks (Textual 8.x); recheck on upgrade
    def _should_highlight(self, cursor: Coordinate, target_cell: Coordinate, type_of_cursor):
        if target_cell.row != -1:
            return super()._should_highlight(cursor, target_cell, type_of_cursor)
        # the row cursor never sits on the header, so only the hover gets here
        if cursor != target_cell or not 0 <= target_cell.column < len(self.ordered_columns):
            return False
        key = self.ordered_columns[target_cell.column].key.value
        return key in SORTABLE.get(self.id or "", {})

    def _refresh_header(self) -> None:
        # refresh_coordinate() ignores the header row
        if self.show_header:
            self.refresh(Region(0, 0, self.size.width, self.header_height))

    def watch_hover_coordinate(self, old: Coordinate, value: Coordinate) -> None:
        super().watch_hover_coordinate(old, value)
        if -1 in (old.row, value.row):
            self._refresh_header()

    def _set_hover_cursor(self, active: bool) -> None:
        super()._set_hover_cursor(active)
        if self.hover_row == -1:
            self._refresh_header()


class PiSessionsApp(App):
    """Four panes (projects / sessions / details / conversation) + resume."""

    COMMAND_PALETTE_BINDING = "p"

    # terminal width at which the layout switches to the "wide" variant
    WIDE_BREAKPOINT = 140

    CSS = """
    Screen {
        background: $surface;
    }

    /* theme palette: narrow and undimmed so the live preview stays visible */
    #theme-palette {
        background: transparent;
    }
    #theme-palette > Vertical {
        width: 30%;
        min-width: 30;
    }

    #main {
        height: 1fr;
    }

    /* each pane is a separate tile with a rounded border and in-border title */
    #projects-table, #sessions-table, #info-scroll, #conv-scroll {
        border: round $primary;
        border-title-color: $text-muted;
    }

    /* pane holding focus — class toggled in _highlight_focused_pane();
       ids plus the class, or the id rule above wins and it never shows */
    #projects-table.active, #sessions-table.active,
    #info-scroll.active, #conv-scroll.active {
        border: round $accent;
        border-title-color: $accent;
        border-title-style: bold;
    }

    /* #group = #sub(Projects, Sessions) + Details; Conversation stays separate.
       Wide terminal: #group forms the left column (P/S/D stacked, same
       40/24/36 split as before), Conversation takes the whole right half. */
    Screen.-wide #main { layout: horizontal; }
    Screen.-wide #group { layout: vertical; width: 50%; height: 100%; }
    Screen.-wide #sub { layout: vertical; height: 64%; width: 100%; }
    Screen.-wide #projects-table { height: 62.5%; width: 100%; }
    Screen.-wide #sessions-table { height: 1fr; width: 100%; }
    Screen.-wide #info-scroll { height: 1fr; width: 100%; }
    Screen.-wide #conv-scroll { width: 1fr; height: 100%; }

    /* Narrow terminal (half screen): #group forms the top half
       (a Projects | Sessions row above a full-width Details),
       Conversation takes the full-width bottom half. */
    Screen.-narrow #main { layout: vertical; }
    Screen.-narrow #group { layout: vertical; height: 50%; width: 100%; }
    Screen.-narrow #sub { layout: horizontal; height: 50%; width: 100%; }
    Screen.-narrow #projects-table { width: 40%; height: 100%; }
    Screen.-narrow #sessions-table { width: 1fr; height: 100%; }
    Screen.-narrow #info-scroll { height: 1fr; width: 100%; }
    Screen.-narrow #conv-scroll { width: 100%; height: 1fr; }

    /* Cursor bar stays neutral so per-cell colors (live dot, eye) survive on
       the highlighted row — with an accent bar, a green eye on green would
       vanish. Focus is signalled by the brighter bar plus the pane border. */
    DataTable > .datatable--cursor {
        background: $panel;
        color: $text;
    }

    /* The selected row goes uniform (cell colours cannot survive a solid bar
       in a 16-colour palette — measured), and grey carries light text far
       better than the accent colour does: contrast 5.46 versus 1.51. */
    DataTable:focus > .datatable--cursor {
        background: ansi_bright_black;
        color: $text;
        text-style: bold;
    }

    /* column labels are chrome, not data — cyan/nord8 reads lighter than the
       pane-title blue, so headers stay distinct from the focus indicators.
       The underline spans the cell padding too, so it reads as a rule under
       the whole header row instead of a separate ---- line. */
    DataTable > .datatable--header {
        background: $boost;
        color: $secondary;
        text-style: bold underline;
    }

    #preview-content, #conversation-content {
        padding: 0 1;
        height: auto;
    }

    #filter-input {
        display: none;
        height: 1;
        border: none;
        padding: 0 1;
        background: $boost;
    }

    #status {
        height: 1;
        background: $boost;
        color: $text-muted;
        padding: 0 1 0 0;  /* left edge in line with the footer keys */
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("escape", "hide_help_panel", "Close side panel", show=False),
        Binding("escape", "clear_marks", "Clear marks"),
        Binding("escape", "cancel_picker", "Cancel"),
        Binding("r", "resume", "Resume"),
        Binding("r", "select_session", "Select", show=False),
        # Override DataTable's Enter binding without changing mouse clicks.
        Binding("enter", "select_session", "Select", priority=True),
        Binding("c", "copy_resume", "Copy command"),
        Binding("a", "archive", "Archive"),
        Binding("a", "restore", "Restore"),
        Binding("space", "mark", "Mark"),
        Binding("*", "mark_all", "Mark / unmark all shown", show=False),
        Binding("d", "delete", "Delete"),
        Binding("n", "rename", "Rename"),
        Binding("e", "export", "Export"),
        Binding("l", "watch", "Live doc"),
        Binding("s", "stats", "Stats"),
        Binding("/", "filter", "Filter"),
        Binding("ctrl+r", "refresh", "Refresh", show=False),
        Binding("tab", "focus_next", "Next pane", show=False),
        Binding("shift+tab", "focus_previous", "Previous pane", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
    ]

    def __init__(self, *, select_mode: bool = False) -> None:
        super().__init__()
        self._select_mode = select_mode
        self.projects: list[Project] = []
        self._cache = TokenCache()
        # share of the session files read so far, None once every project is loaded
        self._scanned: float | None = 0.0
        self._aliases = ProjectAliases()
        self._project_filter = ""
        self._session_filter = ""
        self._filter_target = "projects"
        self._preview_key: tuple[str, object] | None = None
        # live documents kept up to date while this app runs, by session id
        self._watches: dict[str, LiveDoc] = {}
        # snapshots of the currently displayed (filtered) rows
        self._vprojects: list[Project] = []
        self._vsessions: list[Session] = []
        # session files marked for deletion; only the displayed ones are acted on
        self._marks: set[Path] = set()
        # live-document state of each row above, and the project they belong to
        self._vwatch_states: list[str] = []
        self._sessions_project: Project | None = None
        # table id -> (column key, descending); absent = discovery order
        self._sort: dict[str, tuple[str, bool]] = {}
        # pane sizes dragged by their borders, per layout mode:
        # {"wide": {"group": {"width": 40.0}}, "narrow": {...}}
        self._layout = _load_layout(load_settings().get("layout"))
        self._mode = ""
        self._hidden = {
            col
            for setting, col in COLUMN_SETTINGS.items()
            if not load_settings().get(setting, True)
        }
        self._show_resume_command = load_settings().get("show_resume_command", False)

    def compose(self) -> ComposeResult:
        yield Header()
        with Panes(id="main"):
            with Container(id="group"):
                with Container(id="sub"):
                    yield SortTable(
                        id="projects-table",
                        cursor_type="row",
                        zebra_stripes=True,
                    )
                    yield SortTable(
                        id="sessions-table",
                        cursor_type="row",
                        zebra_stripes=True,
                    )
                with VerticalScroll(id="info-scroll"):
                    yield Static("", id="preview-content", markup=True)
            with VerticalScroll(id="conv-scroll"):
                yield Static("", id="conversation-content", markup=False)
        yield FilterInput(id="filter-input")
        # markup off: these carry session titles and paths, never markup,
        # so square brackets in a name must survive instead of being parsed
        yield Static("", id="status", markup=False)
        yield Footer()

    def on_resize(self, event: events.Resize) -> None:
        wide = event.size.width >= self.WIDE_BREAKPOINT
        # not self.screen: the panes must follow a resize made while a dialog is open
        self.default_screen.set_class(wide, "-wide")
        self.default_screen.set_class(not wide, "-narrow")
        mode = "wide" if wide else "narrow"
        if mode != self._mode:
            self._mode = mode
            self._apply_layout()

    def _apply_layout(self) -> None:
        """Drop the other mode's dragged sizes, then apply this mode's."""
        for pane_id in RESIZABLE_PANES:
            pane = self.query_one(f"#{pane_id}")
            pane.styles.width = None
            pane.styles.height = None
            for dimension, percent in self._layout[self._mode].get(pane_id, {}).items():
                setattr(pane.styles, dimension, f"{percent}%")

    def on_panes_resized(self, event: Panes.Resized) -> None:
        if event.percent is None:
            self._layout[self._mode].pop(event.pane_id, None)
        else:
            self._layout[self._mode][event.pane_id] = {event.dimension: event.percent}
        self._save_layout()

    def _save_layout(self) -> None:
        settings = load_settings()
        settings["layout"] = self._layout
        save_settings(settings)

    def action_reset_layout(self) -> None:
        """Forget every dragged size, in both the wide and narrow layouts."""
        self._layout = _load_layout(None)
        self._apply_layout()
        self._save_layout()

    def action_show_help_panel(self) -> None:
        if not self.screen.query(HelpPanel):
            self.screen.query(SettingsPanel).remove()  # one side panel at a time
            self.screen.mount(ClosableHelpPanel())

    def action_hide_help_panel(self) -> None:
        self.screen.query("HelpPanel, SettingsPanel").remove()

    def action_show_settings(self) -> None:
        if not self.screen.query(SettingsPanel):
            self.screen.query(HelpPanel).remove()  # one side panel at a time
            self.screen.mount(SettingsPanel())

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        yield SystemCommand(
            "Reset layout",
            "Put every pane back to its default size (wide and narrow layouts)",
            self.action_reset_layout,
        )
        yield SystemCommand("Settings", "Display preferences", self.action_show_settings)

    def set_show_column(self, setting: str, show: bool) -> None:
        table_id, key = COLUMN_SETTINGS[setting]
        (self._hidden.discard if show else self._hidden.add)((table_id, key))
        settings = load_settings()
        settings[setting] = show
        save_settings(settings)
        if self._sort.get(table_id, ("",))[0] == key:
            del self._sort[table_id]
        self._build_columns(table_id)
        self._refresh_projects_table()

    def set_show_resume_command(self, show: bool) -> None:
        self._show_resume_command = show
        settings = load_settings()
        settings["show_resume_command"] = show
        save_settings(settings)
        self._update_preview(self._current_session(), force=True)

    def set_check_updates(self, check: bool) -> None:
        settings = load_settings()
        settings["check_updates"] = check
        save_settings(settings)
        if check:
            self._check_update()
        else:
            self.sub_title = f"v{__version__}"

    def check_updates_now(self) -> None:
        self._set_status("Checking for a new version...")
        self._check_update(report=True)

    def _shown(self, table_id: str) -> list[str]:
        """Keys of the optional columns of a table the user has not hidden."""
        return [k for k in SORTABLE[table_id] if (table_id, k) not in self._hidden]

    def _build_columns(self, table_id: str) -> None:
        table = self.query_one(f"#{table_id}", DataTable)
        table.clear(columns=True)
        if table_id == "sessions-table":
            table.add_column("  ")  # status marker + watch eye share one cell
            table.add_column("Title", key="fit")
        else:
            # live marker sits in the name cell: one space instead of two paddings
            table.add_column("  Project", key="fit")
        for key in self._shown(table_id):
            table.add_column(SORTABLE[table_id][key][0], key=key)
        self._label_sort_arrows(table)

    def on_mount(self) -> None:
        self.title = "Pi Sessions"
        self.sub_title = f"v{__version__}"  # replaced if a newer release exists
        self.register_theme(FOXBERRY_THEME)
        # precedence: env var > theme saved from a previous run > default
        requested = APP_THEME_OVERRIDE or load_settings().get("theme") or "ansi-dark"
        try:
            self.theme = requested
        except Exception:
            self.theme = "ansi-dark"  # unknown theme name — fall back
        self._apply_markdown_styles()
        ptable = self.query_one("#projects-table", DataTable)
        self._build_columns("projects-table")
        ptable.border_title = "Projects"
        self._build_columns("sessions-table")
        stable = self.query_one("#sessions-table", DataTable)
        stable.border_title = "Sessions"
        self.query_one("#info-scroll").border_title = "Details"
        self.query_one("#conv-scroll").border_title = "Conversation"
        self.action_refresh()
        ptable.focus()
        if load_settings().get("check_updates", True):
            self._check_update()
        self.watch(self.screen, "focused", self._highlight_focused_pane)
        interval = _auto_refresh_seconds()
        if interval:
            self.set_interval(interval, self._tick_refresh)
        # live documents need a tighter loop than the session list
        self.set_interval(2.0, self._tick_watches)
        # re-render the details pane when the theme changes (palette, p)
        self.watch(self, "theme", self._on_theme_changed, init=False)

    def _apply_markdown_styles(self) -> None:
        """Pin Rich markdown styles (bullets, inline code) to the theme palette.

        Rich's defaults use ANSI-named colors resolved through app.console,
        which Textual maps differently per theme — pinning explicit palette
        colors keeps them deterministic across theme switches.
        """
        pal = self._palette()
        if getattr(self, "_md_styles_pushed", False):
            self.console.pop_theme()
        self.console.push_theme(
            RichTheme(
                {
                    "markdown.code": f"bold {pal['secondary']}",
                    "markdown.item.bullet": f"bold {pal['warning']}",
                    "markdown.item.number": f"bold {pal['warning']}",
                }
            )
        )
        self._md_styles_pushed = True

    def _on_theme_changed(self) -> None:
        # remember the choice (palette, p) for the next run
        settings = load_settings()
        settings["theme"] = self.theme
        save_settings(settings)
        self._apply_markdown_styles()
        # DataTable caches rendered rows, so a theme switch leaves stale
        # colors behind — rebuild both tables, keeping the cursor in place
        ptable = self.query_one("#projects-table", DataTable)
        stable = self.query_one("#sessions-table", DataTable)
        prow, srow = ptable.cursor_row, stable.cursor_row
        self._refresh_projects_table()
        if 0 <= prow < ptable.row_count:
            ptable.move_cursor(row=prow)
        if 0 <= srow < stable.row_count:
            stable.move_cursor(row=srow)
        self._update_preview(self._current_session(), force=True)

    # live theme preview: arrowing through the theme palette applies each
    # theme; Esc restores the one active when the palette opened
    _theme_before_preview: str | None = None
    _theme_preview_armed = False

    def search_themes(self) -> None:
        self._theme_before_preview = self.theme
        self._theme_preview_armed = False
        # same as App.search_themes, with an id so the CSS can narrow it
        self.push_screen(
            CommandPalette(
                providers=[ThemeProvider],
                placeholder="Search for themes…",
                id="theme-palette",
            )
        )

    def on_command_palette_option_highlighted(
        self, event: CommandPalette.OptionHighlighted
    ) -> None:
        # a click highlights and selects at once: the palette is already gone
        # by the time this arrives, and the selection sets the theme itself
        if self._theme_before_preview is None or not isinstance(self.screen, CommandPalette):
            return
        hl = event.highlighted_event
        query = self.screen.query_one(CommandInput).value
        # the palette auto-highlights its first row on open; don't jump
        # to that theme until the user navigates or types
        if not self._theme_preview_armed and hl.option_index == 0 and not query:
            return
        self._theme_preview_armed = True
        name = getattr(hl.option, "hit", None) and hl.option.hit.text
        if name in self.available_themes:
            self.theme = name

    def on_command_palette_closed(self, event: CommandPalette.Closed) -> None:
        before, self._theme_before_preview = self._theme_before_preview, None
        if before is not None and not event.option_selected:
            self.theme = before

    def action_refresh(self) -> None:
        self._set_status("Scanning...")
        self._scan()

    def _tick_refresh(self) -> None:
        """Periodic rescan — silent, and paused while a dialog or filter is in use."""
        if len(self.screen_stack) > 1:  # a modal is open
            return
        if isinstance(self.focused, Input):  # typing in the filter bar
            return
        # a thread cannot be stopped, so `exclusive` alone would stack slow scans
        if any(w.group == "scan" and w.is_running for w in self.workers):
            return
        self._scan()

    @work(thread=True, group="update")
    def _check_update(self, report: bool = False) -> None:
        """Show a newer release in the header; `report` also states the outcome in the status bar."""
        latest = latest_version()
        if latest is None:
            outcome = "Could not check for a new version"
        elif is_newer(latest, __version__):
            outcome = f"v{latest} available — {upgrade_command()}"
            self.call_from_thread(setattr, self, "sub_title", outcome)
        else:
            outcome = f"v{__version__} is the latest version"
        if report:
            self.call_from_thread(self._set_status, outcome)

    @work(thread=True, exclusive=True, group="scan")
    def _scan(self) -> None:
        """Disk scan off the UI thread — the interface stays responsive."""
        seen: set[str] = set()
        worker = get_current_worker()
        last_push = last_save = time.monotonic()
        total = 0

        def push(found: list[Project]) -> None:
            # a cold scan can take seconds: show it as it goes, at most every
            # 0.3s, so a warm scan (well under that) still renders only once
            nonlocal last_push, last_save, total
            if worker.is_cancelled:
                # a thread cannot be stopped: end the superseded scan here, so it
                # does not keep reading every file beside the newer one
                raise WorkerCancelled
            now = time.monotonic()
            if now - last_save >= 5:
                # quitting during a long cold scan must not lose what it has read
                self._cache.save()
                last_save = time.monotonic()
            if now - last_push < 0.3:
                return
            last_push = now
            found = newest_first(found)
            self._aliases.apply(found)
            total = total or count_session_files()  # only a slow scan pays for the count
            self.call_from_thread(self._apply_projects, found, total)

        try:
            projects = discover_projects(cache=self._cache, seen_files=seen, on_progress=push)
        except WorkerCancelled:
            return
        # superseded by a newer scan: applying this one could undo a fresher result,
        # and saving would race the newer scan on the cache's .tmp file
        if worker.is_cancelled:
            return
        self._aliases.apply(projects)
        self._cache.prune(seen)
        self._cache.save()
        self.call_from_thread(self._apply_projects, projects)

    def _apply_projects(self, projects: list[Project], total: int | None = None) -> None:
        """`total` is given while the scan still runs: the session files it has to read."""
        # most rescans find nothing new: skip the costly table rebuild. Live documents
        # also come and go outside a scan, so their icons are compared too
        if (
            projects != self.projects
            or [self._watch_state(s) for s in self._vsessions] != self._vwatch_states
        ):
            self.projects = projects
            self._refresh_projects_table()
        all_sessions = [s for p in self.projects for s in p.sessions]
        partial = total is not None
        self._scanned = min(1.0, len(all_sessions) / max(1, total)) if partial else None
        for screen in self.screen_stack:
            if isinstance(screen, StatsScreen):  # opened before this scan ended
                screen.show_progress(self._scanned)
                if not partial:
                    screen.reload(self.projects)
        if self._scanned is not None:
            self._set_status(
                Text.assemble(
                    "Scanning ",
                    progress_bar(self._scanned, self._palette()["primary"]),
                    f" - {plural(len(self.projects), 'project')}"
                    f" - {plural(len(all_sessions), 'session')}",
                )
            )
            return
        live_count = sum(1 for s in all_sessions if s.is_live)
        active = sum(1 for s in all_sessions if not s.is_archived)
        archived = sum(1 for s in all_sessions if s.is_archived)
        extras = [f"+{archived} archived"] if archived else []
        proj_archived = sum(1 for p in self.projects if p.is_archived)
        proj_label = plural(len(self.projects) - proj_archived, "project") + (
            f" (+{proj_archived} archived)" if proj_archived else ""
        )
        self._set_status(
            f"{proj_label} - {plural(active, 'session')}"
            + (f" ({', '.join(extras)})" if extras else "")
            + f" - {live_count} active"
        )

    def _muted_hex(self) -> str | None:
        """Theme-matched muted gray (foreground blended toward background).

        None for ANSI themes, where blending is impossible — callers fall
        back to the terminal's bright_black.
        """
        th = self.current_theme
        fg, bg = th.foreground, th.background
        if not fg or not bg or fg.startswith("ansi") or bg.startswith("ansi"):
            return None
        try:
            return TextualColor.parse(fg).blend(TextualColor.parse(bg), 0.55).hex
        except Exception:
            return None

    def _palette(self) -> dict[str, str]:
        """Rich-safe colors from the active theme for table/conversation content."""
        th = self.current_theme
        return {
            "success": rich_color(th.success, "green"),
            "warning": rich_color(th.warning, "yellow"),
            "error": rich_color(th.error, "red"),
            "primary": rich_color(th.primary, "cyan"),
            "secondary": rich_color(th.secondary, "magenta"),
            "accent": rich_color(th.accent, "blue"),
            "text": rich_color(th.foreground, "white"),
            "muted": self._muted_hex() or "bright_black",
        }

    def _sorted(self, table_id: str, items: list) -> list:
        sort = self._sort.get(table_id)
        if sort is None:
            return items
        column, descending = sort
        return sorted(items, key=SORTABLE[table_id][column][1], reverse=descending)

    def _visible_projects(self) -> list[Project]:
        return self._sorted("projects-table", self._filtered_projects())

    def _filtered_projects(self) -> list[Project]:
        q = self._project_filter.lower()
        if not q:
            return self.projects
        return [
            p
            for p in self.projects
            if q in p.display_name.lower() or q in p.project_path.lower() or q in p.alias.lower()
        ]

    def _visible_sessions_of(self, project: Project) -> list[Session]:
        return self._sorted("sessions-table", self._filtered_sessions_of(project))

    def _filtered_sessions_of(self, project: Project) -> list[Session]:
        q = self._session_filter.lower()
        if not q:
            return project.sessions
        return [
            s
            for s in project.sessions
            if q in s.display_title.lower()
            or q in s.first_prompt.lower()
            or q in s.session_id.lower()
        ]

    def _update_filter_titles(self) -> None:
        ptable = self.query_one("#projects-table", DataTable)
        stable = self.query_one("#sessions-table", DataTable)
        ptable.border_title = (
            f"Projects · /{self._project_filter}" if self._project_filter else "Projects"
        )
        marked = len(self._marked_sessions())
        stable.border_title = (
            "Sessions"
            + (f" · /{self._session_filter}" if self._session_filter else "")
            + (f" · {marked} selected" if marked else "")
        )

    def _refresh_projects_table(self) -> None:
        table = self.query_one("#projects-table", DataTable)
        pal = self._palette()
        self._update_filter_titles()
        # encoded_dir, not project_path: it is what identifies a project row
        prev_dir = (
            self._vprojects[table.cursor_row].encoded_dir
            if 0 <= table.cursor_row < len(self._vprojects)
            else None
        )
        prev_row, scroll_x, scroll_y = table.cursor_row, table.scroll_x, table.scroll_y
        table.clear()
        self._vprojects = self._visible_projects()
        for p in self._vprojects:
            active = [s for s in p.sessions if not s.is_archived]
            archived = [s for s in p.sessions if s.is_archived]
            all_archived = not active
            if p.is_archived:
                live = Text("▪", style=pal["error"])
            elif p.has_live:
                live = Text("●", style=pal["success"])
            else:
                live = Text(" ")
            name_style = f"{pal['muted']} italic" if all_archived else f"bold {pal['primary']}"
            name = Text.assemble(
                live,
                " ",
                (p.display_name, name_style),
                no_wrap=True,
                overflow="ellipsis",
            )
            sess_label = f"{len(active)}" if not archived else f"{len(active)}+{len(archived)}"
            count = Text(sess_label, style=pal["warning"], justify="right")
            tok_style = pal["muted"] if all_archived else pal["secondary"]
            tokens = Text(fmt_tokens(p.total_tokens), style=tok_style, justify="right")
            optional = {"sessions": count, "tokens": tokens}
            table.add_row(name, *(optional[k] for k in self._shown("projects-table")))
        if table.row_count:
            row = 0
            if prev_dir is not None:
                for i, p in enumerate(self._vprojects):
                    if p.encoded_dir == prev_dir:
                        row = i
                        break
            table.move_cursor(row=row)
            if self._vprojects[row].encoded_dir == prev_dir:
                self._keep_scroll(table, scroll_x, scroll_y, moved=row != prev_row)
            self._show_sessions_for(row)
        else:
            self._show_sessions_for(-1)

    def _show_sessions_for(self, project_idx: int) -> None:
        if 0 <= project_idx < len(self._vprojects):
            self._sessions_project = self._vprojects[project_idx]
            sessions = self._visible_sessions_of(self._sessions_project)
            self._update_sessions_table(sessions)
            # the table may have restored a previous selection — follow it
            stable = self.query_one("#sessions-table", DataTable)
            row = stable.cursor_row if 0 <= stable.cursor_row < len(sessions) else 0
            self._update_preview(sessions[row] if sessions else None)
        else:
            self._sessions_project = None
            self._update_sessions_table([])
            self._update_preview(None)

    def _watch_state(self, session: Session) -> str:
        """'live' (updating now), 'idle' (following, session stopped),
        'stale' (file on disk, nobody updating) or '' (no document)."""
        if session.session_id in self._watches:
            return "live" if session.is_live else "idle"
        return "stale" if has_live_doc(session) else ""

    def _watch_eye(self, state: str, pal: dict[str, str]) -> Text:
        if state == "live":
            return Text(EYE_ON, style=pal["success"])
        if state == "idle":
            return Text(EYE_ON, style=pal["warning"])
        if state == "stale":
            # blue rather than grey: a muted glyph vanishes into the cursor bar
            return Text(EYE_OFF, style=pal["primary"])
        return Text(" ")

    def _session_icons(self, s: Session, watch_state: str, pal: dict[str, str]) -> Text:
        if s.jsonl_path in self._marks:
            marker = Text("✓", style=f"bold {pal['warning']}")
        elif s.is_archived:
            marker = Text("▪", style=pal["error"])
        elif s.is_live:
            marker = Text("●", style=pal["success"])
        elif s.parent_session:
            marker = Text("⑂", style=pal["muted"])
        else:
            marker = Text(" ")
        return Text.assemble(marker, self._watch_eye(watch_state, pal))

    def _update_sessions_table(self, sessions: list[Session]) -> None:
        table = self.query_one("#sessions-table", DataTable)
        pal = self._palette()
        # remember what was selected so a rebuild (refresh, filter) keeps it
        prev_sid = (
            self._vsessions[table.cursor_row].session_id
            if 0 <= table.cursor_row < len(self._vsessions)
            else None
        )
        prev_row, scroll_x, scroll_y = table.cursor_row, table.scroll_x, table.scroll_y
        table.clear()
        self._vsessions = sessions
        self._vwatch_states = [self._watch_state(s) for s in sessions]
        for s, watch_state in zip(sessions, self._vwatch_states, strict=True):
            inactive = s.is_archived
            # a title can be a first prompt pages long, and the table measures all of it
            desc_raw = s.display_title[:500].replace("\n", " ").strip() or s.session_id
            if inactive:
                desc_style = pal["muted"]
            elif s.is_live:
                desc_style = f"bold {pal['text']}"
            else:
                desc_style = pal["text"]
            desc = Text(desc_raw, style=desc_style, no_wrap=True, overflow="ellipsis")
            count_style = pal["muted"] if inactive else pal["warning"]
            count = Text(str(s.message_count), style=count_style, justify="right")
            tok_style = pal["muted"] if inactive else pal["secondary"]
            tokens = Text(fmt_tokens(s.tokens), style=tok_style, justify="right")
            modified = Text(fmt_date(s.modified), style=pal["muted"])
            icons = self._session_icons(s, watch_state, pal)
            optional = {"msgs": count, "tokens": tokens, "modified": modified}
            shown = (optional[k] for k in self._shown("sessions-table"))
            table.add_row(icons, desc, *shown)
        self._update_filter_titles()  # the marked count follows the displayed rows
        if prev_sid is not None:
            for row, s in enumerate(sessions):
                if s.session_id == prev_sid:
                    table.move_cursor(row=row)
                    self._keep_scroll(table, scroll_x, scroll_y, moved=row != prev_row)
                    break

    def _keep_scroll(self, table: DataTable, scroll_x: float, scroll_y: float, moved: bool) -> None:
        """clear() snaps a table back to the top: put the view back where the
        user left it, so a rebuild (auto-refresh) never scrolls the list."""

        def restore() -> None:
            table.scroll_to(x=scroll_x, y=scroll_y, animate=False, immediate=True)
            if moved:  # the selection was re-sorted: bring it into view
                table.move_cursor(row=table.cursor_row)

        # now, so no frame paints at the top, and again once Textual has run its
        # queued scroll-to-cursor
        table.scroll_to(x=scroll_x, y=scroll_y, animate=False, immediate=True)
        table.call_after_refresh(restore)

    def _update_preview(self, session: Session | None, force: bool = False) -> None:
        # skip re-rendering (and re-reading the transcript) when nothing changed,
        # so auto-refresh never scrolls the conversation pane under your hands
        key = (session.session_id, session.modified) if session else None
        if not force and key == self._preview_key:
            return
        self._preview_key = key

        self._update_conversation(session)
        widget = self.query_one("#preview-content", Static)
        if session is None:
            widget.update("[dim]No session selected[/dim]")
            return

        # colors follow the active Textual theme instead of being hardcoded
        th = self.current_theme
        # rendered as Rich markup, which spells ansi_green as green
        c_success = rich_color(th.success, "green")
        c_warning = rich_color(th.warning, "yellow")
        c_error = rich_color(th.error, "red")
        c_primary = rich_color(th.primary, "cyan")
        c_secondary = rich_color(th.secondary, "magenta")
        c_accent = rich_color(th.accent, "blue")
        c_text = rich_color(th.foreground, "default")
        c_muted = rich_color(self._muted_hex(), "bright_black")

        if session.is_archived:
            state = f"[{c_error}]▪ archived (a = restore)[/]"
        elif session.is_live:
            state = f"[{c_success}]● active (recently modified)[/]"
        else:
            state = f"[{c_warning}]○ inactive[/]"
        model = f"  [{c_secondary}]{escape(session.model)}[/]" if session.model else ""
        branches = (
            f"  [{c_warning}]⑂ {session.branches} branches[/]" if session.branches > 1 else ""
        )
        fork = ""
        if session.parent_session:
            # match on file name: archiving moves the parent into archived/
            pname = Path(session.parent_session).name
            parent = next(
                (s for p in self.projects for s in p.sessions if s.jsonl_path.name == pname),
                None,
            )
            label = parent.display_title.replace("\n", " ").strip() if parent else pname
            if len(label) > 80:  # a first prompt can be pages long
                label = label[:77] + "..."
            fork = f"[{c_muted}]⑂ fork of {escape(label)}[/]\n"

        # title line only when the session actually has a summary
        title_line = f"[bold {c_primary}]{escape(session.summary)}[/]\n" if session.summary else ""
        first_prompt = session.first_prompt.strip()
        if not first_prompt:
            first_prompt = "(none)"
        # truncate very long first prompt for preview
        if len(first_prompt) > 600:
            first_prompt = first_prompt[:597] + "..."

        cwd_exists = bool(session.project_path) and Path(session.project_path).is_dir()
        if session.is_archived:
            resume_line = ""
        else:
            cmd = build_resume_command(_resume_request(session))
            warn = (
                f"\n[{c_warning}]⚠ project directory no longer exists — no cd[/]"
                if not cwd_exists
                else ""
            )
            # hidden by default: the text can't be mouse-copied, `c` is the way
            show = self._show_resume_command
            shown = f"\n[{c_primary}]{escape(cmd)}[/]" if show else ""
            hint = "(c = copy to clipboard)" if show else ": press c to copy to clipboard"
            resume_line = f"\n[bold]Resume command[/bold] [{c_muted}]{hint}[/]{warn}{shown}\n"

        watch_state = self._watch_state(session)
        if watch_state:
            label = {
                "live": f"[{c_success}]◉ updating[/]",
                "idle": f"[{c_warning}]◉ following (session stopped)[/]",
                "stale": f"[{c_muted}]◌ file only — not updating[/]",
            }[watch_state]
            watch_line = (
                f"\n[bold]Live document[/bold] [{c_muted}](l = toggle)[/]\n"
                f"{label}\n"
                f"[{c_primary}]{escape(str(live_doc_path(session)))}[/]\n"
            )
        else:
            watch_line = ""

        t = session.tokens
        status = f"{state}{model}{branches}\n{fork}"
        # labels apart from values, so a long CWD folds in its own column
        meta = Table.grid(padding=(0, 1))
        meta.add_column(no_wrap=True)
        meta.add_column(ratio=1, overflow="fold")
        missing = "" if cwd_exists else f" [{c_warning}](does not exist)[/]"
        for label, value in (
            ("ID:", f"[{c_text}]{session.session_id}[/]"),
            ("CWD:", f"[{c_text}]{escape(short_path(session.project_path))}[/]{missing}"),
            ("Created:", f"[{c_text}]{fmt_date(session.created)}[/]"),
            ("Modified:", f"[{c_text}]{fmt_date(session.modified)}[/]"),
            ("Messages:", f"[{c_warning}]{session.message_count}[/]"),
        ):
            meta.add_row(Text.from_markup(f"[{c_muted}]{label}[/]"), Text.from_markup(value))
        tokens = (
            f"[bold]Tokens[/bold]\n"
            f"[{c_success}]input:[/]       [{c_text}]{t.input:>12,}[/]\n"
            f"[{c_secondary}]output:[/]      [{c_text}]{t.output:>12,}[/]\n"
            f"[{c_primary}]cache read:[/]  [{c_text}]{t.cache_read:>12,}[/]\n"
            f"[{c_accent}]cache write:[/] [{c_text}]{t.cache_write:>12,}[/]\n"
            f"[bold]Σ total:[/]     [bold {c_warning}]{t.total:>12,}[/]\n"
            f"[bold]$ cost:[/]      [bold {c_warning}]{t.cost:>12.4f}[/]"
        )
        footer = (
            f"{resume_line}"
            f"{watch_line}"
            f"\n"
            f"[bold]First prompt[/bold]\n"
            f"[{c_text}]{escape(first_prompt)}[/]"
        )
        # state and settings left, tokens right
        top = Table.grid(expand=True, padding=(0, 3))
        top.add_column(ratio=1)
        top.add_column(no_wrap=True)
        top.add_row(Group(Text.from_markup(status), meta), Text.from_markup(tokens))
        parts = [Text.from_markup(title_line.rstrip())] if title_line else []
        widget.update(Group(*parts, top, Text.from_markup(footer)))

    def _update_conversation(self, session: Session | None) -> None:
        widget = self.query_one("#conversation-content", Static)
        scroll = self.query_one("#conv-scroll", VerticalScroll)
        if session is None:
            widget.update(Text("No session selected", style="dim"))
            return
        entries = read_conversation_tail(session.jsonl_path)
        if not entries:
            widget.update(Text("(empty conversation)", style="dim"))
            return
        pal = self._palette()
        parts: list[Text | Padding] = []
        prev_day = None
        for role, text, ts in entries:
            local = ts.astimezone() if ts is not None else None
            if local is not None and local.date() != prev_day:
                # sessions are often resumed days later — mark where each day starts
                if prev_day is not None:
                    parts.append(Text(""))
                parts.append(Text(f"── {local:%Y-%m-%d} ──", style=pal["accent"]))
                prev_day = local.date()
            stamp = f"  {stamp_label(local)}" if local is not None else ""
            if role == "tool":
                parts.append(Text(f"  ⚙ {text}", style=pal["muted"]))
                continue
            if role == "command":
                parts.append(Text(f"  ⌘ {text}", style=f"bold {pal['muted']}"))
                continue
            if role == "marker":
                parts.append(Text(f"  {text}", style=f"italic {pal['accent']}"))
                continue
            if role == "command-output":
                if len(text) > 400:
                    text = text[:397] + "..."
                parts.append(Padding(Text(text, style=pal["muted"]), (0, 0, 1, 4)))
                continue
            if len(text) > 1500:
                text = text[:1497] + "..."
            if role == "user":
                # user prompts as plain text — markdown silently drops raw
                # tags/pseudo-HTML, and fidelity matters more here
                parts.append(
                    Text.assemble(("▌ You", f"bold {pal['primary']}"), (stamp, pal["primary"]))
                )
                parts.append(Padding(Text(text, style=pal["text"]), (0, 0, 1, 2)))
            else:
                code_theme = code_theme_for(
                    self.theme or "", self.current_theme.dark, CODE_THEME_OVERRIDE
                )
                parts.append(
                    Text.assemble(("▌ Pi", f"bold {pal['success']}"), (stamp, pal["success"]))
                )
                # Rich annotates code_theme as str but passes it to Syntax.get_theme,
                # which takes a SyntaxTheme too
                md = Markdown(text, code_theme=code_theme)  # pyright: ignore[reportArgumentType]
                parts.append(Padding(md, (0, 0, 1, 2)))
        widget.update(Group(*parts))
        # show the end of the conversation — that's where the freshest context is
        self.call_after_refresh(scroll.scroll_end, animate=False)

    def _highlight_focused_pane(self) -> None:
        focused = self.focused
        for widget_id in ("#projects-table", "#sessions-table", "#info-scroll", "#conv-scroll"):
            widget = self.query_one(widget_id)
            widget.set_class(widget is focused, "active")
        self.refresh_bindings()

    def _set_status(self, msg: str | Text) -> None:
        try:
            self.query_one("#status", Static).update(msg)
        except Exception:
            pass

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        """Click a numeric/date header: descending, then ascending, then unsorted."""
        table = event.data_table
        sortable = SORTABLE.get(table.id or "", {})
        column = event.column_key.value
        if column not in sortable:
            return
        current = self._sort.get(table.id)
        if current is None or current[0] != column:
            self._sort[table.id] = (column, True)
        elif current[1]:
            self._sort[table.id] = (column, False)
        else:
            del self._sort[table.id]
        self._label_sort_arrows(table)
        if table.id == "projects-table":
            self._refresh_projects_table()
        else:
            self._show_sessions_for(self.query_one("#projects-table", DataTable).cursor_row)

    def _label_sort_arrows(self, table: DataTable) -> None:
        sort = self._sort.get(table.id or "")
        for key, (label, _) in SORTABLE[table.id or ""].items():
            if key not in table.columns:
                continue  # hidden by a setting
            arrow = "" if sort is None or sort[0] != key else (" ▼" if sort[1] else " ▲")
            col = table.columns[key]
            col.label = Text(label + arrow)
            # a label only sizes its column when added: make room for the arrow
            col.content_width = max(col.content_width, col.label.cell_len)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        # read the table's live cursor instead of the event payload: clear() and
        # move_cursor() queue events that arrive with an already-stale row
        table = event.data_table
        if table.id == "projects-table":
            # a table rebuild queues this event after it already showed the sessions
            if self._current_project() is not self._sessions_project:
                self._show_sessions_for(table.cursor_row)
        elif table.id == "sessions-table":
            if 0 <= table.cursor_row < len(self._vsessions):
                self._update_preview(self._vsessions[table.cursor_row])
        # the footer label of `a` (Archive/Restore) depends on the selection
        self.refresh_bindings()

    def action_cursor_down(self) -> None:
        focused = self.focused
        if isinstance(focused, DataTable):
            focused.action_cursor_down()
        elif isinstance(focused, VerticalScroll):
            focused.scroll_down(animate=False)

    def action_cursor_up(self) -> None:
        focused = self.focused
        if isinstance(focused, DataTable):
            focused.action_cursor_up()
        elif isinstance(focused, VerticalScroll):
            focused.scroll_up(animate=False)

    def _current_project(self) -> Project | None:
        ptable = self.query_one("#projects-table", DataTable)
        if 0 <= ptable.cursor_row < len(self._vprojects):
            return self._vprojects[ptable.cursor_row]
        return None

    def _current_session(self) -> Session | None:
        stable = self.query_one("#sessions-table", DataTable)
        if 0 <= stable.cursor_row < len(self._vsessions):
            return self._vsessions[stable.cursor_row]
        return None

    def _marked_sessions(self) -> list[Session]:
        """Marked sessions among the displayed rows: what is hidden is never acted on."""
        return [s for s in self._vsessions if s.jsonl_path in self._marks]

    def _redraw_marks(self) -> None:
        table = self.query_one("#sessions-table", DataTable)
        pal = self._palette()
        for row, (s, state) in enumerate(zip(self._vsessions, self._vwatch_states, strict=True)):
            table.update_cell_at(Coordinate(row, 0), self._session_icons(s, state, pal))
        self._update_filter_titles()
        self.refresh_bindings()

    def action_mark(self) -> None:
        s = self._current_session()
        if s is None:
            return
        if s.jsonl_path in self._marks:
            self._marks.remove(s.jsonl_path)
        elif s.is_live:
            self._set_status("Session is live — not marking")
            self.bell()
            return
        else:
            self._marks.add(s.jsonl_path)
        self._redraw_marks()
        self.action_cursor_down()

    def action_mark_all(self) -> None:
        paths = {s.jsonl_path for s in self._vsessions if not s.is_live}
        if paths <= self._marks:
            self._marks -= paths
        else:
            self._marks |= paths
        self._redraw_marks()

    def action_clear_marks(self) -> None:
        self._marks.clear()
        self._redraw_marks()

    def _selected_session(self) -> Session | None:
        s = self._current_session()
        if s is None:
            return None
        if s.is_archived:
            p = self._current_project()
            if p is not None and p.is_archived:
                self._set_status(
                    "Project is archived — restore the whole project (a on Projects pane)"
                )
            else:
                self._set_status("Session is archived — restore it first (a)")
            self.bell()
            return None
        return s

    def action_resume(self) -> None:
        s = self._selected_session()
        if s is not None:
            self.exit(_resume_request(s))

    def action_select_session(self) -> None:
        self.action_resume()

    def action_cancel_picker(self) -> None:
        self.exit()

    def action_copy_resume(self) -> None:
        s = self._selected_session()
        if s is None:
            return
        cmd = build_resume_command(_resume_request(s))
        self.copy_to_clipboard(cmd)
        self._set_status(f"Copied to clipboard: {cmd}")

    def _focus_on_projects(self) -> bool:
        focused = self.focused
        return focused is not None and focused.id == "projects-table"

    def action_filter(self) -> None:
        self._filter_target = "projects" if self._focus_on_projects() else "sessions"
        inp = self.query_one("#filter-input", FilterInput)
        inp.value = (
            self._project_filter if self._filter_target == "projects" else self._session_filter
        )
        inp.placeholder = f"Filter {self._filter_target}…  (Enter = apply, Esc = clear)"
        inp.display = True
        inp.focus()

    def _apply_filter_change(self, value: str) -> None:
        ptable = self.query_one("#projects-table", DataTable)
        if self._filter_target == "projects":
            self._project_filter = value
            self._refresh_projects_table()
        else:
            self._session_filter = value
            self._update_filter_titles()
            self._show_sessions_for(ptable.cursor_row)

    def _focus_after_filter(self) -> None:
        target = "#projects-table" if self._filter_target == "projects" else "#sessions-table"
        self.query_one(target, DataTable).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "filter-input":
            self._apply_filter_change(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "filter-input":
            return
        event.input.display = False
        self._focus_after_filter()

    def on_filter_input_cancelled(self, event: FilterInput.Cancelled) -> None:
        inp = self.query_one("#filter-input", FilterInput)
        inp.value = ""  # triggers Input.Changed, which clears the filter
        inp.display = False
        self._focus_after_filter()

    def action_watch(self) -> None:
        """Toggle the live Markdown document for the selected session."""
        s = self._current_session()
        if s is None:
            return
        if s.session_id in self._watches:
            path = self._watches.pop(s.session_id).out_path
            self._set_status(f"Live doc stopped (file kept): {path}")
            self._refresh_watch_ui()
            return
        try:
            doc = LiveDoc(s)
            doc.poll(s, force=True)
        except WatchError as e:
            self._set_status(f"Live doc failed: {e}")
            self.bell()
            return
        self._watches[s.session_id] = doc
        hint = gitignore_hint(s)
        self._set_status(f"Live doc → {doc.out_path}" + (f" - {hint}" if hint else ""))
        self._refresh_watch_ui()

    def _refresh_watch_ui(self) -> None:
        """Redraw the eye column and the details pane after a watch toggle."""
        self._refresh_projects_table()
        self._update_preview(self._current_session(), force=True)

    def _tick_watches(self) -> None:
        """Refresh live documents; runs often, but only reads appended bytes."""
        if not self._watches:
            return
        sessions = {s.session_id: s for p in self.projects for s in p.sessions}
        for sid, doc in list(self._watches.items()):
            session = sessions.get(sid)
            if session is None:
                continue
            try:
                doc.poll(session)
            except WatchError as e:
                self._watches.pop(sid, None)
                self._set_status(f"Live doc stopped: {e}")

    def action_stats(self) -> None:
        self.push_screen(StatsScreen(self.projects, self._palette(), self._scanned))

    def action_export(self) -> None:
        s = self._current_session()
        if s is None:
            return

        def on_export(result: tuple[str, str] | None) -> None:
            if result is None:
                return
            path_str, fmt = result
            try:
                dest = export_session(s, path_str, fmt)
            except ExportError as e:
                self._set_status(f"Export failed: {e}")
                self.bell()
                return
            size = dest.stat().st_size / 1024
            self._set_status(f"Exported ({fmt}, {size:.0f} kB): {dest}")

        self.push_screen(ExportScreen(s.display_title[:50]), on_export)

    def action_rename(self) -> None:
        if not self._focus_on_projects():
            self._rename_session()
            return
        p = self._current_project()
        if p is None:
            return

        def on_rename(result: str | None) -> None:
            if result is None:
                return
            alias = result.strip()
            if alias:
                self._aliases.set(p, alias)
                msg = f"Alias set: {alias}"
            else:
                self._aliases.remove(p)
                msg = f"Alias removed — default name “{p.default_name}” restored"
            self._aliases.save()
            p.alias = alias
            self._refresh_projects_table()  # keeps the cursor on the same project
            self._set_status(msg)

        self.push_screen(RenameScreen(p.default_name, p.alias), on_rename)

    def _rename_session(self) -> None:
        s = self._selected_session()
        if s is None:
            return
        if s.is_live:
            # pi would chain its next entry past ours, leaving it on a dead branch
            self._set_status("Session is live — rename it from pi with /name")
            self.bell()
            return

        def on_rename(result: str | None) -> None:
            if result is None:
                return
            name = result.strip()
            try:
                rename_session(s, name)
            except ManageError as e:
                self._set_status(f"Rename failed: {e}")
                self.bell()
                return
            self._set_status(f"Session renamed: {name}" if name else "Session name cleared")
            self.action_refresh()

        default = s.first_prompt[:60] or s.session_id
        self.push_screen(RenameScreen(default, s.summary, "Name"), on_rename)

    def _target_is_archived(self) -> bool:
        """Is the item `a` would act on (project or session) archived?"""
        if self._focus_on_projects():
            p = self._current_project()
            return p is not None and p.is_archived
        p = self._current_project()
        if p is not None and p.is_archived:
            return True
        s = self._current_session()
        return s is not None and s.is_archived

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "hide_help_panel":
            return bool(self.screen.query("HelpPanel, SettingsPanel"))
        if action in {"mark", "mark_all"}:
            return self.focused is not None and self.focused.id == "sessions-table"
        if action == "clear_marks":
            return (
                bool(self._marked_sessions())
                and len(self.screen_stack) == 1
                and not self.screen.query("HelpPanel, SettingsPanel")
            )
        if action == "cancel_picker" and self._marked_sessions():
            return False  # Escape clears the marks first
        if action in {"select_session", "cancel_picker"}:
            return (
                self._select_mode
                and len(self.screen_stack) == 1
                and not isinstance(self.focused, Input)
                and not self.screen.query("HelpPanel, SettingsPanel")
            )
        if action == "resume":
            return not self._select_mode
        # `a` is bound twice; exactly one of archive/restore is active,
        # so the footer label follows the selected item
        if action == "archive":
            return not self._target_is_archived()
        if action == "restore":
            return self._target_is_archived()
        return True

    def action_archive(self) -> None:
        if self._focus_on_projects():
            p = self._current_project()
            if p is None:
                return
            if p.has_live:
                self._set_status("Project has a live session — not archiving")
                self.bell()
                return
            try:
                dest = archive_project(p)
            except ManageError as e:
                self._set_status(f"Archive failed: {e}")
                self.bell()
                return
            self._set_status(f"Project “{p.display_name}” moved to {dest.parent}")
            self.action_refresh()
            return
        s = self._current_session()
        if s is None:
            return
        if s.is_live:
            self._set_status("Session is live — not archiving")
            self.bell()
            return
        try:
            archive_session(s)
        except ManageError as e:
            self._set_status(f"Error: {e}")
            self.bell()
            return
        self._set_status(f"Session archived (a = restore): {s.display_title[:40]}")
        self.action_refresh()

    def action_restore(self) -> None:
        if self._focus_on_projects():
            p = self._current_project()
            if p is None:
                return
            try:
                restore_project(p)
            except ManageError as e:
                self._set_status(f"Restore failed: {e}")
                self.bell()
                return
            self._set_status(f"Project “{p.display_name}” restored from archive")
            self.action_refresh()
            return
        p = self._current_project()
        if p is not None and p.is_archived:
            self._set_status("Project is archived — restore the whole project (a on Projects pane)")
            self.bell()
            return
        s = self._current_session()
        if s is None:
            return
        try:
            restore_session(s)
        except ManageError as e:
            self._set_status(f"Restore failed: {e}")
            self.bell()
            return
        self._set_status(f"Session restored from archive: {s.display_title[:40]}")
        self.action_refresh()

    def action_delete(self) -> None:
        if self._focus_on_projects():
            p = self._current_project()
            if p is None:
                return
            if p.has_live:
                self._set_status("Project has a live session — not deleting")
                self.bell()
                return
            msg = (
                f"PERMANENTLY delete project “{p.display_name}”\n"
                f"({plural(len(p.sessions), 'session')}, {fmt_tokens(p.total_tokens)} tokens)?\n\n"
                f"If the sessions directory is synced between machines,\n"
                f"the deletion will propagate to all of them."
            )

            def on_project_confirm(ok: bool | None) -> None:
                if not ok:
                    return
                try:
                    delete_project(p)
                except ManageError as e:
                    self._set_status(f"Delete failed: {e}")
                    self.bell()
                    return
                self._set_status(f"Project “{p.display_name}” deleted")
                self.action_refresh()

            self.push_screen(ConfirmScreen(msg), on_project_confirm)
            return

        marked = self._marked_sessions()
        if marked:
            self._delete_marked(marked)
            return
        s = self._current_session()
        if s is None:
            return
        if s.is_live:
            self._set_status("Session is live — not deleting")
            self.bell()
            return
        msg = (
            f"Delete session “{s.display_title[:50]}”?\n"
            f"This will remove its session file.\n\n"
            f"If the sessions directory is synced between machines, the change propagates."
        )

        def on_session_confirm(ok: bool | None) -> None:
            if not ok:
                return
            try:
                delete_session(s)
            except ManageError as e:
                self._set_status(f"Delete failed: {e}")
                self.bell()
                return
            self._set_status(f"Session deleted: {s.display_title[:40]}")
            self.action_refresh()

        self.push_screen(ConfirmScreen(msg), on_session_confirm)

    def _delete_marked(self, marked: list[Session]) -> None:
        total = TokenStats()
        for s in marked:
            total += s.tokens
        titles = [f"  • {s.display_title[:50]}".replace("\n", " ") for s in marked[:5]]
        if len(marked) > 5:
            titles.append(f"  + {len(marked) - 5} more")
        msg = (
            f"Delete {plural(len(marked), 'marked session')} ({fmt_tokens(total)} tokens)?\n"
            + "\n".join(titles)
            + "\n\nThis will remove their session files.\n"
            "If the sessions directory is synced between machines, the change propagates."
        )

        def on_confirm(ok: bool | None) -> None:
            if not ok:
                return
            deleted = 0
            problems = []
            for s in marked:
                try:
                    # the scan may be stale: the session can have resumed since
                    if not s.is_archived and is_recent(s.jsonl_path.stat().st_mtime):
                        problems.append(f"{s.display_title[:40]}: live, skipped")
                        continue
                    delete_session(s)
                except FileNotFoundError:
                    pass  # already gone
                except (ManageError, OSError) as e:
                    problems.append(f"{s.display_title[:40]}: {e}")
                    continue
                self._marks.discard(s.jsonl_path)
                deleted += 1
            outcome = f"{plural(deleted, 'session')} deleted"
            self._set_status(outcome)
            if problems:
                # a toast: the rescan below overwrites the status bar at once
                more = [f"+ {len(problems) - 5} more"] if len(problems) > 5 else []
                self.notify(
                    "\n".join([*problems[:5], *more]),
                    title=f"{outcome}, {len(problems)} not deleted",
                    severity="warning",
                    timeout=10,
                    markup=False,
                )
                self.bell()
            self.action_refresh()

        self.push_screen(ConfirmScreen(msg), on_confirm)
