# OpenALR versioning policy (pre-1.0)

Every record and amendment event carries an `alr_schema` string that pins
its schema version (e.g. `alr/0.1`, `alr-grade/0.1`, `alr-cost/0.1`).
Consumers select the schema to validate against by this value, never by
guessing or by file location.

While OpenALR is pre-1.0 (`0.x`):

- A MINOR revision (e.g. `alr/0.1` → `alr/0.2`) MAY add new optional
  fields.
- A MINOR revision MUST NOT rename, remove, or re-type any existing
  field, required or optional.
- Any change that would break an existing consumer — renaming, removing,
  or re-typing a field, or changing a required/optional status — MUST
  bump the schema string, even pre-1.0.

Consumers select the applicable schema for a given record or event by
reading its `alr_schema` value, not by assuming a fixed version.

Per §5 of [SPEC.md](SPEC.md), all schemas are open-world:
`additionalProperties` is always `true`, and producers may attach
extension fields at any time without a version bump. Consumers MUST
ignore unknown fields rather than reject the record. Unknown fields are
always legal — this holds at every schema version, not just while pre-1.0.

## Pre-publication amendment of `alr/0.1`

The `alr/0.1` field set was amended once BEFORE its first publication:
the optional `permission_denials` field was removed, and the optional
`cost_basis`, `attempt`, and `supersedes` fields were added, with
supersession made explicit (SPEC §4). In the same amendment the
`alr-cost/0.1` event gained the optional `alr_id` and `cost_basis` fields
and SPEC §3.2.1 defined the effective cost per `cost_basis`. SPEC §2
also tightened two rules for every record and event: each timestamp MUST
be an RFC 3339 `date-time` with an offset, and a record set that repeats
an `alr_id` is invalid. The schema strings stay `alr/0.1` and
`alr-cost/0.1`.
The removal is permitted only because no consumer of `alr/0.1` yet
existed; it is NOT precedent. From first publication on, the rules
above apply without exception — a removal requires a new schema string.
Producers that still want to record a value under a removed name MAY do
so as an extension field (SPEC §5).

## Second pre-publication amendment of `alr/0.1`

The `alr/0.1` field set was amended a second time, still BEFORE its first
publication. The schema strings stay `alr/0.1`; `alr-tag/0.1` is new.
The amendment:

- adds three optional record fields: `turn_index`, `parent_request_id`
  and `parent_inclusion` (SPEC §2.2, §4);
- widens the `tags` item pattern from `^[a-z0-9:_-]{1,128}$` to
  `^[A-Za-z0-9:_.-]{1,128}$` (a loosening: every previously valid tag
  stays valid), and states that tags compare byte-wise and are
  case-sensitive;
- adds the `alr-tag/0.1` amendment event (SPEC §3.3), with its own
  schema, `schema/alr-tag-0.1.schema.json`.

Like the first, this amendment is permitted only because no consumer of
`alr/0.1` yet existed; it is NOT precedent. From first publication on,
the rules above apply without exception: new optional fields, and a
loosened pattern, then need a new minor schema string.

## Third pre-publication amendment of `alr/0.1`

The `alr/0.1` field set is amended a third and LAST time BEFORE its first
publication. The schema strings stay `alr/0.1`, `alr-grade/0.1`,
`alr-cost/0.1` and `alr-tag/0.1`; `alr-session/0.1`, `alr-plan/0.1` and
`alr-acceptance/0.1` are new. The
amendment:

- **A1** adds the optional record field `provider`: the service that
  served and billed the model calls, using the OpenTelemetry
  `gen_ai.provider.name` well-known values where one applies (SPEC §2.2,
  §7);
- **A2** adds the optional record field `turn_index_space`, with the
  value `eager` defined (SPEC §2.2). It replaces the `x_turn_index_space`
  extension field that a pre-publication emitter wrote; consumers MAY
  read that extension field as `turn_index_space`;
- **A3** adds the `alr-session/0.1` session event, with its own schema,
  `schema/alr-session-0.1.schema.json`: session tag state and metering
  gaps, keyed by `(session_id, seq)` (SPEC §3.4);
- **A4** reserves the tag keys `project:`, `task:`, `client:` and
  `cost_center:`, one value per key per record, and makes an
  `alr-tag/0.1` `add` of a reserved-key tag replace the record's prior
  value for that key (SPEC §2.3, §3.3.1). No field is added; a record
  carrying two tags with one reserved key, valid under the earlier text,
  is now invalid. An ambiguous required key (`required_tags`, SPEC
  §2.3) satisfies the requirement, and its ambiguity is reported
  separately, never as a missing key;
- **A5** adds `interrupted` to the record's `outcome` enum (SPEC §2.1);
- **A6** clarifies, without changing any field: the two tag mechanisms
  (SPEC §3.3), `pricing_version` for a published `alr-prices/0.1` price
  book (SPEC §2.2), the projections (SPEC §7, which names
  `openalr/mappings/alr-to-audr.md` as where the informative ALR to AUDR
  mapping is published, informative),
  the currency of money figures (SPEC §2) and transports (SPEC §8);
- **A7** adds the optional record field `credential`, which names the
  billing credential and never carries key material (SPEC §2.4);
- **A8** adds two documents beside the records, each with its own
  schema: `alr-plan/0.1` (`schema/alr-plan-0.1.schema.json`), a
  project's budget in one cost basis, keyed by (`project`, `cost_basis`,
  `plan_version`), with dated tasks, a per-role `human_baseline` and a
  `change` reason on every re-planned task; and `alr-acceptance/0.1`
  (`schema/alr-acceptance-0.1.schema.json`), a task accepted or
  withdrawn, keyed by (`project`, `task`, `seq`). SPEC §9 defines
  earned value on them (0/100 EV, linear PV, CPI and SPI computed by
  consumers and never stored, the human baseline counted only for
  accepted tasks); no record field changes.
- **A9** clarifies, without adding a field or an enum value, the
  `parent_request_id` of a subagent or delegated record: it names the
  `request_id` of the spawning turn, never a bare `session_id` or other
  id that no record carries, and a consumer that cannot resolve it reads
  the child as `separate` and surfaces the link (SPEC §2.2, §4).
- **A10** clarifies, without adding a field or an enum value, that an
  `interrupted` turn whose harness reported no usage still yields a
  record, with `cost_usd: null` and `cost_is_partial: true` and `tokens`
  as a lower bound (SPEC §2.1).
- **A11** clarifies, without adding a field or an enum value, that a
  session with no turns SHOULD yield no session-level record; a producer
  that writes one MUST give it a known zero cost (`cost_usd: 0`, zero
  tokens, `cost_is_partial: false`) and MUST NOT give it a `null` cost
  (SPEC §3.4.2).
- **A12** corrects, without adding a field or an enum value, the
  re-plan rule for `schedule`: a task may go from no `human_baseline`
  and no `baseline_method` (each absent or `null`) to a stated one
  under `schedule`, because a baseline that did not exist cannot move
  money; a change of an existing baseline, or of a `baseline_method`
  the previous version already carried (with or without a baseline), a
  baseline stated where the previous version carried only a
  `baseline_method`, and any `budget_usd` change, still may not (SPEC §9.1.2). The test for `schedule` is that
  no money moved, so a first baseline statement SHOULD carry `schedule`
  whether or not the task's dates moved.
- **A13** clarifies, without adding a field or an enum value, how a
  task states that it has no human effort of its own: `human_baseline:
  []`, formerly invalid, is valid, with baseline value 0, a required
  `baseline_method` and a required non-empty `baseline_note`; omission
  keeps meaning not stated (SPEC §9.1, §9.1.1, §9.3). A publisher
  that redacts free text may replace the required note with a fixed
  vocabulary string, so the note stays non-empty (SPEC §9.4). A plan
  that validated before still validates.
- **A14** ADDS the optional record field `cost_allocation`: a string
  that is non-null when the record's `cost_usd` is its share of a cost
  figure obtained for a larger unit of work, such as a cumulative
  session total split over turns, and that names the allocation method
  (opaque, compared for equality only). Unlike A9 to A13 it adds a
  field. An emitter that never allocates is unaffected, no aggregation
  rule changes, and every record that validated still validates (SPEC
  §2.2), unless it carried its own unprefixed `cost_allocation` member
  (§5 reserves only the `alr_` prefix).
- **A15** clarifies, without adding a field or an enum value, the
  `tokens` members: `input`, `cache_read` and `cache_write` are disjoint
  and additive (`input` excludes cached input tokens), `reasoning` is
  the only breakdown (of `output`) and is never added, and a producer
  whose provider reports an inclusive prompt total MUST subtract the
  cache counts into `input` (SPEC §2.1, §7).
- **A16** clarifies, without adding a field or an enum value, that a
  publisher MAY coarsen every timestamp of a published set to its UTC
  date, keeping the order of instants within each day in the fractional
  seconds, as a rank of one fixed width for the whole set (at least as
  many digits as the largest rank needs) with an exact midnight kept at
  rank 0. Such a set validates, the rules that compare two of its
  timestamps give the same answers on it, an as-of instant is safe at
  midnight UTC, a timestamp difference (such as the elapsed fraction in
  a planned value) is preserved only for `full-date` task dates at a
  midnight as-of, and consumers MUST NOT read a time of day or a
  duration from it (SPEC §6).
- **A17** ADDS the optional record field `cost_share_usd`: a number
  (>= 0) or null, meaningful only on a `cost_in_parent` child, giving
  that child's share of its parent's cost as a breakdown that is NEVER
  added to any total. A producer MUST NOT emit it on any other record,
  and MUST write `cost_usd: null` on a `cost_in_parent` child (was
  SHOULD); a consumer still never adds a number found there and SHOULD
  report it, so no aggregation rule changes, and every record that
  validated still validates except one that already used
  `cost_share_usd` as an extension: holding anything other than a
  number >= 0 or null, or holding a number on a record whose
  `parent_inclusion` is not `cost_in_parent`. `cost_allocation` (A14) also qualifies the
  share on such a child (SPEC §2.2, §4).

**Freeze.** The `alr/0.1` spec freezes on 2026-11-06. After the freeze,
a **defect-only errata window** runs to 2026-12-01: it admits wording
fixes and consumer-semantics fixes found by the first consumers, and no
new fields, events, enum values or schema strings. From 2026-12-01 on,
every change follows the rules above, and a new optional field needs a
new minor schema string (`alr/0.2`).

Like the first two, this amendment is permitted only because no consumer
of `alr/0.1` yet existed; it is NOT precedent.

Mapping documents from ALR to AUDR, OpenTelemetry GenAI and FOCUS were
added under `mappings/` (informative, no spec change).

## Pre-publication reservation of `work_type:`

During the errata window, still BEFORE the first publication of
`alr/0.1`, the tag key `work_type:` is reserved beside the four keys A4
reserved (SPEC §2.3): the kind of work, across tasks (in activity-based
costing terms, the activity), with free-text values and a starter list.
As with A4, a record carries one value per reserved key, and an
`alr-tag/0.1` `add` of a `work_type:` tag replaces the record's prior
value for that key (SPEC §3.3.1). Whether a record must carry it stays
organization policy (`required_tags`). No field, event, enum value or
schema string is added; the one-tag-per-key rule of the `alr/0.1` and
`alr-session/0.1` schemas now names `work_type:` too. A record or session state carrying two
`work_type:` tags, valid under the earlier text, is now invalid.

Like A4, this reservation is permitted only because no consumer of
`alr/0.1` yet existed; it is NOT precedent. After first publication,
reserving a key makes valid records invalid, so it needs a new schema
string.
