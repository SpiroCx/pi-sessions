"""omp (oh-my-pi): same session files as pi, with a few entry types of its own."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import PROJECT_DIR, SID, USAGE, assistant, header, session_file, text, user

import pi_sessions.core.flavor as flavor
from pi_sessions.core.cache import TokenCache
from pi_sessions.core.discovery import discover_projects
from pi_sessions.core.manage import (
    ManageError,
    archive_session,
    delete_session,
    rename_session,
    restore_session,
    sessions_root,
)
from pi_sessions.core.parser import (
    compute_token_stats,
    get_token_stats,
    iter_conversation,
    read_conversation_tail,
)
from pi_sessions.core.resume import ResumeRequest, build_resume_command

SLOT = 256  # omp's fixed title record width, newline included


def compact(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def title_slot(title: str, source: str = "auto") -> str:
    record = {
        "type": "title",
        "v": 1,
        "title": title,
        "source": source,
        "updatedAt": "2026-12-18T22:16:41.726Z",
        "pad": "",
    }
    record["pad"] = " " * (SLOT - len((compact(record) + "\n").encode("utf-8")))
    return compact(record) + "\n"


def model_usage(eid: str, parent: str, cost: float) -> dict:
    return {
        "type": "model_usage",
        "id": eid,
        "parentId": parent,
        "timestamp": "2026-10-14T14:41:06.000Z",
        "purpose": "title",
        "provider": "openrouter",
        "model": "anthropic/claude-haiku-5.5",
        "usage": {**USAGE, "cost": {"total": cost}},
    }


def write_omp_session(path: Path, title: str = "🛠 FIX: Old title") -> None:
    entries = [
        header(),
        {
            "type": "model_change",
            "id": "m0",
            "parentId": None,
            "timestamp": "2026-10-14T14:40:05.000Z",
            "model": "openrouter/anthropic/claude-haiku-5.5",
        },
        user("u0", "m0", "question 0"),
        assistant("a0", "u0", [text("answer 0")], USAGE),
        model_usage("mu0", "u0", 0.5),
        {
            "type": "title_change",
            "id": "t0",
            "parentId": "a0",
            "timestamp": "2026-10-14T14:41:07.000Z",
            "title": title,
            "source": "auto",
        },
    ]
    path.write_text(
        title_slot(title) + "".join(compact(e) + "\n" for e in entries),
        encoding="utf-8",
        newline="",
    )


@pytest.fixture
def omp(monkeypatch):
    monkeypatch.setenv("PI_SESSIONS_FLAVOR", "omp")


@pytest.fixture
def omp_base(tmp_path: Path) -> Path:
    base = tmp_path / "sessions"
    proj = base / PROJECT_DIR
    proj.mkdir(parents=True)
    jsonl = session_file(proj)
    write_omp_session(jsonl)
    # omp keeps per-session artifacts in a directory named after the file
    (jsonl.with_suffix("") / "changes.jsonl").parent.mkdir()
    (jsonl.with_suffix("") / "changes.jsonl").write_text("{}\n", encoding="utf-8")
    return base


def _session(base: Path):
    return discover_projects(base=base)[0].sessions[0]


def test_flavor_detection(tmp_path, monkeypatch):
    monkeypatch.delenv("PI_SESSIONS_FLAVOR")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert flavor.flavor() == "pi"  # neither installed
    (tmp_path / ".omp" / "agent").mkdir(parents=True)
    assert flavor.flavor() == "omp"
    (tmp_path / ".pi" / "agent").mkdir(parents=True)
    assert flavor.flavor() == "pi"  # both: pi, unless told otherwise
    monkeypatch.setenv("PI_SESSIONS_FLAVOR", "OMP")
    assert flavor.flavor() == "omp"


def test_omp_sessions_root(tmp_path, monkeypatch, omp):
    for var in ("PI_SESSIONS_ROOT", "PI_CODING_AGENT_SESSION_DIR", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert sessions_root() == tmp_path / ".omp" / "agent" / "sessions"
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "agent"))
    assert sessions_root() == tmp_path / "agent" / "sessions"


def test_omp_session_is_parsed(omp_base):
    s = _session(omp_base)
    assert s.session_id == SID
    assert s.summary == "🛠 FIX: Old title"
    assert s.first_prompt == "question 0"
    assert s.message_count == 2
    assert s.model == "deepseek/deepseek-flash"  # the last reply's model
    # model_usage (the title's model call) counts, under its own model
    assert s.tokens.cost == pytest.approx(0.001 + 0.5)
    assert s.tokens.input == 20
    assert any("openrouter/anthropic/claude-haiku-5.5" in k for k in s.tokens.usage)
    # the artifacts directory holds no session
    assert len(discover_projects(base=omp_base)[0].sessions) == 1


def test_omp_resume_command(omp, monkeypatch):
    monkeypatch.delenv("PI_SESSIONS_PI_BIN", raising=False)
    cmd = build_resume_command(ResumeRequest("abc", "", "/s/f.jsonl"))
    assert cmd == "omp --resume /s/f.jsonl"


def test_omp_rename_writes_title_change_and_slot(omp_base, omp):
    s = _session(omp_base)
    path = s.jsonl_path
    size, mtime = path.stat().st_size, path.stat().st_mtime
    rename_session(s, "My new name ✨")

    raw = path.read_bytes()
    first, _, rest = raw.partition(b"\n")
    assert len(first) + 1 == SLOT and b"\r" not in raw
    slot = json.loads(first)
    assert slot["title"] == "My new name ✨" and slot["source"] == "user"
    last = json.loads(rest.splitlines()[-1])
    assert last["type"] == "title_change" and last["source"] == "user"
    assert last["parentId"] == "t0" and last["previousTitle"] == "🛠 FIX: Old title"
    assert path.stat().st_size > size and path.stat().st_mtime == mtime

    s = _session(omp_base)
    assert s.summary == "My new name ✨" and s.branches <= 1


def test_omp_rename_cuts_long_title_to_the_slot(omp_base, omp):
    s = _session(omp_base)
    long = "é" * 300
    rename_session(s, long)
    first = s.jsonl_path.read_bytes().split(b"\n", 1)[0]
    assert len(first) + 1 == SLOT
    assert long.startswith(json.loads(first)["title"])
    # the title_change entry keeps the whole title, and that is what shows
    assert _session(omp_base).summary == long


def test_omp_rename_refuses_empty_title(omp_base, omp):
    with pytest.raises(ManageError):
        rename_session(_session(omp_base), "")


def test_rename_without_slot_only_appends(tmp_path, omp):
    proj = tmp_path / "sessions" / PROJECT_DIR
    proj.mkdir(parents=True)
    path = session_file(proj)
    path.write_text(json.dumps(header()) + "\n", encoding="utf-8")
    rename_session(_session(tmp_path / "sessions"), "named")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["type"] == "session"
    assert json.loads(lines[-1])["title"] == "named"


def test_artifacts_follow_archive_restore_and_delete(omp_base):
    s = _session(omp_base)
    artifacts = s.jsonl_path.with_suffix("")
    dest = archive_session(s)
    assert not artifacts.exists() and dest.with_suffix("").is_dir()

    s = _session(omp_base)
    assert s.is_archived
    restored = restore_session(s)
    assert restored.with_suffix("").is_dir() and not dest.with_suffix("").exists()

    delete_session(_session(omp_base))
    assert not restored.exists() and not restored.with_suffix("").exists()


def _append(path: Path, *entries: dict) -> None:
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write("".join(compact(e) + "\n" for e in entries))


def test_side_model_usage_is_neither_a_branch_nor_the_tip(omp_base):
    path = _session(omp_base).jsonl_path
    # a recap's model call, hung off the last reply: the last entry of the file
    _append(path, model_usage("mu1", "t0", 0.1))
    assert _session(omp_base).branches == 1
    tail = read_conversation_tail(path)
    assert [e.text for e in tail if e.role == "assistant"] == ["answer 0"]
    assert [e.text for e in iter_conversation(path) if e.role == "user"] == ["question 0"]


def test_continued_model_usage_is_a_link_across_reads(omp_base):
    path = _session(omp_base).jsonl_path
    cache = TokenCache(omp_base.parent / "stats.json")
    _append(path, model_usage("mu1", "t0", 0.1))
    assert get_token_stats(path, cache).branches == 1
    # the next entry, in a later (incremental) read, continues from it
    _append(path, user("u1", "mu1", "question 1"), assistant("a1", "u1", [text("answer 1")]))
    stats = get_token_stats(path, cache)
    assert stats.branches == 1 and stats.messages == 4
    assert compute_token_stats(path).branches == 1  # a full read agrees
    assert [e.text for e in read_conversation_tail(path) if e.role == "user"] == [
        "question 0",
        "question 1",
    ]
