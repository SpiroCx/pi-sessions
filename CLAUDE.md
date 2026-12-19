# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`pi-sessions` (PyPI: `pi-sessions-tui`, command: `pisessions`) is a Textual TUI that browses, previews, resumes and manages session files of the [pi](https://pi.dev) coding agent. It is a fork of ccsessions (same tool for Claude Code); keep the ccsessions MIT copyright/credit. Runtime dependency: `textual` only. Python ≥ 3.10, targets macOS and Linux.

## Commands

```bash
pip install -e . --group dev        # or: uv sync
pytest                              # all tests
pytest tests/test_parser.py -k name # one file / one test
ruff check .                        # lint (CI runs ruff-action pinned to pyproject's ruff version)
ruff format .                       # formatting (line length 100)
python -m pi_sessions               # run from source (same as `pisessions`)
python docs/screenshots.py          # regenerate README SVG screenshots from fake sessions
python docs/demo_gif.py             # regenerate README GIFs (needs Chrome + ImageMagick)
```

CI (`.github/workflows/ci.yml`): ruff lint + pytest on Python 3.10 and 3.13, Ubuntu only. Publishing to PyPI runs on a GitHub release (`publish.yml`, trusted publishing).

Releases: a `chore(release): X.Y.Z` commit bumps the version in **four** places together: `pyproject.toml`, `pi_sessions/__init__.py`, `uv.lock`, and `CHANGELOG.md`. Commits follow Conventional Commits (`feat(ui):`, `fix(parser):`, `perf(scan):`…).

## Architecture

`pi_sessions/core/` is pure logic with no Textual imports; `pi_sessions/ui/` is the Textual layer (`app.py` holds `PiSessionsApp` and its modals/panels; `stats.py` is the Stats screen).

**pi's on-disk format** (the thing everything reads): `<sessions root>/--<encoded cwd>--/<timestamp>_<id>.jsonl`. Line 1 is a `session` header (`id`, `cwd`, `timestamp`, optional `parentSession`); later lines are entries linked into a **tree** by `id`/`parentId`, so one file can hold several branches. The cwd encoding is lossy: the real path comes from the header. pi has no index and no registry of running sessions.

Data flow:
- `discovery.py` scans the root (off the UI thread, an exclusive `@work(thread=True, group="scan")` worker), builds `Project`/`Session` models (`models.py`), and loads archived projects from `sessions-archive/` next to the root. Projects appear progressively as they load.
- `parser.py` does one streaming pass per file for `TokenStats` (tokens/cost summed across **all branches**, as pi's totals do; usage from assistant messages, `toolResult`s, `usage` entries such as `pi.appendUsage()`, compactions, branch summaries) and turns lines into `Entry` objects for the preview/export. Preview and export follow only the **active branch** (walk `parentId` up from the last entry); the preview reads just the last 512 KB.
- `cache.py` (`~/.cache/pi-sessions/stats.json`) is effectively the index: entries are valid while `(mtime_ns, size)` match. Bump `_VERSION` when the parsed fields change; this forces a full re-read on next launch (mention that in the CHANGELOG, as past releases did).
- `usage.py` flattens per-hour usage tables from the cache into rows for the Stats screen.
- "Live" (🟢) is only a heuristic: file mtime within `PI_SESSIONS_LIVE_SECONDS`. Live sessions are protected from archive/delete/rename.
- `manage.py`: archive = move into `<project>/archived/` (pi lists only flat `*.jsonl`); project archive = move the dir to `sessions-archive/`. Rename is the **only** write to a `.jsonl`: it appends a `session_info` entry parented to the last tree node and restores the mtime so the rename doesn't read as activity.
- `resume.py`: builds `pi --session <absolute file>` (honouring `PI_SESSIONS_PI_BIN` and `PI_SESSIONS_RESUME_ROOT` remapping). The app returns a `ResumeRequest` from `run()`, and `__main__.main()` then `chdir`s and `exec`s pi (or, in `--select --output FILE` picker mode, writes the path as JSON instead).
- `export.py` / `watch.py`: Markdown (YAML front matter, Quarto/Pandoc-ready) or raw JSONL export; `LiveDoc` incrementally keeps a Markdown copy of a running session in sync.
- `settings.py`, `aliases.py` persist to `~/.config/pi-sessions/`; `update.py` is the only network call (PyPI version check, can be disabled).

`flavor.py` picks the agent: `pi`, or `omp` (oh-my-pi, a pi fork with the same file format), from `PI_SESSIONS_FLAVOR` or by which of `~/.pi/agent` / `~/.omp/agent` exists. It decides the agent dir, binary, resume flag (`--session` vs `--resume`) and rename format (pi `session_info` vs omp `title_change` + rewriting omp's fixed 256-byte `title` record on line 1 in place). The parser reads omp-only entry types (`title`, `title_change`, `model_usage`) for every flavor; `model_usage` entries hang off the tree, so they are excluded as tips and branches unless something continues from them. Tests are pinned to `pi` by an autouse fixture; omp tests live in `tests/test_omp.py`.

Robustness rule throughout core: malformed JSON, missing/mistyped fields, unknown roles and I/O errors must degrade the display, never raise to the user. User-facing management errors go through `ManageError`.

## Tests

`tests/conftest.py` has helpers (`header`, `user`, `assistant`, `write_transcript`, `session_file`, the `fake_base` fixture) for building fake pi JSONL in `tmp_path`. Autouse fixtures redirect settings/aliases/cache paths into `tmp_path` and stub the PyPI check: keep new code's on-disk paths as module-level `DEFAULT_*_PATH` constants so they can be patched the same way. UI tests use `App.run_test()` with a pilot.

## SPECS.md

`SPECS.md` (in French) is the original design spec mapping ccsessions behaviour to pi. It is useful for the pi format and the reasoning behind decisions, but parts are out of date (e.g. it says pi-sessions never modifies a `.jsonl`; rename now does). The code and README are authoritative.
