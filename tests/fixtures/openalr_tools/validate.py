# Vendored TEST FIXTURE, not part of the alr-emit package.
# Source repository: openalr
# Source path: tools/validate.py
# Source commit: 09dee8ba3873bd258d749715ae441c5a1953fc4b
# Source sha256 (of the bytes after this header): 313e34cb05d0921ca4fb933bba421fd3951b819c10e7e957e33cac0f0dfa3fe4
# Pinned by tests/test_vendored_openalr_tools.py; refresh by re-copying, never by editing.
# --- end of provenance header; the source bytes follow unchanged ---
#!/usr/bin/env python3
"""OpenALR JSONL validator.

Usage: python validate.py FILE [FILE...]

Each FILE is JSONL; every record is validated against the JSON Schema
selected by its ``alr_schema`` value. A record with an unknown or missing
``alr_schema`` is invalid. Blank lines are skipped.

A record whose ``supersedes`` names its own ``alr_id`` is invalid (SPEC
§2.2), so is a session event whose ``prev_seq`` is not below its ``seq``
(SPEC §3.4), so is a record or session state carrying two tags with the
same reserved key (SPEC §2.3), and so is any timestamp that is not an RFC 3339 date-time with an
offset (SPEC §2: ``format: date-time`` is asserted, not annotated). After the per-document pass, a record-set check runs over every
document of every FILE together and flags lineage links that consumers
ignore or refuse (SPEC §2, §4.1, §3.2.1): a repeated ``alr_id``, a
``supersedes`` link that is part of a cycle, a ``supersedes`` link to a record of another ``request_id`` or
``agent_id``, and a cost correction whose ``alr_id`` names a record of
another ``request_id``; and two different session events under one
``(session_id, seq)`` key (SPEC §3.4.1; an identical resend is not
flagged, and a sequence gap is never an error). A plan task that carries ``schedule`` while its budget or existing
baseline moved is flagged ``replan:`` (SPEC §9.1.2). Each flag prints as
``FILE:LINE: lineage: ...`` or ``FILE:LINE: session: ...`` and makes the
exit status non-zero.

Schemas are loaded from the sibling ``../schema/`` directory by default;
override with ``--schema-dir``. No network access: ``$id`` URLs are never
fetched.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import jsonschema

DEFAULT_SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema"


def _load_totals():
    """The sibling reference consumer, which owns the link rules (§4.1)."""
    spec = importlib.util.spec_from_file_location(
        "openalr_totals", Path(__file__).resolve().parent / "totals.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


totals = _load_totals()

# Format ASSERTION for date-time (SPEC §2: RFC 3339 with a mandatory
# offset). Registered here rather than taken from jsonschema's optional
# format dependencies, so the result never depends on what is installed.
FORMAT_CHECKER = jsonschema.FormatChecker(formats=())
FORMAT_CHECKER.checks("date-time")(
    lambda value: not isinstance(value, str) or totals.is_rfc3339(value)
)

SCHEMA_FILES = {
    "alr/0.1": "alr-0.1.schema.json",
    "alr-grade/0.1": "alr-grade-0.1.schema.json",
    "alr-cost/0.1": "alr-cost-0.1.schema.json",
    "alr-tag/0.1": "alr-tag-0.1.schema.json",
    "alr-session/0.1": "alr-session-0.1.schema.json",
    "alr-plan/0.1": "alr-plan-0.1.schema.json",
    "alr-acceptance/0.1": "alr-acceptance-0.1.schema.json",
}


def load_validators(schema_dir: Path) -> dict[str, jsonschema.protocols.Validator]:
    """Build one compiled validator per known alr_schema value."""
    validators = {}
    for schema_name, filename in SCHEMA_FILES.items():
        with open(schema_dir / filename, encoding="utf-8") as f:
            schema = json.load(f)
        validator_cls = jsonschema.validators.validator_for(schema)
        validator_cls.check_schema(schema)
        validators[schema_name] = validator_cls(schema, format_checker=FORMAT_CHECKER)
    return validators


def validate_stream(lines, validators, filename="<stream>", out=sys.stdout, collect=None):
    """Validate an iterable of JSONL lines; returns (valid_count, invalid_count).

    Prints one ``FILE:LINE: message`` line per failure to ``out``. When
    ``collect`` is a list, each valid document is appended to it as
    ``(filename, lineno, document)`` for ``check_record_set``.
    """
    valid = 0
    invalid = 0
    for lineno, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            print(f"{filename}:{lineno}: invalid JSON: {exc}", file=out)
            invalid += 1
            continue
        if not isinstance(record, dict):
            print(f"{filename}:{lineno}: record is not a JSON object", file=out)
            invalid += 1
            continue
        schema_name = record.get("alr_schema")
        validator = validators.get(schema_name)
        if validator is None:
            print(
                f"{filename}:{lineno}: unknown or missing alr_schema: {schema_name!r}",
                file=out,
            )
            invalid += 1
            continue
        errors = sorted(validator.iter_errors(record), key=lambda e: e.json_path)
        # The schemas carry the one-value rule as maxContains; report it by name.
        repeats = _reserved_key_repeats(schema_name, record)
        if repeats:
            errors = [e for e in errors if e.validator != "maxContains"]
        if errors or repeats:
            for error in errors:
                print(f"{filename}:{lineno}: {error.json_path}: {error.message}", file=out)
            if repeats:
                path, keys = repeats
                print(f"{filename}:{lineno}: {path}: two tags with reserved key(s) "
                      f"{', '.join(k + ':' for k in keys)} (SPEC 2.3)", file=out)
            invalid += 1
        elif schema_name == "alr/0.1" and record.get("supersedes") == record.get("alr_id"):
            print(f"{filename}:{lineno}: $.supersedes: names the record itself", file=out)
            invalid += 1
        elif (schema_name == "alr-session/0.1" and record.get("prev_seq") is not None
              and record["prev_seq"] >= record["seq"]):
            print(f"{filename}:{lineno}: $.prev_seq: is not less than seq", file=out)
            invalid += 1
        else:
            valid += 1
            if collect is not None:
                collect.append((filename, lineno, record))
    return valid, invalid


def _reserved_key_repeats(schema_name, record):
    """``(json path, keys)`` of the first tag list repeating a reserved key, else ``None``.

    Runs before schema errors are reported, so it must tolerate any JSON
    shape: a session state that is not an object, ``tags`` that is not a
    list, and non-string tags are left to the schema errors.
    """
    if schema_name == "alr/0.1":
        lists = [("$.tags", record.get("tags"))]
    elif schema_name == "alr-session/0.1":
        lists = []
        for side in ("from", "to"):
            state = record.get(side)
            if isinstance(state, dict):
                lists.append((f"$.{side}.tags", state.get("tags")))
    else:
        return None
    for path, tags in lists:
        if not isinstance(tags, list):
            continue
        # Count every tag, as the schemas' maxContains does: a repeated
        # identical tag is still two tags with one reserved key.
        counts = {}
        for tag in tags:
            if not isinstance(tag, str):
                continue
            key = totals.reserved_key(tag)
            if key is not None:
                counts[key] = counts.get(key, 0) + 1
        keys = sorted(k for k, n in counts.items() if n > 1)
        if keys:
            return path, keys
    return None


_LINK_FLAGS = {
    "cycle": "supersedes link is part of a cycle; consumers ignore it (SPEC 4.1)",
    "cross-request": "supersedes names a record of another request_id; consumers ignore it (SPEC 4.1)",
    "cross-agent": "supersedes names a record of another agent_id; consumers ignore it (SPEC 4.1)",
}


def check_record_set(documents, out=sys.stdout):
    """Flag lineage links consumers ignore, over ``(filename, lineno, doc)``.

    Returns the number of flags; prints one ``FILE:LINE: lineage: ...``
    line each. Self-supersession is a per-record failure, not a flag.
    """
    where = {}
    records = []
    flags = 0
    for filename, lineno, doc in documents:
        if doc.get("alr_schema") != "alr/0.1":
            continue
        if doc["alr_id"] in where:
            first_file, first_line = where[doc["alr_id"]]
            print(f"{filename}:{lineno}: lineage: duplicate alr_id "
                  f"(first at {first_file}:{first_line}); the record set is invalid (SPEC 2)",
                  file=out)
            flags += 1
            continue
        where[doc["alr_id"]] = (filename, lineno)
        records.append(doc)
    by_id = {r["alr_id"]: r for r in records}
    _, ignored = totals.classify_links(by_id)
    for alr_id, reason in ignored.items():
        if reason == "self":
            continue
        filename, lineno = where[alr_id]
        print(f"{filename}:{lineno}: lineage: {_LINK_FLAGS[reason]}", file=out)
        flags += 1
    for filename, lineno, doc in documents:
        if doc.get("alr_schema") != "alr-cost/0.1":
            continue
        named = by_id.get(doc.get("alr_id"))
        if named is not None and named["request_id"] != doc["request_id"]:
            print(
                f"{filename}:{lineno}: lineage: alr_id names a record of another "
                "request_id; consumers ignore the correction (SPEC 3.2.1)",
                file=out,
            )
            flags += 1
    seen_session = {}
    for filename, lineno, doc in documents:
        if doc.get("alr_schema") != "alr-session/0.1":
            continue
        key = (doc["session_id"], doc["seq"])
        if key not in seen_session:
            seen_session[key] = (filename, lineno, doc)
        elif seen_session[key][2] != doc:
            first_file, first_line, _ = seen_session[key]
            print(f"{filename}:{lineno}: session: a different event holds the same "
                  f"(session_id, seq) (first at {first_file}:{first_line}); consumers "
                  "treat that seq as missing (SPEC 3.4.1)", file=out)
            flags += 1
    flags += _check_schedule_replans(documents, out)
    return flags


def _baseline_value(entries):
    return sorted((e["role"], e["hours"], e["rate_usd"]) for e in entries)


def _check_schedule_replans(documents, out):
    """Flag a ``schedule`` change that moved money (SPEC 9.1.2).

    A task of plan version N + 1 may carry ``schedule`` only when its
    ``budget_usd`` is unchanged and its existing baseline and
    ``baseline_method`` are unchanged. Only a genuine first statement is
    exempt: version N had no baseline and no method (absent or null).
    """
    plans = {}
    for filename, lineno, doc in documents:
        if doc.get("alr_schema") == "alr-plan/0.1":
            plans.setdefault((doc["project"], doc["cost_basis"], doc["plan_version"]), []).append(
                (filename, lineno, doc)
            )
    flags = 0
    for (project, basis, version), held in plans.items():
        previous = plans.get((project, basis, version - 1))
        if len(held) != 1 or previous is None or len(previous) != 1:
            continue  # absent or conflicting versions are not judged here
        filename, lineno, doc = held[0]
        before = {t["task"]: t for t in previous[0][2]["tasks"]}
        for task in doc["tasks"]:
            old = before.get(task["task"])
            if old is None or task.get("change") != "schedule":
                continue
            old_base = old.get("human_baseline")
            old_method = old.get("baseline_method")
            moved = task["budget_usd"] != old["budget_usd"]
            if old_base is not None or old_method is not None:
                # Not a genuine first statement: something existed in version N.
                new_base = task.get("human_baseline")
                moved = (
                    moved
                    or (old_base is None) != (new_base is None)
                    or (old_base is not None
                        and _baseline_value(new_base) != _baseline_value(old_base))
                    or task.get("baseline_method") != old_method
                )
            if moved:
                print(f"{filename}:{lineno}: replan: task {task['task']!r} carries schedule "
                      "but its budget or existing baseline moved; an unexplained change "
                      "(SPEC 9.1.2)", file=out)
                flags += 1
    return flags


def main(argv=None, out=sys.stdout):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", metavar="FILE", help="JSONL file(s) to validate")
    parser.add_argument(
        "--schema-dir",
        type=Path,
        default=DEFAULT_SCHEMA_DIR,
        help="directory holding the OpenALR schemas (default: ../schema next to this script)",
    )
    args = parser.parse_args(argv)

    validators = load_validators(args.schema_dir)

    total_valid = 0
    total_invalid = 0
    documents = []
    for filename in args.files:
        with open(filename, encoding="utf-8") as f:
            valid, invalid = validate_stream(
                f, validators, filename=filename, out=out, collect=documents
            )
        total_valid += valid
        total_invalid += invalid
    flags = check_record_set(documents, out=out)

    summary = f"{total_valid} valid, {total_invalid} invalid"
    if flags:
        summary += f", {flags} lineage flag{'s' if flags != 1 else ''}"
    print(summary, file=out)
    return 0 if total_invalid == 0 and flags == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
