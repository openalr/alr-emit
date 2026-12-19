"""``alr`` — read OpenALR record files on this machine.

Subcommands:

    alr --version                   (OpenALR alr-emit and its installed version)
    alr summary [--by day|model|harness|agent|tag|project|task|client|cost_center|work_type] [FILES...] [--json]
    alr turns SESSION|last [FILES...] [--json]
    alr tail [-n N] [-f] [FILE]
    alr report --html OUT.html [FILES...]
    alr dashboard --out DIR [FILES...] [--price-book FILE] [--tz local|utc] [--include-synthetic]
                  [--redact [--redact-key-file FILE]] [--open]
    alr journal --period START..END --map FILE --profile generic|qbo [--out FILE] [--split]
                [--date-format YYYY-MM-DD|MM/DD/YYYY|DD/MM/YYYY] [--delimiter comma|semicolon]
                [FILES...]
    alr grade REQUEST|last GRADE [--comment TEXT] [--grader NAME]
    alr tag REQUEST|last TAG [--remove] [--session [--turns N[-M]]] [--reason TEXT] [--by NAME]
    alr tag REQUEST|last --move OLD NEW --reason TEXT [--session [--turns N[-M]] [--from-now]]
                                    (past turns only, unless --from-now)
    alr tag --session SESSION --from-now TAG... [-TAG...] --reason TEXT [--by NAME]
                                    (a live session's tags from its next turn; no past record)
    alr check [FILES...] [--home DIR] [--hermes-home DIR] [--json]
    alr projects check [--projects FILE] [--json] [FILES...]
    alr plan new|revise --project P --basis B --from FILE.json|FILE.csv|FILE.toml|FILE.xlsx
                    [--by NAME] [--reason R]
    alr plan [--by NAME] [--file SINK]   (on a terminal: asks for a plan, saves it, can issue it)
    alr plan show --project P [--basis B] [--json] [FILES...]
    alr plan template [--format json|toml|csv]
    alr plan lists [--project P] [--json]
    alr plan workbook [--out FILE]
    alr accept [--withdraw] --project P --task T [--grade 1-5] [--evidence E] [--reason R]
    alr ev [--project P] [--as-of TIMESTAMP] [--json] [FILES...]
    alr install HARNESS [--yes] [--home DIR] [--hermes-home DIR] [--wheel FILE]
    alr uninstall HARNESS [--yes] [--purge] [--home DIR] [--hermes-home DIR]
    alr hook HARNESS [ARGS...]      (what an installed hook runs)
    alr export [FILES...] [--out FILE] [--since T] [--until T] [--project P]
               [--redact [--redact-key-file FILE]]
    alr export --state FILE [FILES...]
                                    (the usable documents as their own lines; --state
                                    prints every complete line added since the last run,
                                    unchanged; exit 3 when a file no longer fits the state)
    alr syslog send --to tcp://HOST:PORT|tls://HOST:PORT [--dry-run] [FILES...]
    alr send [FILES...] [--destination URL] [--ca-file FILE] [--no-gzip] [--dry-run]
                                    (posts the new lines to the ingest endpoint you
                                    configure, over https; the token comes from
                                    $ALR_SEND_TOKEN or <alr home>/send.token, never
                                    from the command line)
    alr prices show [--price-book FILE]
                                    (the book in use, its source: bundled, stored or
                                    --price-book, and its signing key's id)
    alr prices update [--url URL] [--dry-run]
                                    (the one command that fetches; https only, signed books;
                                    --dry-run checks the book and stores nothing)
    alr prices import FILE [--sig SIGFILE]
    alr prices reset                (removes the stored books; the bundled one is used again)
    alr prices local add|list|rm    (your own rates, never signed: a local rate prices only a
                                    metered figure you declare you pay; an api-equivalent
                                    figure is valued at API list prices, so a local rate
                                    never changes it)

With no FILES, the record file the emitters write is read
(``$ALR_EMIT_SINK``, else ``~/.alr-emit/records.jsonl``). A directory
contributes its ``*.jsonl`` files.

Nothing here opens a network connection, except ``alr prices update``,
which fetches a newer price book when you ask it to (``viewer.prices_update``),
``alr syslog send``, which sends records already on disk to the receiver
you name (``syslog_send``), and ``alr send``, which posts them to the ingest
endpoint you configure, only when you run it (``send``; ``send_plan`` alone
for ``--dry-run``). ``alr check`` probes a running ``alr otel-sink`` on
the loopback interface only, when ``alr otel-env`` wrote its settings file
(``otel_probe``).
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import glob
import json
import os
import re
import sys
import time
import uuid
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence, TextIO

from alr_emit import about, atomicfile
from alr_emit import purge as purge_mod
from alr_emit.amendments import build_grade, build_tag
from alr_emit.config import (
    ConfigError,
    alias_applied,
    attempt_text,
    clear_alias_applied,
    deprecation_line,
    load_config,
    refusal_reason,
)
from alr_emit.display import (
    Lines,
    clean,
    exception_detail,
    refusal_message,
    refusal_text,
    shown,
)
from alr_emit.jsonl import BOM, escaped, escaped_id, parse_line
from alr_emit.paths import home_dir
from alr_emit.streams import own_streams
from alr_emit.sink import LOCK_SUFFIX, JsonlSink, SinkLockTimeout, resolve_sink_path
from alr_emit.validate import readable_record, record_notes, validate_grade
from alr_emit.viewer import render
from alr_emit.viewer.corpus import Corpus, load, parent_inclusion
from alr_emit.viewer.glmap import MapError, load_map
from alr_emit.viewer.journal import (
    DATE_FORMATS,
    DELIMITERS,
    PROFILES,
    QBO_MAX_ROWS,
    JournalError,
    Layout,
    build_journal,
    data_rows,
    parse_period,
    qbo_name_warnings,
    render_journal,
    render_qbo_files,
    report_lines,
)
from alr_emit.viewer.pricebook import PriceBookError, load_price_book
from alr_emit.viewer.resolve import instant, reserved_key, reserved_tags
from alr_emit.viewer.summary import DIMENSIONS, reported_sessions, summarize
from alr_emit.viewer.tags import TAG_PATTERN, TAG_RE, validate_tag_event

TAIL_POLL_S = 0.5
# ``--json`` documents: each carries ``schema`` so a reader can tell which
# shape it holds (README, "Machine-readable output"). A change that removes or
# retypes a key bumps the number; adding a key does not.
SUMMARY_SCHEMA = "alr-summary/1"
TURNS_SCHEMA = "alr-turns/1"
CHECK_SCHEMA = "alr-check/1"


class Refusal(Exception):
    """A command that cannot do what was asked; printed, exit status 1."""


def _paths(args: argparse.Namespace) -> list[str]:
    files = getattr(args, "files", None) or []
    return list(files) if files else [str(resolve_sink_path())]


def _corpus(args: argparse.Namespace) -> Corpus:
    paths = _paths(args)
    if not getattr(args, "files", None) and not Path(paths[0]).exists():
        raise Refusal(f"no records yet: {paths[0]} does not exist "
                      "(set $ALR_EMIT_SINK or name a file)")
    corpus = load(paths)
    cfg, problem = _cli_config()
    # Kept for this command's price book (its local rates), so the config is
    # loaded here once, not again there.
    args.loaded_config = cfg
    corpus.required_tags = _tags_of(cfg, problem)
    return corpus


def _cli_config():
    """``(config, None)`` as ``alr`` loads it in this directory, or ``(None, the
    reason it cannot be read)``."""
    try:
        cwd: str | None = os.getcwd()
    except OSError:          # the working directory was deleted: no project layer
        cwd = None
    try:
        return load_config(cwd), None
    except (ConfigError, OSError) as exc:
        return None, exc


def _tags_of(cfg, problem) -> list[str]:
    if cfg is None:
        print(f"alr: config unreadable ({exception_detail(problem)}); required_tags not "
              "checked", file=sys.stderr)
        return []
    return list(cfg.values["required_tags"])


def _required_tags() -> list[str]:
    """The configured ``required_tags`` (warn only); [] when unset.

    Found as every config key is: the user config, then the project
    ``.alr/config.toml`` nearest the directory ``alr`` runs in (README,
    Configuration), so ``alr`` run in another project reads that project's
    policy. A config that cannot be read is reported on stderr, not
    swallowed; the policy warnings are then off and nothing else changes.
    """
    return _tags_of(*_cli_config())


def _book(args: argparse.Namespace):
    from alr_emit.viewer import local_rates

    try:
        book = load_price_book(getattr(args, "price_book", None))
    except PriceBookError as exc:
        raise Refusal(str(exc)) from exc
    # The local rates beside it: they price only metered figures, shown apart.
    # The config the command already loaded is reused, never loaded again.
    book.local_overlay = local_rates.load(cfg=getattr(args, "loaded_config", None))
    return book


def _price_book_doc(book) -> dict[str, Any]:
    doc = {"schema": book.schema, "as_of": book.as_of,
           "published_at": book.published_at, "label": book.label,
           "origin": book.origin, "models": len(book.models)}
    local = getattr(book, "local_overlay", None)
    if local is not None and local.files:
        # Only when a local rates file is in use: without one the document is as before.
        # Its path is the file's name alone, as its pricing_version names it, so a
        # shared document names no home directory.
        doc["local_rates"] = [{"path": Path(f.path).name, "sha256": f.sha256,
                               "source": f.origin,
                               "pricing_version": f.pricing_version,
                               "entries": len(f.entries)} for f in local.files]
    return doc


def local_check_lines() -> list[str]:
    """``alr check``: each local rates file in use, and each refusal, as a warning."""
    from alr_emit.viewer import local_rates

    loaded = local_rates.load()
    lines = [f"prices: local rates file {render.clean(f.path)} ({f.origin}; "
             f"{len(f.entries)} entries; sha256 {f.sha256[:16]}); a local rate prices "
             "only metered figures" for f in loaded.files]
    lines += [f"warning: local rates {render.clean(n)}" for n in loaded.notes]
    return lines


def _dump(doc: dict[str, Any], out: TextIO) -> int:
    json.dump(doc, out, indent=2, sort_keys=True)
    out.write("\n")
    return 0


def cmd_summary(args: argparse.Namespace, out: TextIO) -> int:
    corpus = _corpus(args)
    book = _book(args)
    summary = summarize(corpus, args.by, book, tz=args.tz,
                        include_synthetic=args.include_synthetic)
    left_out = 0 if args.include_synthetic else sum(
        1 for a in corpus.current if corpus.records[a].get("synthetic"))
    # Display only: the user config's [projects] names beside the project codes, and the
    # client and cost-center list files' names beside theirs; rows stay codes.
    from alr_emit import project_names
    names: dict[str, str] = {}
    if summary.by == "project":
        names = project_names.load()
    elif summary.by in ("client", "cost_center"):
        from alr_emit.viewer.plan_cli import UsageError, list_files
        try:
            names = list_files(args)[summary.by].names()
        except UsageError as exc:
            print(f"alr: {refusal_text(exc)}", file=sys.stderr)
            return 2
    named = {r.key: names[r.key] for r in summary.rows if r.key in names}
    # By a planned key: each plan in force's budget beside its actual cost per value.
    from alr_emit import plans as plan_docs
    from alr_emit.viewer import ev as ev_mod
    beside = (ev_mod.plan_vs_actual(ev_mod.report(corpus), summary.by)
              if summary.by in plan_docs.TASK_TAG_KEYS and corpus.plans else [])
    if args.json:
        return _dump({
            **({"plan_vs_actual": beside} if beside else {}),
            **({f"{summary.by}_names": dict(sorted(named.items()))} if named else {}),
            "schema": SUMMARY_SCHEMA,
            "by": summary.by,
            "tz": summary.tz,
            "price_book": _price_book_doc(book),
            "rows": [r.as_dict() for r in summary.rows],
            "total": summary.total.as_dict(),
            "synthetic_left_out": left_out,
            "problems": [str(p) for p in corpus.problems],
            "unmatched_tag_events": len(corpus.unmatched_tags),
            "required_tags": list(corpus.required_tags),
            "required_tags_missing": {k: len(v) for k, v in
                                      sorted(corpus.missing_required(args.include_synthetic).items())},
            "ambiguous_tag_records": {a: k for a, k in sorted(corpus.ambiguous_tags.items())},
            "other_schemas": dict(sorted(corpus.other.items())),
        }, out)
    if not summary.total.records:
        out.write("no current records")
        out.write(f" ({left_out} synthetic left out)\n" if left_out else "\n")
        for line in render.problem_footer(corpus):
            out.write(clean(line) + "\n")
        return 0
    for line in render.summary_lines(summary, corpus, left_out, names):
        out.write(clean(line) + "\n")
    for line in ev_mod.plan_vs_actual_lines(beside, summary.by):
        out.write(clean(line) + "\n")
    return 0


def _latest(records: list[dict[str, Any]]) -> dict[str, Any]:
    return max(records, key=lambda r: (instant(r["finished_at"]), r["alr_id"]))


def select_session(corpus: Corpus, wanted: str) -> tuple[str, list[dict[str, Any]]]:
    """A session's current records: by session id, request id, unique prefix, or 'last'."""
    records = corpus.current_records(include_synthetic=True)
    if not records:
        raise Refusal("no current records")

    def group(record: dict[str, Any]) -> str:
        return record.get("session_id") or record["request_id"]

    if wanted == "last":
        key = group(_latest(records))
    else:
        exact = {group(r) for r in records if wanted in (group(r), r["request_id"])}
        if len(exact) == 1:
            key = exact.pop()
        else:
            prefixed = sorted({group(r) for r in records if group(r).startswith(wanted)})
            if not prefixed:
                raise Refusal(f"no session or request matches {wanted!r}")
            if len(prefixed) > 1:
                raise Refusal(f"{wanted!r} matches {len(prefixed)} sessions: "
                              + ", ".join(_echo_id(p) for p in prefixed[:5])
                              + (" ..." if len(prefixed) > 5 else ""))
            key = prefixed[0]
    chosen = [r for r in records if group(r) == key]
    return key, turn_order(chosen)


def _index(record: dict[str, Any]) -> int | None:
    n = record.get("turn_index")
    return n if isinstance(n, int) and not isinstance(n, bool) else None


def turn_order(chosen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``alr turns``' order: the session's turns by index, each subagent record right after
    the turn that spawned it (its ``parent_request_id`` names a turn record of the listing,
    whatever index the subagent's own record carries), then the records with no place
    (the session record, an auxiliary call), each group by start and end."""
    turn_of = {r["request_id"]: _index(r) for r in chosen if _index(r) is not None}

    def key(r: dict[str, Any]) -> tuple:
        parent = r.get("parent_request_id")
        if parent in turn_of and parent != r["request_id"]:
            place = (turn_of[parent], 1)      # a subagent: right after its spawning turn
        elif _index(r) is not None:
            place = (_index(r), 0)
        else:
            place = (float("inf"), 0)
        return (*place, instant(r.get("started_at") or r["finished_at"]),
                instant(r["finished_at"]), r["alr_id"])

    return sorted(chosen, key=key)


def cmd_turns(args: argparse.Namespace, out: TextIO) -> int:
    corpus = _corpus(args)
    book = _book(args)
    args.tz = args.tz or "utc"      # one zone, shared with /alr-turns, named in the header
    key, records = select_session(corpus, args.session)
    if args.json:
        return _dump(turns_doc(key, records, corpus, book, args.tz), out)
    head = [f"session {key}"]
    for field in ("harness", "agent_id"):
        values = sorted({str(r[field]) for r in records if r.get(field)})
        if values:
            head.append(", ".join(values))
    out.write(render.clean("  ·  ".join(head)) + f"  ·  {len(records)} record{'s' if len(records) != 1 else ''}\n\n")
    covered = reported_sessions(corpus, records)
    for line in render.turn_lines(records, corpus, book, args.tz, covered):
        out.write(clean(line) + "\n")
    for line in render.problem_footer(corpus):
        out.write(clean(line) + "\n")
    return 0


def _local_rate_field(record: dict[str, Any], book, verdict) -> dict[str, Any]:
    """``{"local_rate": ...}`` for a metered record with no reported cost that a
    declared local rate prices, else {} (the document is then exactly as without a
    local rates file)."""
    local = getattr(book, "local_overlay", None)
    if verdict.kind not in ("own", "for-parent") or local is None:
        return {}
    figure = local.price(record, book)
    return {} if figure is None else {"local_rate": figure.as_dict()}


def turns_doc(key: str, records: list[dict[str, Any]], corpus: Corpus, book, tz: str) -> dict[str, Any]:
    """``alr turns --json``: the figures the table prints, as values."""
    covered = reported_sessions(corpus, records)
    turns = []
    for row in render.turn_rows(records, corpus, book, tz, covered):
        record, verdict = row["record"], row["verdict"]
        estimate = verdict.estimate
        grade = row["grade"]
        index = record.get("turn_index")
        turns.append({
            "label": row["label"],
            "alr_id": record["alr_id"],
            "request_id": record["request_id"],
            "turn_index": index if isinstance(index, int) and not isinstance(index, bool) else None,
            "finished_at": record["finished_at"],
            "finished": row["cells"][1],
            "model": record.get("model") or None,
            "tokens": row["tokens"],
            "cost": {
                "text": row["cost_text"],
                "bookings": [{"cost_usd": b.cost_usd,
                              "basis": b.basis,
                              "correction_id": b.correction_id}
                             for b in corpus.bookings.get(record["alr_id"], [])],
                "share_usd": row["share_usd"],
                "inclusion": parent_inclusion(record),
            },
            "estimate": {
                "kind": verdict.kind,
                "text": row["estimate_text"],
                "cost_usd": None if estimate is None else estimate.cost_usd,
                "lower_bound": None if estimate is None else estimate.lower_bound,
                **_local_rate_field(record, book, verdict),
            },
            "outcome": record["outcome"],
            "grade": grade["grade"] if grade else None,
            "tags": row["tags"],
        })
    return {
        "schema": TURNS_SCHEMA,
        "session": key,
        "harnesses": sorted({str(r["harness"]) for r in records if r.get("harness")}),
        "agent_ids": sorted({str(r["agent_id"]) for r in records if r.get("agent_id")}),
        "record_count": len(records),
        "tz": tz,
        "tz_label": render.zone_label(tz),
        "price_book": _price_book_doc(book),
        "turns": turns,
        "footer": render.problem_footer(corpus),
    }


def _split_complete(buf: bytes) -> tuple[list[bytes], bytes]:
    """The finished lines of ``buf`` (up to its last newline), and the rest."""
    end = buf.rfind(b"\n")
    if end < 0:
        return [], buf
    return buf[:end].split(b"\n"), buf[end + 1:]


def _tail_records(lines: list[bytes], first_line: int, path: Path) -> list[dict[str, Any]]:
    """The valid records among ``lines`` (the first is file line ``first_line``).

    A line that is damaged, or a record the spec rejects, is not shown and is
    named on stderr by position and reason, never by its text. Documents of
    other kinds (grades, tag events) are not records and are passed over.
    """
    out = []
    for offset, line in enumerate(lines):
        number = first_line + offset
        if number == 1 and line.startswith(BOM):
            line = line[len(BOM):]
        doc, reason = parse_line(line)
        if doc is None:
            if reason is not None:
                print(f"alr: {clean(path)}:{number}: skipped: {reason}", file=sys.stderr)
            continue
        schema = doc.get("alr_schema")
        if not isinstance(schema, str):
            say = "no alr_schema" if schema is None else "alr_schema is not text"
            print(f"alr: {clean(path)}:{number}: skipped: {say}", file=sys.stderr)
            continue
        if schema != "alr/0.1":
            continue
        ok, why = readable_record(doc)
        if ok:
            out.append(doc)
        else:
            print(f"alr: {clean(path)}:{number}: skipped: invalid alr/0.1: {why}", file=sys.stderr)
    return out


def cmd_tail(args: argparse.Namespace, out: TextIO, *, max_polls: int | None = None) -> int:
    path = Path(args.file) if args.file else resolve_sink_path()
    if not path.exists() and not args.follow:
        raise Refusal(f"no records yet: {path} does not exist")
    # Bytes are split into lines BEFORE decoding, and an unfinished last
    # line is kept as bytes until its newline arrives, so a multi-byte
    # character split across two writes is never mangled. Without -f nothing
    # more will arrive, so the last line is read as it stands.
    position = 0
    pending = b""
    done = 0                 # finished lines read so far, for the line numbers
    if path.exists():
        try:
            with path.open("rb") as fh:
                data = fh.read()
        except OSError as exc:
            raise Refusal(f"cannot read {path}: {exc.strerror or exception_detail(exc)}") from exc
        position = len(data)
        lines, pending = _split_complete(data)
        if pending and not args.follow:
            lines.append(pending)
        records = _tail_records(lines, 1, path)
        done = len(lines)
        for record in records[-args.lines:] if args.lines else []:
            out.write(render.tail_line(record, args.tz) + "\n")
    out.flush()
    if not args.follow:
        return 0
    polls = 0
    try:
        while max_polls is None or polls < max_polls:
            polls += 1
            time.sleep(TAIL_POLL_S)
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size < position:  # truncated or replaced: start over
                position, pending, done = 0, b"", 0
            if size == position:
                continue
            with path.open("rb") as fh:
                fh.seek(position)
                data = fh.read()
            position += len(data)
            lines, pending = _split_complete(pending + data)
            for record in _tail_records(lines, done + 1, path):
                out.write(render.tail_line(record, args.tz) + "\n")
            done += len(lines)
            out.flush()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_report(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.viewer.html_report import write_report

    corpus = _corpus(args)
    book = _book(args)
    target = Path(args.html)
    write_report(corpus, book, target, tz=args.tz, include_synthetic=args.include_synthetic)
    out.write(f"wrote {clean(target)}\n")
    return 0


def cmd_dashboard(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.dashboard import build_data
    from alr_emit.dashboard.site import OutputDirRefused, check_out_dir, write_site

    key = None
    if args.redact_key_file:
        if not args.redact:
            raise Refusal("--redact-key-file needs --redact; nothing was written")
        try:
            key = Path(args.redact_key_file).read_bytes()
        except OSError as exc:
            raise Refusal(f"cannot read {args.redact_key_file}: "
                          f"{exc.strerror or exception_detail(exc)}; nothing was written") from exc
        if not key.strip():
            raise Refusal(f"{args.redact_key_file} is empty; a key file needs some content "
                          "(nothing was written)")
        from alr_emit.dashboard.redact import MIN_KEY_BYTES
        if len(key) < MIN_KEY_BYTES:
            raise Refusal(f"{args.redact_key_file} holds {len(key)} bytes; a key file needs at "
                          f"least {MIN_KEY_BYTES} random bytes, for example 32 bytes from "
                          "/dev/urandom (nothing was written)")
    try:
        check_out_dir(args.out)
    except OutputDirRefused as exc:
        raise Refusal(str(exc)) from exc
    paths = _paths(args)
    if not getattr(args, "files", None) and not Path(paths[0]).exists():
        raise Refusal(f"no records yet: {paths[0]} does not exist "
                      "(set $ALR_EMIT_SINK or name a file)")
    from alr_emit import project_names
    document = build_data(paths, price_book=_book(args), tz=args.tz,
                          include_synthetic=args.include_synthetic, redact=args.redact,
                          redact_key=key,
                          project_names=None if args.redact else project_names.load())
    if not args.redact:
        # A page is often shared: the files it names are written ~-relative, never
        # with the home directory (a redacted page holds tokens in their place).
        from alr_emit.dashboard.builder import home_relative_document
        document = home_relative_document(document)
    try:
        names = write_site(args.out, document)
    except OutputDirRefused as exc:
        raise Refusal(str(exc)) from exc
    note = "; redacted" if args.redact else ""
    out.write(f"wrote {clean(args.out)} ({document['rows']} rows; {', '.join(names)}{note})\n")
    if args.open:
        _open_in_browser(Path(args.out) / "index.html", out)
    return 0


def _open_in_browser(index: Path, out: TextIO) -> None:
    """Hand the built page to the default browser; a page that did not open is only a note.

    Only after a successful build (the caller returns first on any refusal), and no
    server is started: the browser reads the file directly.
    """
    try:
        opened = webbrowser.open(index.resolve().as_uri())
    except webbrowser.Error as exc:
        opened, why = False, exception_detail(exc)
    else:
        why = "no browser was found"
    if not opened:
        out.write(f"could not open a browser ({why}); open {clean(index)} yourself\n")


def _write_atomic(path: Path, text: str) -> None:
    """Write the whole file or leave the old one alone (a random temp beside
    ``path``, never a fixed ``<out>.tmp``; an existing file keeps its mode)."""
    atomicfile.write_atomic(path, text)


def _write_all_atomic(files: list[tuple[Path, str]]) -> None:
    """Write every file or none: all are written aside first, then put in place."""
    atomicfile.write_all_atomic(list(files))


def _split_paths(out: Path, count: int) -> list[Path]:
    """``name-001.csv``, ``name-002.csv`` ... for ``--out name.csv``."""
    return [out.with_name(f"{out.stem}-{n:03d}{out.suffix}") for n in range(1, count + 1)]


def _stale_parts(out: Path, count: int) -> list[Path]:
    wanted = set(_split_paths(out, count))
    found = sorted(out.parent.glob(f"{glob.escape(out.stem)}-[0-9][0-9][0-9]{glob.escape(out.suffix)}"))
    return [path for path in found if path not in wanted]


def cmd_journal(args: argparse.Namespace, out: TextIO) -> int:
    try:
        start, end = parse_period(args.period)
        gl_map = load_map(args.map)
    except (JournalError, MapError) as exc:
        raise Refusal(f"{exc}; nothing was written") from exc
    if args.split and args.profile != "qbo":
        raise Refusal("--split applies to --profile qbo; nothing was written")
    if args.split and not args.out:
        raise Refusal("--split writes numbered files, so it needs --out; nothing was written")
    corpus = _corpus(args)
    journal = build_journal(corpus, gl_map, start, end, args.tz)
    if not journal.lines:
        raise Refusal(f"nothing to post for {args.period} (the exact metered total rounds to "
                      "0.00); nothing was written")
    try:
        layout = Layout(args.date_format, args.delimiter)
        texts = (render_qbo_files(journal, layout=layout) if args.split
                 else [render_journal(journal, args.profile, layout)])
    except JournalError as exc:
        raise Refusal(f"{exc}; nothing was written") from exc
    note = "".join(clean(line) + "\n" for line in report_lines(journal))
    if args.profile == "qbo":
        for account in gl_map.numbered_accounts():
            sys.stderr.write(
                f"warning: map account {account!r} starts with an account number; QuickBooks Online "
                "reads accounts by name with account numbers turned off, so write the name alone "
                "(a sub-account is Parent:Child)\n")
        for warning in qbo_name_warnings(journal):
            sys.stderr.write(clean(warning) + "\n")
        rows = data_rows(journal)
        if rows > QBO_MAX_ROWS and not args.split:
            sys.stderr.write(
                f"warning: the file has {rows} data rows; QuickBooks Online imports fewer than "
                f"1,000 rows per file. Use --split to write numbered files of at most "
                f"{QBO_MAX_ROWS} rows\n")
    if args.split:
        target = Path(args.out)
        stale = _stale_parts(target, len(texts))
        if stale:
            raise Refusal("older numbered files from an earlier export are in the way: "
                          + ", ".join(path.name for path in stale)
                          + "; remove them first, so none is imported by mistake; "
                          "nothing was written")
        paths = _split_paths(target, len(texts))
        _write_all_atomic(list(zip(paths, texts)))
        sys.stderr.write(
            f"warning: these files carry journal numbers {journal.qbo_ref}-1 onward, which differ "
            f"from the number {journal.qbo_ref} of the same period exported without --split; "
            "import one form of a period, never both. QuickBooks Online's duplicate-number "
            "warning compares journal numbers, so it is not expected to flag the overlap "
            "(an assumption)\n")
        out.write(note)
        out.write(f"wrote {len(paths)} file{'s' if len(paths) != 1 else ''}: "
                  + ", ".join(clean(path.name) for path in paths) + "\n")
    elif args.out:
        _write_atomic(Path(args.out), texts[0])
        out.write(note)
    else:
        out.write(texts[0])
        sys.stderr.write(note)
    return 0


def select_request(corpus: Corpus, wanted: str) -> str:
    """The request a grade or tag is for; refuses loudly when nothing matches."""
    records = list(corpus.records.values())
    if not records:
        raise Refusal("there are no records; nothing was written")
    if wanted == "last":
        # The latest finished turn, by the one rule /alr-grade uses (commands.is_finished_turn):
        # never an auxiliary call or a subagent's turn. Records with no turn index (headless
        # runs) fall back to the latest that is no side record (commands.is_side_record).
        from alr_emit.commands import is_finished_turn, is_side_record

        current = corpus.current_records(include_synthetic=True) or records
        turns = [r for r in current if is_finished_turn(r, r.get("session_id"))]
        own = [r for r in current if not is_side_record(r, r.get("session_id"))]
        return _latest(turns or own or current)["request_id"]
    requests = {r["request_id"] for r in records}
    if wanted in requests:
        return wanted
    if wanted in corpus.records:
        return corpus.records[wanted]["request_id"]
    prefixed = sorted({r["request_id"] for r in records if r["request_id"].startswith(wanted)}
                      | {r["request_id"] for r in records if r["alr_id"].startswith(wanted)})
    if not prefixed:
        raise Refusal(f"no record matches {wanted!r}; nothing was written")
    if len(prefixed) > 1:
        raise Refusal(f"{wanted!r} matches {len(prefixed)} requests: "
                      + ", ".join(_echo_id(p) for p in prefixed[:5])
                      + (" ..." if len(prefixed) > 5 else "")
                      + "; nothing was written")
    return prefixed[0]


def default_grader(given: str | None = None, env: Any = None) -> str:
    """Who grades: ``given``, else ``$ALR_GRADER``, else the OS user name."""
    return given or (os.environ if env is None else env).get("ALR_GRADER") or getpass.getuser()


def write_grade(file: str | os.PathLike[str] | None, request: str, grade: int, grader: str,
                comment: str | None) -> str:
    """Append one ``alr-grade/0.1`` event for ``request`` (a request id, record id, a
    unique prefix, or ``last``) to the record file ``file`` (None: the emitters'
    file); returns the request id graded. The one grade writer: ``alr grade`` and
    the in-session ``/alr-grade`` both write through it. Refuses (``Refusal``)
    with nothing written when there is no file, no such request, or the event
    does not validate."""
    sink = JsonlSink(file)
    if not sink.path.exists():
        raise Refusal(f"no records yet: {sink.path} does not exist; nothing was written")
    with sink.locked(timeout=10):
        corpus = load([sink.path])
        request_id = select_request(corpus, request)
        event = build_grade(request_id=request_id, grade=grade, grader=grader, comment=comment)
        ok, reason = validate_grade(event)
        if not ok:
            raise Refusal(f"grade not written: {reason}")
        sink(event)
    return request_id


@contextlib.contextmanager
def _sink_busy() -> Iterator[None]:
    """A record-file lock not taken in time (``SinkLockTimeout``) as a refusal naming the
    lock file, never a traceback: it decorates ``cmd_grade`` and ``cmd_tag`` (every form,
    the move and its ``--from-now`` too)."""
    try:
        yield
    except SinkLockTimeout as exc:
        raise Refusal(f"{exc}; another writer holds the record file; try again; "
                      "nothing was written") from None


def _require_records(sink: JsonlSink) -> None:
    """Refuse a tag or a move with no record file to read: a dangling link at its path
    named as one (never followed), else "no records yet"."""
    if os.path.islink(sink.path) and not sink.path.exists():
        raise Refusal(f"the record file {sink.path} is a symbolic link to a missing file "
                      "(refused, never followed); nothing was written")
    if not sink.path.exists():
        raise Refusal(f"no records yet: {sink.path} does not exist; nothing was written")


@contextlib.contextmanager
def _record_file_lock(sink: JsonlSink) -> Iterator[None]:
    """``sink.locked(timeout=10)``. A lock it cannot take for another reason (a lock file
    that cannot be made: a read-only directory, say) is a refusal naming why, never a
    traceback. Only the taking: an error inside the block is raised as it is."""
    held = contextlib.ExitStack()
    try:
        held.enter_context(sink.locked(timeout=10))
    except SinkLockTimeout:
        raise                                   # _sink_busy names it
    except OSError as exc:
        raise Refusal(f"the record file's lock could not be taken "
                      f"({exception_detail(exc)}); nothing was written") from None
    with held:
        yield


@_sink_busy()
def cmd_grade(args: argparse.Namespace, out: TextIO) -> int:
    grader = default_grader(args.grader)
    request_id = write_grade(args.file, args.request, args.grade, grader, args.comment)
    out.write(f"graded {_echo_id(request_id)}: {args.grade}/5 by {clean(grader)}\n")
    return 0


def _tagger(given: str | None = None, env: Any = None) -> str:
    """Who tags: ``given``, else ``$ALR_TAGGER``, else the OS user name."""
    return given or (os.environ if env is None else env).get("ALR_TAGGER") or getpass.getuser()


_TURN_SPAN = re.compile(r"([0-9]+)(?:-([0-9]+))?")


def parse_turns(text: str) -> tuple[int, int]:
    """``N`` or ``N-M`` (ASCII digits, 1 <= N <= M) as ``(N, M)``; refuses anything else."""
    m = _TURN_SPAN.fullmatch(text) if isinstance(text, str) and text.isascii() else None
    first = int(m.group(1)) if m else 0
    last = int(m.group(2)) if m and m.group(2) is not None else first
    if m is None or first < 1 or last < first:
        raise Refusal(f"turns {text!r}: give N or N-M, whole numbers with 1 <= N <= M; "
                      "nothing was written")
    return first, last


def _span_text(numbers: Sequence[int]) -> str:
    """``3-7, 9`` for the sorted numbers ``numbers``."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def session_turns(corpus: Corpus, session: str,
                  harness: str | None = None) -> tuple[str, dict[int, dict[str, Any]]]:
    """``(session key, {turn number: its record})``: the turns ``alr turns`` and
    ``/alr-turns`` number. A number N is the session's ONE current record with
    ``turn_index`` N that is a finished turn of the session (``commands.is_finished_turn``:
    a turn index in its space, never an auxiliary call or a subagent's turn); of two
    with one number, the later finished (``commands.number_turns``, the one numbering
    ``/alr-turns`` and ``alr turns`` show). With ``harness`` (the in-session command), the
    session id must match exactly and only that harness's records count. Refuses,
    naming why, when the session has no numbered turns, or (``harness`` given) its
    records come from another harness, or (no ``harness``) its turns come from more
    than one."""
    from alr_emit.commands import is_finished_turn, number_turns

    if harness is not None:
        records = [r for r in corpus.current_records(include_synthetic=True)
                   if r.get("session_id") == session]
        key = session
        if not records:
            raise Refusal(f"session {_echo_id(session)} has no records in this record file; "
                          "nothing was written")
    else:
        key, records = select_session(corpus, session)
    numbered = [r for r in records if is_finished_turn(r, key)]
    harnesses = sorted({str(r.get("harness") or "?") for r in numbered})
    if harness is not None:
        own = [r for r in numbered if r.get("harness") == harness]
        if numbered and not own:
            raise Refusal(f"session {_echo_id(key)}'s turns are {', '.join(harnesses)} turns, "
                          f"not {harness} turns; nothing was written")
        numbered = own
    elif len(harnesses) > 1:
        raise Refusal(f"session {_echo_id(key)}'s turns come from more than one harness "
                      f"({', '.join(harnesses)}), so a turn number names no one record; "
                      "nothing was written")
    if not numbered:
        kinds = sorted({str(r.get("harness") or "?") for r in records})
        raise Refusal(f"session {_echo_id(key)} has no numbered turns in this record file "
                      f"(its {', '.join(kinds)} records carry no turn index in its space); "
                      "nothing was written")
    return key, number_turns(numbered, key)


@dataclass
class TagTarget:
    """One thing a tag command writes to: a request (``alr_id`` None: all its
    records) or one record's lineage, named ``label`` in messages."""

    request_id: str
    alr_id: str | None
    label: str


def tag_targets(corpus: Corpus, target: str, *, session: bool = False,
                turns: tuple[int, int] | None = None,
                harness: str | None = None) -> tuple[list[TagTarget], str | None]:
    """What ``alr tag`` (and ``/alr-tag move``) writes to, and the session key when
    the target is a session. ``turns`` (with ``session``) names turns
    N..M of the session (``session_turns``); each is that turn record's lineage. A
    number the session does not have is refused, with the numbers it has."""
    if turns is not None:
        key, held = session_turns(corpus, target, harness)
        wanted = range(turns[0], turns[1] + 1)
        missing = [n for n in wanted if n not in held]
        if missing:
            raise Refusal(f"session {_echo_id(key)} has no turn {_span_text(missing)} "
                          f"(its turns: {_span_text(list(held))}); nothing was written")
        return [TagTarget(held[n]["request_id"], held[n]["alr_id"], f"turn {n}")
                for n in wanted], key
    if session:
        key, records = select_session(corpus, target)
        return [TagTarget(rid, None, _echo_id(rid))
                for rid in dict.fromkeys(r["request_id"] for r in records)], key
    if target in corpus.records:   # a record id: that record's lineage only
        return [TagTarget(corpus.records[target]["request_id"], target, _echo_id(target))], None
    rid = select_request(corpus, target)
    return [TagTarget(rid, None, _echo_id(rid))], None


def started_records(corpus: Corpus, targets: Sequence[TagTarget]) -> dict[int, list[TagTarget]]:
    """The records each target started, by the target's position in ``targets``: every
    current record whose ``parent_request_id`` chain leads to a target's request (its
    subagents' records and their side records, whose cost was spent on that target's
    work), less the records a target already covers. Each is that record's lineage
    (``alr_id`` set), in the order ``current_records`` gives; one led to two targets
    belongs to the first."""
    covered: set[str] = set()
    for t in targets:
        if t.alr_id is not None:
            covered.add(corpus.lineage_of.get(t.alr_id, t.alr_id))
        else:
            covered.update(r["alr_id"] for r in corpus.current_by_request.get(t.request_id, []))
    root_of: dict[str, int] = {}
    for i, t in enumerate(targets):
        root_of.setdefault(t.request_id, i)

    def root(record: dict[str, Any]) -> int | None:
        seen: set[str] = set()
        frontier = [record.get("parent_request_id")]
        while frontier:
            parent = frontier.pop(0)
            if not isinstance(parent, str) or parent in seen:
                continue
            if parent in root_of:
                return root_of[parent]
            seen.add(parent)
            frontier.extend(p.get("parent_request_id")
                            for p in corpus.current_by_request.get(parent, []))
        return None

    out: dict[int, list[TagTarget]] = {}
    for record in corpus.current_records():
        if record["alr_id"] in covered or record["request_id"] in root_of:
            continue
        i = root(record)
        if i is not None:
            out.setdefault(i, []).append(TagTarget(
                record["request_id"], record["alr_id"],
                f"record {_echo_id(record['alr_id'])} ({targets[i].label} started it)"))
    return out


def _carries(corpus: Corpus, target: TagTarget, tag: str) -> bool:
    """Whether ``tag`` is on the target now (the record file's tags, amendments applied)."""
    if target.alr_id is not None:
        current = [corpus.lineage_of.get(target.alr_id, target.alr_id)]
    else:
        current = [a for a in corpus.current if corpus.records[a]["request_id"] == target.request_id]
    return any(tag in corpus.tags.get(a, []) for a in current)


def _utc_now() -> Any:
    """The current UTC time (an aware ``datetime``): the move's clock, a seam for tests."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


def _current_ids(corpus: Corpus, request_id: Any, alr_id: Any,
                 by_request: Mapping[Any, Sequence[str]]) -> set[str]:
    """The current records an ``alr_id`` (its lineage) or, without one, a request names."""
    if isinstance(alr_id, str) and alr_id:
        return {corpus.lineage_of.get(alr_id, alr_id)}
    return set(by_request.get(request_id, ()))


class _Outranking:
    """The ``tagged_at`` of each move line (``stamp``), from one index of the file's tag
    events by the current record they reach."""

    def __init__(self, corpus: Corpus) -> None:
        from datetime import timedelta

        self.corpus = corpus
        self.step = timedelta(microseconds=1)
        self.now = _utc_now()
        self.by_request: dict[Any, list[str]] = {}
        for a in corpus.current:
            self.by_request.setdefault(corpus.records[a]["request_id"], []).append(a)
        self.on: dict[str, list[tuple[Any, Any, Any]]] = {}   # current id -> (tag, action, when)
        for event in corpus.tag_events:
            try:
                seen = instant(event.get("tagged_at"))
            except ValueError:
                continue
            for a in _current_ids(corpus, event.get("request_id"), event.get("alr_id"),
                                  self.by_request):
                self.on.setdefault(a, []).append((event.get("tag"), event.get("action"), seen))

    def stamp(self, target: TagTarget, tag: str, action: str) -> str:
        """Now, or just after the latest tag event on ``target`` that would otherwise
        decide ``tag`` (one naming it; for an add of a one-value key, also an add of
        another value of the key, which removes it), whichever is later. Tags are
        latest-wins by ``tagged_at``, so the line outranks the event that put the old tag
        there, at the same instant (a coarse clock) or later (a clock set back, a
        future-dated event). Each line is judged on its own, so the trigger is an event
        dated later than now that gave OLD or names NEW. The remove of OLD is dated after
        one that gave OLD, so a later plain add of OLD loses. The add of NEW is dated after
        one that names NEW (an add or a remove of it, any key) and, on a one-value key,
        after a later add of OLD (that add would take NEW off again, and the move would
        report done with NEW not in effect). Whenever the add of NEW is so dated, until
        that event's time a later plain remove of NEW loses, and on a one-value key every
        later plain tag of that key on the target loses: an add of any value and a remove
        of NEW alike. On a many-value key the add of NEW is not dated after an event that
        names only OLD, so a plain ``alr tag`` of NEW written later still outranks it."""
        stamp = self.now
        key = reserved_key(tag) if action == "add" else None
        for a in _current_ids(self.corpus, target.request_id, target.alr_id, self.by_request):
            for named, did, seen in self.on.get(a, ()):
                if (named == tag or (key is not None and did == "add"
                                     and reserved_key(named) == key)) and seen >= stamp:
                    stamp = seen + self.step
        return stamp.isoformat()


@dataclass
class Move:
    """What one ``alr tag --move`` wrote: the targets, the lines, the shared id."""

    move_id: str
    targets: list[TagTarget]
    already: list[str]           # labels of the targets that carried the new tag already
    lines: int
    session: str | None
    started: list[TagTarget] = field(default_factory=list)   # records the targets started, moved
    skipped: int = 0             # records the targets started that do not carry the old tag
    changed: list[TagTarget] = field(default_factory=list)   # the targets written (less already)
    started_already: int = 0     # records the targets started that carry the new tag already


def check_move(old: str, new: str, reason: str | None) -> None:
    """The checks a move makes before it reads the record file."""
    from alr_emit import tagmodel as tm

    for tag in (old, new):
        if not TAG_RE.fullmatch(tag):
            raise Refusal(f"tag {tag!r} does not match {TAG_PATTERN}; nothing was written")
    bad = tm.check_tag(new)
    if bad is not None:
        raise Refusal(f"{bad[0]}: {bad[1]}; nothing was written")
    if old == new:
        raise Refusal(f"--move {old} {new}: the two tags are the same; nothing was written")
    if tm.key_of(old) != tm.key_of(new):
        raise Refusal(f"--move {old} {new}: a move keeps the key, and these two tags have "
                      "different keys; to change the key, use --remove for the old tag, "
                      "then add the new one; nothing was written")
    if not (reason or "").strip():
        raise Refusal("--move needs --reason TEXT (why the tag moves); nothing was written")


def write_move(file: str | os.PathLike[str] | None, target: str, old: str, new: str, *,
               reason: str, by: str, session: bool = False,
               turns: tuple[int, int] | None = None, harness: str | None = None,
               tags_in_force_change: bool = False) -> Move:
    """The one move writer (``alr tag --move`` and ``/alr-tag move``): for each target,
    a ``remove`` of ``old`` and an ``add`` of ``new``, every line carrying one shared
    ``x_move`` id and ``reason``, written together in ONE append under the sink lock.
    All or nothing: when any target does not carry ``old`` now (amendments applied),
    nothing is written and those targets are named. A target that already carries
    ``new`` is left alone: no line is written for it (it is named in ``Move.already``),
    so moving back restores the turns exactly; when no line would be written at all, the
    move is refused as changing nothing, unless ``tags_in_force_change`` (a ``from-now``
    move whose session event changes the tags in force): then it writes no line and the
    caller writes only the session event.

    A move also covers the records each target started (``started_records``: its
    subagents' records, whose cost was spent on that turn's work), each right after
    its target's two lines. One that does not carry ``old`` is skipped (counted in
    ``Move.skipped``), never a refusal; one that carries ``new`` already is left alone
    (``Move.started_already``); the others are moved and listed in ``Move.started``."""
    check_move(old, new, reason)
    sink = JsonlSink(file)
    _require_records(sink)
    move_id = str(uuid.uuid4())
    with _record_file_lock(sink):
        corpus = load([sink.path])
        targets, key = tag_targets(corpus, target, session=session or turns is not None,
                                   turns=turns, harness=harness)
        missing = [t.label for t in targets if not _carries(corpus, t, old)]
        if missing:
            raise Refusal(f"{old!r} is not on {', '.join(missing[:5])}"
                          f"{' ...' if len(missing) > 5 else ''} ({len(missing)} of "
                          f"{len(targets)}); nothing was written")
        on = {i for i, t in enumerate(targets) if _carries(corpus, t, new)}
        already = [t.label for i, t in enumerate(targets) if i in on]
        changed = [t for i, t in enumerate(targets) if i not in on]
        children = started_records(corpus, targets)
        dated = _Outranking(corpus)
        events = []
        started: list[TagTarget] = []
        skipped = started_already = 0
        for i, t in enumerate(targets):
            carrying = [c for c in children.get(i, []) if _carries(corpus, c, old)]
            moving = [c for c in carrying if not _carries(corpus, c, new)]
            skipped += len(children.get(i, [])) - len(carrying)
            started_already += len(carrying) - len(moving)
            started += moving
            for w in ([] if i in on else [t]) + moving:
                for tag, action in ((old, "remove"), (new, "add")):
                    events.append(build_tag(request_id=w.request_id, tag=tag, tagged_by=by,
                                            action=action, alr_id=w.alr_id, reason=reason,
                                            tagged_at=dated.stamp(w, tag, action),
                                            move_id=move_id))
        if not events and not tags_in_force_change:
            raise Refusal(f"{new!r} is already on {', '.join(already[:5])}"
                          f"{' ...' if len(already) > 5 else ''} (every target), so the "
                          "move would change nothing; nothing was written")
        for event in events:
            ok, why = validate_tag_event(event)
            if not ok:
                raise Refusal(f"move not written: {why}")
        if events:
            sink.append_lines([json.dumps(e, ensure_ascii=False, separators=(",", ":"))
                               for e in events])
    return Move(move_id, targets, already, len(events), key, started, skipped, changed,
                started_already)


def _records_text(n: int) -> str:
    """``4 subagent records`` (a record a turn started is its subagent's)."""
    return f"{n} subagent record{'s' if n != 1 else ''}"


def _labels(targets: Sequence[TagTarget]) -> str:
    turns = [int(t.label.split()[1]) for t in targets if t.label.startswith("turn ")]
    if turns and len(turns) == len(targets):
        return f"turn{'s' if len(turns) != 1 else ''} {_span_text(turns)}"
    names = ", ".join(t.label for t in targets[:3]) + (" ..." if len(targets) > 3 else "")
    return f"{len(targets)} request{'s' if len(targets) != 1 else ''}: {names}"


def move_lines(move: Move, old: str, new: str) -> list[str]:
    """What a move says it wrote (``alr tag --move``, and ``/alr-tag move`` in short)."""
    of = f" of session {_echo_id(move.session)}" if move.session else ""
    they = "they" if len(move.targets) != 1 else "it"
    if move.changed:
        where = _labels(move.changed) + (
            f" and the {_records_text(len(move.started))} {they} started" if move.started else "")
    else:
        where = f"the {_records_text(len(move.started))} {_labels(move.targets)} started"
    if not move.lines:      # a from-now move whose every target carries NEW already
        lines = [f"no line written: every target{of} already carries {new} "
                 f"(only the tags in force change), x_move {move.move_id}"]
    else:
        lines = [f"moved {old} -> {new} on {where}{of}: {move.lines} lines "
                 f"(a remove and an add each), x_move {move.move_id}"]
    if move.already:
        lines.append(f"{new} already on {', '.join(move.already[:5])}"
                     f"{' ...' if len(move.already) > 5 else ''}: not changed (no lines)")
    if move.started_already:
        lines.append(f"{_records_text(move.started_already)} {they} started already "
                     f"carr{'y' if move.started_already != 1 else 'ies'} {new}: not changed")
    if move.skipped:
        lines.append(f"{_records_text(move.skipped)} {they} started "
                     f"{'do' if move.skipped != 1 else 'does'} not carry {old}: skipped")
    return lines


def is_live_session_form(args: argparse.Namespace) -> bool:
    """``alr tag --session <id> --from-now <tag>... [-<tag>...]``: the form that changes a
    live session's tags in force (``--session`` and ``--from-now``, no ``--move``). Every
    other ``alr tag`` writes tag lines on past records, as before."""
    return (getattr(args, "command", None) == "tag" and bool(args.session)
            and bool(args.from_now) and args.move is None)


def live_session_words(words: Sequence[str], arity: dict[str, int]) -> list[str]:
    """The words after ``alr tag`` that are not its options, IN THE ORDER TYPED: the
    session id, then each ``<tag>`` and ``-<tag>`` (argparse would hand a ``-<tag>`` back
    out of order). ``arity`` maps each option of ``alr tag`` to how many values it takes;
    a long option may be abbreviated as argparse allows, or carry ``=value``. After
    ``--`` every word is a tag. A word that starts with ``--`` and is no option of the
    command is refused (a mistyped option is never read as a tag to remove)."""
    out: list[str] = []
    i = 0
    while i < len(words):
        word = words[i]
        if word == "--":
            out += words[i + 1:]
            break
        if word.startswith("--"):
            name = word.split("=", 1)[0]
            found = [o for o in arity if o == name] or \
                [o for o in arity if o.startswith("--") and o.startswith(name)]
            if len(found) != 1:
                raise Refusal(f"unknown option {word.split('=', 1)[0]!r} (a tag to remove "
                              "is -TAG, or put it after --); nothing was written")
            i += 1 + (arity[found[0]] if "=" not in word else 0)
            continue
        out.append(word)
        i += 1
    return out


def _tag_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """The ``alr tag`` subcommand's parser inside ``alr``'s."""
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return sub.choices["tag"]


def _option_arity(parser: argparse.ArgumentParser) -> dict[str, int]:
    """Each option string of ``parser`` and how many values it takes."""
    arity = {}
    for action in parser._actions:
        n = action.nargs
        count = 1 if n is None else n if isinstance(n, int) else 1
        for name in action.option_strings:
            arity[name] = count
    return arity


@_sink_busy()
def cmd_tag(args: argparse.Namespace, out: TextIO) -> int:
    if args.turns is not None and not args.session:
        raise Refusal("--turns names turns of a session: add --session; nothing was written")
    if is_live_session_form(args):
        return _cmd_live_session(args, out)
    if args.from_now and args.move is None:
        raise Refusal("--from-now goes with --move (or with --session alone, to change a "
                      "live session's tags in force); nothing was written")
    who = _tagger(args.by)
    if args.move is not None:
        return _cmd_move(args, who, out)
    if args.tag is None:
        raise Refusal("name the TAG to add (or --remove), or --move OLD NEW; nothing was written")
    if not TAG_RE.fullmatch(args.tag):
        raise Refusal(f"tag {args.tag!r} does not match {TAG_PATTERN}; nothing was written")
    sink = JsonlSink(args.file)
    _require_records(sink)
    action = "remove" if args.remove else "add"
    turns = parse_turns(args.turns) if args.turns is not None else None
    with _record_file_lock(sink):
        # ONE read of the record file, under its lock: the checks judge the lines the tag
        # lines are written after, so a plan or a tag another writer appends first is seen.
        corpus = load([sink.path])
        targets, _key = tag_targets(corpus, args.request, session=args.session, turns=turns)
        warnings = [] if args.remove else _value_warnings(corpus, targets, args.tag)
        if args.remove:
            missing = [t.label for t in targets if not _carries(corpus, t, args.tag)]
            if missing:
                raise Refusal(f"{args.tag!r} is not on {', '.join(missing[:5])}; "
                              "nothing was written")
        events = [build_tag(request_id=t.request_id, tag=args.tag, tagged_by=who, action=action,
                            alr_id=t.alr_id, reason=args.reason) for t in targets]
        for event in events:
            ok, reason = validate_tag_event(event)
            if not ok:
                raise Refusal(f"tag not written: {reason}")
        for event in events:
            sink(event)
    verb = "removed" if args.remove else "tagged"
    if turns is not None:
        out.write(f"{verb} {args.tag} on {_labels(targets)}\n")
    else:
        names = ", ".join(t.label for t in targets[:3]) + (" ..." if len(targets) > 3 else "")
        out.write(f"{verb} {args.tag} on {len(targets)} request"
                  f"{'s' if len(targets) != 1 else ''}: {names}\n")
    for line in warnings:
        out.write(clean(line) + "\n")
    return 0


def _config_refusal(exc: BaseException) -> Refusal:
    """The refusal for a configuration the tag checks cannot read: the file (through
    ``exception_detail``) and the reason, ConfigError's own sentence, as ``/alr-tag``
    refuses it; shown whole and cleaned by ``refusal_text``. When that sentence already
    starts with the file (a parse or UTF-8 error), the file is named once, by it."""
    reason = str(exc)
    where = getattr(exc, "path", None)
    if where and reason.startswith(str(where)):
        return Refusal(f"config_error: config unreadable: {reason}; nothing was written")
    return Refusal(f"config_error: config unreadable ({exception_detail(exc)}): {reason}; "
                   "nothing was written")


def _checked_config_values() -> dict[str, Any]:
    """The configuration's values as the tag checks read them; a configuration that cannot
    be read is refused by name (``config_error``), as ``/alr-tag`` refuses it, never read as
    an empty one that would drop ``tag_checks = "refuse"`` unseen."""
    from alr_emit.config import ConfigError, load_config

    try:
        cwd: str | None = os.getcwd()
    except OSError:
        cwd = None
    try:
        return dict(load_config(cwd).values)
    except ConfigError as exc:
        raise _config_refusal(exc) from None


def _value_warnings(corpus: Corpus, targets: Sequence[TagTarget], new: str,
                    old: str | None = None) -> list[str]:
    """The ``tag_checks`` of ``new`` for a tag the shell adds (a plain ``alr tag``, a move
    that does not touch a session's tags in force), as ``/alr-tag add`` checks it: a
    ``(warning: ...; accepted)`` line each, or a refusal (nothing written) where the
    provisioned config sets ``tag_checks = "refuse"``. ``corpus`` is the caller's one read
    of the record file (its plans included) and ``targets`` what the tag goes on.
    A ``task:`` is judged against the one ``project:`` every targeted turn carries; with none
    or several nothing is judged. A new ``project:`` re-judges the ``task:`` each targeted turn
    already carries against the new project's issued plan (a project with no issued plan is
    unchecked), as ``/alr-tag add`` and ``/alr-tag move`` do. A key with no list is unchecked."""
    from alr_emit import commands
    from alr_emit.config import TAG_CHECKS_REFUSE
    from alr_emit.viewer import plan_cli

    projects = set()
    turn_tags: set[tuple[str, ...]] = set()
    for t in targets:
        if t.alr_id is not None:
            current = [corpus.lineage_of.get(t.alr_id, t.alr_id)]
        else:
            current = [a for a in corpus.current if corpus.records[a]["request_id"] == t.request_id]
        every = sorted({tag for a in current for tag in corpus.tags.get(a, [])})
        turn_tags.add(tuple(every))
        projects.add(frozenset(tag for tag in every if tag.startswith("project:")))
    carried = sorted(projects.pop()) if len(projects) == 1 else []
    values = _checked_config_values()
    # The plans the same read holds (the corpus keeps the valid ones, as plan show reads them).
    held = plan_cli.Held(list(corpus.plans))

    def tasks_of(project: str) -> set[str] | None:
        found = commands._plan_tasks(held, project)
        return None if found is None else set(found)

    if new.startswith("project:"):
        # The project changes: each distinct set of tags the turns carry is judged as
        # it would stand after the change, its own task: against the new project's plan.
        found = []
        for every in sorted(turn_tags):
            after = [tag for tag in every if tag != old and not tag.startswith("project:")]
            for item in commands.value_checks(list(every), [*after, new], values=values,
                                              env=os.environ, tasks_of=tasks_of):
                if item not in found:
                    found.append(item)
    else:
        found = commands.value_checks([], [*carried, new], values=values, env=os.environ,
                                      tasks_of=tasks_of)
    if found and values.get("tag_checks") == TAG_CHECKS_REFUSE:
        raise Refusal(f"{found[0][0]}: {found[0][1]}; nothing was written")
    return [f"(warning: {what}; accepted)" for _code, what in found]


def _live_tagger(given: str | None) -> str:
    """Who changes a live session's tags: ``--by``, else ``$ALR_TAGGER``, else the user
    name, as every ``alr tag`` resolves it; refused, never a traceback, when none is."""
    try:
        who = _tagger(given)
    except (KeyError, OSError, ImportError):     # no user database (a container)
        who = ""
    if not (who or "").strip():
        raise Refusal("--from-now needs --by NAME (who changes the tags; or set "
                      "$ALR_TAGGER); nothing was written")
    return who


def _cmd_live_session(args: argparse.Namespace, out: TextIO) -> int:
    """``alr tag --session <id> --from-now <tag>... [-<tag>...] --reason TEXT [--by NAME]``:
    the session's tags in force change from its next turn (``commands.shell_tag``); no
    past record is written. The session is found in the session store, which names its
    harness."""
    from alr_emit import commands
    from alr_emit.config import ConfigError

    if args.remove:
        raise Refusal("--from-now removes a tag written as -TAG: give no --remove; "
                      "nothing was written")
    if args.turns is not None:
        raise Refusal("--from-now changes the tags from the session's next turn: give no "
                      "--turns (to retag past turns, use --move without --from-now); "
                      "nothing was written")
    tags = list(getattr(args, "live_tags", None) or ([args.tag] if args.tag is not None else []))
    if not tags:
        raise Refusal("--from-now needs the tags to change: TAG to add, -TAG to remove; "
                      "nothing was written")
    if not (args.reason or "").strip():
        raise Refusal("--from-now needs --reason TEXT (why the tags change); nothing was "
                      "written")
    who = _live_tagger(args.by)
    try:
        found = commands.session_harnesses(args.request)
    except commands.MoveRefused as exc:
        raise Refusal(f"{exc.code}: {exc.detail}; nothing was written") from None
    if not found:
        raise Refusal(f"unknown_session: no session {_echo_id(args.request)} in this "
                      "machine's session state; nothing was written")
    if len(found) > 1:
        raise Refusal(f"ambiguous_session: session {_echo_id(args.request)} is a session of "
                      f"{', '.join(found)}; nothing was written")
    try:
        cwd: str | None = os.getcwd()
    except OSError:
        cwd = None
    ctx = commands.Context(harness=found[0], session_id=args.request, who=who, cwd=cwd)
    try:
        result = commands.shell_tag(ctx, tags, reason=args.reason, file=args.file)
    except commands.MoveRefused as exc:
        raise Refusal(f"{exc.code}: {exc.detail}; nothing was written") from None
    except ConfigError as exc:
        raise _config_refusal(exc) from None
    except ValueError as exc:      # an unreadable session state file names itself
        raise Refusal(f"session state unreadable ({exception_detail(exc)}); nothing was "
                      "written") from None
    if result.refused is not None:
        # /alr-tag's own refusal (its code and sentence), worded as the shell's refusals end.
        detail = result.text.split("): ", 1)[-1].removesuffix("; nothing changed")
        raise Refusal(f"{result.refused}: {detail}; nothing was written")
    said = result.text.removeprefix("alr tags: ").split("\n")
    out.write(clean(f"{found[0]} session {args.request}: {said[0]}") + "\n")
    for line in said[1:]:                 # the (warning: ...; accepted) lines
        out.write(clean(line) + "\n")
    return 0


def _cmd_move(args: argparse.Namespace, who: str, out: TextIO) -> int:
    old, new = args.move
    if args.tag is not None:
        raise Refusal("--move OLD NEW names both tags: give no TAG; nothing was written")
    if args.remove:
        raise Refusal("--move and --remove do not go together; nothing was written")
    check_move(old, new, args.reason)
    turns = parse_turns(args.turns) if args.turns is not None else None
    if not args.from_now:
        sink = JsonlSink(args.file)
        _require_records(sink)
        corpus = load([sink.path])
        targets, _key = tag_targets(corpus, args.request, session=args.session, turns=turns)
        warnings = _value_warnings(corpus, targets, new, old)
        move = write_move(args.file, args.request, old, new, reason=args.reason, by=who,
                          session=args.session, turns=turns)
        for line in move_lines(move, old, new):
            out.write(clean(line) + "\n")
        for line in warnings:
            out.write(clean(line) + "\n")
        out.write("tags in force for the session's next turns: unchanged "
                  "(--from-now changes them too)\n")
        return 0
    if not args.session:
        raise Refusal("--from-now changes a session's tags in force: add --session; "
                      "nothing was written")
    from alr_emit import commands
    from alr_emit.config import ConfigError

    sink = JsonlSink(args.file)
    _require_records(sink)
    key, records = select_session(load([sink.path]), args.request)
    harnesses = sorted({str(r.get("harness")) for r in records if r.get("harness")})
    if len(harnesses) != 1:
        raise Refusal(f"--from-now: session {_echo_id(key)}'s records name "
                      f"{', '.join(harnesses) or 'no harness'}, not one; nothing was written")
    ctx = commands.Context(harness=harnesses[0], session_id=key, who=who, cwd=os.getcwd())
    try:
        move, record, before, after, warnings = commands.move_session(
            ctx, old, new, reason=args.reason, by=who, file=sink.path, turns=turns,
            harness_only=False)
    except commands.MoveRefused as exc:
        # alr's own refusal: its code and its sentence (fixed text, the session's id).
        raise Refusal(f"{exc.code}: {exc.detail}; nothing was written") from None
    except ConfigError as exc:
        raise _config_refusal(exc) from None
    for line in move_lines(move, old, new):
        out.write(clean(line) + "\n")
    if record is None:
        out.write(clean(f"tags in force: unchanged ({' '.join(before) or '(none)'})") + "\n")
    else:
        out.write(clean(f"tags in force from turn {record['effective_from_turn']}: "
                        f"{' '.join(before) or '(none)'} -> {' '.join(after) or '(none)'}") + "\n")
    for line in warnings:
        out.write(clean(line) + "\n")
    return 0


PRICE_SOURCES = {
    "bundled": "source: bundled (shipped with this release)",
    "stored": "source: stored (by alr prices update or alr prices import)",
    "file": "source: per-run --price-book FILE (for this run only, never stored)",
}
KEY_ID_NOTE = "the first 16 hex digits of the SHA-256 of the built-in public key's 32 raw bytes"
# The longest model id, redirect target or note ``alr prices show`` prints from a
# book's metadata; a longer one is cut and ends ``...``.
METADATA_SHOWN_MAX_CHARS = 160


def _shown_text(value: object, limit: int = METADATA_SHOWN_MAX_CHARS) -> str:
    """``value`` as one clean display line, cut to ``limit`` characters."""
    text = render.clean(value)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def model_metadata_lines(book: Any) -> list[str]:
    """One line per model of an ``alr-prices/0.3`` book whose entry in use carries a
    ``deprecated`` date, a ``redirects_to`` target or a ``note``; nothing for another
    schema (its entries' unknown keys are ignored). The metadata never changes a price."""
    from alr_emit.viewer.pricebook import PRICES_SCHEMA_META

    if book.schema != PRICES_SCHEMA_META:
        return []
    lines = []
    for model in sorted(book.models):
        entry = book.models[model]
        parts = []
        if entry.get("deprecated"):
            parts.append(f"deprecated {_shown_text(entry['deprecated'])}")
        if entry.get("redirects_to"):
            parts.append(f"redirects to {_shown_text(entry['redirects_to'])}")
        if entry.get("note"):
            parts.append(f"note: {_shown_text(entry['note'])}")
        if parts:
            lines.append(f"model {_shown_text(model)}: " + "; ".join(parts))
    return lines


ORG_KEY_ID_NOTE = "the first 16 hex digits of the SHA-256 of its public key's 32 raw bytes"


def cmd_prices_show(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.viewer import orgkeys
    from alr_emit.viewer.pricebook import signing_key_id, stored_price_books

    book = _book(args)
    out.write(f"in use: {render.clean(book.version)}, "
              f"published {render.clean(book.published_at)}, "
              f"{len(book.models)} models ({render.clean(book.origin)})\n")
    out.write(PRICE_SOURCES.get(book.source, f"source: {render.clean(book.source)}") + "\n")
    key = signing_key_id(book)
    org = orgkeys.configured()
    signer = org.by_id(key)
    if signer is not None:
        # An organization key: by its configured name and its id, never the key itself.
        out.write(render.clean(f"signing key: {key}, the organization key {signer.name} from "
                               f"your config (key id: {ORG_KEY_ID_NOTE})") + "\n")
    elif key is not None:
        out.write(f"signing key: {key} (key id: {KEY_ID_NOTE})\n")
    elif book.source == "file":
        out.write("signing key: unsigned (a --price-book file is used without a signature "
                  "check)\n")
    else:
        # A stored book is used only when its signature verifies; this is a book
        # whose signature could not be read or checked again just now.
        out.write("signing key: not verified (its signature could not be checked again)\n")
    out.write(f"label: {render.clean(book.label)}\n")
    for note in book.notes:
        out.write(f"note: {render.clean(note)}\n")
    for line in model_metadata_lines(book):
        out.write(render.clean(line) + "\n")
    # Each stored file that is not used: refused, and named, beside the book in use above.
    for note in stored_price_books()[1]:
        out.write(f"refused, not in use: {render.clean(note)}\n")
    # Each organization key entry refused in the user config (price_book_keys).
    for note in org.refusals:
        out.write(f"refused, not in use: {render.clean(note)}\n")
    # The local rates beside the signed book: never signed, and they price only
    # metered figures, from entries declared paid.
    for rates_file in book.local_overlay.files:
        out.write(render.clean(f"local rates: {rates_file.path} ({rates_file.origin}; "
                               f"sha256 {rates_file.sha256[:16]}; unsigned, prices only "
                               "metered figures)") + "\n")
        for entry in rates_file.entries:
            out.write("  " + render.clean(entry.describe()) + "\n")
    for note in book.local_overlay.notes:
        out.write(f"local rates {render.clean(note)}\n")
    return 0


def cmd_prices_update(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.viewer import prices_update

    in_use = _book(argparse.Namespace(price_book=None))
    try:
        if args.dry_run:
            available, newer = prices_update.preview(in_use, args.url)
        else:
            _, _, message = prices_update.update(in_use, args.url)
    except prices_update.UpdateRefused as exc:
        raise Refusal(f"{exc}; nothing stored") from exc
    if not args.dry_run:
        out.write(render.clean(message) + "\n")
        return 0
    for name, book in (("available", available), ("in use", in_use)):
        out.write(f"{name}: {render.clean(book.version)}, "
                  f"published {render.clean(book.published_at)} ({render.clean(book.origin)})\n")
    if newer:
        out.write(f"dry run: nothing stored; without --dry-run, the book as of "
                  f"{render.clean(available.as_of)} would be stored\n")
    else:
        out.write("dry run: nothing stored; the book in use is already current\n")
    return 0


def cmd_prices_reset(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.viewer import prices_update

    def removed(path: Path) -> None:
        out.write(f"removed {render.clean(str(path))}\n")

    try:
        directory, done, kept = prices_update.reset(removed)
    except prices_update.ResetRefused as exc:       # alr's own sentence
        raise Refusal(str(exc)) from exc
    for path in kept:
        out.write(f"kept {render.clean(str(path))} (not a regular file)\n")
    if not done:
        out.write(f"no stored price books in {render.clean(str(directory))}; nothing removed\n")
        return 0
    book = _book(argparse.Namespace(price_book=None))
    out.write(f"in use: {render.clean(book.version)} ({render.clean(book.origin)})\n")
    return 0


def cmd_prices_import(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.viewer import prices_update

    in_use = _book(argparse.Namespace(price_book=None))
    try:
        _, _, message = prices_update.import_file(in_use, args.file, args.sig)
    except prices_update.UpdateRefused as exc:
        raise Refusal(f"{exc}; nothing stored") from exc
    out.write(render.clean(message) + "\n")
    return 0


def local_entry_from_args(args: argparse.Namespace) -> dict[str, Any]:
    """``alr prices local add``'s entry, checked as the reader checks it."""
    from alr_emit.viewer import local_rates

    if (args.model is None) == (args.provider is None):
        raise Refusal("name a MODEL or --provider VENDOR, one of them; nothing changed")
    rates = None
    if args.discount is None:
        if args.input is None or args.output is None:
            raise Refusal("give --input and --output (USD per million "
                          "tokens), or --discount PERCENT; nothing changed")
        rates = {"input": args.input, "output": args.output,
                 "cache_read": args.cache_read, "cache_write": args.cache_write}
    elif any(v is not None for v in (args.input, args.output, args.cache_read,
                                     args.cache_write)):
        raise Refusal("an entry is a rate or a discount, not both; nothing changed")
    try:
        return local_rates.new_entry(
            model=args.model, vendor=args.provider if args.model is None else args.vendor,
            rates=rates, discount=args.discount, paid=args.paid,
            effective_from=args.effective_from or "")
    except local_rates.LocalRatesError as exc:
        raise Refusal(f"{exc}; nothing changed") from exc


def confirm_problem(args: argparse.Namespace, digest: str) -> None:
    """Bind ``alr prices local add``'s save to its preview.

    ``--confirm DIGEST`` on a save refuses unless DIGEST is the entry digest
    the ``--dry-run`` preview printed for this exact entry. ``--interview``
    (the form an agent interview's commands always carry) makes the save
    refuse without ``--confirm``. A plain add, with neither, saves as before.
    """
    if args.dry_run and args.confirm is not None:
        raise Refusal("--confirm goes on the save, not on the --dry-run preview; "
                      "nothing changed")
    if args.dry_run:
        return
    if args.confirm is None:
        if args.interview:
            raise Refusal("an interview's save needs --confirm DIGEST, the entry digest its "
                          "--dry-run preview printed; run the preview again; nothing changed")
        return
    if args.confirm != digest:
        raise Refusal("--confirm does not match this entry's digest, so this is not the "
                      "entry the preview showed; run the preview again; nothing changed")


def cmd_prices_local(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.viewer import local_rates

    try:
        if args.local_command in ("add", "rm"):
            path = local_rates.user_rates_path()
        if args.local_command == "add":
            raw = local_entry_from_args(args)
            digest = local_rates.entry_digest(raw)
            confirm_problem(args, digest)
            entries = local_rates.add(path, raw, dry_run=args.dry_run)
            if args.dry_run:
                out.write(f"would add {len(entries)}. {local_rates.describe_raw(raw)}\n")
                out.write(f"dry run: nothing written; without --dry-run, alr writes "
                          f"{render.clean(str(path))}\n")
                out.write(f"entry digest: {digest} (to save exactly this entry, run the same "
                          f"command without --dry-run and with --confirm {digest})\n")
            else:
                out.write(f"added {len(entries)}. {local_rates.describe_raw(raw)}\n")
                out.write(f"wrote {render.clean(str(path))}\n")
            if not raw["paid"]:
                out.write("note: not declared paid, so this entry prices nothing; add it "
                          "with --paid if this is the rate you pay\n")
            return 0
        if args.local_command == "rm":
            gone = local_rates.remove(path, args.number)
            out.write(f"removed {args.number}. {local_rates.describe_raw(gone)}\n")
            out.write(f"wrote {render.clean(str(path))}\n")
            return 0
    except local_rates.LocalRatesError as exc:
        raise Refusal(str(exc)) from exc
    for line in local_list_lines():
        out.write(render.clean(line) + "\n")
    return 0


def local_list_lines(cwd: str | os.PathLike[str] | None = None) -> list[str]:
    """``alr prices local list``: each entry with its file, then each refusal."""
    from alr_emit.viewer import local_rates

    lines = []
    path = None
    try:
        path = local_rates.user_rates_path()
        stored = local_rates.raw_entries(path)
    except local_rates.LocalRatesError as exc:
        stored = []
        lines.append(f"refused, not in use: {render.clean(str(exc))}")
    if stored:
        lines.append(f"local rates file: {render.clean(str(path))} (yours)")
        lines += [f"  {i}. {local_rates.describe_raw(raw)}" for i, raw in enumerate(stored, 1)]
    elif not lines:
        lines.append(f"no local rates ({render.clean(str(path))} has none); add one with "
                     "alr prices local add")
    loaded = local_rates.load(cwd)
    for rates_file in loaded.files:
        if rates_file.origin != local_rates.ORIGIN_REPO:
            continue
        paid = ("you declared you pay these (project_rates_paid)" if loaded.project_paid
                else "not declared paid: they price nothing")
        lines.append(f"local rates file: {render.clean(rates_file.path)} (the repository's, "
                     f"trusted with alr trust; {paid})")
        lines += [f"  - {e.describe().split('; ', 1)[0]}" for e in rates_file.entries]
    # The user's own file is listed above, each refused entry in its place.
    # (A refused local_rates setting is listed above too, once.)
    lines += [render.clean(n) for n in loaded.notes
              if render.clean(n) not in lines
              and (path is None or render.clean(str(path)) not in n)]
    return lines


def _hermes_check(args: argparse.Namespace) -> list[tuple[str, str]]:
    """``alr check`` for Hermes (rc-0.1c): its ``(level, text)`` lines."""
    from alr_emit import kit

    try:
        return list(kit.hermes_check(_config_home(args), _hermes_home(args)))
    except kit.KitError as exc:
        return [("problem", refusal_message(exc))]


def _hermes_lines(args: argparse.Namespace, out: TextIO) -> tuple[bool, bool]:
    """Print the Hermes lines; True if there are any, and whether one is a problem."""
    lines = _hermes_check(args)
    for level, text in lines:
        out.write(("problem: hermes: " if level == "problem" else "hermes: ") + shown(text) + "\n")
    return bool(lines), any(level == "problem" for level, _ in lines)


def _config_refused_lines(home: Path | None = None, *, project: bool = True) -> list[str]:
    """``alr check``: each config value refused where it was set (a project
    file's ``log_dir`` or billing label, a lower layer's ``profile``), as
    ``/alr-ctl config`` lists it, cleaned. A config that cannot be read is
    reported once, by the record reader (``required_tags not checked``).
    A refusal from the environment names no file (it has none).

    With ``home`` (``alr check --home DIR``) the lines are that home's: its
    user config (``DIR/.config/openalr/config.toml``) and the environment,
    never the project file of the directory ``alr`` runs in. With ``project``
    false (``alr check --hermes-home DIR``) there is no project layer either."""
    env: Mapping[str, str] = os.environ
    cwd: str | None = None
    if home is None and project:
        try:
            cwd = os.getcwd()
        except OSError:      # the working directory was deleted: no project layer
            cwd = None
    elif home is not None:
        env = {k: v for k, v in os.environ.items() if k != "XDG_CONFIG_HOME"}
        env["HOME"] = env["USERPROFILE"] = str(home)
    try:
        cfg = load_config(cwd, env)
    except (ConfigError, OSError):
        return []
    from alr_emit import config as cf
    from alr_emit.commands import _value_shown

    files = {"user": cfg.user_path, "project": cfg.project_path}
    lines = project_file_lines(cfg, env)
    summary = cf.project_refusal_line(cfg)
    if summary is not None:
        # A warning, never a failed check: alr check stays usable in a hostile clone.
        lines.append(clean("warning: " + summary))
    # An organization key is shown by name and key id, never in full (_value_shown).
    lines += [clean(f"config: {k} = "
                    f"{_value_shown(k, v, clean) if k == cf.PRICE_BOOK_KEYS else attempt_text(v)}"
                    f" from {src}"
                    + (f" ({files[src]})" if files.get(src) else "")
                    + f": refused ({refusal_reason(k, src, cfg.profile)})")
              for k, v, src in cfg.refused if src != "project"]
    # Every routing attempt the user's [routing] table refused, with its reason.
    lines += [clean(f"warning: routing: {k} = {cf.route_text(v)} from {src}"
                    + (f" ({files[src]})" if files.get(src) else "")
                    + f": refused ({why})")
              for k, v, src, why in cfg.routing_refused]
    # alr's own words about a config entry that was not read, naming its file.
    lines += [clean(f"config: {note}" + (f" ({files[src]})" if files.get(src) else ""))
              for src, note in cfg.notes]
    # Each value set anywhere but the defaults, with where it came from (a
    # routed value: the project file, its hash and the user rule that let it in).
    lines += [clean(f"config: {k} = {_value_shown(k, cfg.values[k], clean)}  "
                    f"({cf.routing_source(cfg, k) or cf.source_label(cfg, cfg.sources[k])})")
              for k in cf.KEYS if cfg.sources[k] != "default"]
    return lines + record_mode_lines(cfg, env)


def record_mode_lines(cfg, env: Mapping[str, str]) -> list[str]:
    """``alr check`` on POSIX: the record file when its mode is looser than
    ``record_file_mode``. Reported, never changed (no silent chmod), and only
    when ``record_file_mode`` is set: a file older than the key (an upgrade)
    is not warned about until its owner chooses a mode. The file is named
    in a short form: ``~/...`` under the home, else its directory's name
    and its own, never an absolute path."""
    from alr_emit import config as cf

    if os.name == "nt":
        return []                 # no such mode on Windows: the key has no effect there
    if cfg.sources.get("record_file_mode", "default") == "default":
        return []
    want = cf.RECORD_FILE_MODES.get(cfg.values.get("record_file_mode"), 0o600)
    try:
        path = cf.record_file(cfg, env)
        have = os.stat(path).st_mode & 0o777
    except (OSError, ValueError):
        return []
    if not have & ~want:
        return []
    return [clean(f"warning: record file {short_path(path, env)} is mode {have:04o}, "
                  f"looser than record_file_mode {want:04o}; alr does not change it "
                  f"(chmod {want:o} it to match)")]


def short_path(path: Path, env: Mapping[str, str]) -> str:
    """``path`` without the absolute part: ``~/<rest>`` when it is under the
    home, else ``.../<directory>/<name>``."""
    from alr_emit.paths import home_dir

    path = Path(path)
    try:
        return "~/" + path.relative_to(home_dir(env)).as_posix()
    except (ValueError, OSError):
        return f".../{path.parent.name}/{path.name}" if path.parent.name else path.name


def project_file_lines(cfg, env: Mapping[str, str]) -> list[str]:
    """``alr check``: the project file, its trust state, and when it is not
    applied, what it would set (the ``alr trust`` question's text)."""
    from alr_emit import config as cf
    from alr_emit import trust

    path = cfg.project_path
    if path is None:
        return []
    where = clean(str(path))
    root = clean(str(path.parent.parent))
    state = cfg.project_trust
    if state == cf.TRUST_OFF:
        return [f'config: project file {where}: ignored (repo_settings = "off")']
    if isinstance(cfg.project_error, cf.ProjectOutsideError):
        return [f"warning: project file {where}: refused, it resolves outside the "
                "repository; it contributes nothing"]
    if cfg.project_error is not None:
        return [f"warning: project file {where}: unreadable "
                f"({exception_detail(cfg.project_error)}); it contributes nothing"]
    if state in cf.APPLIED_TRUST:
        return [f"config: project file {where}: repo ({state})"]
    lines: list[str] = []
    if state == cf.TRUST_CHANGED:
        lines.append(f"warning: project file {where}: changed since it was trusted "
                     f"(sha256 {(cfg.trusted_sha256 or '')[:16]} now "
                     f"{(cfg.project_sha256 or '')[:16]}); its settings are ignored")
        diff = trust.changes(trust.snapshot(cfg.trusted_sha256 or "", env), cfg.project_pending)
        if diff is None:
            lines.append("  the trusted file is not kept, so its keys cannot be compared")
        else:
            for name, keys in zip(("added", "removed", "changed"), diff):
                if keys:
                    lines.append(f"  keys {name}: " + clean(cf.name_list(keys)))
    else:
        lines.append(f"warning: project file {where}: untrusted; its settings are ignored")
    pending = cfg.project_pending or {}
    lines += ["  " + line for line in trust.summary_lines(
        path, cfg, pending, trust.refused_names(pending, cfg.routing_modes),
        cfg.routing_modes)]
    lines.append(f"  Use them? Run: alr trust {root}")
    return lines


def check_doc(corpus: Corpus) -> dict[str, Any]:
    """What ``alr check`` reports about the record files, as values; the text
    output is rendered from this, so the two say the same."""
    return {
        "records": len(corpus.records),
        "current": len(corpus.current),
        "grades": len(corpus.grades),
        "cost_corrections": len(corpus.corrections),
        "tag_events": len(corpus.tag_events),
        "other_schemas": dict(sorted(corpus.other.items())),
        "problems": [str(p) for p in corpus.problems],
        # An alr_id repeated as exact copies, read as one record: a warning, never a problem.
        "collapsed_repeats": [{"alr_id": a, "places": list(places)}
                              for a, places in sorted(corpus.collapsed.items())],
        "ignored_supersedes": [{"alr_id": a, "reason": r}
                               for a, r in sorted(corpus.ignored_links.items())],
        "ambiguous_cost_corrections": [{"correction_id": c, "reason": r}
                                       for c, r in sorted(corpus.ambiguous_corrections.items())],
        "ignored_cost_corrections": [{"correction_id": c, "reason": r}
                                     for c, r in sorted(corpus.ignored_corrections.items())],
        "unmatched_tag_events": [
            {"tag_id": e["tag_id"], "reason": reason, "action": e["action"], "tag": e["tag"],
             "request_id": e["request_id"], "alr_id": e.get("alr_id")}
            for e, reason in corpus.unmatched_tags],
        "notes": [{"alr_id": a, "note": n} for a in sorted(corpus.records)
                  for n in record_notes(corpus.records[a])],
        "required_tags_missing": [
            {"key": k, "alr_ids": list(ids)}
            for k, ids in sorted(corpus.missing_required(include_synthetic=True).items())],
        "ambiguous_reserved_tags": [
            {"alr_id": a, "keys": [{"key": k, "values": list(reserved_tags(corpus.tags[a]).values[k])}
                                   for k in keys]}
            for a, keys in sorted(corpus.ambiguous_tags.items())],
        # Two or more work_type: values make a record non-conforming (one kind of work per
        # record); it is booked in the (ambiguous) row, never under either type.
        "nonconforming_work_type": [a for a, keys in sorted(corpus.ambiguous_tags.items())
                                    if "work_type" in keys],
    }


def _echo(value: Any) -> str:
    return escaped(value if isinstance(value, str) else json.dumps(value))


def _echo_id(value: Any) -> str:
    return escaped_id(value if isinstance(value, str) else json.dumps(value))


def _check_lines(doc: dict[str, Any]) -> list[str]:
    out = [f"{doc['records']} records ({doc['current']} current), "
           f"{doc['grades']} grades, {doc['cost_corrections']} cost corrections, "
           f"{doc['tag_events']} tag events"]
    out += [f"{count} documents of another schema: {schema}"
            for schema, count in sorted(doc["other_schemas"].items())]
    out += [f"problem: {p}" for p in doc["problems"]]
    out += [f"warning: alr_id {_echo_id(c['alr_id'])} repeated {len(c['places'])} times as exact "
            f"copies ({', '.join(c['places'])}); read as one record"
            for c in doc["collapsed_repeats"]]
    # Every value taken from a file is echoed in its safe form (an id by
    # jsonl.escaped_id, any other value by jsonl.escaped).
    out += [f"ignored supersedes link on {_echo_id(i['alr_id'])}: {i['reason']}"
            for i in doc["ignored_supersedes"]]
    out += [f"ambiguous cost correction {_echo_id(i['correction_id'])}: {i['reason']}"
            for i in doc["ambiguous_cost_corrections"]]
    out += [f"ignored cost correction {_echo_id(i['correction_id'])}: {i['reason']}"
            for i in doc["ignored_cost_corrections"]]
    for e in doc["unmatched_tag_events"]:
        scope = f" record {_echo_id(e['alr_id'])}" if e.get("alr_id") else ""
        out.append(f"unmatched tag event {_echo_id(e['tag_id'])} ({e['reason']}): "
                   f"{_echo(e['action'])} {_echo(e['tag'])} on request "
                   f"{_echo_id(e['request_id'])}{scope}")
    out += [f"note: record {_echo_id(n['alr_id'])}: {render.clean(n['note'])}"
            for n in doc["notes"]]
    out += [f"warning: {len(m['alr_ids'])} records carry no {_echo(m['key'])}: tag (required_tags): "
            f"{', '.join(_echo_id(a) for a in m['alr_ids'][:5])}"
            f"{', ...' if len(m['alr_ids']) > 5 else ''}"
            for m in doc["required_tags_missing"]]
    for item in doc["ambiguous_reserved_tags"]:
        detail = "; ".join(f"{_echo(k['key'])}: " + " / ".join(_echo(v) for v in k["values"])
                           for k in item["keys"])
        out.append(f"warning: record {_echo_id(item['alr_id'])} holds two values of a reserved tag key, "
                   f"not allocated to either: {detail}")
    bad = doc["nonconforming_work_type"]
    if bad:
        out.append(f"warning: {len(bad)} {'record holds' if len(bad) == 1 else 'records hold'} two or more "
                   "work_type: values (non-conforming; shown in the (ambiguous) row, never "
                   f"under either type): {', '.join(_echo_id(a) for a in bad[:5])}"
                   f"{', ...' if len(bad) > 5 else ''}")
    return out


# The one sink line of `alr check --hermes-home DIR` with no --home: no probe ran.
HERMES_HOME_NOT_PROBED = (
    "otel-sink: not probed: --hermes-home names a Hermes directory, which holds no sink "
    "settings file, and no alr home is named; run alr check, or alr check --home DIR, "
    "to probe one")


def cmd_check(args: argparse.Namespace, out: TextIO) -> int:
    # The machine check (no FILES, or a home named) covers Hermes too; a
    # check of named files reads only those files.
    as_json = args.json
    hermes_lines: list[tuple[str, str]] = []
    hermes, hermes_bad = False, False
    checked = not args.files or bool(args.home) or args.hermes_home is not None
    if checked:
        if as_json:
            hermes_lines = _hermes_check(args)
            hermes = bool(hermes_lines)
            hermes_bad = any(level == "problem" for level, _ in hermes_lines)
        else:
            hermes, hermes_bad = _hermes_lines(args, out)
    hermes_doc = {"checked": checked,
                  "lines": [{"level": level, "text": text} for level, text in hermes_lines]}
    # A named home (--home or --hermes-home) is checked, never the project
    # file of the directory alr runs in.
    config_lines = (_config_refused_lines(_config_home(args) if args.home else None,
                                          project=args.hermes_home is None)
                    if checked else [])
    if checked and not args.home and args.hermes_home is None:
        config_lines += local_check_lines()
    if not as_json:
        out.writelines(line + "\n" for line in config_lines)
        if checked and args.home:
            # A running alr otel-sink, probed on the loopback interface only, when
            # alr otel-env wrote its settings file; informational, never the exit status.
            # With --home DIR, the settings file of that home's state directory.
            from alr_emit import otel_probe
            out.writelines(clean(line) + "\n" for line in otel_probe.check_lines(_home_env(args)))
        elif checked and args.hermes_home is None:
            from alr_emit import otel_probe
            out.writelines(clean(line) + "\n" for line in otel_probe.check_lines())
        elif checked:
            # With --hermes-home DIR alone no home is named, and a Hermes directory holds
            # no sink settings file: nothing is probed (never the person's own file), and
            # one line says so, so a skipped probe never reads as nothing to report.
            out.write(clean(HERMES_HOME_NOT_PROBED) + "\n")
        if checked:
            # This Python's OpenSSL, when it is older than syslog over TLS supports.
            from alr_emit.syslog_send import openssl_check_lines
            out.writelines(line + "\n" for line in openssl_check_lines())
    config_doc = {"checked": checked, "lines": config_lines}
    try:
        corpus = _corpus(args)
    except Refusal as exc:
        if not hermes:
            raise
        if as_json:
            _dump({"schema": CHECK_SCHEMA, "ok": not hermes_bad, "records_unavailable": str(exc),
                   "hermes": hermes_doc, "config": config_doc}, out)
        else:
            out.write(refusal_text(exc) + "\n")
        return 1 if hermes_bad else 0
    doc = check_doc(corpus)
    from alr_emit.viewer import ev as ev_mod
    from alr_emit.viewer.plan_cli import check_lines
    plan_lines, plan_bad = check_lines(corpus.plans, corpus.acceptances, corpus.plan_problems)
    # Turns of a planned task whose client, cost_center or work_type is not the plan's:
    # warnings only; nothing is changed or written.
    doc["plan_tag_mismatches"] = ev_mod.tag_mismatches(corpus) if corpus.plans else []
    plan_lines += ev_mod.tag_mismatch_lines(doc["plan_tag_mismatches"])
    # The client and cost-center list files' problems and warnings, by file and line: a
    # problem fails the check (a broken list would turn its tag check off unseen).
    from alr_emit import tag_lists
    doc["list_problems"] = tag_lists.problem_items()
    list_lines, list_bad = tag_lists.problem_lines()
    plan_lines += list_lines
    bad = bool(corpus.problems) or hermes_bad or plan_bad or list_bad
    if as_json:
        # The plan and acceptance problems lead the list, as their lines precede the
        # records' problems in the text; each as the text prints it after "problem: ".
        lead = "problem: "
        doc["problems"] = [line[len(lead):] for line in plan_lines
                           if line.startswith(lead)] + doc["problems"]
        _dump({"schema": CHECK_SCHEMA, "ok": not bad, **doc, "hermes": hermes_doc,
               "config": config_doc}, out)
        return 1 if bad else 0
    lines = _check_lines(doc)
    # The plan and acceptance lines follow the documents of another schema.
    at = 1 + len(doc["other_schemas"])
    lines[at:at] = plan_lines
    out.writelines(clean(line) + "\n" for line in lines)
    return 1 if bad else 0


def cmd_projects_check(args: argparse.Namespace, out: TextIO) -> int:
    """Exit 0 when no record's project code is missing from the list and the list
    has no problem; 1 otherwise; 2 when the named list cannot be found."""
    from alr_emit import projects
    from alr_emit.viewer import projects_check

    try:
        listing = projects.open_list(args.projects)
    except projects.ProjectsError as exc:
        print(f"alr: {refusal_text(exc)}", file=sys.stderr)
        return 2
    corpus = _corpus(args)
    report = projects_check.build_report(
        corpus, _book(args), listing.rows, listing.problems,
        source=listing.discovery.source if listing.discovery.path else None,
        path=str(listing.discovery.path) if listing.discovery.path else None,
        include_synthetic=args.include_synthetic)
    if args.json:
        json.dump(report, out, indent=2, sort_keys=True)
        out.write("\n")
    else:
        for line in projects_check.render_lines(report, str(listing.discovery.looked_at)):
            out.write(clean(line) + "\n")
    return projects_check.exit_status(report)


def preview_heading(verb: str, harness: str, changes: bool) -> str:
    """The line a preview opens with (``alr install|uninstall`` without --yes):
    what it is, and that nothing is written yet. ("plan" in alr means a cost
    plan, so a preview is never called one.)"""
    what = (f"alr {verb} {clean(harness)} would make these changes. Nothing is written "
            "until you run it with --yes." if changes
            else f"alr {verb} {clean(harness)} would change nothing.")
    return f"{verb.capitalize()} preview: {what}\n"


def _show(plan, out: TextIO, heading: str = "") -> None:
    """An install or uninstall preview, after ``heading`` (none with --yes).
    Each path and note is ``clean``: a value (a --hermes-home or $HERMES_HOME
    path) shows as one line, and only alr's own ``Lines`` start a line."""
    out.write(heading)
    for change in plan.changes:
        out.write(f"{clean(change.path)}: {clean(change.summary)}\n")
        out.write(change.diff())
    for note in plan.notes:
        out.write(shown(note) + "\n")


def _config_home(args: argparse.Namespace) -> Path:
    """The harness's config home, where install and uninstall write a harness's
    settings (and the kit keeps its record of them): --home, else the OS user home the
    harnesses read (Path.home(): %USERPROFILE% on Windows, $HOME on POSIX)."""
    return Path(args.home).expanduser() if args.home else Path.home()


def _home_env(args: argparse.Namespace) -> dict[str, str]:
    """This process's environment with the home that ``--home`` names as its home
    (``HOME`` and ``USERPROFILE``), and without ``ALR_EMIT_HOME`` and
    ``XDG_STATE_HOME``: those name the person's own state directory, so the state
    directory alr resolves from it is always the named home's, never your own."""
    home = str(Path(args.home).expanduser())
    env = {k: v for k, v in os.environ.items() if k not in ("ALR_EMIT_HOME", "XDG_STATE_HOME")}
    return {**env, "HOME": home, "USERPROFILE": home}


def _records_home(args: argparse.Namespace) -> Path:
    """alr's own home, where the emitters write the record file and its lock, so
    --purge finds what the hooks wrote: --home, else paths.home_dir ($HOME, then
    %USERPROFILE%). On POSIX, and wherever HOME and USERPROFILE agree, the two homes
    are one directory."""
    return Path(args.home).expanduser() if args.home else home_dir()


def _hermes_home(args: argparse.Namespace) -> Path | None:
    if args.hermes_home is None:
        return None
    if not args.hermes_home.strip():
        raise Refusal("--hermes-home needs a directory")
    return Path(args.hermes_home)


def cmd_install(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit import kit

    wheel = Path(args.wheel) if args.wheel else None
    try:
        plan = kit.get(args.harness, _hermes_home(args), wheel).install(_config_home(args))
        _show(plan, out, "" if args.yes else
              preview_heading("install", args.harness, not plan.empty))
        # A blocker refuses whether or not anything is left to write: current
        # files with Hermes gone are not an install, let alone a
        # proven one. Only a preview of a plan with changes left says so and
        # exits 0 (it changes nothing, and names what --yes would refuse).
        if plan.blocker and (args.yes or plan.empty):
            raise Refusal(Lines(plan.blocker, "nothing changed"))
        if plan.empty:
            return 0            # its notes already said each file is installed
        if not args.yes:
            out.write("nothing changed; " + ("--yes refuses until that is fixed\n" if plan.blocker
                                             else "run again with --yes to apply these "
                                                  "changes\n"))
            return 0
        kit.carry_out(plan, out)
    except kit.KitError as exc:
        raise Refusal(refusal_message(exc)) from exc
    out.write(f"installed for {args.harness}\n")
    return 0


def cmd_uninstall(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit import kit

    home = _config_home(args)
    try:
        plan = kit.get(args.harness, _hermes_home(args)).uninstall(home)
    except kit.KitError as exc:
        raise Refusal(refusal_message(exc)) from exc
    # With --purge the records to delete are found below: the heading says
    # "would make these changes" for them too.
    _show(plan, out, "" if args.yes else
          preview_heading("uninstall", args.harness, not plan.empty or args.purge))
    purges: list[purge_mod.FilePurge] = []
    left: list[Path] = []      # record files gone, their locks left by a writer
    names = purge_mod.record_names(args.harness)
    if args.purge:
        found = kit.purge_paths(_records_home(args), dict(os.environ))
        sinks = [p for p in found if not p.name.endswith(LOCK_SUFFIX)]
        left = [record for record in (Path(str(p)[:-len(LOCK_SUFFIX)]) for p in found
                                      if p.name.endswith(LOCK_SUFFIX))
                if purge_mod.left_lock(record) is not None]
        try:
            purges = [purge_mod.plan(p, names) for p in sinks]
        except purge_mod.PurgeRefused as exc:
            raise Refusal(Lines(str(exc), "nothing changed")) from exc
    for item in purges:
        out.write(f"{clean(item.path)}: delete {item.records} documents of {args.harness} (--purge); "
                  f"{item.keep - len(item.unreadable)} other documents stay\n")
        for line in item.delete[:purge_mod.LIST_LIMIT]:
            out.write(f"  delete {render.clean(line)}\n")
        if len(item.delete) > purge_mod.LIST_LIMIT:
            out.write(f"  ... and {len(item.delete) - purge_mod.LIST_LIMIT} more\n")
        # A line the strict reader refuses is never deleted; each is named.
        out.writelines(render.clean(f"{item.path}:{number}: kept, {reason}; alr check lists it")
                       + "\n" for number, reason in item.unreadable)
        # An amendment whose owner a refused line may be is kept; each is named once.
        out.writelines(render.clean(f"{item.path}:{number}: kept, owner unknown (a line here "
                                    "could not be read)") + "\n"
                       for number in item.owner_unknown)
    out.writelines(f"{clean(purge_mod.left_lock(record))}: remove the lock a writer left "
                   "(--purge)\n" for record in left)
    wanted = any(item.records for item in purges) or bool(left)
    if plan.empty and not wanted:
        return 0
    if not args.yes:
        out.write("nothing changed; run again with --yes to apply these changes\n")
        return 0
    try:
        kit.carry_out(plan, out)
    except kit.KitError as exc:
        raise Refusal(refusal_message(exc)) from exc
    deleted = 0
    try:
        for item in purges:
            deleted += purge_mod.carry_out(item.path, names)
            if args.harness == "grok":  # the Grok emitter replays its own files: it reads this
                from alr_emit.adapters import grok_tui
                grok_tui.note_purged(item.path, dict(os.environ))
        for record in left:
            purge_mod.remove_left_lock(record)
    except purge_mod.PurgeRefused as exc:
        raise Refusal(str(exc)) from exc
    out.write(f"uninstalled for {args.harness}"
              + (f"; {deleted} records deleted" if args.purge else "; records kept") + "\n")
    if args.purge and args.harness == "grok":
        out.write("a later 'alr-emit-grok-tui backfill' replays only sessions with turns "
                  "that have no record, and never writes again a record of a turn that "
                  "ended before this purge\n")
    return 0


def cmd_syslog_send(args: argparse.Namespace, out: TextIO) -> int:
    # Imported here, never at module level: no hook or emit path reaches it.
    from alr_emit import syslog_send

    try:
        return syslog_send.run(args, out)
    except syslog_send.Refused as exc:
        raise Refusal(refusal_message(exc)) from exc


def cmd_send(args: argparse.Namespace, out: TextIO) -> int:
    # Imported here, never at module level: no hook or emit path reaches either,
    # and the network half (``send``) only when the command sends.
    from alr_emit import send_plan

    try:
        plan = send_plan.prepare(args)
        if args.dry_run:
            return send_plan.dry_run(plan, out)
        from alr_emit import send

        return send.run(plan, out)
    except send_plan.Refused as exc:
        raise Refusal(refusal_message(exc)) from exc


def _quiet_error(parser: argparse.ArgumentParser):
    """``parser.error`` that never repeats what was typed (``alr send``: an argument
    may be a secret typed in the wrong place)."""
    def error(message: str):
        from alr_emit.send_plan import UNKNOWN_ARGUMENT

        parser.print_usage(sys.stderr)
        print(UNKNOWN_ARGUMENT, file=sys.stderr)
        raise SystemExit(2)
    return error


def cmd_export(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.viewer import export

    if args.redact_key_file and not args.redact:
        raise Refusal("--redact-key-file needs --redact; nothing was written")
    try:
        return export.run(args, out)
    except export.Refused as exc:
        raise Refusal(refusal_message(exc)) from exc


def cmd_hook(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit import kit

    target = kit.HOOK_TARGETS.get(args.harness)
    if target is None:
        # A hook must never break the harness: say so and exit 0.
        print(f"alr hook: no emitter for {args.harness!r}", file=sys.stderr)
        return 0
    return target(list(args.args))


def cmd_otel_sink(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit import otel

    try:
        token = otel.sink_token()
        # The spool is the hooks' own (the state directory): they read no other.
        server = otel.make_server(args.host, args.port, otel.Spool(), token=token,
                                  announce_to=out)
    except ValueError as exc:       # alr's own sentence (loopback only, the token)
        raise Refusal(str(exc)) from exc
    except OSError as exc:          # the token file or the port: the class and the file
        raise Refusal(f"the sink cannot start ({exception_detail(exc)})") from exc
    host, port = server.server_address[:2]
    held = None
    if getattr(args, "pid_file", False):    # started by alr otel start: own the pid file
        import signal

        from alr_emit import otel_ctl

        try:
            # its own start stamp beside its pid: alr otel stop ends only this process
            held = otel.hold_pid_file(otel.pid_path(), port,
                                      start=otel_ctl.process_start(os.getpid()))
        except (ValueError, OSError) as exc:
            server.server_close()
            raise Refusal(f"the sink cannot start ({exception_detail(exc)})") from exc

        def _terminate(*_: Any) -> None:    # alr otel stop's SIGTERM: a clean exit
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, _terminate)
        if hasattr(signal, "SIGBREAK"):     # Windows: a console's CTRL_BREAK, the same exit
            signal.signal(signal.SIGBREAK, _terminate)
    # Never the token itself (a startup line ends up in logs): where it is kept.
    out.write(f"alr otel-sink: listening on {otel.endpoint(host, port, '<token>')}, where "
              f"<token> is the text of {clean(otel.token_path())}, readable by you only "
              f"(spool {clean(otel.Spool().dir)}); 'alr otel-env' writes Claude Code's "
              "settings for it to a private file to source\n")
    out.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if held is not None:
            otel.release_pid_file(otel.pid_path(), held)
    return 0


def cmd_otel_env(args: argparse.Namespace, out: TextIO) -> int:
    """``alr otel-env``: write Claude Code's telemetry settings for the sink to a 0600 file."""
    import shlex

    from alr_emit import otel

    try:
        if args.file:
            path = Path(args.file)
        else:
            path = otel.env_path()
            otel.refuse_linked_chain()      # never through a linked <state> or <state>/otel
            otel.private_dir(path.parent)
        token = otel.sink_token()      # made here as alr otel-sink would, when there is none
        if not token:
            raise Refusal(f"the sink token file {clean(otel.token_path())} is empty; delete it "
                          "and run this again (it makes a new token)")
        otel.write_settings(path, otel.telemetry_settings(token))
    except ValueError as exc:   # otel's own sentences (SettingsRefused, a non-UTF-8 token file)
        raise Refusal(str(exc)) from exc
    except OSError as exc:                  # the class and the file, never a byte of it
        raise Refusal(f"cannot write the settings file ({exception_detail(exc)})") from exc
    # Never the token: the file's path and the line that loads it.
    out.write(f"alr otel-env: wrote Claude Code's telemetry settings for alr otel-sink to "
              f"{clean(path)} (readable by you only: it holds the sink's token)\n")
    out.write(f"load them in the shell you start claude from: . {clean(shlex.quote(str(path)))}\n")
    return 0


def cmd_otel(args: argparse.Namespace, out: TextIO) -> int:
    """``alr otel start|stop|status``: the sink in the background and Claude Code's
    telemetry settings for it, in the user settings file (``otel_ctl``)."""
    from alr_emit import otel_ctl

    env = _home_env(args) if args.home else dict(os.environ)
    verb = args.otel_command
    extra = {"port": args.port} if verb == "start" else {}
    try:
        return getattr(otel_ctl, verb)(env=env, home=_config_home(args), out=out, **extra)
    except ValueError as exc:       # otel_ctl's own sentences: never the token or a value
        raise Refusal(f"alr otel {verb}: {exc}") from exc
    except OSError as exc:          # the class and the file, never a byte of it
        raise Refusal(f"alr otel {verb}: {exception_detail(exc)}") from exc


def _as_of(text: str):
    try:
        return instant(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{escaped(text)} is not an RFC 3339 date-time with an offset "
            "(for example 2026-10-26T00:00:00Z)") from exc


def cmd_ev(args: argparse.Namespace, out: TextIO) -> int:
    """``alr ev``: earned value per plan (SPEC section 9.3), read-only."""
    from alr_emit.viewer import ev

    from alr_emit.viewer.plan_cli import configured_project

    project = args.project if args.project is not None else configured_project()
    doc = ev.report(_corpus(args), args.as_of, project=project)
    if args.json:
        return _dump(doc, out)
    out.writelines(line + "\n" for line in ev.lines(doc))
    return 0


class HelpFormatter(argparse.HelpFormatter):
    """argparse's formatter, wrapping help only at spaces: textwrap's default
    breaks at a hyphen, so a flag such as --from-now could end one line as
    "--from-" at some terminal widths."""

    def _split_lines(self, text: str, width: int) -> list[str]:
        import textwrap

        text = self._whitespace_matcher.sub(" ", text).strip()
        return textwrap.wrap(text, width, break_on_hyphens=False)

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        import textwrap

        text = self._whitespace_matcher.sub(" ", text).strip()
        return textwrap.fill(text, width, initial_indent=indent,
                             subsequent_indent=indent, break_on_hyphens=False)


class ArgumentParser(argparse.ArgumentParser):
    """The ``alr`` parser: HelpFormatter unless told otherwise. A subparser
    is made by its parent's class, so every subcommand at every depth gets it."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("formatter_class", HelpFormatter)
        super().__init__(*args, **kwargs)


# ``alr otel stop --help``: what stop does when several settings files use one sink.
OTEL_DESCRIPTIONS = {
    "stop": ("Removes the settings alr otel start set in one settings file, where you have not "
             "changed them, and detaches that file from the sink: the --home one, or "
             "$CLAUDE_CONFIG_DIR/settings.json when that is set. With no other settings file "
             "attached, it also stops the sink, as before. When alr otel start also set up "
             "other settings files for this sink (each under its own CLAUDE_CONFIG_DIR), the "
             "sink keeps running for them, and stop names them; run alr otel stop with each "
             "one's CLAUDE_CONFIG_DIR to detach it, and the last one stops the sink. "
             "alr otel status lists the attached files."),
}


def build_parser() -> argparse.ArgumentParser:
    parser = ArgumentParser(
        prog="alr", description="Read OpenALR record files on this machine.")
    parser.add_argument("--version", action="version", version=about.version_line(),
                        help="print OpenALR alr-emit and its version, then exit")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser, files: bool = True, tz: bool = True) -> None:
        if files:
            p.add_argument("files", nargs="*", metavar="FILE",
                           help="record files or directories (default: the emitters' file)")
        if tz:
            p.add_argument("--tz", choices=("local", "utc"), default="local",
                           help="time zone for days and clocks (default: local)")

    p = sub.add_parser("summary", help="tokens and cost by day, model, harness, agent, tag "
                                       "or a reserved tag key")
    common(p)
    p.add_argument("--by", choices=DIMENSIONS, default="day", metavar="KEY",
                   help=f"what to group by: {', '.join(DIMENSIONS)} (default: day)")
    p.add_argument("--price-book", metavar="FILE", help="price book for estimates")
    p.add_argument("--include-synthetic", action="store_true")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    from alr_emit.viewer import plan_cli as plan_options
    plan_options.list_options(p)
    p.set_defaults(func=cmd_summary)

    p = sub.add_parser("journal", help="a balanced journal CSV for a period, from resolved records")
    common(p, tz=False)
    p.add_argument("--period", required=True, metavar="START..END",
                   help="ISO dates, both days included")
    p.add_argument("--map", required=True, metavar="FILE", help="GL-mapping file (TOML)")
    p.add_argument("--profile", choices=PROFILES, default="generic",
                   help="journal layout (default: generic)")
    p.add_argument("--out", metavar="FILE", help="file to write (default: standard output)")
    p.add_argument("--split", action="store_true",
                   help=f"qbo only: write numbered files of at most {QBO_MAX_ROWS} rows, each "
                        "whole entries, each balanced (needs --out)")
    p.add_argument("--date-format", choices=tuple(DATE_FORMATS), default="YYYY-MM-DD",
                   help="how the entry date is written (default: YYYY-MM-DD)")
    p.add_argument("--delimiter", choices=tuple(DELIMITERS), default="comma",
                   help="the cell separator (default: comma)")
    p.add_argument("--tz", choices=("local", "utc"), default="utc",
                   help="time zone for cutting the period (default: utc)")
    p.set_defaults(func=cmd_journal)

    p = sub.add_parser("turns", help="the records of one session, in order")
    p.add_argument("session", help="session id, request id, a unique prefix, or 'last'")
    common(p)
    p.add_argument("--price-book", metavar="FILE")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_turns, tz=None)   # UTC unless --tz local (as /alr-turns shows)

    p = sub.add_parser("tail", help="the newest records; -f follows the file")
    p.add_argument("file", nargs="?", metavar="FILE")
    p.add_argument("-n", "--lines", type=int, default=10, metavar="N")
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("--tz", choices=("local", "utc"), default="local")
    p.set_defaults(func=cmd_tail)

    p = sub.add_parser("report", help="write a single-file HTML report")
    common(p)
    p.add_argument("--html", required=True, metavar="OUT", help="file to write")
    p.add_argument("--price-book", metavar="FILE")
    p.add_argument("--include-synthetic", action="store_true")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("dashboard", help="write the static dashboard to a directory")
    common(p)
    p.add_argument("--out", required=True, metavar="DIR",
                   help="directory to write (new, empty, or holding only a previous dashboard)")
    p.add_argument("--price-book", metavar="FILE")
    p.add_argument("--include-synthetic", action="store_true")
    p.add_argument("--redact", action="store_true",
                   help="replace tag values, agent and session ids, task classes, credentials, "
                        "file names and request ids with keyed hashes (a random key per build)")
    p.add_argument("--redact-key-file", metavar="FILE",
                   help="with --redact: derive the hashes from this file's content, so the "
                        "same inputs redact the same way in every build. Use random bytes, "
                        "at least 16, for example: head -c 32 /dev/urandom > FILE (a shorter "
                        "file is refused; a short or chosen key can be guessed, and whoever "
                        "holds the file can test guesses; keep it private)")
    p.add_argument("--open", action="store_true",
                   help="open the built index.html in the default browser (no server)")
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("grade", help="grade a request 1 (worst) to 5 (best)")
    p.add_argument("request", help="request id, record id, a unique prefix, or 'last'")
    p.add_argument("grade", type=int, choices=range(1, 6), metavar="GRADE")
    p.add_argument("--comment")
    p.add_argument("--grader", help="who grades (default: $ALR_GRADER, else your user name)")
    p.add_argument("--file", metavar="FILE", help="record file (default: the emitters' file)")
    p.set_defaults(func=cmd_grade)

    p = sub.add_parser("tag", help="add (or --remove, --move) a tag on a request after the fact; "
                                   "with --session and --from-now, change a live session's "
                                   "tags from its next turn")
    p.add_argument("request", help="request id, record id, a unique prefix, or 'last'; "
                                   "with --session, a session id or 'last'; with --session "
                                   "--from-now, a session id this machine's session state holds")
    p.add_argument("tag", nargs="?", help=(f"one tag, matching {TAG_PATTERN} (not with --move); "
                                           "with --session --from-now (no --move): one or "
                                           "more, TAG to add and -TAG to remove, applied in "
                                           "order as /alr-tag add and rm apply them"))
    p.add_argument("--remove", action="store_true", help="remove the tag instead")
    p.add_argument("--move", nargs=2, metavar=("OLD", "NEW"),
                   help=("move a tag on turns already done: for each target a remove of OLD "
                         "and an add of NEW (one key; any other tag stays), written together "
                         "and linked by one x_move id, and the same for the subagent records "
                         "each target started (one without OLD is skipped); all or nothing: "
                         "refused when a target does not carry OLD; a target already "
                         "carrying NEW is left alone (no lines), and refused when every one "
                         "does (with --from-now, when the tags in force change, it writes only "
                         "the session event); "
                         "needs --reason; moving back restores the turns exactly (not "
                         "a started record that carried NEW but not OLD: it is moved back)"))
    p.add_argument("--session", action="store_true",
                   help="tag every request of a session")
    p.add_argument("--turns", metavar="N[-M]",
                   help=("with --session: only turns N to M, the numbers alr turns shows "
                         "(each is that turn's record)"))
    p.add_argument("--from-now", action="store_true",
                   help=("with --move and --session: also change the session's tags in force "
                         "from its next turn (a session event); without it they stay. With "
                         "--session and no --move: change a live session's tags in force "
                         "from its next turn and write no past record (one session event, "
                         "cause shell; /alr-tag undo reverts it); needs --reason"))
    p.add_argument("--reason", help="why (required with --move, and with --session --from-now)")
    p.add_argument("--by", help="who tags (default: $ALR_TAGGER, else your user name)")
    p.add_argument("--file", metavar="FILE", help="record file (default: the emitters' file)")
    p.set_defaults(func=cmd_tag)

    for name, helptext in (("install", "wire the emitters into a harness (shows a preview first)"),
                           ("uninstall", "remove what install added (shows a preview first; "
                                         "records are kept)")):
        p = sub.add_parser(name, help=helptext)
        # the names of kit.HARNESSES, in its order (kit is imported only when a command runs)
        p.add_argument("harness", help=("claude-code, grok (Grok Build), hermes, or claude-sdk "
                                        "(the Anthropic SDK)"))
        p.add_argument("--yes", action="store_true", help="apply these changes")
        home_help = (f"the home to {'remove from' if name == 'uninstall' else 'install into'}: "
                     "where the harness reads its settings "
                     "(default: the OS user home, %%USERPROFILE%% on Windows)")
        if name == "uninstall":
            # --purge is an uninstall flag only: install's help does not name it
            home_help += ("; --purge also looks there for the record file (default: alr's "
                          "own home, $HOME, else %%USERPROFILE%%)")
        p.add_argument("--home", metavar="DIR", help=home_help)
        p.add_argument("--hermes-home", metavar="DIR",
                       help=("hermes only: the Hermes directory to use (default: Hermes's own, "
                             "~/.hermes; on Windows %%LOCALAPPDATA%%\\hermes)"))
        if name == "uninstall":
            p.add_argument("--purge", action="store_true",
                           help=("also delete the harness's records from the record file "
                                 "(the file and its lock go only when nothing else is left)"))
        else:
            p.add_argument("--wheel", metavar="FILE",
                           help=("hermes only: the alr-emit wheel Hermes's package manager "
                                 "installs (default: the one a former install kept, else the "
                                 "one this alr was installed from; with none, Hermes's package "
                                 "manager installs alr-emit==<this version> from PyPI)"))
        p.set_defaults(func=cmd_install if name == "install" else cmd_uninstall)

    p = sub.add_parser("hook", help="what an installed hook runs (hands the event on)")
    p.add_argument("harness")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_hook)

    p = sub.add_parser("otel-sink", help=("listen on loopback for Claude Code's OpenTelemetry "
                                          "events, so each turn carries the cost Claude Code "
                                          "itself reports"))
    p.add_argument("--host", default="localhost", help="loopback address (default: localhost)")
    p.add_argument("--port", type=int, default=4318, help="port (default: 4318)")
    # alr otel start's own: hold <state>/otel/sink.pid while running (not shown in help)
    p.add_argument("--pid-file", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_otel_sink)

    p = sub.add_parser("otel-env", help=("write Claude Code's telemetry settings for alr "
                                         "otel-sink (its token included) to a private file to "
                                         "source; the token is never printed"))
    p.add_argument("--file", metavar="FILE",
                   help="the file to write (default: otel.env beside the sink's token file)")
    p.set_defaults(func=cmd_otel_env)

    p = sub.add_parser("otel", help=("start, stop or check alr otel-sink and Claude Code's "
                                     "telemetry settings for it"))
    otel_sub = p.add_subparsers(dest="otel_command", required=True)
    for name, helptext in (
            ("start", "run the sink in the background and set Claude Code's telemetry "
                      "settings for it in your user settings file"),
            ("stop", "remove the settings alr set in your user settings file, where "
                     "unchanged, and stop that sink once no other settings file uses it"),
            ("status", "the sink, the settings files it serves, each setting and what "
                       "overrides it; read-only")):
        q = otel_sub.add_parser(name, help=helptext, description=OTEL_DESCRIPTIONS.get(name))
        q.add_argument("--home", metavar="DIR",
                       help=("the home whose Claude Code settings to use, as alr install's "
                             "(default: the OS user home); it also switches to that home's "
                             "own state directory (its own sink, token and record), so homes "
                             "on different state directories never share a sink"))
        if name == "start":
            q.add_argument("--port", type=int, default=4318, help="the sink's port (default: 4318)")
        q.set_defaults(func=cmd_otel)

    p = sub.add_parser("export", help="write the usable record documents to one stream, "
                                      "optionally filtered or redacted")
    p.add_argument("files", nargs="*", metavar="FILE",
                   help="record files or directories (default: the emitters' file)")
    p.add_argument("--out", metavar="FILE",
                   help="file to write, mode 0600 (default: standard output)")
    p.add_argument("--since", metavar="TIME",
                   help="only records finished at or after this RFC 3339 time (with an offset)")
    p.add_argument("--until", metavar="TIME",
                   help="only records finished before this RFC 3339 time (with an offset)")
    p.add_argument("--project", metavar="P",
                   help="only records whose project: tag, as resolved, is P (and the plans "
                        "and acceptances of P)")
    p.add_argument("--redact", action="store_true",
                   help="replace tag values, ids, names and free text with keyed hashes, "
                        "write each line in RFC 8785 form (a random key per run)")
    p.add_argument("--redact-key-file", metavar="FILE",
                   help="with --redact: derive the hashes from this file's content, so the "
                        "same inputs redact the same way in every run (at least 16 random "
                        "bytes; keep it private)")
    p.add_argument("--state", metavar="FILE",
                   help="print every complete line after the offset FILE holds, byte for "
                        "byte (usable or not), then move the offset (no --out, filter or "
                        "--redact)")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("syslog", help="forward records already on disk to a syslog receiver")
    syslog = p.add_subparsers(dest="syslog_command", required=True)
    q = syslog.add_parser("send", help="send each record as one RFC 5424 message over TCP or TLS")
    q.add_argument("files", nargs="*", metavar="FILE",
                   help="record files or directories (default: the emitters' file)")
    q.add_argument("--to", required=True, metavar="URL",
                   help="tcp://HOST:PORT or tls://HOST:PORT (UDP is not offered)")
    q.add_argument("--ca-file", metavar="FILE",
                   help="tls only: trust this CA bundle instead of the system store")
    q.add_argument("--facility", type=int, default=1, metavar="N",
                   help="syslog facility 0 to 23 (default: 1, user)")
    q.add_argument("--hostname", metavar="NAME",
                   help="HOSTNAME to send (default: none; the machine's name stays here)")
    q.add_argument("--dry-run", action="store_true",
                   help="print the frames to stdout; no network, no cursor")
    q.set_defaults(func=cmd_syslog_send)

    p = sub.add_parser(
        "send", help="post the new record lines to the ingest endpoint you configure, over "
                     "https (uses the network)",
        description=(
            "Post every complete line added since the last send, byte for byte, to "
            "DESTINATION/v1/records over https, in batches of at most 1,000 lines and "
            "1 MiB. The destination is --destination, else the destination key from "
            "ALR_DESTINATION or your user config (never a project file). The token is "
            "ALR_SEND_TOKEN, else <alr home>/send.token (yours, mode 0600); there is no "
            "option for it. TLS always verifies. Exit status: 0 sent or nothing new; 1 "
            "refused here; 2 usage; 4 the token was refused (401, 403); 5 a reply that "
            "breaks the protocol; 6 the service refused a batch; 7 gave up after retries."))
    p.add_argument("files", nargs="*", metavar="FILE",
                   help="record files or directories (default: the emitters' file)")
    p.add_argument("--destination", metavar="URL",
                   help="the ingest service's https URL, such as https://ingest.example.com "
                        "(default: the destination config key)")
    p.add_argument("--ca-file", metavar="FILE",
                   help="trust this CA bundle instead of the system store")
    p.add_argument("--no-gzip", action="store_true",
                   help="send the batches uncompressed")
    p.add_argument("--dry-run", action="store_true",
                   help="print the batches a send would make now, from where this "
                        "destination's cursor stopped (read only); no network, no token, "
                        "nothing written")
    p.error = _quiet_error(p)
    p.set_defaults(func=cmd_send)

    p = sub.add_parser(
        "prices", help="the price book used for estimates, and your local rates",
        description=(
            "The price book used for estimates. 'update' fetches a newer book over https "
            "only, with its detached signature (URL.sig); 'import' stores one from a local "
            "file with its signature (FILE.sig). Both store a book only when its signature "
            "verifies with the key built into this release (or the one organization key "
            "your own user config trusts, price_book_keys), it is a valid book and it is "
            "newer than the one in use (an equal book is already current and is not "
            "stored). 'update --dry-run' runs the same fetch and checks and stores "
            "nothing. 'reset' removes the stored books (each book and its .sig, nothing "
            "else), so the bundled book is used again. Without a signature, use a book for "
            "one run "
            "with --price-book FILE on the command that estimates; it is never stored. "
            "'show' names the book in use, its source and its signing key. 'local' keeps "
            "your own rates, never signed: a local rate prices only a metered figure you "
            "declare you pay (--paid), shown beside the estimate as local rate. An "
            "api-equivalent figure is valued at API list prices, so a local rate never "
            "changes it."))
    prices = p.add_subparsers(dest="prices_command", required=True)
    q = prices.add_parser("show", help="which price book is in use, its source (bundled, "
                                       "stored or --price-book) and its signing key's id "
                                       "(the built-in key, or your organization key by "
                                       "its name)")
    q.add_argument("--price-book", metavar="FILE",
                   help="show this book (unsigned, for this run) instead")
    q.set_defaults(func=cmd_prices_show)
    q = prices.add_parser("update", help="fetch a newer signed price book over https "
                                         "(uses the network)")
    q.add_argument("--url", help="https URL of the book; its signature is URL.sig "
                                 "(default: $ALR_EMIT_PRICES_URL, else the public price list)")
    q.add_argument("--dry-run", action="store_true",
                   help="fetch and check the book as update does, show the version available "
                        "against the one in use, and store nothing")
    q.set_defaults(func=cmd_prices_update)
    q = prices.add_parser("import", help="store a signed price book from a local file "
                                         "(no network)")
    q.add_argument("file", metavar="FILE", help="the price book")
    q.add_argument("--sig", metavar="SIGFILE", help="its signature (default: FILE.sig)")
    q.set_defaults(func=cmd_prices_import)
    q = prices.add_parser("reset", help="remove the stored price books, so the bundled one "
                                        "is used again (no network)")
    q.set_defaults(func=cmd_prices_reset)
    q = prices.add_parser(
        "local", help="your own rates (a negotiated rate, a discount, a model the book does "
                      "not list), read over the signed book",
        description=(
            "Your local rates file (the user config's local_rates, default "
            "<alr home>/local-rates.json), never signed. A local rate prices ONLY a metered "
            "figure (money charged), and only from an entry you declare you pay (--paid); "
            "it is shown beside the list-price estimate, labelled local rate. An "
            "api-equivalent figure is valued at API list prices, so a local rate never "
            "changes it. local_rates is an absolute path or ~/...; a relative one is "
            "refused."))
    local = q.add_subparsers(dest="local_command", required=True)
    r = local.add_parser("add", help="add a rate or a discount for a model or a provider")
    r.add_argument("model", nargs="?", metavar="MODEL", help="the model id a harness records")
    r.add_argument("--provider", metavar="VENDOR",
                   help="a discount for every model of this provider (instead of MODEL)")
    r.add_argument("--vendor", metavar="VENDOR", help="the model's vendor (a rate entry)")
    for flag in ("input", "output", "cache-read", "cache-write"):
        r.add_argument(f"--{flag}", type=float, metavar="USD",
                       help=f"{flag.replace('-', ' ')} rate, USD per million tokens")
    r.add_argument("--discount", type=float, metavar="PERCENT",
                   help="percent off the signed book's entry (more than 0, at most 100)")
    r.add_argument("--paid", action="store_true",
                   help="you declare this is the rate you pay; without it the entry prices "
                        "nothing")
    r.add_argument("--effective-from", metavar="YYYY-MM-DD",
                   help="the UTC date the rate takes effect (default: always)")
    r.add_argument("--dry-run", action="store_true",
                   help="check the entry as the save does and show it as it would be "
                        "saved, with its entry digest; write nothing")
    r.add_argument("--confirm", metavar="DIGEST",
                   help="save only if this is the entry digest the --dry-run preview "
                        "printed for this exact entry; else refuse and write nothing")
    r.add_argument("--interview", action="store_true",
                   help="the form an agent interview (/alr-prices) runs: its save "
                        "refuses without --confirm")
    r.set_defaults(func=cmd_prices_local)
    r = local.add_parser("list", help="each local entry and the file it is in")
    r.set_defaults(func=cmd_prices_local)
    r = local.add_parser("rm", help="remove entry N, as list numbers it")
    r.add_argument("number", type=int, metavar="N")
    r.set_defaults(func=cmd_prices_local)

    p = sub.add_parser("projects", help="the project list (alr-projects.csv) against the records")
    projects_sub = p.add_subparsers(dest="projects_command", required=True)
    q = projects_sub.add_parser(
        "check", help=("project codes in the records but not in the list, list rows never "
                       "seen, and the list's problems; exit 1 when codes are missing "
                       "or the list has problems"))
    common(q)
    q.add_argument("--projects", metavar="FILE",
                   help="the project list (default: $ALR_PROJECTS, else alr-projects.csv in "
                        "the OpenALR home)")
    q.add_argument("--include-synthetic", action="store_true")
    q.add_argument("--price-book", metavar="FILE", help="price book (the summary it reads needs one)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_projects_check)

    from alr_emit.viewer import accept_cli, plan_cli
    plan_cli.add_parsers(sub, common)
    accept_cli.add_parser(sub, common)
    from alr_emit import trust
    trust.add_parser(sub)

    p = sub.add_parser("ev", help="earned value per plan: BAC, EV, AC, PV, CPI, SPI "
                                  "(SPEC section 9.3; read-only)")
    common(p, tz=False)
    p.add_argument("--project", help="one project's plans only (default: the project key, "
                                      "else every project)")
    p.add_argument("--as-of", type=_as_of, metavar="TIMESTAMP",
                   help="the instant to report (RFC 3339 with an offset; default: now), shown "
                        "in UTC to the second; a plan's planned days are UTC days")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_ev)

    p = sub.add_parser("check", help=("list lines and documents the viewer could not use, "
                                      "and whether Hermes can load the alr-emit plugin"))
    common(p)
    p.add_argument("--home", metavar="DIR",
                   help=("for Hermes: the home its settings are under (default: the OS user "
                         "home, %%USERPROFILE%% on Windows)"))
    p.add_argument("--hermes-home", metavar="DIR",
                   help="the Hermes directory to check (default: Hermes's own)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_check)
    return parser


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    """The one entry point of ``alr``. While the user config names the profile
    by its deprecated spelling, the fixed deprecation line is written here,
    once, to stderr at the end of the command (refused or failing too),
    whichever code loaded the config and however often. Never for ``alr
    hook``: a hook says nothing about it (the in-harness replies show it)."""
    if out is None:
        own_streams()
        out = sys.stdout
    clear_alias_applied()
    hook = False
    try:
        parser = build_parser()
        # Files may follow options (``alr turns last --tz utc FILE``); before
        # Python 3.12 argparse leaves such trailing positionals unparsed.
        args, extra = parser.parse_known_args(argv)
        hook = args.command == "hook"
        # ``alr tag REQUEST --session -- TAG``: before Python 3.12 the separator is left
        # over with the TAG; it ends the options, as it does on 3.12 and later.
        leftover = extra[1:] if args.command == "tag" and extra[:1] == ["--"] else extra
        if is_live_session_form(args):
            # ``alr tag --session <id> --from-now <tag>... [-<tag>...]``: the session and
            # its tags, read again from the words typed so the tags keep their order.
            words = list(sys.argv[1:] if argv is None else argv)
            try:
                found = live_session_words(words[words.index("tag") + 1:],
                                           _option_arity(_tag_parser(parser)))
                if not found:
                    raise Refusal("name the SESSION whose tags change; nothing was written")
            except Refusal as exc:
                print(f"alr: {refusal_text(exc)}", file=sys.stderr)
                return 1
            args.request, args.live_tags, extra = found[0], found[1:], []
        if extra:
            if args.command == "tag" and getattr(args, "tag", "") is None \
                    and len(leftover) == 1 \
                    and (leftover is not extra or not leftover[0].startswith("-")):
                # ``alr tag REQUEST --session TAG``: before Python 3.12 the optional TAG
                # was matched empty with REQUEST, so a TAG after an option is left over.
                args.tag = leftover[0]
            elif hasattr(args, "files") and not any(e.startswith("-") for e in extra):
                args.files = list(args.files or []) + extra
            elif args.command == "send":
                # never repeated: a token typed as an option must not reach the screen
                _quiet_error(parser)("")
            else:
                parser.error(f"unrecognized arguments: {' '.join(extra)}")
        try:
            return args.func(args, out)
        except Refusal as exc:
            print(f"alr: {refusal_text(exc)}", file=sys.stderr)
            return 1
        except BrokenPipeError:  # e.g. piped into head
            return 0
    finally:
        alias = alias_applied()
        if alias is not None and not hook:
            try:
                print(deprecation_line(alias), file=sys.stderr)
            except (OSError, ValueError):  # stderr closed: nothing to say it on
                pass


if __name__ == "__main__":
    # ``python -m alr_emit.viewer.cli`` runs this file as ``__main__``. plan_cli and
    # accept_cli import ``alr_emit.viewer.cli`` (its Refusal), which would load this
    # file a second time, so main() would catch a different Refusal class and a
    # refusal would escape as a traceback. This run IS that module: no second import,
    # and the same main() the ``alr`` console script runs.
    sys.exit(sys.modules.setdefault("alr_emit.viewer.cli", sys.modules[__name__]).main())
