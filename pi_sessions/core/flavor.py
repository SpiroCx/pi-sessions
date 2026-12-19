"""Which agent's sessions to manage: pi, or omp (oh-my-pi, a fork of pi).

omp writes the same session files, plus a few entry types of its own that the
parser reads whatever the flavor. What differs is the agent directory, the
binary, the resume flag and how a session is renamed.
"""

from __future__ import annotations

import os
from pathlib import Path

PI = "pi"
OMP = "omp"


def flavor() -> str:
    """PI_SESSIONS_FLAVOR if set to pi or omp; otherwise omp only when ~/.omp/agent
    exists and ~/.pi/agent does not. Read at call time so tests can set it."""
    value = os.environ.get("PI_SESSIONS_FLAVOR", "").strip().lower()
    if value in (PI, OMP):
        return value
    home = Path.home()
    if not (home / ".pi" / "agent").is_dir() and (home / ".omp" / "agent").is_dir():
        return OMP
    return PI


def default_agent_dir() -> Path:
    """~/.pi/agent or ~/.omp/agent: both honour PI_CODING_AGENT_DIR over this."""
    return Path.home() / f".{flavor()}" / "agent"


def resume_flag() -> str:
    """pi resumes a file with `--session`; omp with `--resume`."""
    return "--resume" if flavor() == OMP else "--session"


def rename_command() -> str:
    """The agent's own command for naming the current session."""
    return "/rename" if flavor() == OMP else "/name"
