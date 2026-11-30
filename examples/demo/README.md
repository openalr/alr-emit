# OpenALR demo kit

Three scripts that build a throwaway demo of OpenALR, load a sample corpus into
it, and run the steps that are safe to show on screen, from tagging to earned
value. Beside them: `plan.json` (the demo's plan), `dated_plan.py` (dates it
around the run day), `plan_records.jsonl` (the plan's records), and
`hook_reply.py` (prints a hook's reply). Everything happens inside
one demo directory: the scripts point `HOME`, `ALR_EMIT_HOME`, `ALR_EMIT_SINK`,
and the XDG directories there (`demo_env.sh`), so your own home, your Claude
Code settings, and your own records are never read or written.

## Prerequisites

- macOS or Linux, with `bash` and `python3` (3.10 or newer, with its `venv`
  module).
- An alr-emit wheel (`uv build --wheel`, or a release wheel), or this checkout
  with the build backend, `hatchling`, already installed for the `--python`
  interpreter. Nothing is downloaded: pip runs with `--no-index`.
- If rustup's `rustc` is on your PATH, use rustup 1.28.1 or later: pip runs
  `rustc --version`, and an older rustup may download a toolchain then.
- A demo directory that does not exist yet, given as an absolute path, and that
  is not your home or a directory above it. The scripts refuse a relative path, a
  home, and a directory that holds anything but an earlier demo.

## The scripts

All three take the demo directory as their first argument.

1. **`./setup.sh <demo-dir> [--wheel FILE | --checkout DIR] [--python PYTHON]`**
   creates the demo directory, a virtual environment in it with alr-emit
   installed, runs `alr install claude-code --yes` into the demo home (hooks in
   `.claude/settings.json` under `<demo-dir>/home`, the `/alr-*` command files beside
   it), and runs `alr check`. Running it again on the same directory reinstalls.

2. **`./seed_corpus.sh <demo-dir>`** copies a sample corpus of Claude Code
   transcripts into `<demo-dir>/corpus` and mines it into the demo's record file
   with `alr-emit-claude --agent-id demo-dev backfill`, so every record names
   `demo-dev`, never a user name. The corpus is the repository's synthetic
   fixtures (`fixtures/claude-code`, see `fixtures/README.md`). To show another
   corpus, set `ALR_DEMO_CORPUS` to a directory laid out as Claude Code keeps its
   transcripts (`<project>/<session>.jsonl`), as an absolute path. It is only
   read. A plain directory under your home, such as `~/tmp/demo-corpus`, is fine;
   a home itself, a directory above one, a home's dot-directory (`~/.claude`,
   `~/.alr-emit`, any `~/.<name>`), and a corpus holding a symbolic link are
   refused before anything in them is read. The marked `CORPUS HOOK` block in
   the script is the one place to change. It refuses a record file that already
   holds records: reset first. It then adds the demo plan's records,
   `plan_records.jsonl`: five made-up metered records by `demo-dev`, each tagged
   `project:demo-app` and a `task:` of the demo plan, for the earned-value steps.

3. **`./show.sh <demo-dir> [STEP...]`** runs the on-camera steps. Each prints
   `== Step N: <caption>`, the command, and its output. With no step numbers it
   runs them all; `./show.sh <demo-dir> 3 9` runs only those, one take at a time;
   `./show.sh <demo-dir> --list` prints the captions. Paths on screen are relative
   to the demo directory, and the dashboard is built with `--redact`.

   | Step | What it shows |
   |---|---|
   | 1 | `alr --version` |
   | 2 | `alr check`: every record in the demo's record file reads cleanly |
   | 3 | `alr summary`: tokens and cost by day |
   | 4 | `alr summary --by model` |
   | 5 | `alr tag --session last demo:walkthrough`: tagging after the fact |
   | 6 | `alr summary --by tag` |
   | 7 | `alr grade last 5` |
   | 8 | `/alr-help`, as the installed Claude Code hook answers it |
   | 9 | `alr dashboard --redact --out out/dashboard` |
   | 10 | `/alr-help` under the managed profile (the locked verbs) |
   | 11 | `/alr-ctl stop` refused under the managed profile |
   | 12 | `alr plan new --project demo-app`: plan the work, a budget per task |
   | 13 | `alr summary --by task`: the spend the task tags booked |
   | 14 | `alr accept --task demo-app:design --grade 4`: the finished task |
   | 15 | `alr ev --project demo-app`: earned value as of now |
   | 16 | `alr dashboard --redact` again: the Earned Value screen shows the plan |

   Steps 8, 10, and 11 hand the prompt to the hook `alr install` wired in
   (`alr hook claude-code-tag`) exactly as Claude Code does, and print the reply
   the session would display. Steps 10 and 11 set `profile = "managed"` in the
   demo's own user config for the one command and put it back afterwards.

   Steps 12 to 16 are plan, build, track, and assess on the demo's own data. The
   plan is `plan.json`, dated around 2026-02-26; step 12 first writes
   `out/plan.json` with `dated_plan.py`, every date moved so that day becomes
   the run day (today in UTC: a plan's planned days are UTC days), so the plan
   is never stale: the design task ended two days ago, the build task spans
   today, and the review task is two days ahead. The build is the records
   `seed_corpus.sh` added; step 13 tracks them by task, step 14 accepts the
   design task, and steps 15 and 16 assess. Step 12 refuses a second plan with
   different dates on a later day: reset to show it again. In the redacted
   dashboard the project and task names are tokens, and the page prints no
   command or hint for a token.

   A session that works on more than one task is split by its turns' shares
   in steps 13, 15, and 16: each turn's share of the session's cost is
   booked under the turn's own `task:` value, and the session's own task
   (the one in force when it ended) keeps the remainder. The remainder is
   printed when it is not zero and flagged when the turns' shares exceed
   the session's cost (a negative remainder). A Claude Code session's turn
   shares are allocated by tokens at list price, so the figures say
   `includes price-weighted allocation` (or `includes token-weighted allocation`
   when a turn's model has no price); with `alr otel-sink` each turn carries
   its own figure, the cost Claude Code reported for it, and says nothing. A
   session with no turn records, or whose turns carry no share, is booked
   whole under its own task. The demo's own plan records are whole records, one per task, so
   steps 13 and 15 show no split unless the recorded sessions carry turns.

```sh
DEMO="$HOME/tmp/alr-demo"          # any new directory outside your home's own files
examples/demo/setup.sh "$DEMO" --wheel dist/alr_emit-*.whl
examples/demo/seed_corpus.sh "$DEMO"
examples/demo/show.sh "$DEMO"
```

To try the in-session commands in a real Claude Code session, start it with the
demo's environment so it reads the demo home's hooks, not yours:
`HOME="$DEMO/home" PATH="$DEMO/venv/bin:$PATH" claude` (from `$DEMO/project`).
Claude Code then needs its own login inside that home.

For a real session whose figures you will show:

- **Name the agent.** A turn record's `agent` is the login name unless
  `ALR_EMIT_AGENT_ID` (or `--agent-id`) names it; the seeded records say `demo-dev`.
  `ALR_PRINCIPAL` names who issues or accepts a plan and `ALR_TAGGER` who tags; neither
  changes a record's `agent`.
- **State the cost basis.** A Claude Code transcript does not say how the session was billed,
  so its records' basis is `unstated` unless `ALR_EMIT_COST_BASIS` says it. For a session billed
  to an API key, set `ALR_EMIT_COST_BASIS=metered` before starting `claude`.
- **When planned value counts.** A task planned for one day adds its whole budget to PV only once
  that UTC day has ended; a task over several days accrues from the start of its first UTC day
  to the end of its last. So on the run day, step 15 counts the design task (it ended two days
  ago) and part of the build task, and none of the review task.

## Checking the dashboard in a browser

Build a sample dashboard from the demo's synthetic records (five made-up metered records), from a
checkout of this repository:

```sh
uv sync --extra dev
uv run alr dashboard --out ~/a11y-dash --tz utc examples/demo/plan_records.jsonl
```

In PowerShell (Windows):

```powershell
uv sync --extra dev
uv run alr dashboard --out "$env:USERPROFILE\a11y-dash" --tz utc examples/demo/plan_records.jsonl
```

Then open `a11y-dash/index.html` straight from disk (`file://`, with no server) in each of Chrome
or Edge, Firefox, and Safari. Use the system's light setting, then its dark setting. In each
browser:

1. The page renders and the dev-tools console shows no CSP, CORS, or module errors. Firefox's
   `file://` origin is the one most likely to differ.
2. Press Tab from the top. Focus goes: Overview period select, the Cost panel, the For What
   panel, the Earned Value link in Worth It, the Headline Figures panel, the Trust links, then the
   Breakdown selects, the synthetic box, the 18 filter toggles, Expand all, the Breakdown table, Download
   CSV, the Sessions controls and links, and so on in reading order. Shift-Tab walks back. The ring is visible on
   every stop in both schemes.
3. Narrow the window to phone width. On the Cost / For What panel, press Tab, then Left/Right:
   the table scrolls.
4. In the Breakdown, open a filter toggle with Enter. Focus is in its search box. Tab to a value
   and press Space or Enter (both pick it). Escape closes the picker and returns focus to the
   toggle.
5. Period select set to "Custom range": the two date boxes appear and join the tab order. Set
   back to "Whole input": they leave it.
6. If the Sessions list has a session link, Tab to it and press Enter. The drill-down is shown
   and focus is on its "Session Drill-Down" heading, so the next Tab reaches the drill-down
   table, then its Download CSV.
   (If this corpus has no session links, skip this step or use any records file with session
   ids.)
7. Dark scheme: the chart bars, the axis, and all text are readable. To see the dark error color,
   open a copy of the site with `data.js` edited to
   `window.ALR_DASHBOARD_DATA=JSON.parse("{}");`. The "This data cannot be shown" line is a light
   rose (#ff6682), not dark red.
8. Download CSV works from `file://` (blob or data URL).
9. At phone width, the Breakdown table and the Session drill-down table are each a Tab stop of
   their own (the ring is on the table's box); with one focused, Left/Right scroll it.

## Reset

Everything the demo made is inside the demo directory. To start over:

```sh
rm -rf "$DEMO"
```

then run `./setup.sh` and `./seed_corpus.sh` again. To keep the install and only
reload the records, remove the record file (the tag and grade events are in it) and
the built dashboard, then seed again:

```sh
rm -f "$DEMO/alr-home/records.jsonl" && : > "$DEMO/alr-home/records.jsonl"
rm -rf "$DEMO/alr-home/state" "$DEMO/out"
examples/demo/seed_corpus.sh "$DEMO"
```

## Safe to show

Every step of `./show.sh`, and nothing else:

- `alr --version` and `alr check` (the version, and the health of the demo's own
  records: counts only, no records and no paths);
- `alr summary`, by day, model, and tag (always `--tz utc`);
- tagging (`alr tag`) and grading (`alr grade`, the shell form of `/alr-grade`);
- the `/alr-help` screen;
- the dashboard built with `--redact`;
- the managed profile: `/alr-help` with its locked verbs, and `/alr-ctl stop`
  refused;
- the earned-value steps: the demo plan, the spend by task, the acceptance,
  `alr ev`, and the redacted dashboard's Earned Value screen (every name in them
  is the demo's own: `demo-app`, `demo-dev`).

## Off camera

Keep these out of any recording; `./show.sh` runs none of them:

- killing Claude Code in the middle of a session;
- how a turn still in progress shows in `/alr-turns`;
- Grok Build: Ctrl-C, backfill, and reasoning-token cost;
- the row order of `alr turns`;
- installing or uninstalling the Hermes plugin;
- `--tz local` on Windows with no time zone set (the steps pass `--tz utc`);
- anything outside the demo directory: your own home, your own records, your
  real Claude Code settings, and a dashboard built without `--redact`.

## Known limits

- The kit's own tests read the scripts for every way to reach a home other than the demo's (a
  static check of the text). A home reached through a name built from strings in a form that
  check does not list passes it; the run-time check, which watches the top level of the real
  home while the scripts run and fails on any change there, is the backstop.
- In Claude Code, an `/alr-*` command is shown with Claude Code's own label
  `UserPromptSubmit operation blocked by hook` beside OpenALR's answer. The OpenALR hook blocks the
  prompt on purpose, so the command takes no model turn and writes no record; the label is not
  an error.
