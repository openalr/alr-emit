# Grok interactive: a fork and a rewind (SYNTHETIC, metadata shape only)

A hand-built session store in the shape Grok Build 1.0.70 writes for a
`/fork` and a `/rewind`. Only the metadata files and fields the shape needs
are here: `summary.json` (no free-text fields), `usage.json`,
`events.jsonl` (only `type`, `ts`, `turn_number`,
`conversation_message_count` and `outcome`), `signals.json` and
`rewind_points.jsonl`. Every id, timestamp, token count and cost is
synthetic; there is no prompt, answer or chat text, and the only path is
the made-up working directory `/work`.

- `<…000a>/` is the parent P: two turns.
- `<…000b>/` is the fork F. Its `summary.json` carries `session_kind:
  "fork"`, `parent_session_id` (P) and `forked_at`. Its `usage.json`
  `turns[]` begins with P's two turns, byte-equal (`endedAt`, tokens,
  `costUsdTicks`), then F's own turns 3, 4 and 5, then turn 6 after a
  `/rewind` of turn 5: the rewind APPENDS, so the rewound turn 5 stays,
  with its cost.
- F's `events.jsonl` does not repeat P's turns (its `turn_number`s are 2,
  3, 4, 4: the rewind reuses 4). `signals.json` `hasReverted` is true on F
  only; `rewind_points.jsonl` keeps only the current branch.

Facts the tests pin (`tests/test_grok_tui_fork.py`):

- P is 250,000,000 ticks; F's own `usage.json` total is 610,000,000 ticks,
  which already contains P's 250,000,000.
- Booked, P plus F is 610,000,000 ticks ($0.061): P's two turns plus F's
  four own turns (3 to 6), never P's turns a second time.
