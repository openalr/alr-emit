# OpenALR alr-emit 0.2.0 release notes

These notes describe OpenALR alr-emit 0.2.0, released 2026-12-19. It adds two commands,
`alr export` and `alr send`, reads exact copies of a record as one, and carries a set of
fixes to the dashboard, the tag commands and `alr otel`. Your records and your
configuration are as in 0.1.2.

## What changed

- **Exact copies of a record are read as one record, with a warning.** A record set that repeats
  an `alr_id` is still invalid. When every copy is the same record (the same text once each is
  written in RFC 8785 canonical JSON, so key order, spacing and number spelling such as `1.0` or
  `1` do not count), `alr summary`, `alr turns`, `alr ev`, `alr report`, the dashboard and
  `alr check` read the copies as one record, and every figure is the one the set without the
  copies gives. `alr check` warns, naming the id and the `file:line` of each copy
  (`alr check --json`: `collapsed_repeats`). A warning does not change the exit status.
- **Conflicting copies are still refused.** Two different records under one `alr_id` are a
  problem as before: every copy is left out and `alr check` names the id. There is no tolerance:
  a cost of 1.9589796999999995 and one of 1.9589797 are different records.
- **`alr export` writes your usable record documents to one stream.** `alr export [FILE...]`
  writes every document `alr summary` can use (records, tag events, grades, cost corrections,
  plans and acceptances) as its own line, in file order; exact copies of an `alr_id` once,
  conflicting copies not at all, unusable lines counted by kind. `--since`, `--until` and
  `--project` filter it (amendments go with their request), `--out FILE` writes it atomically
  with mode 0600, and `--redact [--redact-key-file FILE]` replaces names with the dashboard's
  keyed-hash tokens and writes RFC 8785 lines, each read back and checked before anything is
  written. Redaction fails closed: only the schema name, the spec's fixed words and public
  model, provider and harness names stay readable, and the names of members the spec does
  not define are replaced too. `alr export --state FILE` prints every complete line added since the last run, byte for
  byte and usable or not (no judging, no collapsing), saving its offset after the output is
  flushed; a file that was shortened, replaced or
  rewritten before the offset is refused with exit status 3. The syslog sender's saved-offset
  code moved to a module both commands use; the syslog cursor file is unchanged.
- **`alr send` posts your records to an ingest endpoint over HTTPS.** `alr send [FILE...]`
  sends every complete line added since the last send, byte for byte, in batches of at most
  1,000 lines and 1 MiB (smaller when the service says so), to `DESTINATION/v1/records`. The
  destination is `--destination`, else the `destination` key from `ALR_DESTINATION` or your
  user config, never a project file; only https, and TLS always verifies. The token comes from
  `ALR_SEND_TOKEN` or `send.token` in the OpenALR home (yours, mode 0600), never from the
  command line, and is never printed. The cursor (one per destination, never the export
  state) moves only when the service confirms every line of a batch. A `413` halves the batch;
  `408`, `429`, `5xx` and connection failures are retried up to 3 times. Exit status: 0 sent or
  nothing new; 1 refused here; 2 usage; 4 the token was refused; 5 a reply that breaks the
  protocol; 6 the service refused a batch; 7 gave up after the retries, or a certificate
  that does not verify. `--dry-run` prints the
  batches a send would make now, from where the cursor stopped; it reads the cursor, writes
  nothing and opens no connection. `alr send` connects only to the destination you configure,
  and only when you run it. The price update's request clock moved to a module both commands
  use; the price update behaves as before.
- **A line over the size cap is skipped, never sent.** A line may be at most 1 MiB (1,048,576
  bytes), or less when the service advertises a smaller limit. A line over it is not sent: `alr
  send` reports it locally as `FILE:LINE: line_too_large (N bytes, sha256 HASH)`, with its size
  and its hash and never its content, counts it as quarantined, and the cursor passes it, so the
  next run does not report it again. The lines around it go as usual, and a run whose only
  problem was such lines exits 0. `--dry-run` reports it the same way.
- **A running session's tags can be changed from a shell.** `alr tag --session SESSION_ID
  --from-now TAG -TAG --reason TEXT` changes the tags in force for a session that is still
  running, with nobody at the harness (Claude Code, Hermes or interactive Grok Build). The
  change takes effect from the session's next turn and writes nothing to past records; it
  records cause `shell` with `--by` and `--reason`, applies the checks `/alr-tag add` applies,
  and `/alr-tag undo` reverts it. An unknown or ambiguous session id is refused by name.
- **`alr uninstall --help` names the right home.** The `--home` option of `alr uninstall` was
  described as "the home to install into"; it now reads "the home to remove from".
- **The dashboard's Turns counts turn records only.** A session record states the turn count of its
  whole session, which its turn records already make up, so the Turns figures of the Breakdown and
  of the Sessions screen counted every turn twice (32 shown for 16 turns). A record with no turn index now counts
  its turns only when its session holds no numbered turn at all (older records, or a harness that does
  not number turns). A child turn, a row `alr turns` lists as `sub`, is not counted, so the page's
  Turns is the number of turns `alr turns` lists. That includes a child turn written while its
  parent turn is still open (a Hermes subagent's turn, whose request id carries `:sub:`): the page
  takes the `sub` verdict from the same rule `alr turns` uses, through a new `sub` column in the
  dashboard data, whose `data_version` is now `"10"`. A child turn whose parent is a synthetic
  record left out of the page is no longer counted either, so the page's Turns can be lower than
  the count `alr turns` gives when that command includes synthetic records.
- **The Earned Value Status column no longer breaks a word.** "accepted" was split across two lines
  ("accepte", "d") in a narrow window; the column now stays on one line.
- **`/alr-plan` says who it will issue the plan as.** Before it asks whether to issue, the interview
  names the issuer: the name given with `--by`, else `ALR_PRINCIPAL`. A plan meant for someone else needs
  that person's name, which the interview adds with `--by`.
- **A known limit is written down.** `alr prices update` follows a same-origin redirect even when the
  redirect reply's own body is badly framed; the manual's section on price books now says so.
- **A plain `alr tag` checks what it writes after.** `alr tag TARGET TAG` now reads the record file
  once, after it takes the record file's lock, and makes its `tag_checks` on that read. A plan or a
  tag another writer adds while the tag waits for the lock is part of the check; before, the check
  read the file a first time outside the lock, and read the plans a second time.
- **The session tag file refuses what `/alr-tag add` refuses.** The tag command behind the
  per-session tag file that the headless Grok Build and Anthropic SDK adapters read now refuses a
  malformed `effort:` tag and a `task_class:` tag, by code and argument position, as `/alr-tag add`
  does. A session tag file that already holds one is read without it, with the stderr note an invalid
  line gets, so such a tag no longer reaches those records.
- **The `alr trust` question shows only the tags it would apply.** A project file's `default_tags`
  may hold only `project:`, `task:`, `client:`, `cost_center:` and free tags. The question (and
  `alr check`'s copy of it) listed every one, an `effort:` tag included, as if it would apply; it
  now shows only those it applies after trust, and lists the others as refused by entry number
  (`refused (a repository may not set these): default_tags entries 1 3`).
- **A project config's refused default tag gets its stderr note.** A tag a repository may not set
  (an `effort:` tag, say) in a trusted project config's `default_tags` was left off the record with
  no word at emission. It is now named by its entry number, never its text, in one stderr note, as
  an invalid tag and a refused `.alr-tags` line already were; the manual says so under Tagging at
  emit.
- **`alr otel stop` ends only the sink it started.** The sink now writes its own start time
  beside its pid in `<state>/otel/sink.pid`, and `alr otel stop` checks it against the process it is
  about to end, through a handle on that process (OpenProcess and TerminateProcess on Windows, a
  pidfd on Linux 5.3 and later; on macOS and an older Linux, a second read of the start time just
  before the signal). A pid that another process has taken since is refused, and nothing is
  signalled.
- **A sink that does not answer at start is ended by its own pid file.** When the sink
  `alr otel start` runs does not answer in time, start now ends it as `alr otel stop` does, by the
  pid the sink wrote. It ended the process it had started, which on Windows can be a virtual
  environment's `python.exe` or `pythonw.exe` that runs the sink as its own child, so the sink
  could keep running. A Windows sink that has written no pid file yet is left running, and the
  refusal says so.
- **`alr otel stop` finishes when another `alr otel` command is checking the sink.** When the
  check lock (`<state>/otel/sink.pid.check`) stayed busy after the sink was signalled, stop ended
  with the busy message: it did not say the sink had been asked to stop, and it left the settings
  it had set in place until a second run. It now says the sink was asked to stop and that whether
  it stopped was not checked, and removes those settings as usual.
- **A pid file that changed while a Windows stop removed it is named.** `alr otel stop` said only
  "stopped the sink" when the pid file the terminated sink left behind had been replaced while it
  was checked; it now adds that the file changed and was left as it is.
- **Several Claude Code settings files can share one sink.** `alr otel start` run again with
  another `CLAUDE_CONFIG_DIR` finds the sink running, sets the four keys in that settings file too,
  and names the files the sink already serves. `<state>/otel/settings-owned.json` is now
  `{"version": 2, "homes": {<settings file>: ...}}`, one entry per settings file, changed under a
  lock (`<state>/otel/settings-owned.lock`); a record an earlier release wrote is read as it is and
  written in the new shape at the next change. `alr otel stop` removes only its own settings file's
  keys and stops the sink only when no other settings file is attached; otherwise it says the sink
  keeps running and names the files it still serves. `alr otel status` lists the attached files.
  With one settings file, start and stop do what they did.
- **The manual names `sink.pid.check`**, the file beside the sink's pid file that every
  `alr otel` command, `status` included, makes when there is none, and two accepted limits of the
  pid-file checks.
- **No record or field changed.** The record schemas are as in 0.1.2.

## Upgrading

Install over 0.1.2 with `uv tool upgrade alr-emit`. Your records and your configuration are read
as before, with one change: exact copies of a repeated `alr_id` now count once, with a warning
from `alr check`, where they were all left out.

Nothing is sent anywhere until you configure a destination and run `alr send`. Two new
environment variables belong to it: `ALR_SEND_TOKEN` (the bearer token; else the `send.token`
file in the OpenALR home) and `ALR_DESTINATION` (the https destination; else the `destination`
key of your user config, or `--destination`).

`alr send` connects only to the destination you configure, and only when you run it.

A dashboard file built by 0.1.2 has data version 9, which the 0.2.0 page does not read: build it
again with `alr dashboard`. A `settings-owned.json` an earlier release wrote for `alr otel` is
read as it is and written in the new shape at the next change.

## Known limits

The manual's "Known limitations" section lists them, per harness. They are the same as in 0.1.2, except the line on `transmit` and `destination`: a routed `transmit` or `destination` is recorded and shown only, and `alr send` is the one command that sends, only when you run it, to the destination you give it (`--destination`, `ALR_DESTINATION` or your user config).
