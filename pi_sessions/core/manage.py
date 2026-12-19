from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .flavor import OMP, default_agent_dir, flavor
from .models import Project, Session

ARCHIVE_SUBDIR = "archived"
# omp keeps line 1 of a session as a fixed-width title record, rewritten in place
_OMP_TITLE_TYPE = "title"


def sessions_root() -> Path:
    """Where pi (or omp) keeps its sessions, resolved the way pi does.

    PI_SESSIONS_ROOT (ours) wins, for a root pi itself cannot tell us about
    — e.g. a host directory mounted into a pi container.
    """
    for var in ("PI_SESSIONS_ROOT", "PI_CODING_AGENT_SESSION_DIR"):
        value = os.environ.get(var, "").strip()
        if value:
            return Path(value).expanduser()
    agent_dir = os.environ.get("PI_CODING_AGENT_DIR", "").strip()
    base = Path(agent_dir).expanduser() if agent_dir else default_agent_dir()
    return base / "sessions"


SESSIONS_DIR = sessions_root()
# next to the sessions root: ~/.pi/agent/sessions-archive by default
SESSIONS_ARCHIVE_DIR = SESSIONS_DIR.parent / "sessions-archive"


class ManageError(RuntimeError):
    pass


def _artifacts_dir(jsonl: Path) -> Path | None:
    """The directory omp keeps beside a session file (`<stem>/changes.jsonl`…)."""
    path = jsonl.with_suffix("")
    return path if path.is_dir() else None


def _move_session(jsonl: Path, dest_dir: Path) -> Path:
    """Move a session file, and its artifacts directory if it has one, into dest_dir."""
    artifacts = _artifacts_dir(jsonl)
    dest = dest_dir / jsonl.name
    if artifacts is not None and (dest_dir / artifacts.name).exists():
        raise ManageError(f"{dest_dir.name}/ already contains {artifacts.name}")
    try:
        jsonl.rename(dest)
        if artifacts is not None:
            artifacts.rename(dest_dir / artifacts.name)
    except OSError as e:
        raise ManageError(str(e)) from e
    return dest


def archive_session(session: Session) -> Path:
    """Move the .jsonl into the archived/ subdirectory — pi lists only the
    files directly in a project directory, so it disappears from
    `pi --resume` but stays on disk and can be restored."""
    if not session.jsonl_path.is_file():
        raise ManageError("session file not found")
    dest_dir = session.jsonl_path.parent / ARCHIVE_SUBDIR
    try:
        dest_dir.mkdir(exist_ok=True)
    except OSError as e:
        raise ManageError(str(e)) from e
    return _move_session(session.jsonl_path, dest_dir)


def restore_session(session: Session) -> Path:
    """Move the .jsonl from archived/ back into the project directory."""
    if not session.jsonl_path.is_file():
        raise ManageError("file not found in the archive")
    if session.jsonl_path.parent.name != ARCHIVE_SUBDIR:
        raise ManageError("session is not archived")
    return _move_session(session.jsonl_path, session.jsonl_path.parent.parent)


def _compact(obj: dict) -> str:
    # what JSON.stringify writes: the byte widths of omp's title slot depend on it
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _omp_title_slot(title: str, updated_at: str, width: int) -> bytes | None:
    """omp's line-1 title record, padded with spaces to exactly `width` bytes
    (newline included); the title is cut, by characters, to fit, as omp does."""

    def line(text: str, pad: str) -> bytes:
        record = {
            "type": _OMP_TITLE_TYPE,
            "v": 1,
            "title": text,
            "source": "user",
            "updatedAt": updated_at,
            "pad": pad,
        }
        return (_compact(record) + "\n").encode("utf-8")

    chars = list(title)
    while chars and len(line("".join(chars), "")) > width:
        chars.pop()
    text = "".join(chars)
    room = width - len(line(text, ""))
    if room < 0:
        return None
    slot = line(text, " " * room)
    return slot if len(slot) == width else None


def rename_session(session: Session, name: str) -> None:
    """Name a session the way its agent does, and keep the file's mtime.

    pi: append a session_info entry, as its /name does; empty clears the name.
    omp: append a title_change entry, as its /rename does, and rewrite the
    fixed-width title record on line 1 in place; omp has no empty title.
    pi, omp and pi-sessions all take the last entry.
    """
    path = session.jsonl_path
    omp = flavor() == OMP
    if omp and not name:
        raise ManageError("omp sessions cannot have an empty title: type a new one")
    try:
        st = path.stat()
        last_id, ends_nl, previous = None, True, ""
        slot_width = 0
        with path.open("rb") as f:
            for lineno, line in enumerate(f):
                ends_nl = line.endswith(b"\n")
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                typ = obj.get("type")
                if lineno == 0 and typ == _OMP_TITLE_TYPE and ends_nl:
                    slot_width = len(line)
                if typ in (_OMP_TITLE_TYPE, "title_change") and isinstance(obj.get("title"), str):
                    previous = obj["title"]
                # the session header's id is the session id, not a tree node
                if typ not in ("session", _OMP_TITLE_TYPE) and isinstance(obj.get("id"), str):
                    last_id = obj["id"]
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        entry: dict = {"id": secrets.token_hex(4), "parentId": last_id, "timestamp": now}
        if omp:
            entry = {"type": "title_change", **entry, "title": name, "source": "user"}
            if previous:
                entry["previousTitle"] = previous
        else:
            entry = {"type": "session_info", **entry, "name": name}
        text = _compact(entry) if omp else json.dumps(entry, ensure_ascii=False)
        # newline="": no \r\n on Windows, the agent writes bare \n
        with path.open("a", encoding="utf-8", newline="") as f:
            f.write(("" if ends_nl else "\n") + text + "\n")
        if omp and slot_width:
            slot = _omp_title_slot(name, now, slot_width)
            if slot is not None:
                with path.open("r+b") as f:
                    f.write(slot)
        # a rename is not activity: keep the mtime so it neither reads as live nor reorders
        os.utime(path, (st.st_atime, st.st_mtime))
    except OSError as e:
        raise ManageError(str(e)) from e


def _use_trash() -> bool:
    flag = os.environ.get("PI_SESSIONS_TRASH", "").lower() not in ("", "0", "false", "no")
    return flag and shutil.which("trash") is not None


def delete_session(session: Session) -> None:
    """Delete the session file — through `trash` when PI_SESSIONS_TRASH is set,
    as pi's own /resume does — with omp's artifacts directory, if it has one."""
    if not session.jsonl_path.is_file():
        return
    artifacts = _artifacts_dir(session.jsonl_path)
    try:
        if _use_trash():
            targets = [str(session.jsonl_path)] + ([str(artifacts)] if artifacts else [])
            subprocess.run(["trash", *targets], check=True, capture_output=True)
        else:
            session.jsonl_path.unlink()
            if artifacts is not None:
                shutil.rmtree(artifacts)
    except (OSError, subprocess.CalledProcessError) as e:
        raise ManageError(str(e)) from e


def archive_project(project: Project) -> Path:
    """Move the whole project directory into the sessions archive."""
    try:
        SESSIONS_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ManageError(str(e)) from e
    dest = SESSIONS_ARCHIVE_DIR / project.encoded_dir.name
    if dest.exists():
        raise ManageError(f"archive already contains directory {dest.name}")
    try:
        shutil.move(str(project.encoded_dir), str(dest))
    except OSError as e:
        raise ManageError(str(e)) from e
    return dest


def restore_project(project: Project) -> Path:
    """Move an archived project directory back into the sessions root."""
    if not project.encoded_dir.is_dir():
        raise ManageError("project directory not found")
    dest = SESSIONS_DIR / project.encoded_dir.name
    if dest.exists():
        raise ManageError(f"sessions directory already contains {dest.name}")
    try:
        shutil.move(str(project.encoded_dir), str(dest))
    except OSError as e:
        raise ManageError(str(e)) from e
    return dest


def delete_project(project: Project) -> None:
    """Permanently delete the whole project directory."""
    try:
        shutil.rmtree(project.encoded_dir)
    except OSError as e:
        raise ManageError(str(e)) from e
