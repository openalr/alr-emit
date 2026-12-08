# OpenALR alr-emit 0.1.2 release notes

These notes describe OpenALR alr-emit 0.1.2. It fixes one false warning. Your records, your
configuration and every figure are as in 0.1.1.

## What changed

- **No false "turn shares exceed a session's cost".** Claude Code writes a session's cost as a
  floating-point number, such as 1.9589796999999995, while the shares of its turns add up to
  1.9589797. The two differ by less than a billionth of a cent, but `alr ev` took that for an overrun
  and printed "(turn shares exceed a session's cost)" when nothing had overrun. The warning is now
  given only when the shares exceed the session's cost by more than one nano-dollar (0.000000001 USD).
  `alr summary` (by task, by tag or by a reserved key) and the dashboard use the same limit,
  decided once: the dashboard builder asks the same engine rule on the exact, unrounded sums and
  writes the answer into the dashboard data (data version 9, a new `sh_over` column), and the
  page only reads it. The page no longer compares the rounded nano-dollar columns, which could
  add up to a few nano-dollars more than the cost across many turns.
- **Real overruns are still flagged.** Shares that exceed a session's cost by more than that are
  flagged as before, in `alr ev`, `alr summary` and the dashboard.
- **No figure changed.** The limit decides only the warning. A remainder is never rounded or
  clamped: it is shown as computed.

## Upgrading

Install over 0.1.1 with `uv tool upgrade alr-emit`. Your records and your configuration are read
exactly as before.
A dashboard file built by 0.1.1 has data version 8, which the 0.1.2 page does not read: build it
again with `alr dashboard`.

## Known limits

The manual's "Known limitations" section lists them, per harness. They are the same as in 0.1.1.
