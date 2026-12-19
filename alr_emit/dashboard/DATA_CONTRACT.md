# Dashboard data contract

`data_version: "10"`. Produced by `alr_emit.dashboard.build_data(paths, price_book=None,
tz="local", include_synthetic=False, redact=False, as_of=None, project_names=None)`. A front end filters and sums
these rows; it resolves nothing (no supersession, correction, parent-inclusion, tag
or estimate rule lives outside the viewer engine).

The version changes whenever a column is added, removed, renamed or re-typed; a
reader refuses a `data_version` it does not know.

## The rules

This contract and its tests name four rules:

- **One engine**: every resolution (supersession, corrections, parent inclusion, tags,
  estimates) is the viewer engine's; the dashboard sums its rows and derives nothing.
- **Bases stay separate**: each `cost_basis` has its own columns, the estimate has its
  own, and no figure adds two of them.
- **Conformance**: every figure the dashboard shows equals what `alr summary --json` (or
  `alr check --json`, `alr ev --json`) reports for the same files.
- **Nothing silent**: every problem the engine finds is counted and shown, and a reader
  refuses what it cannot decode instead of reading it wrong.

## Changelog

- **Version 10**: one column is added, `sub` (see Columns): 1 when `alr turns` lists the row as
  `sub`, a child turn, by the engine's own rule (`render.is_sub`): the record names a parent
  request, and either a current record of that request has a turn index, or none is held and the
  record's request id carries a `:sub:` segment (a child turn written while its parent turn is still
  open). The page counts no turns of a `sub` row and no longer works the first half of that rule
  out from `request` and `parent_request`, so the second half, which a reader cannot see in the
  document, is followed too. No column is removed, renamed or re-typed, and every other column and
  key holds what it held in version 9. The version changes because a column was added; a reader
  of version 9 would count a child turn whose parent turn is not yet in the file.
- **Version 9** (before first release): one column is added, `sh_over` (see Shares): 1 when
  the shares taken off the row's cost exceed it by more than the tolerance
  (`summary.SHARE_TOLERANCE_USD`, 1e-9 USD), decided once by the engine on the unrounded sums
  (`ev.shares_over`, which `alr ev` flags with). The page reads it for its over-share note and
  compares no amounts for that warning. No column is removed, renamed or re-typed, and every
  other column and key holds what it held in version 8. The version changes because a column
  was added; a reader of version 8 would decide the warning from the rounded share columns
  and could show it where the engine does not.
- **Version 8** (before first release): the header's `price_book` names the book in use:
  it gains `format`, `sha256`, `signing_key_kind`, `signing_key_id` and, for a book signed
  by an organization key, `signing_key_name` (see Header). A redacted document carries the
  first four (a schema name, a hash of the book, a fixed word and a hash of a public key) and
  never the name. No column is added, removed, renamed or re-typed, and every other key
  holds what it held in version 7. The version changes because fields were added; a reader
  of version 7 would not name the book's sha256 or its signing key.
- **Version 7** (before first release): a plain document built with a local rates file in
  use (`alr dashboard` reads the user's local rates as `alr summary` does) carries three
  columns, `local_cost`, `local_lower` and `local_file`, and the header's `price_book` gains
  `local_rates` (see Local rates). They hold the local-rate figure `alr summary` shows beside
  the estimate: a view, never a list-price figure. Without a local rates file, and in every
  redacted document, none of them is present and every key holds what it held in version 6.
  No column is removed, renamed or re-typed. The version changes because columns were added;
  a reader of version 6 would not show the local-rate figure.
- **Version 6** (before first release): the document may carry `project_names`, an object
  from a project code (a value `reserved_dicts.project` holds) to the name shown beside it,
  taken from the `[projects]` table of the user's config (`alr_emit.project_names`). It is
  display only: the page shows `code (name)` where it shows a project, and every row,
  figure and column is as in version 5. Absent when no code has a name, and never in a
  redacted build. No column is added, removed, renamed or re-typed. The version changes
  because a field was added; a reader of version 5 would show the codes without their names.
- **Version 5** (before first release): the spec reserves a fifth tag key, `work_type`
  (the kind of work, across tasks; SPEC 2.3). One column is added, `rk_work_type`, and
  `reserved_dicts` gains `work_type`; the page groups by it as by the other reserved keys
  (`Work type (split by turn shares)`), and its rows equal `alr summary --by work_type`.
  The health counts gain `rows_ambiguous_work_type`. No column is removed, renamed or
  re-typed, and every other column holds what it held in version 4, except that a record
  with two `work_type:` tags is now booked once in the tag index, as
  `work_type:(ambiguous)`, as the engine books it. The version changes because a column
  was added.
- **Version 4**: the reserved keys (`project`, `task`, `client`, `cost_center`) read the
  share columns as the tag dimension does, so a reserved key's value row equals
  `alr summary --by <key>`, which now splits a session by its turns' shares (SPEC 2.2, 2.3:
  a turn's share under the turn's own value, the remainder under the session's own value);
  the Overview's projects and the Quality screen's projects read them too. Two columns are
  added (see Shares): `sh_alloc`, 1 when the share a row adds is an allocation
  (`cost_allocation` set, such as `token-weighted`), not a measurement; and `sh_partial`, 1
  when the share a row adds is a lower bound (its record is `cost_is_partial`), which a
  reserved key's row marks incomplete. No column is removed, renamed or re-typed, and every
  other column holds what it held in version 3. The version changes because columns were
  added and because a reader of version 3 would show reserved-key rows without the shares.
- **Version 3** (before first release): `health` gains `spend`, `untagged_sessions`,
  `required_tags` and `required_tags_missing` (see Health). Each dollar folds the engine's per-row `cost_<basis>`, `bk_<basis>` and
  `inc_<basis>` columns, so `complete` is the engine's own flag (an uncorrected
  `cost_is_partial` figure is incomplete). Additive: no column is added, removed, renamed
  or re-typed, and every column holds what it held in version 2. The version changes
  because a field was added; a reader of version 2 would have no dollars to show beside
  a health count. Also in version 3: `health.counts` gains `plans`, `acceptances` and
  `invalid_plans_and_acceptances`, and `health.other_schemas` no longer counts
  `alr-plan/0.1` or `alr-acceptance/0.1` documents (see Health); no column changes.
  Also in version 3: the document gains `ev`, earned value per plan (see Earned value);
  additive, no column changes, and every other key holds what it held.
- **Version 2** (before first release): six share columns are added, `sh_add_<basis>` and
  `sh_take_<basis>` for each basis (see Shares), so that the tag dimension can report what the
  engine's tag rows report since cost shares (SPEC 2.2): a `cost_in_parent` child's share on
  its own tags, taken off its parent's. Additive: no column is removed, renamed or re-typed,
  and every other column holds what it held in version 1. The version changes because a
  column was added; a reader of version 1 would show tag rows without the shares.
- **Version 1**: the first shape, with the changes before first release below.

## Change note (version 1, before first release)

Before first release the document shape was changed for scale (the 200,000-record
document was 42 MB raw): the `request` column is an ordinal and the request id strings
are gone (see Request ids; `parent_request` carries the parent link as an ordinal), and columns that are all or mostly one value are stored
sparse (`sparse`, see Encoding). Neither is a rename of a shipped field.

Later, still before first release, the reserved-key fields stopped being a placeholder
split of the dashboard's own and became the viewer engine's reading (see Reserved keys):
the same columns with the same names and types, whose values now follow the engine. Two
value rules changed with it: a record whose reserved key holds two values is booked in
the tag index once, as `<key>:(ambiguous)`, and an empty value (`project:`) is the value
`""`, as the engine reads it. No column was added, removed, renamed or re-typed.

## Document

| key | type | meaning |
|---|---|---|
| `data_version` | string | `"10"` |
| `header` | object | see Header |
| `rows` | int | N, the length of every column |
| `dicts` | object | per string column (every dictionary column except `request`): array of distinct strings |
| `reserved_dicts` | object | per reserved key (`project`, `task`, `client`, `cost_center`, `work_type`): array of values |
| `tag_dict` | array of string | distinct tag rows, whole (`key:value` or bare): each record's effective tags as the engine books them by tag (`summary.keys_for`), so a reserved key holding two values is the one entry `<key>:(ambiguous)` (see Reserved keys) |
| `columns` | object | name -> array of length N, for each column stored dense (below) |
| `sparse` | object | name -> `{default, at, values}`, for each column stored sparse (see Encoding) |
| `tags` | object | `offsets` (N+1 ints) and `values` (ints into `tag_dict`): row i holds `values[offsets[i]:offsets[i+1]]` |
| `health` | object | see Health |
| `ev` | object | earned value per plan as of `as_of` (SPEC 9.3): `viewer.ev.report(corpus, as_of)` as it is, the dict `alr ev --json` prints; see Earned value |
| `project_names` | object, optional | project code -> the name shown beside it (display only; the user config's `[projects]`); absent when no code has a name and in a redacted build |

One row is one **contribution**: one current record (after supersession), in the
engine's order (`finished_at`, then `alr_id`). Synthetic records are left out unless
`include_synthetic`.

## Encoding

A dictionary column holds integers: an index into `dicts[<column>]`, or `-1` for no
value. A reserved-key column is named `rk_<key>` (so `rk_cost_center` is never one of
the `cost_*` basis columns) and holds an index into `reserved_dicts[<key>]`, `-1` for no
value, or `-2` for ambiguous (two or more different values for that key on one record,
as the engine reads them; shown as its own row, never split, as the engine's tag row
`<key>:(ambiguous)` is). Numbers are JSON numbers; `null` is JSON null.
Costs are USD floats, except the share columns (`sh_add_<basis>`, `sh_take_<basis>`), which
are whole nano-dollars (see Shares).

**Dense and sparse columns.** Every column named under Columns is in exactly one of
`columns` and `sparse`. A dense column is an array of N values. A sparse column is
`{"default": D, "at": [i, ...], "values": [v, ...]}` with `at` strictly increasing and
`len(at) == len(values)`: row `i` holds `values[j]` when `i == at[j]`, and `D` for
every other row. A column that is all `null`, or all `0`, has `at: []` and
`values: []` and costs a few bytes. The builder stores a column sparse when at most one
row in five (`builder.SPARSE_RATIO`) differs from its most common value, which becomes
`D`; the rule is the same for every document size. A value's JSON type is part of its
identity (`0` is not `0.0`). Equal values of one type are one value: a `-0.0` among
`0.0`s is not listed in `at` and decodes as `0.0` (no column the builder makes holds
`-0.0`, and JavaScript's `===` treats the two as equal). A reader expands a sparse column once at load (an array of
N copies of `D`, then `values` placed at `at`) and then reads the same arrays as before:
it applies no rule of its own, and this is the whole of the encoding. The text under
Columns describes the column once expanded.

**A reader refuses a malformed column** (nothing silent: nothing is decoded silently wrong). It
refuses the document, and decodes nothing from it, when a column is in both `columns`
and `sparse`; a dense column's length is not N; a sparse column's `at` and `values`
differ in length; an `at` entry is not an integer in `0 .. N-1` (a negative index must
not count from the end); or `at` is not strictly increasing (a repeated row must not let
the later value win). The reference reader (`tests/dashboard_conformance.py`, `dense`)
does exactly these checks.

## Columns

Source column names are the viewer engine's. "Engine" means the function whose result
the column holds unchanged.

| column | type | null rule | source |
|---|---|---|---|
| `day` | dict | never null | `summary.day_of(finished_at, tz)` |
| `agent` | dict | -1 when absent | record `agent_id` |
| `model` | dict | -1 | record `model` |
| `provider` | dict | -1 | record `provider` |
| `harness` | dict | -1 | record `harness` |
| `harness_version` | dict | -1 | record `harness_version` |
| `session` | dict | -1 | record `session_id` |
| `request` | int ordinal (no dictionary) | never null | record `request_id`, numbered 0, 1, 2... in order of first appearance: two rows hold the same number when and only when they are the same request. The id string itself is not in the document (see Request ids) |
| `parent_request` | int ordinal | never null: `-1` no parent, `-2` parent not in this document | record `parent_request_id`, as the `request` ordinal of the parent request: the rows whose `request` equals it are the parent's. `-1` (`builder.NO_PARENT`) when the record names no parent; `-2` (`builder.PARENT_NOT_IN_DOCUMENT`) when it names one that no row of this document holds (not arrived, or left out as synthetic) |
| `task_class` | dict | -1 | record `task_class` |
| `outcome` | dict | -1 | record `outcome` |
| `credential` | dict | -1 | record `credential.label`, else `credential.id` |
| `rk_project`, `rk_task`, `rk_client`, `rk_cost_center`, `rk_work_type` | reserved | -1 none, -2 ambiguous | `resolve.reserved_tags(Corpus.tags[alr_id]).reserved[<key>]` (see Reserved keys) |
| `finished_s` | int | never null | `resolve.instant(finished_at)`, UTC epoch seconds |
| `turn_index` | int | null | record `turn_index` |
| `turns` | int | null | record `turns` |
| `wall_ms` | int | null | record `wall_ms` |
| `grade` | int 1-5 | null when ungraded | `Corpus.latest_grade[request_id]` |
| `partial` | 0/1 | never null | record `cost_is_partial` |
| `synthetic` | 0/1 | never null | record `synthetic` |
| `sub` | 0/1 | never null | 1 when `alr turns` lists the record as `sub` (a child turn): `render.is_sub(corpus, record)`, the function `alr turns` labels with, so the parent lookup holds every current record, a synthetic one included, whatever `include_synthetic` says; else 0. The page counts no turns of a row whose `sub` is 1 |
| `tok_input`, `tok_output`, `tok_cache_read`, `tok_cache_write` | int | 0 | record `tokens`, 0 for a row whose `verdict` is `included` (its tokens are its parent's) |
| `tok_reasoning` | int | 0 | as above; a breakdown of `tok_output`, never added to it |
| `cost_metered`, `cost_api_equivalent`, `cost_unstated` | float | null when no known figure of that basis is booked on the row | sum of `Corpus.bookings[alr_id]` with that `basis` and a known `cost_usd` |
| `bk_metered`, `bk_api_equivalent`, `bk_unstated` | int | 0 | number of bookings of that basis on the row (a null-cost booking counts) |
| `inc_metered`, `inc_api_equivalent`, `inc_unstated` | 0/1 | 0 | 1 when a booking of that basis is unknown, or partial and not corrected |
| `sh_add_metered`, `sh_add_api_equivalent`, `sh_add_unstated` | int, nano-dollars | null unless the engine adds a share of that basis to this row's tag rows; `0` is a share of zero, which the engine still adds | `summary.tag_shares(summary.share_plan(...), record, summary.contribution(...)).added[<basis>]`: the share a `cost_in_parent` child states (`cost_share_usd`) when it counts, as whole nano-dollars (see Shares). Read by a tag row and a reserved key's row only |
| `sh_take_metered`, `sh_take_api_equivalent`, `sh_take_unstated` | int, nano-dollars | null unless the engine takes shares of that basis off this row's tag rows | the same function's `.taken[<basis>]`: the shares of this row's counting children, each as whole nano-dollars, added up; the row is their parent's record that carries the cost (see Shares). Read by a tag row and a reserved key's row only |
| `sh_alloc` | 0/1 | never null | 1 when the row adds a share (a non-null `sh_add_<basis>`) and that share is an allocation, not a measurement: `summary.share_allocation(record)` is not None (the record's `cost_allocation` is set, such as `token-weighted`, SPEC 2.2); else 0 |
| `sh_over` | 0/1 | never null | 1 when the shares taken off this row's cost exceed it by more than `summary.SHARE_TOLERANCE_USD` (1e-9 USD) in any basis: `ev.shares_over(plan, record, contribution)`, which compares the exact decimal sum of the shares with the row's own cost through `summary.shares_exceed`; else 0. Read by a tag row and a reserved key's row only; the page decides nothing for the warning (see Shares) |
| `sh_partial` | 0/1 | never null | 1 when the row adds a share (a non-null `sh_add_<basis>`) and the record is `cost_is_partial`, so the share is a lower bound (SPEC 2.1, 2.2); else 0. Read by a reserved key's row only (see Shares) |
| `verdict` | int | never null | index into `VERDICT_KINDS` = `booked, included, in-parent, for-parent, own, empty, in-reported-session`; `summary.cost_verdict(...).kind` |
| `included` | 0/1 | never null | `summary.contribution(...).included`: tokens and cost are the parent's |
| `unknown` | 0/1 | never null | `.unknown`: the row's own figure is unknown (`unknown_cost_records`) |
| `no_tokens` | 0/1 | never null | `.no_tokens`: unknown, and no tokens to estimate from (`no_token_records`) |
| `in_session` | 0/1 | never null | `.in_session`: unknown, inside a session with a known figure (`inside_reported_session`) |
| `unpriced` | 0/1 | never null | `.unpriced`: would be estimated, but the price book has no rate (`unpriced_records`) |
| `for_parent` | 0/1 | never null | `.for_parent`: estimated in place of a parent's unknown cost (`for_parent_records`) |
| `estimated` | 0/1 | never null | `.estimated`: the row carries an estimate, its own or for a parent (`estimate.records`) |
| `est_cost` | float | null unless `estimated` = 1 | `.estimate_cost` (public list price, never a bill) |
| `est_lower` | 0/1 | never null | `.est_lower`: estimated, and the estimate is a lower bound or the record is partial |
| `local_cost` | float | null unless a local rate prices the row; the column is present only with a local rates file in use, never in a redacted document | `summary.local_rate_figure(...).cost_usd`: the local-rate figure (see Local rates), never a list price and never added to `est_cost` or a basis |
| `local_lower` | 0/1 | never null (where present) | `summary.local_rate_is_lower_bound(...)`: 1 when `local_cost` is a lower bound or the record is partial |
| `local_file` | int | `-1` unless `local_cost` is set (where present) | index into `header.price_book.local_rates`: the file whose entry priced the row |

The 0/1 bucket columns are the engine's own per-record reading
(`summary.contribution`, the function `summary._add` folds into every summary row).
They are not derived from `verdict`: a reader sums them and never re-derives one.
`verdict` is carried for display only. For example, a `for-parent` row with no
estimate has `unpriced` = 1 and `unknown` = 0, and an `empty` or `in-reported-session`
row has `unknown` = 1 and `estimated` = 0; the columns already say so.

`unstated` is the booking with no `cost_basis`. **Bases stay separate:** the three basis columns are
separate and no column adds them; `est_cost` is its own column and is never added to
a reported figure. A row with `verdict = included` books no cost.

Summing columns over any subset of rows, grouped by a dictionary column or a tag,
gives the figures of `alr summary --json --by <dimension>` for the same files (`day`,
`model`, `harness`, `agent`, `tag`, and the reserved keys `project`, `task`, `client`,
`cost_center`, `work_type`), with no rule of its own; a tag row and a reserved key's row also add the
share columns (see Shares), and nothing else does:

| summary figure | plain sum over the rows |
|---|---|
| `records` | count of rows |
| `requests` | count of distinct `request` |
| `tokens.<kind>` | sum of `tok_<kind>` (0 on an included row, so no filter is needed) |
| `reported.<basis>.cost_usd` | sum of non-null `cost_<basis>`; null when every one is null. A tag row or a reserved key's row: plus the non-null `sh_add_<basis>`, minus the non-null `sh_take_<basis>` (nano-dollars), and null only when every `cost_<basis>` and every `sh_add_<basis>` is null |
| `reported.<basis>.records` | sum of `bk_<basis>` (the basis is listed when this is > 0). A tag row or a reserved key's row: plus the count of non-null `sh_add_<basis>` |
| `reported.<basis>.complete` | no row has `inc_<basis>` = 1; a reserved key's row: and no row has `sh_partial` = 1 with a non-null `sh_add_<basis>` |
| `included_in_parent_records` | sum of `included` |
| `unknown_cost_records` | sum of `unknown` |
| `estimate.cost_usd` | sum of non-null `est_cost` |
| `estimate.records` | sum of `estimated` |
| `estimate.lower_bound` | any row has `est_lower` = 1 |
| `estimate.unpriced_records` | sum of `unpriced` |
| `estimate.inside_reported_session` | sum of `in_session` |
| `estimate.for_parent_records` | sum of `for_parent` |
| `estimate.for_parent_cost_usd` | sum of `est_cost` over rows with `for_parent` = 1 |
| `estimate.no_token_records` | sum of `no_tokens` |

The test helper `tests/dashboard_conformance.py` does exactly that, reading no
`verdict` (conformance).

## Local rates

A local rate is the user's own declared rate (`alr prices local add`), read over the
signed price book. It is a VIEW: it prices only a record whose `cost_basis` is `metered`
and that has no reported cost (an estimated row, or one the book cannot price), from an
entry the user declared paid. An `api-equivalent` figure is valued from the signed book and
never gets one, and a model the book does not list keeps its cost unknown unless a local
rate prices a metered record of it. The figure is the engine's (`summary.local_rate_figure`,
what `alr summary` folds), labelled `local rate` on the page as in `alr summary`, and it is
never written into a record, the journal, or any list-price column: `cost_<basis>`,
`est_cost` and every other column hold exactly what they hold without a local rates file.

`header.price_book.local_rates` lists each file in use: `path` (its name alone, never its
directory), `sha256`, `source` (`user` or `repo`), `pricing_version`
(`local-rates:<sha256> (<name>)`) and `entries`; names are one line (`display.clean`). The
three columns and this list are present only when a local rates file is in use, and never in
a redacted document.

Over any subset of rows, `alr summary --json`'s `local_rate` (present when a row has one) is:

| summary figure | plain sum over the rows |
|---|---|
| `local_rate.cost_usd` | sum of non-null `local_cost` |
| `local_rate.records` | count of non-null `local_cost` |
| `local_rate.lower_bound` | any row has `local_lower` = 1 |
| `local_rate.pricing_versions` | the `pricing_version` of each `header.price_book.local_rates` entry a non-null row's `local_file` names, sorted |

`tests/test_dashboard_local_rate.py` checks these against `alr summary --json`.

## Shares

A `cost_in_parent` record (a turn whose cost is reported once, on its session) may state its
share of the parent's cost, `cost_share_usd` (SPEC 2.2). In `alr summary --by tag` and
`alr summary --by project|task|client|cost_center|work_type` (one arithmetic, SPEC 2.3) the engine
reports a counting share on the child's own tag rows, and under the child's own value of each
reserved key, and takes it off the rows of the parent record that carries the cost, per basis,
so the parent keeps the remainder; a share is a breakdown, never added to a total, and no
other dimension sees it. The share columns carry exactly those amounts, so the page's tag and
reserved-key rows equal the engine's:

- `sh_add_<basis>` on a child's row: the share the engine adds to each of the row's tag rows
  and to its row of each reserved key (`summary._add_shares` adds it as a known figure of that
  basis and as one booking of it);
- `sh_take_<basis>` on the carrier's row: the shares the engine takes off each of the row's tag
  rows and its row of each reserved key (`summary._add_shares` subtracts them from the sum only;
  the bookings and completeness are the carrier's own);
- `sh_alloc` on a child's row: 1 when its added share is an allocation (`cost_allocation` set,
  such as `token-weighted`), not a measurement. The page says, for each reserved-key row that
  holds one, that it includes allocated shares;
- `sh_partial` on a child's row: 1 when its added share is a lower bound (the record is
  `cost_is_partial`, SPEC 2.1 and 2.2). A reserved key's row that adds it is incomplete in that
  basis (`reported.<basis>.complete` false in `alr summary --by <key> --json`, '+' in its text,
  `(incomplete)` on the page), as `alr ev` marks the same AC a lower bound; a tag row reads
  it as it always has (it changes no completeness there).

- `sh_over` on the carrier's row: 1 when its shares taken exceed its own cost by more than
  1e-9 USD (`summary.SHARE_TOLERANCE_USD`). The engine decides it on the unrounded values, as
  `alr ev` and `alr summary` do; the page does not compare `sh_take_<basis>` with
  `cost_<basis>` (the rounded nano-dollar columns can differ by more than the tolerance across
  many turns) and only counts the rows that carry the flag.

A carrier whose shares taken exceed its own cost by more than 1e-9 USD leaves a negative
remainder that the engine flags (`remainder.<basis>.negative` in `alr summary --json`), and the
page names the rows that hold one (`sh_over`). A remainder within the tolerance (a harness's
binary-float rounding of a cost) is shown as computed and not flagged. Nothing clamps or rounds
a figure.

**Source.** `summary.tag_shares(plan, record, contribution)` with `plan =
summary.share_plan(corpus, current records)`, the plan `alr summary --by tag` and `--by <key>`
make over the same records (a synthetic parent left out leaves its children's shares out too). Which shares
count, and which parent record carries them, is the engine's rule; the builder only writes the
amounts down.

**Type.** Whole nano-dollars, an integer: the share's double `usd * 1e9` rounded half toward
+infinity (`builder.nano_dollars`, the same rounding the page applies to a cost), and for
`sh_take_<basis>` the sum of each share's nano-dollars, so that over a document every basis's
`sh_add` and `sh_take` add up to the same total (when none is saturated, below): a share moves
money between tag rows and never makes or loses any. A value whose magnitude is above 2^53 - 1 is saturated and listed in
`health.unsafe_integers` (see Unsafe integers); one that is not a finite number is held as it is
(and, like any non-finite figure, `data.js` refuses it). The page adds only a whole number within
2^52 exactly, and says "cannot be added exactly" for any other, as it does for a cost.

**Null rule.** Null when the engine moves nothing of that basis on the row; a counting share of
zero is `0` (the engine still adds it as a booking). The share columns carry no completeness
flag: a share changes no tag row's completeness in the engine; `sh_partial` (above) is the one
flag, and only a reserved key's row reads it.

**Who reads them.** A group of the tag dimension or of a reserved key (`project`, `task`,
`client`, `cost_center`, `work_type`): a tag row, a reserved key's value row (and its `(ambiguous)` and
no-value rows), a cell whose row or column is one of them, the Overview's projects and the
Quality screen's projects. Every other dimension, every period and grand total and the
session drill ignore them: a share is a breakdown of a cost already counted on its parent.
So a reserved key's value row is the engine's row of `alr summary --by <key>` and equally its
tag row `key:value`. The page labels each of these dimensions "split by turn shares" wherever
it shows one, with a note that says how a session's cost is split. Within a period, a child
and its carrier can fall on different days: each period row then holds the share or the
remainder that falls in it, so a reserved key's rows add up to the period's total only when
every child and its carrier are both in it.

## Size target (v0)

For 200,000 records of the repository's synthetic corpus (`tools/measure_dashboard.py`,
`synthetic_corpus`, seed 7; 25 agents, 5 models, 30 projects, 10,001 sessions, 200,000
distinct requests, 5% unknown cost), the data document as compact JSON (`separators=(",",":")`)
must be at most:

- **6,000,000 bytes gzip** (the transfer size), and
- **23,000,000 bytes raw** (what the page parses).

Measured when set: about 5.37 million gzip (gzip varies by a few bytes between runs) and 20,488,261 raw, so each limit holds about 12%
headroom; with the `parent_request` column (all `-1` here, so sparse) the raw size is
20,488,313, 52 bytes more. Version 2's six share columns are all null on this corpus (it has no
parent links), so they are sparse and add 343 bytes raw, worked out from their encoding and not
re-measured: 20,488,656. Before the request ordinal and the sparse encoding the same
corpus gave 9,666,699 gzip and 42,352,122 raw.

**This target is a regression ceiling on the synthetic corpus, not an estimate for real
data.** The corpus leaves these fields empty, so their columns are sparse and cost almost
nothing here: `turn_index`, `turns`, `wall_ms`, `harness_version`, `task_class`,
`credential`, `parent_request_id` (so `parent_request` is all `-1`), grades,
`tokens.reasoning`, `cost_is_partial`, `synthetic`, the `client` and `cost_center`
reserved keys, and amendments (no cost corrections and no tag events); it is built with no
price book, so `est_cost` is all null. A real corpus that fills them gives a larger
document, and a render budget must not take these figures as the real-world size. A document that grows past either limit is a
change to this contract, not a drift. `ALR_MEASURE_200K=1` runs the test that fails
above them (`tests/test_dashboard_data.py::test_the_200k_document_is_within_the_size_target`);
the default suite checks only that this section and the tool state the same numbers.
In a default run (CI's included) that test is skipped, and the run's summary shows only
a skip count; `python -m pytest tests -rs` prints the skip reason, which names the
variable.

There is **no first-render time target** in this version: it needs the front end. The
inputs a render budget will need, measured on the same corpus and document:

| input | measured |
|---|---|
| rows | 200,000 |
| columns | 47 (20 dense, 27 sparse); in version 2, 53 (the six share columns sparse) |
| raw / gzip | 20.5 MB / 5.4 MB |
| largest part | the tag index (`tags`) 3.1 MB raw; the widest dense column `finished_s` 2.2 MB |
| dictionaries | 10,001 sessions (130 KB), 133 distinct tags, 25 agents; all others under 2 KB |
| sparse columns | 27, 0.34 MB in all |
| peak memory of the builder | about 1.1 GB (not the page's) |
| builder wall time | 29-32 s on the build host, of which the engine's `load()` is 18-23 s |

The page's own parse and expand time, and its memory for 47 columns of 200,000
values, are the numbers a render budget still needs, and only the front end can
measure them. The engine's `load()` speed is a build-side cost, outside this contract.

## Request ids

Version 1 carries no request id string. The dashboard v0 shows none, and what it needs
of the request the ordinals supply:

- **Row key.** A row is identified by its row index: its position in the engine's
  order. Session and `turn_index` are **not** a row key: `turn_index` is null on
  session records, on records from harnesses that do not number turns and on subagent
  children, and one (session, `turn_index`) pair can be held by several rows.
- **Request key.** `request` is a request key, not a row key. The engine allows a
  request several current records, so several rows of one request share its `request`
  ordinal, and such ties are normal. A reader that needs one row names it by its row
  index. (In this repository's record fixtures each request happens to have one current
  record; that is an observation about those files, not a property of the encoding.)
- **Nesting** (the session drill's subagent records under their parent): a row's
  `parent_request` is its parent request's `request` ordinal, so a child is nested by
  numbers alone; the sentinels say when there is no parent, or one outside the document.
- **`requests`** (a count of distinct requests): the `request` ordinal supplies it
  exactly.

An ordinal is local to its document: two documents number the same request differently. Request ids are random and do not compress (about 8 MB
of the 200,000-record document before this change, a fifth of it), so carrying them for
a screen that does not show them is not paid for. A later version that shows request or
record ids adds them as a separate table the page loads on demand, not as a column here.

## Unsafe integers

A JavaScript number holds an integer exactly only up to 2^53 - 1 (9007199254740991,
`builder.MAX_SAFE_INTEGER`). A reader sums `tok_*` as numbers, so a token count above that
would be summed wrong without a word (nothing silent), and `turns`, `wall_ms` and `turn_index` are
shown as they are. The builder therefore never emits an integer a record supplies above it:
the guard covers every such column, `tok_<kind>`, `turns`, `wall_ms` and `turn_index`
(`builder.SUPPLIED_INTEGER_FIELDS` and the token columns), and the share columns
`sh_add_<basis>` and `sh_take_<basis>`, whose nano-dollars come from a figure a record supplies
(every other integer column is a 0/1 flag, a dictionary index, an ordinal or a count the
builder itself makes, none of which can reach the limit). For a share column `value` is the
true count of nano-dollars. A value whose magnitude is above 2^53 - 1 is **saturated** to
9007199254740991 in its column (negative: -9007199254740991), and the record is named in
`health.unsafe_integers`, a list of `{row, column, alr_id, request_id, value}` where `value`
is the true count as a decimal **string** (never a number, which would lose it again).
`health.counts.unsafe_integers` is the length of that list; the page shows both. A document
with `unsafe_integers` > 0 does not conform to `alr summary --json` for a `tok_*` figure
(the engine prints the true count), and says so; conformance is claimed only for
`unsafe_integers` = 0. A count of exactly 2^53 - 1 is safe and is not listed. Only the
values are checked: a sum of many safe values passing 2^53 - 1 needs 9 quadrillion tokens
in one view and is not guarded.

## Reserved keys

The fields `rk_project`, `rk_task`, `rk_client`, `rk_cost_center`, `rk_work_type`, `reserved_dicts`,
`tag_dict` (with `tags`) and the health counts `rows_without_project` and
`rows_ambiguous_<key>` are the viewer engine's reading of a record's effective tags, and
the builder holds no reserved-key rule of its own: each `rk_<key>` is
`resolve.reserved_tags(...).reserved[<key>]` (SPEC 2.3), and the tag index holds the
rows the engine books the record in by tag, `summary.keys_for(record, "tag", ...)`. So:

- a tag `key:value` is split at the first `:`; `key` must be one of `project`, `task`,
  `client`, `cost_center`, `work_type`;
- two or more different values for one key on one record are ambiguous (`-2`); the
  record is never allocated to either value, and the tag index holds it once under
  `<key>:(ambiguous)` instead of each value's tag, exactly as `alr summary --by tag`
  books it (no tag can spell that entry: the tag pattern has no parentheses);
- an empty value (`project:`) is the value `""` (the engine's reading: its
  `required_tags` check counts the key as carried), held in `reserved_dicts` as `""`;
  beside a non-empty value it is a second value, so ambiguous;
- a bare key with no `:` (`project`) is a free tag only, never a reserved value;
- keys and values are case-sensitive: `Project:p1` is not a reserved tag, and
  `project:P1` with `project:p1` is ambiguous;
- the same value twice (`project:p1` on the record and again from a tag event) is
  one value, not ambiguous.

An ambiguous required key still satisfies `required_tags` in the engine and is reported
separately; the dashboard carries no required-key policy (see Not in version 1), and its
`rows_ambiguous_<key>` counts are the engine's ambiguous records for that key.

## Conformance coverage

Conformance is a suite, `tests/test_dashboard_conformance_suite.py`. For every input set and
every configuration (each `--tz`, with and without a price book, with and without
`--include-synthetic`) the figures the page reads from `data.js` equal
`alr summary --json` for the same files: per dimension (`day`, `model`, `harness`,
`agent`, `tag`, and the reserved keys `project`, `task`, `client`, `cost_center`, `work_type`, each
equal to `alr summary --by <key>`, its `(ambiguous)` row and its `(none)` row included (the
page names the latter `(untagged)`); and, as a second check, each value against the tag row
`key:value` and its ambiguous records against the tag row `key:(ambiguous)`, shares read on
both, since a reserved key moves the shares as the tag rows do (see Shares))
and per basis, counts included. With node present the
page's own code is run too and its totals compared. A failure names the set, the
dimension, the key and, for a reported figure, the basis.

The sets (`tests/dashboard_sets.py`): each emitter fixture alone and all together;
seeded random corpora; the repository's synthetic corpus; the turn-shares shape (a
session record and its turn records, with `cost_in_parent` and `included_in_parent`
children and an interrupted partial turn); the cost shares, each case of the engine's; tagged
`included_in_parent` children in the same tag rows as a share (they move none); a partial /
unknown / synthetic mix; a synthetic exported multi-agent ledger; and the OpenALR spec's own
examples.

**The exported multi-agent ledger** is one ALR file holding the records of several agents
that share one ledger. It is generated by a test helper (`dashboard_sets.ledger_export_docs`,
fixed seed): the fields the emitter writes on such a record, five agents, four harnesses,
several models and providers, sessions, project / effort / client tags, a mix of bases,
unknown and partial figures, cost corrections, retries that supersede their predecessors,
parent links with each `parent_inclusion`, grades, and tag events (an add, a remove, and
one for a request nobody holds). `tests/test_dashboard_ledger_export.py` pins that it holds
each of these. It is run whole and split across two files.

**The spec's examples** are vendored unedited in `tests/fixtures/openalr_examples/`,
copied from the OpenALR spec repository, `examples/<name>`, at
commit 867991a77 (`SOURCE.json` names every file's path and sha256; the suite pins the
same sha256 list, so a changed or missing file fails). All twenty-two example files of that
commit are vendored; its README is not. They are multi-line JSON, which the loader does not
read, so the tests write each out as JSON Lines in a temporary directory; the vendored
files are never edited.

## Header

`header`: `data_version`; `generated_at` (local time, ISO 8601); `engine_version` (the
installed `alr-emit` version, `"unknown"` if not installed); `inputs` (one entry per
file read: `path`, `sha256`, `bytes`; both null for a file that could not be read);
`price_book` (`version`, `format` (the book's schema; the bundled book's is `alr-prices/0.3`), `as_of`,
`published_at`, `origin`, `models`, `label`, `sha256` (of the exact bytes the book was read
from; null for a book made in code), `signing_key_kind` (`built_in`, `organization`,
`unsigned` for a `--price-book` file, or `not_verified`, as `alr prices show` names them),
`signing_key_id` (the id `alr prices show` prints, a hash of the public key, never the key;
null when unsigned or not verified), `signing_key_name` (an organization key's configured
name; only then, and never in a redacted document), and `local_rates` only with a local
rates file in use, see Local rates); `tz`;
`include_synthetic`; `redact`; `redact_key` (only in a redacted document: `"per-build"` or
`"supplied"`, never the key); `rows`; `schemas` (document schemas the engine reads).

`build_data` gives each path as it was given. `alr dashboard --out` writes every file
path the document names (each input's `path`, the price book's `origin`, and each
problem's `source` and wording) under the user's home directory as `~` and the rest
(`~/.alr-emit/records.jsonl`; on Windows `~\.alr-emit\records.jsonl`), so the page never
shows the home directory; a path outside the home is written as it is. A redacted
document is written as before: its paths are tokens.

## Redaction

`build_data(..., redact=True)` / `alr dashboard --redact` (`dashboard/redact.py`) returns
the same document with every string that could name a person, a project, a machine or a
file replaced by a **token** `<kind>_<hex>`: an HMAC-SHA-256 of the string under a key,
cut to 12 hex digits (longer only if two different strings would otherwise share one).
Only strings change. Every number, every column, every dictionary index, `tags`, `sparse`
and every health count is exactly the plain document's, so the redacted document sums to
the same figures (the conformance suite runs it, comparing groups by token).

**Replaced:** the `agent`, `session`, `task_class` and `credential` dictionaries; every
`tag_dict` entry's value, every `reserved_dicts` value, every free tag (no `:`), and the
key of a tag whose key is not the engine's own; `model`, `provider`, `harness`,
`harness_version` and `outcome` entries that are not plain names (see below); the input
paths and their `sha256`; a supplied price book's `origin`; and, in `health`, every
`alr_id`, `request_id`, `correction_id` and `tag_id`, every `untagged_sessions` session
id, every tag, every schema name that is
not an `alr-<kind>/<n>.<n>` one, and each problem's `source` and `reason`; and, in `ev`,
each plan's `project`, each `no_plan` entry's `project` and every `task` (as the same reserved-value tokens `reserved_dicts`
holds, keyed by `project` and `task`), every `by_tag` `value` (the same tokens, keyed by
its key), every `issued_by` and `accepted_by`, and every
`ac_straddling_corrections.request_ids` entry (the `req` token `health` gives a request
id; the list re-sorted by token).
A problem's `reason` is kept only when it is one of the engine's fixed wordings (a
tag the schema rejects shows as `tag <redacted> does not match the schema pattern`,
file names inside a repeated-id wording become tokens); any other wording, and any
`source` that is neither a known input file nor `alr_id <id>`, is shown as `withheld by
--redact`. Unknown cases are withheld, never shown.

**Readable:** `day`; the tag keys `project`, `task`, `client`, `cost_center`, `work_type`, `effort` and
`phase`; the engine's fixed wording, the tag entry `<key>:(ambiguous)` and the empty
reserved value `""` among them; the `bundled` price book origin; and a `model`,
`provider`, `harness`, `harness_version` or `outcome` value that matches
`[A-Za-z0-9][A-Za-z0-9._+:-]{0,63}` and does not look like a token. The page is
meaningless without those, and a public product name is not a person. The cost is that a
model name that is itself identifying (a private fine-tune named for its owner) stays
readable; a value with a path separator, a space, an `@` or a quote is hashed. A value
shaped like a token is hashed too, so no readable value can pose as a token. So is a value
that contains a token-shaped run anywhere (`<kind>_` and 12 or more hex digits, inside a
longer name too), so no readable value can carry a token either.

**Tokens and keys.** The same string is the same token within one build, per kind (an
agent and a session of the same text differ; a reserved value and the same value inside
`tag_dict` agree, because both are keyed by tag key and value). By default the key is
random per build and discarded: tokens are **not** comparable between builds, and a short
value such as a project code cannot be recovered by hashing a list of guesses, which is
the safer default for a published demo. A caller who needs the same tokens in every build
supplies the key (`redact_key=bytes`, `--redact-key-file FILE`: the file's exact bytes,
refused when shorter than 16 bytes); this is opt-in because whoever holds the key can test
guesses. **Use random bytes**, for example 32 bytes from `/dev/urandom`: a short or
human-chosen key can itself be found by anyone who knows one plain value (their own agent
id, say), and with it every short value can be reversed. The key is never written to the
output.

Not redacted, by design: `generated_at`, `engine_version`, the price book's date and
label, the price book's name (its `format`, `sha256`, `signing_key_kind` and
`signing_key_id`, never an organization key's `signing_key_name`), `tz`, row counts, input byte sizes, timestamps in `finished_s`, the dates and
instants in `ev` (`as_of`, `issued_at`, `accepted_at`, `planned_start`, `planned_finish`),
and the figures.
A redacted dashboard hides who and what; it does not hide when or how much.

## Health (nothing silent)

Nothing the engine reports is dropped. `health.counts` holds an integer for each of:
`records_read`, `records_current`, `records_superseded`, `synthetic_left_out`,
`grades`, `cost_corrections`, `tag_events`, `problems`, `other_schema_documents`,
`plans`, `acceptances`, `invalid_plans_and_acceptances` (plan and acceptance documents
read beside the records: never records and never `problems`; `alr check` lists them),
`ignored_supersedes_links`, `ambiguous_cost_corrections`, `ignored_cost_corrections`,
`unmatched_tag_events`, `rows`, `unsafe_integers`, `rows_unknown_cost`, `rows_unpriced`,
`rows_included_in_parent`, `rows_cost_is_partial`, `rows_unstated_basis`,
`rows_without_project` (no `project` value; not the engine's `(untagged)`, which means no tags at all), `rows_ungraded`, `rows_without_session`, and
`rows_ambiguous_<key>` for each reserved key.

The lists carry the detail: `problems` (`source`, `reason`: invalid lines, schema
failures, repeated `alr_id`s whose copies differ, unreadable files; exact copies are
read as one record and are not a problem), `other_schemas` (schema -> count;
plans and acceptances, `alr-plan/0.1` and `alr-acceptance/0.1`, are read beside the
records and are not counted here; their counts are the three above),
`ignored_supersedes_links`, `ambiguous_cost_corrections`, `ignored_cost_corrections`,
`unmatched_tag_events` (`tag_id`, `request_id`, `alr_id`, `tag`, `action`, `reason`), `unsafe_integers` (see Unsafe integers).
`session_events` is a note: the engine reads no session events yet, so metering gaps
are not reported.

`health.spend` is the dollars at stake for the items a health screen orders by spend,
each **per basis** and never summed across bases. A basis is `metered`,
`api-equivalent` or `unstated`. Each figure folds the engine's own per-row columns
the way `summary._add` folds `Row.reported`: `cost_<basis>` (the known dollars),
`bk_<basis>` (how many bookings of that basis the row holds) and `inc_<basis>` (1 when
the engine's figure of that basis is incomplete). Those columns are
`summary.contribution(...).reported`. A basis with no booking on the item is absent;
one the engine marks incomplete is `{cost_usd, complete: false}` with `cost_usd` the
sum of the known figures (or `null` when none is known). A child whose cost sits
inside its parent holds no booking of its own in those columns and adds nothing here.
An uncorrected `cost_is_partial` figure is incomplete, because the engine's column
says so.

- `spend.untagged`: current rows with no `project` value (the same rows
  `rows_without_project` counts).
- `spend.cost_is_partial`: current rows with `cost_is_partial` (the same rows
  `rows_cost_is_partial` counts). A correction that replaces the figure does not clear
  the flag; the dollars are the booked figure.
- `spend.unknown_cost`: current rows the engine counts as an unknown cost (the same rows
  `rows_unknown_cost` counts). Such a row books no known dollar, so each basis it books
  is `cost_usd: null`.
- `spend.unknown_basis`: current rows booked on the unstated basis (the same rows
  `rows_unstated_basis` counts).
- `spend.ambiguous_reserved`: per reserved key, the current rows the engine books on
  the `<key>:(ambiguous)` tag row (the same rows `rows_ambiguous_<key>` counts). Its
  dollars fold each record's own reported figures and leave out shares moved by the
  tag row.

`health.untagged_sessions` is the sessions contributing to `spend.untagged`, at most
ten, ordered by spend at stake (the known dollars, used only to order) and then by
the session id (a row that names no session sorts first). Each entry is `session` (the session id, or `null` for the rows that
name no session), `session_index` (the index into `dicts.session`, or `-1`), `records`
and `by_basis` (the same shape as one `spend` item). A redacted document tokens
`session` the way it tokens the session dictionary.

`health.required_tags` is the configured `required_tags` list, in config order (`[]` when
none is configured or the config cannot be read). It is read by the viewer's own function
(`alr_emit.viewer.cli._required_tags`, the one `alr check` uses; `build_data(...,
required_tags=)` overrides it for a caller that already holds the list), so the dashboard
and `alr check` agree record for record.

`health.required_tags_missing` is a list, in config order, with one entry for each
configured key that at least one current record lacks (a key no record lacks has no
entry): `{key, records, by_basis}`. `records` is the number of current rows the engine's
`Corpus.missing_required` lists for the key. `alr check --json` lists the same records
under `required_tags_missing[].alr_ids`, but it always counts synthetic records, while
the document follows `--include-synthetic`: the two match when synthetic records are
included, and otherwise the document holds only its non-synthetic rows. `by_basis` is the
same shape as one `spend` item, folded from exactly those rows and never summed across
bases. A key that holds two values on a record counts as carried (Reserved keys), as in
the engine. A required key is a configuration string, not a record value: a redacted
document keeps `required_tags` and each `key` as they are.

## Earned value

`ev` is `alr_emit.viewer.ev.report(corpus, as_of)` unchanged: the one earned-value
computation (SPEC 9.3), which `alr ev --json` prints too, so every figure in `ev` equals
`alr ev --json --as-of <as_of>` for the same files (the conformance suite checks it set by
set). `as_of` defaults to the build's one clock reading, the header's `generated_at` (to
the second). It reads the engine's own plans and
acceptances (an invalid one is left out exactly as `health.counts.invalid_plans_and_acceptances`
counts it; a key in conflict is missing), its current records with synthetic ones always
left out (SPEC 2.1, whatever `include_synthetic` says), each record's figures per basis from
`summary.contribution`, and its project and task from `resolve.reserved_tags`.
Turn shares split a session (SPEC 2.2, 2.3, 9.3 item 3), as `alr summary --by project` and
`--by task` split it: a `cost_in_parent` turn's `cost_share_usd` is spend of the turn's own
project and task, and the session record's figure is its effective cost minus its turns'
shares, so the session's own task holds the remainder. The shares are `summary.share_plan`
over the records held as of `as_of` (a share moves only once its session record is held); a
share counts only in the basis its session holds; a session from an older emitter (no turn
records, or turns with no share) is booked whole.
A record superseded by one emitted after `as_of` counts in neither as of `as_of` (the
current records of the final set, SPEC 9.3 item 3, read literally), so the AC at a past
`as_of` can read lower than the spend recorded by then.

**Numbers.** Every money figure is an exact decimal string (`"4.10"`, never a float). A
ratio (`cpi`, `spi`, `leverage`) and a planned value inside a task's span are rounded
half-even to `places` (6) decimal places. A ratio over a zero divisor is `"undefined"`; a
plan-level `pv` and `spi` that SPEC 9.3 item 4 withholds are `"unavailable"`; a task whose
baseline states no human effort has `leverage` `"no_human_effort"`. A spend is an object
of `cost_usd`, `lower_bound` and `records` (the records booked): `lower_bound` is true when a null cost is among its
records (SPEC 9.3 item 3) or an uncorrected `cost_is_partial` figure is (a partial figure is
a lower bound, SPEC 2.1; the engine's own `complete` flag decides both), and a ratio over it carries `cpi_upper_bound` or
`leverage_upper_bound`. A spend that holds turn shares may also hold, each only when it
applies: `share_allocation`, an object from an allocation method to the count of allocated
shares in it (a share whose `cost_allocation` is set is an allocation, not a measurement,
SPEC 2.2); the method is `price-weighted` or `token-weighted` when the record says so and `other` for any other
value, so no record text becomes a key; and `over_share_sessions`, the count of sessions
whose turns' shares exceed the session's own cost and whose negative remainder is in it
(never clamped). A partial turn's share makes its spend a lower bound.

**Shape.** `ev_version` (1), `as_of` (RFC 3339, UTC), `places`, `plans`,
`ambiguous_project_spend` (records with two `project:` values, in no plan; the empty
value is one of them, so `project:` together with `project:X` is ambiguous, never X's and
never no-project spend) and
`unplanned_spend` (records with no `project:` tag, or an empty value `project:`, which
names no project), each of the last two per basis
(`metered`, `api-equivalent`, `unstated`; a basis with no record is absent; never summed),
and `no_plan`: no plan on record, one entry per project value with current spend or
acceptances as of `as_of` and no plan in force (none held, or none issued yet), sorted by
project, each `project`, `spend` (per basis, the same shape, never summed, with its
`lower_bound` flags) and `acceptances` (how many acceptances, held without a conflict as of
`as_of`, name the project).
One `plans` entry per (`project`, `cost_basis`): a project budgeted in both bases has two
entries, and no field adds them. An entry holds `project`, `cost_basis`, `versions_held`,
`versions_missing` (`[first, last]` intervals), `versions_in_conflict` and `status`:
`not_issued` (no version in force as of `as_of`; every other field is null) or
`in_force`, with `plan_version`, `issued_at`, `issued_by`, `bac`, `ev`, `ac` (a spend in
the plan's basis), `ac_unstated_basis` (beside the AC, never in it),
`ac_straddling_corrections` (`count` and `request_ids`, sorted: the request-scoped
corrections in the plan's basis issued after `as_of` whose targets are records emitted on
both sides of `as_of`; such a correction is one figure booked on its latest target, so as
of `as_of` each of its records at or before `as_of` counts as a record of unknown cost, and
`ac`, the task or split spend it lands in, and every ratio over them are marked as bounds;
a correction in the unstated basis marks `ac_unstated_basis` the same way), `ac_split`
(`unassigned`, `ambiguous`, and `unplanned`: one spend per task value no task of the
version in force holds, with `dropped`, the version and `change` of its drop, or null),
`pv`, `cpi`, `cpi_upper_bound`, `spi`, `tasks` (in the plan's order: `task`,
`budget_usd`, `planned_start`, `planned_finish`, `pv` or null, `accepted`, `acceptance`
(the deciding one: `seq`, `accepted_at`, `accepted_by`, `withdrawn`, `grade`; or null) and
`ac`), `unplanned_acceptances` (`task`, `accepted`, `acceptance`), `first_plan`
(`available`, `bac`, `ev` and `cpi` at version 1's budgets, `cpi_upper_bound`, and
`moved`: `task`, `budget_v1`, `budget_in_force` and `changes`, each `plan_version`,
`change`, `dropped`) and `worth` (`tasks`: each accepted task that carries a
`human_baseline`, with `baseline_usd`, `baseline_method`, `estimate`, `no_human_effort`,
`ac`, `leverage`, `leverage_upper_bound`; and the plan's `baseline_usd`, `ac`,
`leverage`, `leverage_upper_bound`, `baseline_methods`, `estimate`), and `by_tag`:
planned budget beside actual cost per planned value, one list each for `client`,
`cost_center` and `work_type`, one row per value with `value` (the task's own planned
value; for `client` and `cost_center`, without one, its project's from the project list
`alr-projects.csv`; null for the tasks with no planned value, which come last), `tasks`
(how many tasks are planned with it), `budget_usd` (their budgets in the version in
force) and `ac` (a spend: those tasks' AC, joined by their `task:` tag, in the plan's
basis; each basis its own plan, never added). It is additive: every other key holds what
it held, and no column changes.

`ev` holds no free text: no plan or acceptance `reason`, no `evidence`, no
`baseline_note` and no role. A redacted document tokens its project, task and principal
strings and each `by_tag` value (see Redaction) and re-sorts `plans`, `no_plan`,
`ac_split.unplanned`, `unplanned_acceptances` and each `by_tag` list by their tokens; every
figure, date and fixed word stays.

## Not in version 1

Per-row `alr_id` and request id strings (see Request ids), superseded-record lineage, required-key policy, project names,
session events: later versions. Plans and acceptances are read only for `ev`.
