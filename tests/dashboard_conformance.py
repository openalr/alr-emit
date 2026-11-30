"""Conformance helper: the dashboard's columnar rows sum to ``alr summary --json``.

``assert_conforms(paths)`` builds the data document for ``paths`` and, for
every summary dimension, groups the rows the way a front end would (sums
only; no resolution) and requires equality with the engine's own summary
for the same files, per dimension and per basis.
"""

from __future__ import annotations

import io
import json

import pytest

from alr_emit.dashboard import build_data
from alr_emit.dashboard.builder import (
    AMBIGUOUS,
    BASIS_COLUMNS,
    NULL,
    RESERVED_KEYS,
    RESERVED_PREFIX,
    VERDICT_KINDS,
)
from alr_emit.record import TOKEN_KEYS
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import load as load_corpus
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.summary import (
    AMBIGUOUS_VALUE,
    DIMENSIONS,
    NONE,
    UNTAGGED,
    contribution,
    keys_for,
    reported_sessions,
    share_plan,
    tag_shares,
)

SUMMARY_DIMENSIONS = ("day", "model", "harness", "agent", "tag", "project", "task", "client", "cost_center",
                      "work_type")


class MalformedDocument(ValueError):
    """The document breaks the encoding's invariants: a reader refuses it."""


def dense(doc) -> dict[str, list]:
    """The reader's one expansion: every column as a full list of ``rows`` values.

    A dense column is taken as it is; a sparse column (``doc["sparse"]``) is its
    ``default`` repeated, with ``values`` put at ``at``. Nothing else is done. A
    column that breaks the encoding is refused (``MalformedDocument``), never
    decoded: in two places, a dense column not of length N, ``at`` and ``values``
    of different lengths, an ``at`` entry that is not an integer in ``0..N-1``,
    or ``at`` not strictly increasing. A document of the wrong JSON shape is
    refused the same way: ``rows`` not a non-negative integer, a dense column
    that is not a list, a sparse column without ``default``, ``at`` or ``values``.
    """
    n = doc["rows"]
    if type(n) is not int or n < 0:
        raise MalformedDocument(f"rows {n!r} is not a non-negative integer")
    out = {}
    for name, col in doc["columns"].items():
        if not isinstance(col, list):
            raise MalformedDocument(f"{name}: dense column is a {type(col).__name__}, not a list")
        if len(col) != n:
            raise MalformedDocument(f"{name}: dense column of length {len(col)}, not {n}")
        out[name] = list(col)
    for name, sp in doc["sparse"].items():
        if name in out:
            raise MalformedDocument(f"{name}: in both columns and sparse")
        missing = [key for key in ("default", "at", "values") if key not in sp]
        if missing:
            raise MalformedDocument(f"{name}: sparse column without {', '.join(missing)}")
        at, values = sp["at"], sp["values"]
        if len(at) != len(values):
            raise MalformedDocument(f"{name}: {len(at)} at entries, {len(values)} values")
        previous = -1
        for i in at:
            if type(i) is not int or not 0 <= i < n:
                raise MalformedDocument(f"{name}: at entry {i!r} is not a row in 0..{n - 1}")
            if i <= previous:
                raise MalformedDocument(f"{name}: at is not strictly increasing ({previous}, {i})")
            previous = i
        col = [sp["default"]] * n
        for i, v in zip(at, values, strict=True):
            col[i] = v
        out[name] = col
    return out


def view(doc) -> dict:
    """``doc`` with every column dense, for code that indexes ``columns[name][i]``."""
    return {**doc, "columns": dense(doc)}


def engine_summary(paths, by, tz="local", include_synthetic=False, price_book=None) -> dict:
    argv = ["summary", "--by", by, "--json", "--tz", tz, *map(str, paths)]
    if include_synthetic:
        argv.append("--include-synthetic")
    if price_book:
        argv += ["--price-book", str(price_book)]
    out = io.StringIO()
    assert cli.main(argv, out=out) == 0
    return json.loads(out.getvalue())


def _value(doc, column, i):
    idx = doc["columns"][column][i]
    return None if idx == NULL else doc["dicts"][column][idx]


def _plain(keymap):
    return keymap if keymap is not None else (lambda by, key: key)


def _keys(doc, by, i):
    if by == "day":
        return [_value(doc, "day", i)]
    column = {"model": "model", "harness": "harness", "agent": "agent"}.get(by)
    if column:
        return [_value(doc, column, i) or NONE]
    if by in RESERVED_KEYS:
        # the reserved column as it is: a value's index, -2 ambiguous, -1 no value
        code = doc["columns"][RESERVED_PREFIX + by][i]
        if code == AMBIGUOUS:
            return [AMBIGUOUS_VALUE]
        return [NONE] if code == NULL else [doc["reserved_dicts"][by][code]]
    tags = doc["tags"]
    held = [doc["tag_dict"][t] for t in tags["values"][tags["offsets"][i]:tags["offsets"][i + 1]]]
    return list(dict.fromkeys(held)) or [UNTAGGED]


def _new():
    return {"records": 0, "requests": set(), "tokens": {k: 0 for k in TOKEN_KEYS},
            "reported": {}, "unknown": 0, "est": 0.0, "est_n": 0, "lower": False,
            "unpriced": 0, "in_session": 0, "included": 0, "fp_n": 0, "fp": 0.0, "empty": 0}


def _add(acc, doc, i):
    """Sums only: no verdict is read and no bucket is derived (one engine)."""
    c = doc["columns"]
    acc["records"] += 1
    acc["requests"].add(c["request"][i])
    for k in TOKEN_KEYS:
        acc["tokens"][k] += c["tok_" + k][i]
    for basis, name in BASIS_COLUMNS:
        if not c["bk_" + name][i]:
            # No booking of this basis: the row's cost columns of it are not read, unless the
            # engine moved a share of it on the row. Then they must be empty too: a share lives in
            # the share columns only, never in a cost column of a row that books nothing.
            if c["sh_add_" + name][i] is not None or c["sh_take_" + name][i] is not None:
                assert c["cost_" + name][i] is None and not c["inc_" + name][i], (
                    "a row with a share and no booking of its basis holds a cost of it",
                    name, i, c["cost_" + name][i])
            continue
        fig = acc["reported"].setdefault(basis, {"cost": 0.0, "known": 0, "records": 0,
                                                 "complete": True})
        fig["records"] += c["bk_" + name][i]
        if c["cost_" + name][i] is not None:
            fig["known"] += 1
            fig["cost"] += c["cost_" + name][i]
        if c["inc_" + name][i]:
            fig["complete"] = False
    acc["included"] += c["included"][i]
    acc["unknown"] += c["unknown"][i]
    acc["empty"] += c["no_tokens"][i]
    acc["in_session"] += c["in_session"][i]
    acc["unpriced"] += c["unpriced"][i]
    acc["fp_n"] += c["for_parent"][i]
    acc["est_n"] += c["estimated"][i]
    if c["est_cost"][i] is not None:
        acc["est"] += c["est_cost"][i]
        if c["for_parent"][i]:
            acc["fp"] += c["est_cost"][i]
    if c["est_lower"][i]:
        acc["lower"] = True


def _add_shares(acc, doc, i, reserved=False):
    """A tag row's or a reserved key's row's shares (``sh_add_<basis>``, ``sh_take_<basis>``),
    applied as the engine's ``summary._add_shares`` applies them: an added share is a known figure
    of its basis and a booking of it; a share taken comes off the sum only. No other group reads
    them. ``reserved``: the row is a reserved key's, so a share that is a lower bound
    (``sh_partial``) makes its basis incomplete, as ``alr summary --by <key>`` marks it."""
    c = doc["columns"]
    for basis, name in BASIS_COLUMNS:
        added, taken = c["sh_add_" + name][i], c["sh_take_" + name][i]
        if added is None and taken is None:
            continue
        fig = acc["reported"].setdefault(basis, {"cost": 0.0, "known": 0, "records": 0,
                                                 "complete": True})
        if added is not None:
            fig["records"] += 1
            fig["known"] += 1
            fig["cost"] += added / 1e9
            if reserved and c["sh_partial"][i]:
                fig["complete"] = False
        if taken is not None:
            fig["cost"] -= taken / 1e9


def engine_tag_summary_less_shares(paths, tz="local", include_synthetic=False, price_book=None) -> dict:
    """``alr summary --by tag --json`` with the shares the engine moved on each tag row taken back
    out: the figures a group of exactly those records has in any dimension that is not the tag one.

    The amounts are the engine's own (``summary.share_plan`` and ``summary.tag_shares`` over the
    records it summarizes): a row loses each share it was given (its sum, its booking and its known
    figure) and gets back each share taken off it; a basis no record of the row books stays unlisted.
    """
    summary = engine_summary(paths, "tag", tz, include_synthetic, price_book)
    corpus = load_corpus(list(paths))
    book = load_price_book(price_book)
    records = corpus.current_records(include_synthetic=include_synthetic)
    covered = reported_sessions(corpus, records)
    plan = share_plan(corpus, records)
    names = {None: "unstated", "metered": "metered", "api-equivalent": "api-equivalent"}
    moved: dict[str, dict[str, dict]] = {}
    for record in records:
        mine = contribution(corpus, record, book, covered)
        shares = tag_shares(plan, record, mine)
        for key in keys_for(record, "tag", tz, corpus.tags.get(record["alr_id"])):
            row = moved.setdefault(key, {})
            for basis, part in mine.reported.items():
                entry = row.setdefault(names[basis], {"given": 0.0, "shares": 0, "back": 0.0, "known": 0,
                                                      "bookings": 0})
                entry["known"] += len(part.costs)
                entry["bookings"] += part.records
            for basis, amount in shares.added.items():
                entry = row.setdefault(names[basis], {"given": 0.0, "shares": 0, "back": 0.0, "known": 0,
                                                      "bookings": 0})
                entry["given"] += amount
                entry["shares"] += 1
            for basis, parts in shares.taken.items():
                entry = row.setdefault(names[basis], {"given": 0.0, "shares": 0, "back": 0.0, "known": 0,
                                                      "bookings": 0})
                for amount in parts:
                    entry["back"] += amount
    out = json.loads(json.dumps(summary))
    for row in out["rows"]:
        for name, entry in moved.get(row["key"], {}).items():
            fig = row["reported"].get(name)
            if fig is None:
                continue
            if not entry["bookings"]:
                del row["reported"][name]
                continue
            fig["records"] -= entry["shares"]
            fig["cost_usd"] = (None if not entry["known"] else
                               (fig["cost_usd"] or 0.0) - entry["given"] + entry["back"])
    return out


def _check(acc, expect, where):
    assert acc["records"] == expect["records"], where
    assert len(acc["requests"]) == expect["requests"], where
    assert acc["tokens"] == expect["tokens"], where
    names = {None: "unstated", "metered": "metered", "api-equivalent": "api-equivalent"}
    got = {names[b]: f for b, f in acc["reported"].items()}
    missing = sorted(set(expect["reported"]) - set(got))
    extra = sorted(set(got) - set(expect["reported"]))
    detail = (f"basis mismatch: the document has no figure for basis {missing}; "
              f"the engine has none for basis {extra}")
    assert not missing and not extra, (where, detail)
    for name, fig in got.items():
        want = expect["reported"][name]
        assert fig["records"] == want["records"], (where, name)
        assert fig["complete"] == want["complete"], (where, name)
        if fig["known"]:
            assert fig["cost"] == pytest.approx(want["cost_usd"], rel=1e-9, abs=1e-9), (where, name)
        else:
            assert want["cost_usd"] is None, (where, name)
    assert acc["unknown"] == expect["unknown_cost_records"], where
    assert acc["included"] == expect["included_in_parent_records"], where
    e = expect["estimate"]
    assert acc["est"] == pytest.approx(e["cost_usd"], rel=1e-9, abs=1e-9), where
    assert acc["est_n"] == e["records"], where
    assert acc["lower"] == e["lower_bound"], where
    assert acc["unpriced"] == e["unpriced_records"], where
    assert acc["in_session"] == e["inside_reported_session"], where
    assert acc["fp_n"] == e["for_parent_records"], where
    assert acc["fp"] == pytest.approx(e["for_parent_cost_usd"], rel=1e-9, abs=1e-9), where
    assert acc["empty"] == e["no_token_records"], where


def assert_included_rows_book_nothing(doc) -> None:
    """A row whose verdict is ``included`` carries no tokens and no booking of any basis."""
    c = doc["columns"]
    included = VERDICT_KINDS.index("included")
    for i in range(doc["rows"]):
        if c["verdict"][i] != included:
            continue
        for k in TOKEN_KEYS:
            assert c["tok_" + k][i] == 0, ("included row", i, "tok_" + k)
        for _, name in BASIS_COLUMNS:
            assert c["bk_" + name][i] == 0, ("included row", i, "bk_" + name)
            assert c["cost_" + name][i] is None, ("included row", i, "cost_" + name)
            assert c["inc_" + name][i] == 0, ("included row", i, "inc_" + name)


def _tags_of(doc, i) -> list[str]:
    tags = doc["tags"]
    held = [doc["tag_dict"][t] for t in tags["values"][tags["offsets"][i]:tags["offsets"][i + 1]]]
    return list(dict.fromkeys(held))


def assert_reserved_keys_conform(doc, paths, label, tz="local", include_synthetic=False,
                                 price_book=None, keymap=None) -> int:
    """The second check of the reserved keys: their columns against the TAG rows; return groups.

    The first is ``assert_doc_conforms``: each reserved key equals ``alr summary --by <key>``.
    This one ties it to the tag dimension: the tag row ``key:value`` holds the records of that
    reserved value, and an ambiguous record (two different values of one key) is booked once,
    in the row ``key:(ambiguous)`` (``summary.keys_for``), never in the row of either value. So
    a value's column rows are the records of ``key:value`` and the ambiguous ones those of
    ``key:(ambiguous)``, exactly. A reserved key moves the shares as the tag rows do (one
    arithmetic), so its figures, shares read, are the tag row's as the engine reports it.
    Nothing here knows which rows are ambiguous but the column itself.
    """
    keymap = _plain(keymap)
    expect = engine_summary(paths, "tag", tz, include_synthetic, price_book)
    by_key = {keymap("tag", r["key"]): r for r in expect["rows"]}
    checked = 0
    for key in RESERVED_KEYS:
        column = doc["columns"][RESERVED_PREFIX + key]
        groups: dict[str, dict] = {}
        for i in range(doc["rows"]):
            code = column[i]
            if code >= 0:
                name = f"{key}:{doc['reserved_dicts'][key][code]}"
            elif code == AMBIGUOUS:
                name = keymap("tag", f"{key}:{AMBIGUOUS_VALUE}")
            else:
                continue
            _add(groups.setdefault(name, _new()), doc, i)
            _add_shares(groups[name], doc, i)
        want = {k for k in by_key if k.startswith(key + ":")}
        assert set(groups) == want, (label, "reserved:" + key)
        for name, acc in groups.items():
            _check(acc, by_key[name], (label, "reserved:" + key, name))
            checked += 1
    return checked


def assert_doc_conforms(doc, paths, label="", tz="local", include_synthetic=False,
                        price_book=None, keymap=None) -> int:
    """``doc`` (dense view) equals the engine for every dimension and the reserved keys.

    ``keymap(by, key)`` maps the engine's plain group key to the key the document uses (a
    redacted document names its groups by token); the default is the identity.
    Returns the number of (dimension, key) groups compared. Every failure names
    ``label`` (the input set), the dimension, the key and, for a reported figure, the basis.
    """
    assert_included_rows_book_nothing(doc)
    keymap = _plain(keymap)
    checked = 0
    # named here, not read from the engine, so a reserved key the engine dropped fails here
    assert DIMENSIONS == SUMMARY_DIMENSIONS, DIMENSIONS
    for by in SUMMARY_DIMENSIONS:   # the reserved keys too: each equals ``alr summary --by <key>``
        expect = engine_summary(paths, by, tz, include_synthetic, price_book)
        groups: dict[str, dict] = {}
        total = _new()
        for i in range(doc["rows"]):
            _add(total, doc, i)
            for key in _keys(doc, by, i):
                _add(groups.setdefault(key, _new()), doc, i)
                # a tag row and a reserved key's row read the shares; the total never does
                if by == "tag" or by in RESERVED_KEYS:
                    _add_shares(groups[key], doc, i, reserved=by in RESERVED_KEYS)
        _check(total, expect["total"], (label, by, "total"))
        assert set(groups) == {keymap(by, r["key"]) for r in expect["rows"]}, (label, by)
        for row in expect["rows"]:
            _check(groups[keymap(by, row["key"])], row, (label, by, row["key"]))
            checked += 1
        counts = doc["health"]["counts"]
        assert counts["problems"] == len(expect["problems"]), (label, by, "problems")
        assert counts["unmatched_tag_events"] == expect["unmatched_tag_events"], (label, by)
        assert doc["health"]["other_schemas"] == {
            keymap("schema", k): v for k, v in expect["other_schemas"].items()}, (label, by)
        assert counts["synthetic_left_out"] == expect["synthetic_left_out"], (label, by)
    return checked + assert_reserved_keys_conform(doc, paths, label, tz, include_synthetic,
                                                  price_book, keymap)


def assert_conforms(paths, tz="local", include_synthetic=False, price_book=None) -> dict:
    """Assert every dimension and basis equals the engine's summary; return the document."""
    paths = list(paths)
    built = build_data(paths, price_book=price_book, tz=tz, include_synthetic=include_synthetic)
    assert_doc_conforms(view(built), paths, "", tz, include_synthetic, price_book)
    return built
