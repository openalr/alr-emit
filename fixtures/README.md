# Synthetic-structure fixtures

These files are hand-built synthetic fixtures: the structural patterns
are real (verified against live harness behavior), the bytes are not —
no real transcript content, session id, cost figure, hostname, or
organization detail appears here. Real transcripts contain prompt and
response content and are kept only where marked REAL below (a
probe capture whose prompts are throwaway one-liners, scrubbed and
documented); otherwise the trap catalog transfers, the bytes don't.

The REAL captures are not part of the published source: they stay in the
maintainers' repository, `git archive` and the sdist leave them out
(`.gitattributes`, `pyproject.toml`), and the tests that read them skip,
saying so, when they are absent. The REAL entries below describe those files
as the maintainers' repository holds them, each with its own `README.md`.

Emitted records built from these fixtures must validate against the
OpenALR v0.1 JSON Schemas.

## Before you commit a capture

Run the leak scan over it and commit only when it exits 0:

```
python tools/leak_scan.py <capture dir> --identity-from-env [--identity <your name>]...
```

It flags home paths, API keys and tokens, emails, IP addresses, private
host names, URL hosts that are not public, and the names you pass with
`--identity` (never stored). A secret-shaped hit prints only its first
4 characters. A deliberate exception goes into the tool's `ALLOWLIST` as
a digest (`--digest` prints it), with a line saying why. The test suite
keeps everything here at zero hits.

## claude-code/

- `transcript-basic.jsonl` — minimal well-formed session transcript:
  two human turns, three assistant messages, one tool_result-only user
  line (NOT a turn: a line of tool results only opens none), one streamed rewrite (same
  `message.id` three times with growing usage — dedupe keeps the LAST
  occurrence), cache-write split (`cache_creation` nested 5m/1h under
  a total `cache_creation_input_tokens`). No harness cost anywhere →
  the emitted record is `cost_usd: null` +
  `pricing_source: "unknown"` (a cost is never invented).
- `transcript-traps.jsonl` — the hardened-parser trap reel: leading
  custom-title retitles the still-empty leading span in place; a LATER
  differing title stamp appears mid-session (the emitter's unit of
  record stays one per session, but the parser must survive the
  stamps); a `sessionId`-bearing line overrides the filename-derived
  session id; an `isSidechain` assistant message; a
  `permission_denials`-bearing line (harness telemetry outside the
  `alr/0.1` field set — parsed past, never emitted); a malformed JSON line and a blank
  line (both skipped); a terminal result line carrying
  `total_cost_usd` (harness cost present → `pricing_source:
  "harness_reported"`, summed across result lines if several). No real
  transcript has ever carried a result line (real ones carry the cost in
  `cost-state` lines, see `real-2.1.296/`); this path is kept for a
  transcript without `cost-state`, and a `cost-state` figure wins.
- `subagent-layout/demo-project/` — the per-file subagent layout: a
  session transcript `<session>.jsonl` and, under `<session>/subagents/`,
  two subagent transcripts — `agent-<agentId>.jsonl` directly, and one
  nested under a `workflows/run-0001/` subdirectory — plus an
  `agent-<agentId>.meta.json` metadata sidecar (NOT a transcript; its
  content is a placeholder). Every subagent line carries the PARENT's
  `sessionId` and `isSidechain: true`, so the subagent's identity must
  come from its path. The session transcript ends with a result line
  carrying `total_cost_usd` (0.02): the session's cost, subagents
  included, which is the only cost a SPEC §4.1 total over the emitted
  records sums. The direct subagent's transcript ALSO ends with a
  synthetic result line (0.005), kept only to prove it is ignored: a
  subagent record is always `cost_usd: null`, `pricing_source:
  "unknown"`. The nested subagent carries none. Tokens are pinned per
  record and in total.
- `multi-turn/demo-project/` — the turn-grain trap reel: a five-turn
  session `<session>.jsonl` plus one subagent file under
  `<session>/subagents/`. Turn 1 has a streamed duplicate `message.id`, a
  5m/1h cache-write split, a tool_use and a tool_result-only user line
  (not a turn), and two models; a custom-title line sits mid-session
  (never splits a turn); turn 2's message id is REWRITTEN after turn 3
  opened (the rewrite is dropped); turn 3 opens on a bare-string
  content element and holds a zero-usage `<synthetic>` message (dropped)
  and a `<synthetic>` message WITH usage (kept); turn 4 holds only a
  zero-usage `<synthetic>` message (no record, but the index counts it);
  turn 5 is plain; an assistant line before the first turn belongs to
  no turn; two `cost-state` lines (a resume) — the last wins. The
  subagent file has two turns and one message the parent also carries
  (left out). Tokens, parent links and cost are pinned in
  `tests/test_claude_code_turns.py`.
- `hook-event-sessionend.json` / `hook-event-stop.json` — the JSON a
  Claude Code hook receives on stdin for `SessionEnd` / `Stop`
  (`session_id`, `transcript_path`, `cwd`, `hook_event_name`, and the
  event-specific fields). The adapter resolves the transcript from
  `transcript_path`, never by globbing.

- `real-2.1.296/` (REAL, a second exception to the synthetic rule) — a
  Claude Code 2.1.296 capture (2026-10-12, model
  `claude-sonnet-5-5`, `claude -p` in a scratch config dir), laid out as
  its project directory: `186d4864-….jsonl` (a plain one-turn session),
  `0826d736-….jsonl` (one turn that ran ONE general-purpose subagent via
  the Agent tool) and `0826d736-…/subagents/agent-aa6e8fb9a5aec7ca1.jsonl`
  with its `.meta.json` sidecar. Their prompts are one-line probe
  instructions ("Reply with the single word: captured.", a subagent that
  replies "sub"); the `attachment` lines carry Claude Code's own system
  prompt, tool and agent listings (`prompt_snapshot`, `skill_listing`,
  `agent_listing_delta`, …). Line types new to the parser: `queue-operation`,
  `attachment`, `atis-latch`, `last-prompt`, `cost-state`; none is a
  `result` line. The session cost lives ONLY in the `cost-state` lines
  (`totalCostUSD` 0.0140292 and 0.0230513, equal to the `claude -p`
  results' `total_cost_usd`); the subagent transcript carries none.
  `records-emitted-by-hook-mode.jsonl` is the three records the emitter's
  hook mode wrote from these transcripts on the capture host BEFORE the
  cost-state fix: every one `cost_usd: null`, `pricing_source:
  "unknown"` — the defect, kept as evidence. Redaction (the only changes
  to the bytes): in the agent listing, the description of a locally
  defined agent named a private tool, and that name was removed (the
  sentence now reads "The default when no agent name is typed."); and the
  capture directory's absolute host path became
  `/capture` everywhere it appeared (`cwd` fields, the `environment`
  attachment and its rendered text, the auto-memory path in the system
  prompt), and the encoded project-directory name that embeds the same
  path (`-home-…-capture-cwd`, inside that auto-memory path) became
  `-capture-cwd`. Nothing else was host-identifying: no username,
  hostname, token, key or other home path (the `environment` attachment
  names only `linux`, `bash` and the kernel version string). One public
  vendor e-mail address remains: the vendor's no-reply address in
  Claude Code's own commit-attribution attachment
  (`remote_session_change`) of `186d4864-….jsonl`, allowlisted for that
  one file in `tools/leak_scan.py`.
  The 2.1.280 rows stay on the synthetic fixtures above.
- `real-tui-2.1.296/` (REAL, redacted): a Claude Code 2.1.296 INTERACTIVE
  session (2026-10-14, `claude-opus-5-5`). It holds the transcript, one
  general-purpose subagent, all 14 hook payloads in firing order (including three
  `SubagentStop`s of Claude Code's own side agents, which name no transcript, and
  the subagent's hand-back arriving as a `UserPromptSubmit`) and the six records the
  kit wrote. Its `continue/` stage is the `claude --continue` resume: the lines it
  appended to the same session file, its four hook payloads and the two records it added (a new
  turn, and the session record restated exactly once). Paths are `/capture`, `agent_id` is
  `capture`. Its own `README.md` travels with it.

## grok/

The one exception to the synthetic rule above: the two cost-reported
files are REAL grok-cli 1.0.50 headless results (`--output-format json`,
an API-key run, `--no-subagents`), kept byte for byte. Their only
content is a short command-status answer; their session ids and cost
figures are real. `result-spawn-denied.json` is REAL too (below). The
other three are synthetic, shaped like the real result (`text`,
`requestId`; grok emits no `result` key), and carry a top-level
`_fixture_note` saying so, which the adapter ignores.

- `result-spawn-denied.json` (REAL, grok-4.5, 1.0.50, subagents ENABLED,
  kept byte for byte) — the model called `spawn_subagent` and the
  `dontAsk` permission mode denied it ("denied by prompt policy (tool not
  pre-approved)"), so no subagent ran. Its answer and `thought` say so
  (they describe a tiny scratch task: two notes and a README); the
  result itself carries one `modelUsage` row, `modelCalls` 3 ==
  `num_turns` 3 and no partial flag → 3 `llm_calls`, `cost_usd`
  0.0368588 (`total_cost_usd_ticks` 368588000), `pricing_source:
  "harness_reported"`, `cost_is_partial: false`. It is a "subagents
  enabled, spawn denied" capture, NOT a subagent capture: no
  `result-with-subagent.json` exists yet.

Cost-honesty triple (the per-harness mapping rules):

- `result-cost-reported.json` (REAL, grok-4.5) and
  `result-cost-reported-grok-4.6.json` (REAL, grok-4.6, also carrying
  `thought`) — `total_cost_usd > 0` → `cost_usd` = that figure,
  `pricing_source: "harness_reported"`. Pinned: the answer (`text`),
  `thought`, `requestId` and `total_cost_usd_ticks` (USD × 10^10) never
  reach the record, and a zero `cache_creation_input_tokens` stays absent.
- `result-cost-zero.json` (synthetic) — a reported `0.0` means the harness did
  not meter → `0.0` ≡ UNREPORTED: `cost_usd: null`,
  `pricing_source: "unknown"` (never emit a fabricated zero cost).
- `result-cost-partial.json` (synthetic) — `cost_is_partial` /
  `usage_is_incomplete` true and cost floats OMITTED entirely →
  `cost_usd: null` + `pricing_source: "unknown"`, with any known
  token counters still carried; set `cost_is_partial: true` on the
  emitted record when a partial figure IS present.
- `result-usage-incomplete.json` (synthetic) — `usage_is_incomplete` true ALONE
  (no `cost_is_partial`), cost floats omitted, token counters and an
  explicit `modelCalls` present → `cost_usd: null`,
  `pricing_source: "unknown"`, `cost_is_partial: true` (the flag is
  the only completeness marker alr/0.1 has; the token totals may
  under-count subagents), tokens and `llm_calls` still carried. No
  cost figure appears in it — grok omits every cost float under this
  flag, and a fixture never invents one.

`modelUsage` keys are the model labels; only explicit `modelCalls`
values may be summed into `llm_calls` (missing data stays absent —
tokens and turns are never call-count proxies).

## claude-p/

- `result.json` — a `claude -p --output-format json` terminal object:
  `result`, `session_id`, `total_cost_usd`, `usage`, `modelUsage`,
  `num_turns`, `permission_denials` (outside the `alr/0.1` field set,
  never emitted). Trap pinned here: `modelUsage`
  lists the background utility model FIRST — the primary `model` is
  the key that did the WORK (max by `costUSD`, then `outputTokens`),
  never "first key"; the full key list belongs in `models`.
- `result-2.1.296.json` and `result-2.1.296-subagent.json` (REAL, byte
  for byte; nothing needed redacting) — the `claude -p --output-format
  json` result objects of the two `claude-code/real-2.1.296/` sessions
  (2026-10-12, Claude Code 2.1.296, `claude-sonnet-5-5`). New
  keys outside the `alr/0.1` field set, never emitted: `subagent_stats`,
  `permission_denials`, `safety_stops`, `terminal_reason`,
  `fast_mode_state`, `fast_mode_disabled_reason`, `queued_turn_count`,
  `result_index`, `ttft_ms`, `ttft_stream_ms`, `time_to_request_ms`,
  `first_content_frame_ms`, `api_error_status`, `uuid`; under `usage`:
  `iterations`, `output_tokens_details`, `server_tool_use`,
  `cache_creation`, `service_tier`, `speed`, `inference_geo`,
  `fallback_credit`; per `modelUsage` row: `canonicalModel`, `provider`,
  `costBasis`, `contextWindow`, `maxOutputTokens`, `thinkingTokens`,
  `webSearchRequests`. Pinned: the top-level `usage` is mapped and
  `iterations` is never added to it (the subagent result's `usage` input
  is 4, its one listed iteration's is 2), and — a measured fact — that
  top-level `usage` is the PARENT's tokens only, while `modelUsage` and
  `total_cost_usd` include the subagent.

## hermes/

Hook-payload sequences: each file is `{"hermes_version", "description",
"events": [{"hook", "kwargs"}]}`, the kwargs shaped per the Hermes hooks
documentation (0.21.5 and 0.21.6 document the same fields for every hook
the plugin registers) and wire-encoded as a plugin host receives them
under `plugins.isolation: host`: a live object (`assistant_message`, an
auxiliary `error`) is `{"__opaque__": "<type>", "repr": ...}`. Content
fields (messages, goals, summaries, tool args and results) are the
placeholder `<synthetic>`; ids, models, timestamps and token counts are
invented. No cost appears: Hermes usage carries none.

- `hook-sequence-0.21.5.json` / `hook-sequence-0.21.6.json` — the same
  sequence for both versions: a delegating root turn with an in-turn
  compression call; child a, a child b nested under a, and a child c
  interrupted before `post_llm_call` (flushed by its `subagent_stop`); a
  titling call after its turn's record (its own record); a streamed and
  a failed auxiliary attempt (no usage, nothing booked); an auxiliary
  call outside any turn; a background fork turn that never sees
  `post_llm_call` (flushed by `on_session_finalize`). The 0.21.6 file
  differs only in `platform` (`cli`, a one-shot run, which 0.21.6
  finalizes) and an extra `context_length` on `post_api_request` (passed
  by the 0.21.6 source, not in its doc table). Pinned: the records' token
  totals equal the fixture's, so nothing is missed or double-counted;
  every child books under `sess-root`, and each child's
  `hermes_subagent.parent_session_id` names its immediate parent
  (`sess-child-a` for the nested child b, `sess-root` for a and c).
- `hook-sequence-orphan-ttl.json` — an orphan turn and a live turn; each
  event carries `at`, the monotonic second the test clock reads, so the
  TTL flush (3600 s) is exercised without waiting.
- `real-0.21.6/` (REAL) — a Hermes 0.21.6 capture (2026-10-12, a
  scratch install under `plugins.isolation: host`, model `grok-4.6`):
  `hook-sequence.json` (35 events, the shim's seven hooks, as the plugin
  host received them) and `records-emitted-by-shim.jsonl` (the nine
  records the shim wrote in that run). Redacted: content fields,
  reasoning text, encrypted reasoning blobs and tool-call arguments are
  `<synthetic>`, paths are `/capture`, `agent_id` is `capture`; ids,
  models, timestamps and token counts are real. Pinned: replaying the
  sequence reproduces the nine records (all but the per-emission ids,
  clock and agent id); tokens equal the sequence's usage; both
  delegated children link to the root; `subagent_start` precedes each
  child's first `post_api_request`; the usage keys equal the synthetic
  0.21.6 sequence's. Its own `README.md` travels with it.

## sdk/

- `usage-object.json` — duck-typed SDK usage fields (`model`,
  `input_tokens`, `output_tokens`, no cache fields) for the
  library-level mapping; absent counters default to 0, absent cost →
  the null-cost path.
- `usage-full.json` — every billable `Usage` field of `anthropic`
  1.13.0: the cache 5m/1h split under `cache_creation`,
  `output_tokens_details.thinking_tokens`, `server_tool_use` request
  counts, `service_tier`, `inference_geo`. Its keys are a subset of the
  SDK model's fields (pinned where the SDK is importable).
- `usage-beta-iterations.json` — a `BetaUsage` with `speed` and
  `iterations`: a `message`, a `compaction` (added to the tokens) and an
  `advisor_message` with its own model (added to the tokens, like
  `compaction`).
- `real-1.13.0/advisor-response.json` (REAL) — a recorded beta Messages
  response (2026-10-12, executor `claude-haiku-5-5`, advisor tool
  `advisor_20260301` on `claude-sonnet-5-5`): the top-level counters
  (2215 in / 53 out) equal the two `message` iterations, so the
  `advisor_message` iteration (2633 / 130) is outside them. Pinned: the
  record's tokens are 4848 / 183.

## grok-tui/

- `real-1.0.50/` (REAL, redacted) — a Grok CLI 1.0.50 interactive
  session: a four-turn parent and its one subagent child, as the CLI
  wrote them under `grok-home/sessions/%2Fcapture%2Fcwd/`: both
  `usage.json` and `summary.json`, the parent's
  `subagents/<child>/meta.json`, and the `events.jsonl` lines the adapter
  reads (`turn_started` / `tool_started` / `turn_ended`); plus the
  recorded `Stop` (end of turn, shutdown) and `SessionEnd` (parent,
  child) hook payloads. Prompts, titles, summaries, descriptions and
  `lastAssistantMessage` are `<synthetic>`, paths are `/capture`; ids,
  models, timestamps and numbers are real. Pinned: the parent's
  `usage.json` already includes the child's two calls, so the records
  total to the parent's session (110,408 input of which 86,016 cached,
  379 output, 10 calls, 486,407,000 ticks) with the child counted once.
  Its own `README.md` travels with it.

## older-layouts/

Files an earlier release wrote, produced by that release's own code (not
hand-built), so a reader of this release is tested against real older bytes.
`tests/test_older_layouts.py` copies them into a temporary home and reads them.

- `first-release/userdir/` — a home directory as the first release left it:
  `.alr-emit/records.jsonl` (records without the newer optional fields, the
  turn numbering space in the `x_turn_index_space` extension, one grade, one
  tag event), `.alr-emit/kit/state.json` and the files it names under
  `.claude/`, an rc-0.1a per-session tag file under `.alr-emit/sessions/`, and
  a session directory under `.local/state/openalr/` whose `changes.jsonl`
  holds `alr-tag-change/0.1` entries (the shape before `alr-session/0.1`).
- `replies-release/userdir/` — a session directory with the `replies.jsonl` as the
  release that introduced it wrote it.
