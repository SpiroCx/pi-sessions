# pi-sessions

[![PyPI version](https://img.shields.io/pypi/v/pi-sessions-tui)](https://pypi.org/project/pi-sessions-tui/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/psychobarge/pi-sessions/blob/main/LICENSE)
[![pi companion](https://img.shields.io/badge/pi-companion-8A2BE2)](https://pi.dev)
[![python](https://img.shields.io/badge/python-%3E%3D3.10-3776AB)](https://www.python.org)

A terminal UI to browse, preview, resume and manage your [pi](https://pi.dev) coding agent sessions: every project on your machine, every session, and the conversation, without opening pi.

![pi-sessions in a wide terminal](https://raw.githubusercontent.com/psychobarge/pi-sessions/main/docs/screenshot-wide.svg)

Based on a fork of [ccsessions](https://github.com/miskiewiczm/ccsessions) by Marek Miśkiewicz, which does the same for Claude Code.

## Features

- **Every project, every session** : newest first, with message count, tokens and cost
- **Live at a glance** : 🟢 marks a session active in the last 2 minutes
- **Preview without pi** : the conversation tail, Markdown rendered, tool calls marked ⚙️
- **One-key resume** : `r` reopens the session in pi, `c` copies the command
- **Sort, filter, rename** : click a column header, `/` to filter, `n` to rename
- **Archive & delete** : per session or per project, reversible archiving
- **Export** : Markdown (Quarto/Pandoc ready) or raw JSONL
- **Stats** : `s` charts tokens and cost by day, month, project and model, and shows which tools fail with which model
- **Live document** : `l` keeps a Markdown copy of a running session in sync
- **Your layout** : drag pane borders, hide columns, pick a theme; all remembered
- **Fast** : projects appear as they load, metadata cached per file
- **Update check** : a newer release shows in the header with its upgrade command

## Demo

**On a narrow terminal (half a screen) the panes stack**

![pi-sessions in a narrow terminal](https://raw.githubusercontent.com/psychobarge/pi-sessions/main/docs/screenshot-narrow.svg)

**Resize panes and hide columns**

![Resize panes and hide columns](https://raw.githubusercontent.com/psychobarge/pi-sessions/main/docs/demo.gif)

**Sort, filter and rename**

![Sort, filter and rename](https://raw.githubusercontent.com/psychobarge/pi-sessions/main/docs/demo-resume.gif)

**Live theme preview**

![Live theme preview](https://raw.githubusercontent.com/psychobarge/pi-sessions/main/docs/demo-themes.gif)

**Usage stats**

![Usage stats](https://raw.githubusercontent.com/psychobarge/pi-sessions/main/docs/demo-stats.gif)

## Install

Needs Python ≥ 3.10 on macOS or Linux; `pi` on your PATH only for resuming.
Each method installs the `pisessions` command.

### Homebrew (macOS / Linux)

```bash
brew install psychobarge/tap/pi-sessions
```

### pipx or uv

```bash
pipx install pi-sessions-tui
# or
uv tool install pi-sessions-tui
```

### From source

```bash
git clone https://github.com/psychobarge/pi-sessions && pip install -e pi-sessions
```

### Without installing

```bash
uvx --from pi-sessions-tui pisessions
```

## Use

```bash
pisessions # launch
pisessions --version # show version
```

| Key | Action |
| --- | --- |
| `j` / `k` / arrows | Move within the focused pane |
| `Tab` / `Shift+Tab` | Switch panes |
| `r` | Resume the selected session (in place) |
| `c` | Copy the resume command to the clipboard |
| `a` | Archive ↔ restore session · archive ↔ restore project |
| `d` | Delete session / project (with confirmation) |
| `n` | Rename session (as pi's `/name`) · rename project (display alias) |
| `e` | Export the session (Markdown or raw JSONL) |
| `l` | Follow the session in a live Markdown document |
| `s` | Usage statistics, with filters (`Tab` + `Enter`) |
| `/` | Filter the focused list (projects or sessions) |
| `p` | Command palette (main menu : settings, change theme, reset, etc...) |
| `Ctrl+R` | Rescan now (a rescan also runs automatically) |
| `q` | Quit |

`a` and `d` act on the **session** when the Sessions pane is focused and on
the whole **project** when the Projects pane is focused.

### Use as a picker

A terminal application can open the same browser and handle the session itself:

```bash
pisessions --select --output /path/to/new-selection.json
```

Press **Enter** or `r` to select an unarchived session without launching Pi.
The output file must not already exist. On selection it contains the absolute
JSONL path as a JSON string on one line (local to this machine, without
`PI_SESSIONS_RESUME_ROOT` remapping). Press **Escape** or `q` to cancel without
creating the file. Escape first closes an open side panel or clears an active
filter.

Management actions stay available, and cancelling does not undo them. Close
any affected Pi sessions before archiving, deleting, or renaming: the browser
checks file recency, so an idle but open session can appear inactive. A Live Doc
stops updating when the picker exits and leaves its Markdown file in place.

## Settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `PI_SESSIONS_FLAVOR` | `omp` if only `~/.omp/agent` exists, else `pi` | Which agent's sessions to manage: `pi` or `omp` (see below) |
| `PI_SESSIONS_ROOT` | pi's own (`PI_CODING_AGENT_SESSION_DIR`, `$PI_CODING_AGENT_DIR/sessions`, `~/.pi/agent/sessions`) | Where to read sessions |
| `PI_SESSIONS_PI_BIN` | `pi` (`omp` for omp) | Command used to resume |
| `PI_SESSIONS_RESUME_ROOT` | - | Rewrite the sessions root in resume commands, for a pi that sees it elsewhere (container) |
| `PI_SESSIONS_LIVE_SECONDS` | `120` | Recently-active threshold |
| `PI_SESSIONS_TRASH` | `0` | Delete through the `trash` command |
| `PI_SESSIONS_LIVE_DIR` | session cwd | Where live documents go (use a plain directory for Quarto projects) |
| `PI_SESSIONS_REFRESH_SECONDS` | `10` | Auto-refresh interval, `0` disables |
| `PI_SESSIONS_THEME` | saved choice, else `ansi-dark` | Textual theme |
| `PI_SESSIONS_CODE_THEME` | follows the theme | Pygments style for code blocks |
| `PI_SESSIONS_NERD_FONT`, `PI_SESSIONS_EYE`, `PI_SESSIONS_EYE_OFF` | - | Live-document glyphs |

Settings and project aliases live in `~/.config/pi-sessions/`, the cache in
`~/.cache/pi-sessions/`.

The `foxberry` light theme is by
[miskiewiczm](https://github.com/miskiewiczm/foxberry) (MIT).

### omp (oh-my-pi)

pi-sessions also manages the sessions of [omp](https://github.com/can1357/oh-my-pi),
a fork of pi that writes the same session files. It switches to omp by itself
when `~/.omp/agent` exists and `~/.pi/agent` does not; set `PI_SESSIONS_FLAVOR=omp`
when both are installed. With omp, sessions are read from `~/.omp/agent/sessions`,
show omp's titles, count the model calls omp makes for titles and recaps, and resume
with `omp --resume <file>`. `n` renames a session as omp's `/rename` does, and archiving
or deleting a session also moves or deletes the folder omp keeps beside it.
The `ompsessions` command launches the same app on omp's sessions, even when pi is
installed too (`PI_SESSIONS_FLAVOR`, if set, still wins).

### pi in a container

If pi runs in Docker with its agent directory in a named volume, the host
cannot see the sessions. Bind-mount a host directory over the container's
sessions directory (e.g. `-v ~/.pi/agent/sessions:/root/.pi/agent/sessions`),
then set `PI_SESSIONS_RESUME_ROOT=/root/.pi/agent/sessions` so resume
commands use the path pi sees.

## How it works

pi stores each session as `<sessions root>/--<encoded cwd>--/<timestamp>_<id>.jsonl`:
a header line, then entries linked into a tree. pi-sessions reads those files
and modifies one only when you rename its session: `n` appends the name, the way
pi's `/name` does. Archiving a session moves it into an `archived/`
subdirectory, which pi does not list. Archiving a project moves its directory
to `sessions-archive/` next to the sessions root. Everything happens locally.
The only network request is the check for a new version on PyPI, which you can
turn off in the Settings panel.

## Develop

```bash
pip install -e . --group dev
pytest
python docs/screenshots.py   # regenerate the README screenshots from fake sessions
python docs/demo_gif.py      # regenerate the README GIFs (needs Chrome and ImageMagick)
```

## Known limitations

- **"Running" is a guess.** pi keeps no record of running sessions and writes to the session file only when something happens, so 🟢 means *modified in the last `PI_SESSIONS_LIVE_SECONDS` seconds* (default 120). Sessions marked this way cannot be archived, deleted or renamed. A session still open in pi but idle past that delay shows as stopped, and nothing stops you from archiving, deleting or renaming it: close it in pi first (renaming an open session leaves the name on a dead branch, so pi ignores it).

## Changelog

See [CHANGELOG.md](https://github.com/psychobarge/pi-sessions/blob/main/CHANGELOG.md) for version history and the changes from ccsessions.

## My other pi extensions & tools

| Extension/tool | What it does | Install |
|---|---|---|
| [pi-spec-mode](https://github.com/psychobarge/pi-spec-mode) | Writes feature specs with the agent and keeps them true to the code | `pi install npm:pi-spec-mode` |
| [pi-memory-forge](https://github.com/psychobarge/pi-memory-forge) (beta) | Gives the agent a per-project memory across sessions | `pi install npm:pi-memory-forge@beta` |
| [pi-web-tester](https://github.com/psychobarge/pi-web-tester) | Gives the agent a real browser to test web apps | `pi install git:github.com/psychobarge/pi-web-tester` |
| [pi-deepseek-peak](https://github.com/psychobarge/pi-deepseek-peak) | Shows DeepSeek peak-hour status and corrects session prices | `pi install npm:pi-deepseek-peak` |
| [pi-deepseek-vision](https://github.com/psychobarge/pi-deepseek-vision) | Gives DeepSeek vision through a local or remote vision LLM | `pi install npm:pi-deepseek-vision` |
| [pi-sandbox](https://github.com/psychobarge/pi-sandbox) | Runs pi in a Docker container on macOS that sees only the folders you allow, API keys hidden behind a proxy | `git clone` + `./install.sh` |
| [pi-sandbox-windows](https://github.com/psychobarge/pi-sandbox-windows) | The Windows version of pi-sandbox | `git clone` + `.\install.ps1` |

## License

MIT
