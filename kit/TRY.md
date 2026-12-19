# Try OpenALR in ten minutes

This page takes you from nothing to a readable bill for your agent work. You install the package,
wire one harness, work as usual, and read the numbers. Your records stay on your machine.

Eight commands work inside a session. Six are answered before any model call: `/alr-tag`,
`/alr-ctl`, `/alr-turns`, `/alr-grade`, `/alr-help`, and its alias `/alr` (section 4). Two more,
`/alr-plan` and `/alr-prices`, are agent interviews, so they are model turns.

You need Python 3.10 or later, on Windows, macOS, or Linux, and one of these harnesses:
Claude Code 2.1.296 or later, Grok Build 1.0.53 or later, or Hermes 0.21 or later (each is the
earliest version OpenALR was built and tested against).

## 1. Install uv

`uv` installs the package as a tool, in its own environment. Check for it first: if `uv --version`
prints a version, go on to section 2.

**Windows (PowerShell, not WSL):**

```
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then close and reopen PowerShell, and check `uv --version` again.

**macOS and Linux:**

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then run the exact `source ...` line the installer prints at its end, or open a new shell, and check
`uv --version` again.

## 2. Install the package

The package, alr-emit, is on PyPI:

```
uv tool install alr-emit
alr --help
alr --version                                              # OpenALR alr-emit 0.2.0
```

You can also install from a wheel file, `alr_emit-0.2.0-py3-none-any.whl`: one you downloaded from
PyPI, or one you build from a checkout with `uv build --wheel -o dist` (it lands in `dist/`).

**Check a downloaded file first.** PyPI lists the SHA-256 hash of each file it serves (under
"Download files"); the command must print exactly that hash.

```
Get-FileHash -Algorithm SHA256 .\alr_emit-0.2.0-py3-none-any.whl   # Windows (prints capitals)
shasum -a 256 alr_emit-0.2.0-py3-none-any.whl                      # macOS
sha256sum alr_emit-0.2.0-py3-none-any.whl                          # Linux
```

**Install it:**

```
uv tool install .\alr_emit-0.2.0-py3-none-any.whl       # Windows
uv tool install ./alr_emit-0.2.0-py3-none-any.whl       # macOS, Linux
```

`alr --help` lists `summary, journal, turns, tail, report, dashboard, grade, tag, install, uninstall, hook, otel-sink, otel-env, otel, syslog, prices, projects, plan, accept, trust, ev, check`.

**If you installed a pre-release build,** add `--reinstall` (`uv tool install --reinstall alr-emit`,
or the same with the wheel's path), because a pre-release build may carry the same version number.
Then run `alr install <harness>` again for each harness you use: the preview shows what it adds or
refreshes (or says it is already installed). Your records are kept. The manual's section
"If you installed a pre-release build" says how 0.1.0 reads what a pre-release build wrote.

**If `alr` is not found,** the tool directory is not on your `PATH`:

```
uv tool update-shell
```

Then close and reopen PowerShell (Windows) or open a new shell (macOS, Linux).

## 3. Wire your harness

Every install shows you a preview first and changes nothing until you add `--yes`. The preview
opens with a heading line (`Install preview: alr install <harness> would make these changes. Nothing
is written until you run it with --yes.`); an uninstall's opens with `Uninstall preview:`.

```
alr install <harness>          # shows each file it would change, as a diff
alr install <harness> --yes    # applies it, keeping a copy of each file it changes
```

| harness | command | what it does |
|---|---|---|
| Claude Code | `alr install claude-code` | adds hooks to `~/.claude/settings.json` and eight command files to `~/.claude/commands/` (the six commands, `/alr-plan`, and `/alr-prices`) |
| Grok Build | `alr install grok` | adds its own hook file, `~/.grok/hooks/alr-emit.json`, and the `/alr-plan` and `/alr-prices` skills under `~/.grok/skills/` |
| Anthropic SDK | `alr install claude-sdk` | writes nothing; shows the few lines of code to add |
| Hermes | `alr install hermes` | the whole install: copies the plugin into `~/.hermes/plugins/alr-emit/` (on Windows `%LOCALAPPDATA%\hermes\plugins\alr-emit\`) and the `/alr-plan` and `/alr-prices` skills into that Hermes home's `skills/` folder, enables it through Hermes, restarts a running gateway, and proves the load |

**Claude Code.** The install adds five hooks to `~/.claude/settings.json`, each placed first among
that event's hooks and leaving yours as they are:
- `Stop`, `SubagentStop`, and `SessionEnd` write a record per turn and a session cost record;
- `UserPromptExpansion` (matched to `alr-tag|alr-ctl|alr-turns|alr-grade|alr-help|alr`) and
  `UserPromptSubmit` answer the commands; `UserPromptSubmit` also notes each turn's start and the
  tags it takes.

It also adds eight command files, `alr-tag.md`, `alr-ctl.md`, `alr-turns.md`, `alr-grade.md`,
`alr-help.md`, `alr.md`, `alr-plan.md`, and `alr-prices.md`, to `~/.claude/commands/`, so the
commands are known to the CLI. A file you already have by one of those names is left alone.

**Grok Build.** The install adds one hook file of its own, `~/.grok/hooks/alr-emit.json` (`Stop`,
`SessionEnd`, `UserPromptSubmit`, `SubagentStart`, and `SubagentStop`), and the two skills
`~/.grok/skills/alr-plan/SKILL.md` and `~/.grok/skills/alr-prices/SKILL.md`. Your `config.toml` is
not touched. A turn's record is written at the next `Stop`, because Grok Build writes a turn's usage
just after its `Stop` fires; `SessionEnd` completes the session.

**Anthropic SDK.** There is no file to change. The command prints the code: after each request, call
`record_from_sdk_usage(response.usage, agent_id=..., model=response.model, sink=JsonlSink())`.

**Hermes.** You need terminal Hermes (the `hermes` command), not only the desktop app. If
`hermes --version` does not answer, install it with Hermes's own installer and open a new shell; on
Windows, `iex (irm https://hermes-agent.nousresearch.com/install.ps1)`, then a NEW PowerShell window.
The install works on Hermes's own home (`~/.hermes`, or on Windows `%LOCALAPPDATA%\hermes`), or on
the directory you name with `--hermes-home DIR`. `alr install hermes --yes` then does the whole
install, with nothing left for you to do by hand (the preview prints these five steps):

1. Checks that terminal Hermes is installed (`hermes --version`), and says how to install it if not.
2. Copies the plugin into Hermes's plugins folder, with `alr-emit==<this version>` in its `python_dependencies`.
3. Runs `hermes plugins enable alr-emit`, so Hermes's own package manager installs alr-emit into Hermes's Python. With a wheel at hand it keeps the wheel in `~/.alr-emit/kit/hermes-wheels/` and names that folder in `UV_FIND_LINKS`, with the package index off; with none it sets no `UV_FIND_LINKS`, and Hermes's package manager installs `alr-emit==<this version>` from PyPI. The kit never runs pip.
4. Restarts a running gateway (`hermes gateway restart`), or says plainly that one must be restarted.
5. Proves the load: `hermes --run-module alr_emit.kit` must import alr-emit under Hermes's own Python, load the installed plugin and run its `register`, and Hermes's `logs/errors.log` must name no failed load.

With a wheel at hand (the one you installed alr-emit from in section 2, the copy a former install
kept, or one you name with `--wheel alr_emit-0.2.0-py3-none-any.whl`), the install keeps it and
alr-emit comes from that wheel, not from PyPI. With none (you installed
with `uv tool install alr-emit`), Hermes's package manager installs `alr-emit==0.2.0` from PyPI, and
the preview says so. Either way, Hermes's package manager may fetch packages Hermes itself needs
while it prepares the new environment. Then open a new `hermes chat`: `/alr-ctl` must answer, not `Unknown command`.

`alr check` says whether Hermes can load the plugin. It flags a plugin that is installed but not
enabled, one copied by an older kit, and an enabled plugin Hermes cannot load. A `hermes update` or
`hermes pm repair` can rebuild Hermes's environment and drop the package; `alr check` then names it,
and the recovery is to run `alr install hermes --yes` again.

To look at a preview against a scratch directory instead of your real home, add `--home DIR`.

## 4. The commands in a session

Type these as a prompt inside a session. None of them reaches the model.

```
/alr-tag add project:alpha        # tag the turns from the next one on
/alr-tag                          # show the tags in force
/alr-tag rm project:alpha
/alr-ctl                          # one status line: version, emitting, profile, last turn, record file
/alr-ctl config                   # every setting and where it came from
/alr-ctl stop lunch               # stop metering (a recorded gap); /alr-ctl start resumes
/alr-turns                        # your last 5 turns: model, tokens, cost, tags
/alr-turns 10
/alr-grade 4 solid work           # grade your last finished turn 1 to 5; /alr-grade 4 turn 2 grades turn 2
/alr-help                         # every command and verb on one screen (/alr and /alr-ctl help too)
```

Where the answer appears:
- **Claude Code:** as the block message under your prompt.
- **Grok Build:** Grok Build 1.0.70 and later shows the answer under your prompt, and the session
  goes on. An earlier Grok Build shows it in a modal: read it, then choose **discard**. Resend is
  safe: a command that changes nothing answers `unchanged` and writes nothing.
- **Hermes:** inline, in the interactive CLI and the gateway (not `hermes -q`).

`/alr-turns` marks a turn whose record is not written yet as `not yet emitted`; on Grok Build that is
normal for the latest turn.

A Claude Code turn shows a dash for cost: its cost is inside the session's, which Claude Code reports
only at session exit. Run `alr otel start` once per boot: it runs `alr otel-sink` in the
background and points Claude Code's telemetry at it (the sink does not start again after a
reboot). Claude Code reads its telemetry settings when it starts, so restart any running `claude`
after `alr otel start`. With the sink running, each turn's record carries its own
figure, the cost Claude Code reported for that turn, at turn end, and `alr turns` shows it.

On a managed install (`profile = "managed"`), `/alr-ctl stop` and setting values are refused, and
the profile comes only from your user config (`~/.config/openalr/config.toml`). Under the managed
profile the environment and the session cannot set `transmit` or `destination`: that user config
does, or, where its `[routing]` table takes `transmit` or `destination` `"from_project_file"`, a
project file your own `alr trust` record holds, within that table's limits. The manual's
"Commands" section has every subcommand.

## 5. Work, then look

Use the harness as you normally do. A record is written at the end of each turn. Then run:

```
alr tail -f              # records as they arrive (Ctrl-C to stop)
alr summary              # tokens and cost by day
alr summary --by model   # ... or --by harness, agent, or tag
alr turns last           # every turn of your latest session
alr dashboard --out dash # a static page: open dash/index.html, and copy the whole directory to share it
```

How to read the numbers:

- **Reported cost** is the figure your harness reported. It is kept per basis: `metered` (money
  charged) and `api-equivalent` (a valuation, for example under a subscription) are never added
  together.
- A `+` means a lower bound, and `?` means no figure is known.
- **`est.`** is an estimate from a price book, shown only where no cost was reported. It is never a
  bill and never added to reported cost. `alr prices update` fetches a newer price book, and
  `--price-book FILE` uses your own.

If the harness was killed (`kill -9`, a closed terminal) before it exited:

- **Claude Code:** resume the session (`claude --resume <session id>`) and exit it normally. Its
  records are restored once each; the cost of the killed process is not in the session's reported
  figure, so the session record says `cost_is_partial: true` and the turns before the kill show
  their own estimate. With `alr otel-sink` running, those turns keep the figure recorded at each
  turn's end instead.
- **Grok Build:** run `alr-emit-grok-tui backfill`. It writes only the sessions whose turns the hook
  saw and nothing recorded (`--session <id>` for one session, `--since <date>` or `--all` for
  more), and it never writes again records an `alr uninstall grok --purge` deleted.
- **Hermes:** the turn that was running when it was killed has no record.

## 6. Tag and grade after the fact

```
ALR_TAGS=project:alpha <harness>      # tag every record of this run at launch
alr tag last project:alpha            # tag your latest request after the fact
alr tag last sprint-3 --session       # ... or every request of the session
alr tag last project:alpha --remove
alr grade last 4 --comment "solid"    # 1 (worst) to 5 (best)
alr summary --by tag
alr report --html report.html         # one self-contained page, nothing fetched
alr check                             # every line the viewer could not use, and why
```

A tag or grade that matches no record is refused, and nothing is written.

## 7. Where files live

| what | Windows (`%USERPROFILE%` = your user folder) | macOS and Linux |
|---|---|---|
| records (in the OpenALR home) | `%USERPROFILE%\.alr-emit\records.jsonl` | `~/.alr-emit/records.jsonl` |
| config | `%USERPROFILE%\.config\openalr\config.toml` | `~/.config/openalr/config.toml` |
| session state (in the state directory) | `%USERPROFILE%\.local\state\openalr\sessions\` | `~/.local/state/openalr/sessions/` |
| Claude Code | `%USERPROFILE%\.claude\settings.json`, `%USERPROFILE%\.claude\commands\alr-*.md` | `~/.claude/settings.json`, `~/.claude/commands/alr-*.md` |
| Grok Build hook file | `%USERPROFILE%\.grok\hooks\alr-emit.json` (or under `GROK_HOME`: the preview says so) | `~/.grok/hooks/alr-emit.json` |

`ALR_EMIT_SINK` (a file) or `log_dir` in the config (a directory) moves the record file;
`XDG_CONFIG_HOME` and `XDG_STATE_HOME` move the config and the state directory, and `ALR_EMIT_HOME`
moves the OpenALR home and the state directory together.

### Which provider and which key (optional)

Records name the `provider` that billed the calls (`anthropic`, `aws.bedrock`, `gcp.vertex_ai`,
`x_ai`, ...) when the harness exposes it, and omit it otherwise. To name the credential the work was
charged to, give it an alias of your own in the config (Windows:
`%USERPROFILE%\.config\openalr\config.toml`):

```toml
credential_label = "team-a-prod"   # your alias; never the key itself
credential_kind  = "api_key"       # api_key | subscription | workspace | other
# credential_id = "..."            # the provider's non-secret id; only if you want it on records
# provider      = "aws.bedrock"    # overrides the detected provider (e.g. behind a gateway)
```

Never put a key (or its hash, or its first or last characters) there: a value that looks like a key
is dropped with a warning and never written. OpenALR never reads `~/.claude/.credentials.json`,
Hermes's `auth.json`, or a keychain, and makes no network call to fill these in.

## 8. Uninstall

```
alr uninstall <harness>          # shows what it would remove
alr uninstall <harness> --yes    # removes only what the install added
alr uninstall <harness> --purge --yes   # ... and also deletes that harness's records
uv tool uninstall alr-emit
```

Your records are kept unless you pass `--purge`, which deletes only the named harness's records:
other harnesses' records in the same file stay. Without `--yes` it shows what it would delete.

A line the purge cannot read (a repeated key, a number that is not finite, nested too deeply, not
valid UTF-8, text that is not valid Unicode, not JSON, not a JSON object) is never deleted: it
stays as it is, and the purge names it. A line it can read but `alr check` judges schema-invalid is
judged like any other line. In a file with a line the purge cannot read, a grade, cost correction,
or tag event that no readable kept record owns stays too (its owner is unknown), and the purge
names it. The purge removes the file only when it would be empty.

The copies the install kept sit beside each changed file, named `*.alr-backup-<time>`. A file the
install added whole (the Grok Build hook file, the command files and skills, or the Hermes plugin)
is removed only if you have not changed it; otherwise it stays, and the preview says so. For Hermes,
the uninstall also runs `hermes plugins disable alr-emit` and restarts a running gateway.

## Network use

Nothing in this package sends anything about your work anywhere on its own, and there is no
telemetry. Four commands can open a network connection, and only when you run them:
`alr prices update` fetches a newer price book, `alr syslog send` sends records to a syslog
receiver you name, `alr send` posts records to the ingest endpoint you configure, and
`alr install hermes --yes` runs Hermes's own package manager, which may fetch packages (from PyPI
when no wheel is at hand). `alr otel-sink` only listens on the loopback interface, and
`alr check`, `alr otel start`, and `alr otel status` only probe that sink there.
