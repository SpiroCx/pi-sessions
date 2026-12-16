"""Flat usage rows for the Stats screen, from the per-hour tables of each session."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from .models import Project


class Usage(NamedTuple):
    when: datetime  # local time, to the hour
    project: str
    model: str
    session: str  # session file
    input: int
    output: int
    cache_read: int
    cache_write: int
    cost: float
    replies: int

    @property
    def tokens(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_write

    @property
    def uncached(self) -> int:
        return self.tokens - self.cache_read


class ToolUse(NamedTuple):
    when: datetime
    project: str
    model: str
    tool: str
    calls: int
    failures: int


def _project_labels(projects: list[Project]) -> dict[str, str]:
    """Project path -> display name, with the parent folder when two paths share one."""
    paths = defaultdict(set)
    for p in projects:
        paths[p.display_name].add(p.project_path)
    return {
        p.project_path: p.display_name
        if len(paths[p.display_name]) == 1
        else f"{p.display_name} ({Path(p.project_path).parent.name})"
        for p in projects
    }


def collect(projects: list[Project]) -> tuple[list[Usage], list[ToolUse]]:
    """Every session's usage and tool calls; entries without a valid date are left out."""
    labels = _project_labels(projects)
    hours: dict[str, datetime | None] = {}

    def local(hour: str) -> datetime | None:
        if hour not in hours:
            try:
                utc = datetime.fromisoformat(f"{hour}:00:00+00:00")
                hours[hour] = utc.astimezone().replace(tzinfo=None)
            except (ValueError, OverflowError):
                hours[hour] = None
        return hours[hour]

    def rows(table: dict[str, list], names: int) -> Iterator[tuple[datetime, list[str], list]]:
        for key, values in table.items():
            hour, *found = key.split("\t", names)
            when = local(hour)
            if when is not None:
                yield when, found, values

    usage: list[Usage] = []
    tools: list[ToolUse] = []
    for p in projects:
        label = labels[p.project_path]
        for s in p.sessions:
            for when, (model,), values in rows(s.tokens.usage, 1):
                usage.append(Usage(when, label, model, str(s.jsonl_path), *values))
            for when, (model, tool), values in rows(s.tokens.tools, 2):
                tools.append(ToolUse(when, label, model, tool, *values))
    return usage, tools
