"""``alr export``: write the usable record documents of some files to one stream.

Two forms, both reading only and printing the documents' own lines:

- ``alr export [FILES...] [--out FILE] [--since T] [--until T] [--project P]
  [--redact [--redact-key-file K]]``: every usable document of the 0.1 family
  (records, tag events, grades, cost corrections, plans and acceptances), as
  its line bytes, in file order. Exact copies of one ``alr_id`` are written
  once, as the first copy; copies that differ are left out, as the readers
  leave them out. ``--redact`` writes each line with its names replaced by
  tokens (``export_redact``).
- ``alr export --state FILE [FILES...]``: every complete line after the offset
  the state file holds, byte for byte (a line that is not a document, a blank
  line and a leading byte order mark included; no judging, no collapsing);
  only an unterminated last line is held back for a later run. Then the offset
  moves. Nothing new prints nothing. The state file is ``offsets.Cursor``: a
  file that was replaced, shortened or rewritten before the offset is refused,
  never guessed at.

Exit statuses: 0 done; 1 refused (``Refused``); 2 usage; 3 ``--state``
mismatch. This module opens no network connection.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from alr_emit import atomicfile, offsets
from alr_emit.display import clean, exception_detail
from alr_emit.offsets import HEAD_BYTES, TAIL_BYTES, Refused
from alr_emit.sink import resolve_sink_path
from alr_emit.viewer import corpus as corpus_mod
from alr_emit.viewer.resolve import instant, reserved_tags

STATE_SCHEMA = "alr-export-state/0.1"
STATE_IDENT = "alr export"
EXIT_MISMATCH = 3

_LEFT_OUT_NOTE = "run alr check to name them"
_MISMATCH_TEXT = {
    offsets.SHORTER: "the file is shorter than the saved offset",
    offsets.REPLACED: "the file was replaced (another device or inode)",
    offsets.REWRITTEN: "the file was rewritten before the saved offset",
}


@dataclass
class Line:
    """One usable document of an input file."""

    where: str            # "<file>:<line>"
    kind: str             # a corpus.USABLE_KINDS value
    doc: dict[str, Any]
    raw: bytes            # the line as read, without its newline


@dataclass
class LeftOut:
    """What was not written, by kind (counted, never named line by line)."""

    unreadable: int = 0          # not UTF-8, not JSON, not an object, nested too deeply, ...
    invalid: int = 0             # no schema, or invalid against its schema
    other_schema: int = 0        # a document of another schema
    conflicting: int = 0         # copies of one alr_id that differ
    filtered: int = 0            # outside --since/--until/--project

    def report(self, err: TextIO) -> None:
        parts = [(self.unreadable, "not readable as a document"),
                 (self.invalid, "invalid"),
                 (self.other_schema, "of another schema"),
                 (self.conflicting, "copies of one alr_id that differ")]
        shown = [f"{n} {text}" for n, text in parts if n]
        if shown:
            print(f"alr: lines left out: {', '.join(shown)} ({_LEFT_OUT_NOTE})", file=err)


def _input_files(args: argparse.Namespace) -> list[Path]:
    named = list(getattr(args, "files", None) or [])
    if not named:
        default = resolve_sink_path()
        if not Path(default).exists():
            raise Refused(f"no records yet: {default} does not exist "
                          "(set $ALR_EMIT_SINK or name a file)")
        named = [str(default)]
    for raw in named:
        if not Path(raw).exists():
            raise Refused(f"cannot read {raw}: no such file or directory")
    return corpus_mod.expand_paths(named)


def _time(flag: str, text: str | None):
    if text is None:
        return None
    try:
        return instant(text)
    except ValueError:
        raise Refused(f"{flag} takes an RFC 3339 time with an offset, such as "
                      "2026-03-01T00:00:00Z") from None


def _key(args: argparse.Namespace) -> bytes | None:
    if not args.redact_key_file:
        return None
    from alr_emit.dashboard.redact import MIN_KEY_BYTES
    try:
        key = Path(args.redact_key_file).read_bytes()
    except OSError as exc:
        raise Refused(f"cannot read {args.redact_key_file}: "
                      f"{exc.strerror or exception_detail(exc)}; nothing was written") from None
    if not key.strip():
        raise Refused(f"{args.redact_key_file} is empty; a key file needs some content "
                      "(nothing was written)")
    if len(key) < MIN_KEY_BYTES:
        raise Refused(f"{args.redact_key_file} holds {len(key)} bytes; a key file needs at "
                      f"least {MIN_KEY_BYTES} random bytes, for example 32 bytes from "
                      "/dev/urandom (nothing was written)")
    return key


def _write(out: TextIO, data: bytes) -> None:
    """Write ``data`` to ``out`` and flush it, so a failure shows now (OSError)."""
    buffer = getattr(out, "buffer", None)
    if buffer is not None:
        out.flush()
        buffer.write(data)
        buffer.flush()
    else:
        out.write(data.decode("utf-8"))
        out.flush()


# ------------------------------------------------------------------ reading

def _read(paths: list[Path], left: LeftOut) -> list[Line]:
    """Every usable document of the files, in file order (copies not yet judged)."""
    lines: list[Line] = []
    for path in paths:
        try:
            for number, doc, _reason, raw in corpus_mod._sink_lines(path):
                if doc is None:
                    left.unreadable += 1
                    continue
                kind, _ = corpus_mod.judge(doc)
                if kind in corpus_mod.USABLE_KINDS:
                    lines.append(Line(f"{path}:{number}", kind, doc, raw))
                elif kind == corpus_mod.OTHER:
                    left.other_schema += 1
                else:
                    left.invalid += 1
        except OSError as exc:
            raise Refused(f"cannot read {path}: {exc.strerror or exception_detail(exc)}") from None
    return lines


def _settle_copies(lines: list[Line], left: LeftOut) -> list[Line]:
    """Exact copies of one ``alr_id`` once (the first); differing copies not at all."""
    copies: dict[str, list[Line]] = {}
    for line in lines:
        if line.kind == corpus_mod.RECORD:
            copies.setdefault(line.doc["alr_id"], []).append(line)
    drop: set[int] = set()
    for group in copies.values():
        if len(group) == 1:
            continue
        texts = {g.where: g.raw for g in group}
        if corpus_mod._exact_copies([(g.where, g.doc) for g in group], texts):
            drop.update(id(g) for g in group[1:])
        else:
            drop.update(id(g) for g in group)
            left.conflicting += len(group)
    return [line for line in lines if id(line) not in drop]


def _filter(lines: list[Line], since, until, project: str | None, left: LeftOut) -> list[Line]:
    """The lines inside the filters: ``since`` inclusive, ``until`` exclusive, both against
    a record's ``finished_at``; ``project`` against the record's resolved ``project:`` tag.
    An amendment goes with the request it targets; a plan or an acceptance follows
    ``project`` only."""
    if since is None and until is None and project is None:
        return lines
    corpus = corpus_mod.build([(ln.where, ln.doc) for ln in lines])
    keep_requests: set[str] = set()
    chosen: set[int] = set()
    for line in lines:
        if line.kind != corpus_mod.RECORD:
            continue
        doc = line.doc
        when = instant(doc["finished_at"])
        if (since is not None and when < since) or (until is not None and when >= until):
            continue
        if project is not None:
            tip = corpus.lineage_of.get(doc["alr_id"], doc["alr_id"])
            tags = corpus.tags.get(tip, doc.get("tags") or [])
            if project not in reserved_tags(tags).values.get("project", []):
                continue
        chosen.add(id(line))
        keep_requests.add(doc["request_id"])
    out = []
    for line in lines:
        if line.kind == corpus_mod.RECORD:
            ok = id(line) in chosen
        elif line.kind in (corpus_mod.PLAN, corpus_mod.ACCEPTANCE):
            ok = project is None or line.doc["project"] == project
        else:
            ok = line.doc["request_id"] in keep_requests
        if ok:
            out.append(line)
        else:
            left.filtered += 1
    return out


# ------------------------------------------------------------------ the filtered form

def _refuse_input_as_output(target: str, paths: list[Path]) -> None:
    here = os.path.realpath(target)
    for path in paths:
        same = os.path.realpath(path) == here
        if not same and os.path.exists(target) and os.path.exists(path):
            same = os.path.samefile(target, path)
        if same:
            raise Refused(f"--out {target} is one of the files being read; nothing was written")


def _export(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    since, until = _time("--since", args.since), _time("--until", args.until)
    if since is not None and until is not None and since > until:
        raise Refused("--since is after --until; nothing was written")
    key = _key(args)
    paths = _input_files(args)
    if args.out:
        _refuse_input_as_output(args.out, paths)
    left = LeftOut()
    lines = _settle_copies(_read(paths, left), left)
    lines = _filter(lines, since, until, args.project, left)
    if args.redact:
        from alr_emit.dashboard.redact import Redactor
        from alr_emit.viewer.export_redact import RedactionFailed, redact_line
        red = Redactor(key)
        data = []
        for line in lines:
            try:
                data.append(redact_line(red, line.kind, line.raw))
            except RedactionFailed as exc:
                raise Refused(f"{clean(line.where)}: {exc.why}; nothing was written") from None
    else:
        data = [line.raw + b"\n" for line in lines]
    body = b"".join(data)
    if args.out:
        try:
            atomicfile.write_atomic(args.out, body, mode=0o600)
        except OSError as exc:
            raise Refused(f"cannot write {args.out}: {exc.strerror or exception_detail(exc)}") \
                from None
    else:
        try:
            _write(out, body)
        except (OSError, ValueError) as exc:
            raise Refused(f"cannot write the output: {exc.__class__.__name__}") from None
    left.report(err)
    print(f"alr: exported {len(lines)} lines", file=err)
    return 0


# ------------------------------------------------------------------ the incremental form

class _Item:
    """The end of one line passed, for ``offsets.entry``."""

    def __init__(self, end: int, tail: bytes) -> None:
        self.end = end
        self.tail = tail


def _state_cursor(state: str) -> offsets.Cursor:
    path = Path(state)
    return offsets.Cursor(path, path.with_name(path.name + ".lock"), STATE_SCHEMA, STATE_IDENT,
                          own_dir=False,
                          busy_text=f"another alr export with {state} is already running",
                          reset_hint="remove it to export from the start again")


def _create_private(path: Path) -> None:
    """Make the lock file with mode 0600 (as the state file is) when it is not there yet.
    A failure is left for the lock itself to report."""
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600))
    except OSError:
        pass


def _scan_new(path: Path, saved: dict[str, Any] | None,
              err: TextIO) -> tuple[list[bytes], dict[str, Any] | None, str | None]:
    """Every complete line of ``path`` after ``saved``, byte for byte (a blank line, a line
    that is not a document, a leading BOM: all as they are), and the entry that passes
    them (None when no line was passed). Only an unterminated last line is held back.
    On a mismatch, no lines and alr's sentence naming the file and the cause."""
    emitted: list[bytes] = []
    entry = None
    with open(path, "rb") as fh:
        st = os.fstat(fh.fileno())
        head = fh.read(HEAD_BYTES)
        verdict = offsets.resume_point(fh, st, saved)
        if verdict.kind == offsets.MISMATCH:
            return [], None, f"{clean(path)}: {_MISMATCH_TEXT[verdict.cause]}"
        start = verdict.offset
        fh.seek(max(0, start - TAIL_BYTES))
        tail = fh.read(start - fh.tell())
        fh.seek(start)
        number, offset = verdict.line_no, start
        for raw in fh:
            if not raw.endswith(b"\n"):
                print(f"alr: {clean(path)}:{number}: unterminated last line left for a later run",
                      file=err)
                break
            end = offset + len(raw)
            tail = (tail + raw[-TAIL_BYTES:])[-TAIL_BYTES:]
            emitted.append(raw)
            entry = offsets.entry(st, head, _Item(end, tail))
            offset = end
            number += 1
    return emitted, entry, None


def _export_state(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    for flag, given in (("--redact", args.redact), ("--redact-key-file", args.redact_key_file),
                        ("--out", args.out), ("--since", args.since), ("--until", args.until),
                        ("--project", args.project)):
        if given:
            raise Refused(f"--state takes no {flag}: it prints the new lines unchanged; "
                          "nothing was written")
    paths = _input_files(args)
    cursor = _state_cursor(args.state)
    _create_private(cursor.lock_path)
    with cursor.exclusive():
        cursor.load()
        emitted: list[bytes] = []
        pending: dict[str, dict[str, Any]] = {}
        for path in paths:
            key = os.path.abspath(path)
            try:
                lines, entry, mismatch = _scan_new(path, cursor.files.get(key), err)
            except OSError as exc:
                raise Refused(f"cannot read {path}: "
                              f"{exc.strerror or exception_detail(exc)}") from None
            if mismatch is not None:
                print(f"alr: {mismatch}; nothing was written. To export from the start "
                      f"again, remove {clean(args.state)}", file=err)
                return EXIT_MISMATCH
            emitted.extend(lines)
            if entry is not None:
                pending[key] = entry
        try:
            _write(out, b"".join(emitted))
        except (OSError, ValueError) as exc:
            raise Refused(f"cannot write the output ({exc.__class__.__name__}); the state "
                          f"file {args.state} was not changed, so a re-run prints these "
                          "lines again") from None
        if pending:
            try:
                cursor.save({**cursor.files, **pending}, durable=True)
            except OSError as exc:
                raise Refused(f"cannot save {args.state}: {exc.strerror or exception_detail(exc)}"
                              "; a re-run prints these lines again") from None
    return 0


def run(args: argparse.Namespace, out: TextIO, err: TextIO | None = None) -> int:
    err = err or sys.stderr
    if args.state:
        return _export_state(args, out, err)
    return _export(args, out, err)
