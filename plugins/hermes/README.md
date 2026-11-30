# alr-emit Hermes gateway plugin

Emits one [OpenALR](https://github.com/openalr/openalr) `alr/0.1`
record per completed Hermes gateway turn — token deltas summed across
the turn's API calls, tool call counts, wall time, and the
gateway-reported cost. Metadata only, never message content, and a
metering failure never affects the gateway's reply: every capture and
sink error is swallowed with a one-line stderr note.

## Install

`alr install hermes --yes` is the install. It copies this folder into
Hermes's plugins folder with `alr-emit` pinned in `plugin.yaml`, has
Hermes's own package manager admit the package (`hermes plugins enable
alr-emit`, never pip), restarts a running gateway, and proves the load.
`alr check` verifies it later; `alr uninstall hermes --yes` removes it.
Do not copy this folder yourself: a manual copy carries an unpinned
`plugin.yaml`. The OpenALR documentation is at https://openalr.org/.

The plugin registers observer hooks for turn start (`pre_llm_call`,
which fixes the turn's index and the tags it takes), API usage
(`post_api_request`), auxiliary calls (`post_auxiliary_call`), tool
calls (`post_tool_call`), turn completion (`post_llm_call`), subagent
start and stop (`subagent_start`, `subagent_stop`), and session
finalize (`on_session_finalize`), and flushes open turns at process
exit. It works in-process and under `plugins.isolation: host`. It also
registers the commands `/alr-tag`, `/alr-ctl`, `/alr-turns`, `/alr-grade`,
`/alr-help` and its alias `/alr`
(`register_command`), answered inline with no model call and no turn,
in the interactive CLI and the gateway (one-shot `hermes -q` sends them
to the model).

Each turn record carries a per-session `turn_index`; a restarted gateway
continues the count by reading the default JSONL sink once per session
(with a custom sink callable the count starts again at 1). Delegated
children are linked to their root session and each child turn is its
own record that names the parent turn it was spawned from; auxiliary
calls fold into their turn or become their own records; turns that never
finish are flushed at session finalize, at subagent stop, at exit, or
after `ALR_EMIT_HERMES_TURN_TTL_S` idle seconds (default 3600, 0
disables). See the package README's Hermes section and its known
limitations.

## Sink configuration

Records append to a JSONL file, resolved in order:

1. `ALR_EMIT_SINK` environment variable (set it in the gateway's
   service environment)
2. `<log_dir>/records.jsonl` when your user config
   (`~/.config/openalr/config.toml`) or `ALR_LOG_DIR` sets `log_dir`; a
   `log_dir` in a project `.alr/config.toml` is refused (`alr check`
   lists it)
3. `~/.alr-emit/records.jsonl`

`/alr-turns` reads the same file.

The agent id on emitted records resolves as `ALR_EMIT_AGENT_ID` >
local username. For a custom transport, construct
`alr_emit.adapters.hermes.AlrEmitObserver(record_sink=...)` yourself
with any callable that accepts a dict, and register its hooks in your
own shim.

## Cost honesty

A gateway-reported cost > 0 ships as
`pricing_source: "harness_reported"`. Absent or zero means the gateway
did not meter — `cost_usd: null` + `pricing_source: "unknown"`. The
plugin never computes a cost. Set `ALR_EMIT_COST_BASIS` to `metered`
(the gateway's figure is money charged) or `api-equivalent` (a
valuation at API list prices) to stamp `cost_basis`; unset, the field
is omitted.
