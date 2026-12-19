"""Reading pi session files (`docs/session-format.md` in pi-coding-agent).

One JSON object per line: a `session` header, then entries linked into a
tree by `id`/`parentId`. Unknown types, roles and malformed lines are
skipped, never raised.

omp (oh-my-pi, a fork) writes the same format, with a `title` record before
the header and entries of its own: `title_change` names the session and
`model_usage` records model calls made outside the conversation (titles,
recaps, predictions). pi writes none of them, so they are read for both.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from .models import Entry, TokenStats

if TYPE_CHECKING:
    from .cache import TokenCache


# toolResult/system messages hold most of a session's bytes but count neither as
# messages nor as usage: only their place in the tree matters, plus the tool's name
# and outcome. pi writes compact JSON with the keys in this order; any other
# spelling falls back to json.loads.
_TREE_ONLY_LINE = re.compile(
    rb'\{"type":"message","id":"([^"\\]*)","parentId":(?:null|"([^"\\]*)"),'
    rb'"timestamp":"([^"\\]*)","message":\{"role":"'
    rb'(?:system"|toolResult","toolCallId":"[^"\\]*","toolName":"([^"\\]*)")'
)


# omp hangs some entries beside the conversation (model calls for titles, recaps):
# one is a link of the tree only once an entry names it as parent, never the tip
_SIDE_TYPES = ("model_usage",)
# how a side entry is kept among the leaves: marker, id, ">", its parent's id
_SIDE = "~"


def _is_tip(obj: dict) -> bool:
    return isinstance(obj.get("id"), str) and obj.get("type") not in ("session", *_SIDE_TYPES)


def _settle_side_entries(ids: set[str], parents: set[str]) -> None:
    """Drop the side entries that something continued from, and their parents
    with them: those are links of the tree, not leaves. The others stay, as
    side entries, for a later read that may find their child."""
    changed = True
    while changed:
        changed = False
        for token in [t for t in ids if t.startswith(_SIDE)]:
            eid, _, pid = token[len(_SIDE) :].partition(">")
            if eid in parents:
                ids.discard(token)
                if pid and pid not in parents:
                    parents.add(pid)
                    ids.discard(pid)
                    changed = True


def _load(line: str) -> dict | None:
    line = line.strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _num(value: object) -> float:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _count(table: dict[str, list], key: str, values: list) -> None:
    # a new list, never `+=`: the old one may still belong to the cache's entry
    table[key] = (
        [a + b for a, b in zip(table[key], values, strict=True)] if key in table else values
    )


def _hour_key(stats: TokenStats, timestamp: object, model: str = "") -> str:
    """Key of the per-hour tables: the UTC hour, and the model in use."""
    return f"{str(timestamp or '')[:13]}\t{model or stats.model or '?'}"


def _add_tool(stats: TokenStats, timestamp: object, tool: str, failed: bool) -> None:
    _count(stats.tools, f"{_hour_key(stats, timestamp)}\t{tool}", [1, int(failed)])


def _add_usage(
    stats: TokenStats, usage: object, timestamp: object, replies: int = 0, model: str = ""
) -> None:
    if not isinstance(usage, dict):
        return
    before = [stats.input, stats.output, stats.cache_read, stats.cache_write, stats.cost]
    stats.input += int(_num(usage.get("input")))
    stats.output += int(_num(usage.get("output")))
    stats.cache_read += int(_num(usage.get("cacheRead")))
    stats.cache_write += int(_num(usage.get("cacheWrite")))
    cost = usage.get("cost")
    if isinstance(cost, dict):
        stats.cost += float(_num(cost.get("total")))
    after = [stats.input, stats.output, stats.cache_read, stats.cache_write, stats.cost]
    added = [a - b for a, b in zip(after, before, strict=True)]
    _count(stats.usage, _hour_key(stats, timestamp, model), [*added, replies])


def _text_of(content: object) -> str:
    """User/custom content: a string, or text blocks joined by newlines."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(
            b["text"].strip()
            for b in content
            if isinstance(b, dict)
            and b.get("type") == "text"
            and isinstance(b.get("text"), str)
            and b["text"].strip()
        )
    return ""


def compute_token_stats(jsonl_path: Path) -> TokenStats:
    """One streaming pass: tokens, cost, counts and session metadata."""
    return _read_token_stats(jsonl_path)[0]


def _read_token_stats(
    jsonl_path: Path,
    start: int = 0,
    stats: TokenStats | None = None,
    leaves: set[str] | None = None,
) -> tuple[TokenStats, int, set[str]]:
    """Add the entries from byte `start` on into `stats`.

    Also returns the offset where reading should resume (a last line that
    does not parse yet is still being written, so it is left for next time)
    and the tree's leaf ids, which the next read needs to keep `branches` right.
    """
    stats = stats or TokenStats()
    end = start
    ids: set[str] = set(leaves or ())
    parents: set[str] = set()
    try:
        with open(jsonl_path, "rb") as f:
            f.seek(start)
            for raw in f:
                # a line without its newline may still be cut short: parse it in full
                m = _TREE_ONLY_LINE.match(raw) if raw.endswith(b"\n") else None
                # a tool that called a model carries its usage: parse that one in full too
                if m is not None and b'"usage":{' not in raw:
                    end += len(raw)
                    ids.add(m[1].decode())
                    if m[2] is not None:
                        parents.add(m[2].decode())
                    if m[4] is not None:
                        # quotes inside the output are escaped, so this is the real key
                        failed = raw.rfind(b'"isError":true') > raw.rfind(b'"isError":false')
                        _add_tool(stats, m[3].decode(), m[4].decode(), failed)
                    continue
                obj = _load(raw.decode("utf-8", errors="replace"))
                if obj is None and raw.strip() and not raw.endswith(b"\n"):
                    break  # still being written
                end += len(raw)
                if obj is None:
                    continue
                typ = obj.get("type")
                if typ == "session":
                    stats.session_id = str(obj.get("id") or "")
                    stats.cwd = str(obj.get("cwd") or "")
                    stats.created = str(obj.get("timestamp") or "")
                    stats.parent_session = str(obj.get("parentSession") or "")
                    continue
                eid, pid = obj.get("id"), obj.get("parentId")
                if typ in _SIDE_TYPES and isinstance(eid, str):
                    ids.add(f"{_SIDE}{eid}>{pid if isinstance(pid, str) else ''}")
                else:
                    if isinstance(eid, str):
                        ids.add(eid)
                    if isinstance(pid, str):
                        parents.add(pid)
                if typ == "session_info":
                    name = obj.get("name")
                    if isinstance(name, str):
                        stats.name = name.strip()
                elif typ in ("title", "title_change"):
                    # omp: the line-1 record, then every change; omp itself writes no
                    # automatic title after one the user gave, so the last one wins
                    title = obj.get("title")
                    if isinstance(title, str) and title.strip():
                        stats.name = title.strip()
                elif typ == "model_change":
                    if obj.get("modelId"):
                        stats.model = f"{obj.get('provider') or '?'}/{obj['modelId']}"
                    elif isinstance(obj.get("model"), str) and obj["model"]:
                        stats.model = obj["model"]  # omp: "provider/model" in one field
                elif typ in ("usage", "model_usage", "compaction", "branch_summary"):
                    # a usage entry names its own model (pi.appendUsage, e.g. a subagent's;
                    # omp's model_usage, e.g. the model that wrote the title)
                    model = (
                        f"{obj.get('provider') or '?'}/{obj['model']}" if obj.get("model") else ""
                    )
                    _add_usage(stats, obj.get("usage"), obj.get("timestamp"), model=model)
                elif typ == "message":
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    role = msg.get("role")
                    if role == "user":
                        stats.messages += 1
                        if not stats.first_prompt:
                            stats.first_prompt = _text_of(msg.get("content"))
                    elif role == "assistant":
                        stats.messages += 1
                        if msg.get("model"):
                            stats.model = f"{msg.get('provider') or '?'}/{msg['model']}"
                        _add_usage(stats, msg.get("usage"), obj.get("timestamp"), 1)
                    elif role == "toolResult":
                        _add_usage(stats, msg.get("usage"), obj.get("timestamp"))
                        if isinstance(msg.get("toolName"), str):
                            failed = msg.get("isError") is True
                            _add_tool(stats, obj.get("timestamp"), msg["toolName"], failed)
    except OSError:
        pass
    # an entry is appended after its parent, so an old line never names a new one as
    # parent: the old leaves plus the new ids, minus the new parents, are the leaves
    ids -= parents
    _settle_side_entries(ids, parents)
    stats.branches = sum(not i.startswith(_SIDE) for i in ids)
    return stats, end, ids


def get_token_stats(jsonl_path: Path, cache: TokenCache | None = None) -> TokenStats:
    """Like compute_token_stats, but skips the read when the cache is fresh,
    and reads only the new lines of a session file that grew (a live session)."""
    if cache is None:
        return compute_token_stats(jsonl_path)
    try:
        stat = jsonl_path.stat()
    except OSError:
        return TokenStats()
    cached = cache.get(jsonl_path, stat)
    if cached is not None:
        return cached
    prev = cache.get_partial(jsonl_path)
    # ponytail: a bigger file is assumed appended to, as pi does; one rewritten
    # to a larger size would be miscounted until its cache entry goes
    if prev is not None and prev[1] < stat.st_size:
        stats, end, leaves = _read_token_stats(jsonl_path, prev[1], prev[0], prev[2])
    else:
        stats, end, leaves = _read_token_stats(jsonl_path)
    cache.put(jsonl_path, stats, stat, end, leaves)
    return stats


_TOOL_ARG_KEYS = (
    "command",
    "path",
    "file_path",
    "pattern",
    "query",
    "url",
    "prompt",
    "description",
    "skill",
)


def _summarize_tool_call(name: str, args: object) -> str:
    if not isinstance(args, dict):
        return name
    for key in _TOOL_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            first = val.strip().splitlines()[0]
            if len(first) > 80:
                first = first[:77] + "..."
            return f"{name}: {first}"
    return name


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        # fromisoformat only learned to read the trailing "Z" in 3.11
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def entries_from_obj(obj: dict) -> list[Entry]:
    """Turn one session entry into zero or more conversation entries."""
    typ = obj.get("type")
    ts = _parse_ts(obj.get("timestamp"))

    if typ == "compaction":
        before = obj.get("tokensBefore")
        detail = f" ({before:,} tokens summarized)" if isinstance(before, int) else ""
        return [Entry("marker", f"⧉ compaction{detail}", ts)]
    if typ == "branch_summary":
        return [Entry("marker", "⑂ branch switch", ts)]
    if typ == "custom_message":
        if obj.get("display") is not True:
            return []
        text = _text_of(obj.get("content"))
        return (
            [Entry("command-output", f"[{obj.get('customType') or 'extension'}] {text}", ts)]
            if text
            else []
        )
    if typ != "message":
        return []

    msg = obj.get("message")
    if not isinstance(msg, dict):
        return []
    role = msg.get("role")

    if role == "user":
        text = _text_of(msg.get("content"))
        return [Entry("user", text, ts)] if text else []

    if role == "bashExecution":
        command = msg.get("command")
        if not isinstance(command, str) or not command.strip():
            return []
        out = [Entry("command", f"! {command.strip()}", ts)]
        output = msg.get("output")
        if isinstance(output, str) and output.strip():
            out.append(Entry("command-output", output.strip(), ts))
        return out

    if role != "assistant" or not isinstance(msg.get("content"), list):
        return []
    entries: list[Entry] = []
    for b in msg["content"]:
        if not isinstance(b, dict):
            continue
        btype = b.get("type")
        if btype == "text" and isinstance(b.get("text"), str) and b["text"].strip():
            entries.append(Entry("assistant", b["text"].strip(), ts))
        elif btype == "toolCall":
            name = str(b.get("name") or "?")
            entries.append(Entry("tool", _summarize_tool_call(name, b.get("arguments")), ts))
    return entries


def entries_from_line(line: str) -> list[Entry]:
    obj = _load(line)
    return entries_from_obj(obj) if obj is not None else []


def active_branch(objs: list[dict]) -> list[dict]:
    """Entries on the path from the last entry back to the root, in file order.

    Walks `parentId` only through the entries given (the tail of a file
    yields the tail of the branch). Entries without an `id` (legacy v1
    files) all count as on the branch.
    """
    by_id = {
        o["id"]: o for o in objs if isinstance(o.get("id"), str) and o.get("type") != "session"
    }
    if not by_id:
        return objs
    leaf = next((o for o in reversed(objs) if _is_tip(o)), None)
    if leaf is None:
        return objs
    chain: set[str] = set()
    cur: dict | None = leaf
    while cur is not None and cur["id"] not in chain:
        chain.add(cur["id"])
        cur = by_id.get(cur.get("parentId"))
    return [o for o in objs if o.get("id") in chain or not isinstance(o.get("id"), str)]


def _entries(objs: Iterable[dict]) -> list[Entry]:
    out: list[Entry] = []
    for o in objs:
        out.extend(entries_from_obj(o))
    return out


def read_conversation_tail(
    jsonl_path: Path,
    max_entries: int = 40,
    max_bytes: int = 512_000,
) -> list[Entry]:
    """Last entries of the active branch, newest last.

    Only the tail of the file (max_bytes) is read, so this stays fast even
    for transcripts spanning many megabytes.
    """
    try:
        with open(jsonl_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - max_bytes)
            f.seek(start)
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]  # the first line is usually cut mid-record
    objs = [o for o in map(_load, lines) if o is not None]
    return _entries(active_branch(objs))[-max_entries:]


def iter_conversation(jsonl_path: Path) -> Iterator[Entry]:
    """Stream the active branch of the whole conversation.

    Two passes: the first keeps only `id -> parentId`, the second parses the
    entries on the branch one line at a time, so even huge transcripts never
    land in memory at once.
    """
    parent: dict[str, object] = {}
    last = None
    try:
        with open(jsonl_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                obj = _load(line)
                if obj is None or obj.get("type") == "session":
                    continue
                if isinstance(obj.get("id"), str):
                    parent[obj["id"]] = obj.get("parentId")
                    if _is_tip(obj):
                        last = obj["id"]
        chain: set[str] = set()
        cur = last
        while isinstance(cur, str) and cur in parent and cur not in chain:
            chain.add(cur)
            cur = parent[cur]
        with open(jsonl_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                obj = _load(line)
                if obj is None:
                    continue
                eid = obj.get("id")
                if not isinstance(eid, str) or eid in chain:
                    yield from entries_from_obj(obj)
    except OSError:
        return
