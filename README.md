# alr-emit

**An open record of what agent work costs.**

`alr-emit` records each turn of an AI agent's work as it happens: who asked,
which task it was for, which model ran, how many tokens it used, and what it
cost. You can see where the money went, task by task, and judge whether the
work was worth it.

It is the reference emitter for the OpenALR record format (`alr/0.1`), an open
specification for Agent Labor Records: [openalr.org](https://openalr.org/).

## What a record holds, and what it never holds

One JSON record per agent turn: tokens, cost, model, harness, tags, outcome.
Records are metadata only. **Prompts and responses are never recorded.**
Records stay on your machine, in a plain file you own, until you choose to
send them somewhere.

## Honest about cost

A record's cost is the figure the harness reported, or it is marked unknown.
`alr-emit` never invents a cost and never shows an unknown cost as zero.
Money actually charged (`metered`) and a valuation at API list prices
(`api-equivalent`, as for a subscription seat) are kept apart and labeled.
Where one figure covers several turns, each turn shows an allocated share, and
a figure worked out from a price book is an estimate. Both are labeled as
such.
[How costs are worked out](https://openalr.org/concepts/costing/)

## Install

```
uv tool install alr-emit
alr --version                    # OpenALR alr-emit 0.2.0
```

You need uv and Python 3.10 or later; the
[get started page](https://openalr.org/get-started/) walks through both.
`alr-emit` is pure Python and has no runtime dependencies. It runs on Windows,
macOS, and Linux.

## Your first record (Claude Code)

```
alr install claude-code          # shows exactly what it would change
alr install claude-code --yes    # applies it, keeping a backup of each file
```

Start Claude Code, do one piece of work, then:

```
alr turns last                   # each turn: model, tokens, cost, tags
alr summary --by task            # totals by task (or by day, model, tag)
alr dashboard --out alr-dash --open   # writes a page and opens it in your browser
```

Per-turn cost for Claude Code, plans, grades, tags, and the month-end journal
export are in the [manual](https://github.com/openalr/alr-emit/blob/main/MANUAL.md)
and on [openalr.org](https://openalr.org/).

## Works with

- Claude Code 2.1.296 or later
- Grok Build 1.0.53 or later (interactive; the headless reader takes 1.0.41 or later)
- Hermes 0.21 or later
- The Anthropic SDK (Python)

## Also in the box

- **Plans and acceptance:** set what a task should cost, then see how the work
  did against it.
- **Tags and grades:** mark turns by task, project, or client, and grade the
  result.
- **Journal export:** turn a month of agent spend into accounting entries,
  with a QuickBooks Online profile.
- **Syslog forwarding:** send records you already have to a syslog receiver.
- **Record export:** write your records to one stream, filtered, redacted, or only what is new
  since the last run.
- **HTTPS sending:** `alr send` posts the records added since the last send to an ingest
  endpoint you configure, only when you run it.

## Tags

Tag turns in the session (`/alr-tag add task:a`), retag turns already done
(`alr tag --move`), or change a running session's tags from a shell, with
nobody at the harness:
`alr tag --session <session_id> --from-now sprint-9 -sprint-8 --reason "sprint moved"`.
That form takes effect from the session's next turn, writes nothing to past
records, and records cause `shell` with `--by` and `--reason`; `/alr-tag undo`
reverts it. If a turn starts at the same moment, whichever takes the session's
lock first decides: a turn that starts first keeps the old tags, and a turn
that starts after the command carries the new ones, so a turn that starts at
the same moment is never half changed.

## Links

- Documentation: [openalr.org](https://openalr.org/)
- The full manual: [MANUAL.md](https://github.com/openalr/alr-emit/blob/main/MANUAL.md)
- The record format: [github.com/openalr/openalr](https://github.com/openalr/openalr)
- Signed price data: [github.com/openalr/prices](https://github.com/openalr/prices)
- Source and issues: [github.com/openalr/alr-emit](https://github.com/openalr/alr-emit)

If you tried a pre-release build, `uv` may still have it cached. Reinstall
by version: `uv tool install --reinstall --no-cache alr-emit==0.2.0`.

alr-emit is maintained by Kochab Agentics LLC. Licensed under Apache-2.0.
