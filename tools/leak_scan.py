#!/usr/bin/env python3
"""leak_scan: check captures and fixtures for anything that identifies a person, machine or credential.

Run it on a capture before you share or commit it::

    python tools/leak_scan.py PATH... [--identity TERM]... [--identity-from-env] [--json]

PATH is a file or a directory (scanned recursively). Exit status: 0 no
hits, 1 hits, 2 usage error.

What it flags (``RULES``): home-directory paths, API keys and tokens,
private-key blocks, bearer and assignment secrets, email addresses, IP
addresses, private host names, the host of any URL that is not on the
public-host list (``PUBLIC_HOSTS``) and is not a name reserved for
documentation (RFC 2606 and 6761: example.com, .net and .org and the
names under them, and every name under .example, .test and .invalid), a
bare host name with no scheme (an intranet name such as
``intranet.acme-co`` with ``.net`` after it, split here so this file is
not itself a hit) under the same lists, and
every ``--identity`` term (your user name, host name, real name; given
when you run it and never stored). ``--identity-from-env`` adds your user
name, this machine's name and your home directory's last part.

A file that starts with a UTF-16 or UTF-32 byte-order mark is decoded by
that mark; any other file is read as UTF-8 (a byte that is not UTF-8 reads
as U+FFFD). A file is binary (skipped and counted) only when it cannot run
and still holds a NUL in its first 4 KiB, so a ``.js``, ``.css`` or ``.svg``
file is scanned like any other. A file that can run (a name ending in one
of ``RUNNABLE_SUFFIXES``, or a ``#!`` first line) is never skipped: if it
still holds a NUL after decoding (no mark, or a mark its bytes do not fit)
it is scanned AND reported as ``file.unscannable`` on line 0, a hit that
is never allowlisted. ``decode``, ``is_binary`` and ``as_text`` are the one
classifier; the maintainers' hygiene scan (not in the published source) uses them too.

JSON files (``.json``, ``.jsonl``) are also decoded line by line and
every string value is scanned, so an escaped value cannot slip past. A
secret-shaped hit is printed redacted (its first 4 characters and its
length), so the scan's own output never repeats a secret.

``ALLOWLIST`` holds the known, deliberate exceptions, each exact: a
path, a rule, the matched text's digest (so the allowlist never repeats
the text), and ``line``, which is None (anywhere in that one file) or
the exact stripped text of the one line it may appear on. ``--digest``
prints the digest of each hit, for adding one deliberately. Standard library only; it opens no network connection.
"""

from __future__ import annotations

import argparse
import fnmatch
import getpass
import hashlib
import json
import os
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator

RULES_VERSION = "4"   # v2: net.bare-host; v3: reserved documentation names (RFC 2606, 6761); v4: file.unscannable

# --------------------------------------------------------------------------- #
# Rules: (id, pattern, flags, secret?). A "secret" hit is printed redacted.
# --------------------------------------------------------------------------- #

_KEY = r"[A-Za-z0-9_-]"
RULES: list[tuple[str, str, int, bool]] = [
    ("fs.home-posix", r"(?<![\w.])/(?:home|Users)/(?!\*)[\w.-]+|(?<![\w.])/root/", 0, False),
    ("fs.home-windows", r"\b[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[\w.-]+", 0, False),
    ("fs.tilde-user", r"(?<![\w/])~[A-Za-z_][\w.-]*/", 0, False),
    ("secret.anthropic", rf"\bsk-ant-{_KEY}{{20,}}", 0, True),
    ("secret.openai-style", rf"\bsk-(?!ant-){_KEY}{{20,}}", 0, True),
    ("secret.xai", rf"\bxai-{_KEY}{{20,}}", 0, True),
    ("secret.github", r"\bgh[pousr]_[A-Za-z0-9]{36,}|\bgithub_pat_[A-Za-z0-9_]{22,}", 0, True),
    ("secret.aws", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", 0, True),
    ("secret.slack", r"\bxox[abprs]-[A-Za-z0-9-]{10,}", 0, True),
    ("secret.jwt", r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{8,}", 0, True),
    ("secret.private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", 0, True),
    ("secret.bearer", r"\b[Bb]earer\s+[A-Za-z0-9._~+/=-]{16,}", 0, True),
    ("secret.assignment",
     r"""(?i)["']?\b(?:api[_-]?key|apikey|secret|token|password|passwd|auth)["']?\s*[:=]\s*"""
     r"""["'](?!\*{3}|<redacted>|\$\{)([^"'\s]{8,})["']""", 0, True),
    ("net.email", r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b", 0, False),
    ("net.ipv4", r"\b(?!0\.0\.0\.0\b)(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
                 r"(?:25[0-5]|2[0-4]\d|1?\d?\d)\b", 0, False),
    ("net.ipv6", r"(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){2,7}[0-9A-Fa-f]{1,4}(?![\w:])"
                 r"|(?<![\w:])(?:[0-9A-Fa-f]{1,4}:)+:(?:[0-9A-Fa-f]{1,4})?(?![\w:])", 0, False),
    ("net.private-host",
     r"\b[\w-]+(?:\.[\w-]+)*\.(?:local|lan|internal|corp|localdomain|home\.arpa)\b(?!\.\w)",
     0, False),
]

# URL hosts that are public and expected in captures and docs. A host not
# here is reported as net.url-host. Add a host deliberately, with why.
PUBLIC_HOSTS_AS_OF = "2026-11-27"
PUBLIC_HOSTS: dict[str, str] = {
    "example.invalid": "reserved for examples (RFC 2606)",
    "example.com": "reserved for examples (RFC 2606)",
    "example.org": "reserved for examples (RFC 2606)",
    "json-schema.org": "JSON Schema meta-schemas named in tool definitions",
    "api.anthropic.com": "the vendor API endpoint",
    "docs.anthropic.com": "vendor documentation",
    "platform.claude.com": "vendor documentation and pricing",
    "www.anthropic.com": "the vendor's site, a pricing source in the bundled price book",
    "ai.google.dev": "vendor documentation and pricing, cited by the bundled price book",
    "developers.openai.com": "vendor documentation and pricing, cited by the bundled price book",
    "openai.com": "the vendor's site, a pricing source in the bundled price book",
    "claude.com": "the vendor's site, named by Claude Code's attribution text",
    "claude.ai": "the vendor's site",
    "api.x.ai": "the vendor API endpoint",
    "docs.x.ai": "vendor documentation and pricing",
    "x.ai": "the vendor's site",
    "github.com": "public code hosting",
    "quickbooks.intuit.com": ("the accounting vendor's help pages, cited by the README's "
                              "QuickBooks Online profile section"),
    "prices.openalr.org": "the public price list",
    "openalr.org": "the project's site",
    "docs.openalr.org": ("the project's own public documentation, cited by the README's "
                         "How costs are computed section"),
    "www.rfc-editor.org": "the public RFC series, cited by the syslog section of the README",
    "astral.sh": "the uv installer, named by the install guide (kit/TRY.md)",
    "hermes-agent.nousresearch.com": ("terminal Hermes's own installer, named by the install "
                                      "guide's Hermes section (kit/TRY.md)"),
    "schemas.openxmlformats.org": ("the Office Open XML (ECMA-376) namespace names the parts of "
                                   "an .xlsx workbook use (alr_emit.plan_workbook); a name, "
                                   "never fetched"),
}

_URL_HOST = re.compile(r"\bhttps?://([A-Za-z0-9.-]+)")

# A bare host: a dotted name with no scheme that ends in a common public
# top-level domain (a file extension such as .md, .py or .json is none of
# them; private suffixes are net.private-host's). Not part of a URL (``//``),
# an address (``@``), a path or a longer dotted name on either side.
_BARE_TLDS = ("com|net|org|io|dev|ai|app|cloud|gov|mil|edu|info|biz|sh|co|us|uk|de|eu|me|xyz|"
              "tech|site|online|ly|so|gg|tv")
_BARE_HOST = re.compile(
    r"(?<![\w@/.:-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:" + _BARE_TLDS + r"))"
    r"(?![\w-]|\.[A-Za-z0-9])", re.IGNORECASE)


# Names reserved for documentation and testing: they name no real machine.
# RFC 2606 section 3: these three second-level names and every name under
# them; RFC 2606 section 2 and RFC 6761: every name under these top-level
# domains. Nothing else is admitted here.
RESERVED_DOC_DOMAINS = ("example.com", "example.net", "example.org")
RESERVED_DOC_TLDS = ("example", "test", "invalid")


def is_reserved_name(host: str) -> bool:
    """A name reserved for documentation (RFC 2606, RFC 6761), never a host hit."""
    return (host in RESERVED_DOC_DOMAINS or host.endswith(tuple("." + d for d in RESERVED_DOC_DOMAINS))
            or host.endswith(tuple("." + t for t in RESERVED_DOC_TLDS)))


def _public(host: str) -> bool:
    """A public host (on the list exactly) or a reserved documentation name."""
    return host in PUBLIC_HOSTS or is_reserved_name(host)

# Known, deliberate exceptions: (relative path, rule, sha256 of the matched
# text (first 16 hex digits), line-or-None, why). The matched text is held as
# a hash so the allowlist never repeats it. Paths are relative to the root of
# this repository (the directory that holds tools/). ``match_digest`` gives the
# digest of a hit.
ALLOWLIST: list[tuple[str, str, str, str | None, str]] = [
    ("fixtures/claude-code/hook-event-stop.json", "fs.home-posix", "b98d692c4574a80e", None,
     "the synthetic placeholder home path of a hand-built hook event"),
    ("fixtures/claude-code/hook-event-sessionend.json", "fs.home-posix", "b98d692c4574a80e", None,
     "the synthetic placeholder home path of a hand-built hook event"),
    # The three real captures below are kept in the maintainers' repository and left out
    # of the published source (fixtures/README.md); there these entries match nothing.
    ("fixtures/claude-code/real-2.1.296/186d4864-6b53-4682-afcf-ac30c82dda22.jsonl", "net.email",
     "cd29c5ac348a026a", None,
     "Claude Code's own commit-attribution text names the vendor's public no-reply address"),
    ("fixtures/claude-code/real-tui-2.1.296/a166a7f5-0707-4ae9-a747-0d3556628c3c.jsonl", "net.email",
     "cd29c5ac348a026a", None,
     "Claude Code's own commit-attribution text names the vendor's public no-reply address"),
    ("fixtures/claude-code/real-tui-2.1.296/a166a7f5-0707-4ae9-a747-0d3556628c3c/subagents/agent-a258219ec925060fd.jsonl",
     "net.email", "cd29c5ac348a026a", None,
     "Claude Code's own commit-attribution text names the vendor's public no-reply address"),
]


def match_digest(text: str) -> str:
    """The allowlist's digest of a matched text: sha256, first 16 hex digits."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


_COMPILED = [(rid, re.compile(pat, flags), secret) for rid, pat, flags, secret in RULES]
# The one text/binary classifier. A file that can run is always text; any
# other file is binary only when a NUL byte is in its first 4 KiB. A shipped
# .js, .css or .svg is text.
_BINARY_SNIFF = 4096
RUNNABLE_SUFFIXES = (".py", ".pyw", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".sh", ".bash", ".zsh",
                     ".ps1", ".psm1", ".bat", ".cmd")


def is_runnable(raw: bytes, name: str = "") -> bool:
    """A name with a runnable suffix (any case), or a ``#!`` first line."""
    return name.lower().endswith(RUNNABLE_SUFFIXES) or raw.startswith(b"#!")


# Byte-order marks, longest first: a UTF-32 LE mark begins with the UTF-16 LE one.
_BOMS = ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
         (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"))
UNSCANNABLE_RULE = "file.unscannable"
UNSCANNABLE_TEXT = "a runnable file that still holds a NUL after decoding"


@dataclass(frozen=True)
class Decoded:
    text: str | None        # None: a binary file, with no text to scan
    codec: str              # "utf-8", "utf-16" or "utf-32"
    unscannable: bool       # a runnable file that still holds a NUL after decoding
    also: str | None = None  # a marked file's UTF-8 view, NULs removed

    @property
    def views(self) -> tuple[str, ...]:
        """Every text to scan: the decoded text, and a marked file's UTF-8 view.

        A mark can be forged: two bytes in front of a UTF-8 script read as
        UTF-16 would turn its text into other characters while the script
        still runs as UTF-8. So a marked file is scanned both ways.
        """
        if self.text is None:
            return ()
        return (self.text,) if self.also is None else (self.text, self.also)


def decode(raw: bytes, name: str = "") -> Decoded:
    """The one text/binary classifier.

    A UTF-16 or UTF-32 byte-order mark decodes the file when its bytes fit
    that codec and the text holds no NUL; otherwise the file is read as
    UTF-8, a byte that is not UTF-8 reading as U+FFFD (one stray byte never
    switches a check off). A file that can run is never binary: one that
    still holds a NUL is text AND unscannable. Any other file is binary when
    a NUL is in its first 4 KiB.
    """
    for bom, codec in _BOMS:
        if raw.startswith(bom):
            try:
                text = raw.decode(codec)        # strict: a mark the bytes do not fit is not honoured
            except UnicodeDecodeError:
                break
            if "\0" not in text:
                return Decoded(text, codec, False, raw.decode("utf-8", errors="replace").replace("\0", ""))
            break
    text = raw.decode("utf-8", errors="replace")
    if "\0" not in text:
        return Decoded(text, "utf-8", False)
    if is_runnable(raw, name):
        return Decoded(text, "utf-8", True)
    if b"\0" in raw[:_BINARY_SNIFF]:
        return Decoded(None, "utf-8", False)
    return Decoded(text, "utf-8", False)


def is_binary(raw: bytes, name: str = "") -> bool:
    """Binary: no text to scan (see ``decode``)."""
    return decode(raw, name).text is None


def as_text(raw: bytes, name: str = "") -> str | None:
    """The file's text, or None for a binary file (see ``decode``)."""
    return decode(raw, name).text


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    rule: str
    match: str
    secret: bool

    def shown(self) -> str:
        """The match as printed: a secret-shaped one as its first 4 characters and its length."""
        if self.secret:
            return f"{self.match[:4]}…({len(self.match)} chars)"
        return self.match

    def render(self) -> str:
        return f'{self.path}:{self.line}: {self.rule} "{self.shown()}"'

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "line": self.line, "rule": self.rule, "match": self.shown()}


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _scan_text(text: str, identity: list[re.Pattern[str]]) -> Iterator[tuple[str, str, bool]]:
    for rule, pattern, secret in _COMPILED:
        for m in pattern.finditer(text):
            yield rule, (m.group(1) if m.groups() and m.group(1) else m.group(0)), secret
    for m in _URL_HOST.finditer(text):
        host = m.group(1).lower().strip(".")
        if host and not _public(host):
            yield "net.url-host", host, False
    for m in _BARE_HOST.finditer(text):
        host = m.group(1).lower()
        if not _public(host):
            yield "net.bare-host", host, False
    for pattern in identity:
        for m in pattern.finditer(text):
            yield "id.term", m.group(0), False


def scan_lines(rel: str, lines: Iterable[str], identity: list[re.Pattern[str]],
               json_aware: bool) -> list[Hit]:
    hits: dict[tuple, Hit] = {}
    for number, line in enumerate(lines, start=1):
        texts = [line]
        if json_aware and line.strip():
            try:
                texts.extend(_strings(json.loads(line)))
            except ValueError:
                pass
        for text in texts:
            for rule, match, secret in _scan_text(text, identity):
                hits.setdefault((number, rule, match), Hit(rel, number, rule, match, secret))
    return list(hits.values())


def allowed(hit: Hit, line_text: str) -> bool:
    digest = match_digest(hit.match)
    for path_glob, rule, wanted, line, _why in ALLOWLIST:
        if fnmatch.fnmatchcase(hit.path, path_glob) and rule == hit.rule and digest == wanted and (
            line is None or line == line_text.strip()
        ):
            return True
    return False


def iter_files(paths: Iterable[str | os.PathLike[str]]) -> Iterator[Path]:
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            yield from sorted(p for p in path.rglob("*") if p.is_file())
        elif path.is_file():
            yield path
        else:
            raise FileNotFoundError(str(path))


@dataclass
class Report:
    hits: list[Hit]
    files: int
    allowlisted: int
    skipped_binary: int

    def summary(self) -> str:
        state = "CLEAN" if not self.hits else f"{len(self.hits)} HIT(S)"
        return (f"leak scan: {state} — {self.files} files; rules v{RULES_VERSION}, "
                f"public hosts as of {PUBLIC_HOSTS_AS_OF}; {self.allowlisted} allowlisted, "
                f"{self.skipped_binary} binary skipped")


def scan(paths: Iterable[str | os.PathLike[str]], root: str | os.PathLike[str] | None = None,
         identity_terms: Iterable[str] = ()) -> Report:
    """Scan files; hit paths are relative to ``root`` (default: the current directory)."""
    base = Path(root) if root is not None else Path.cwd()
    identity = [re.compile(rf"(?<![\w]){re.escape(t)}(?![\w])", re.IGNORECASE)
                for t in identity_terms if t and len(t) >= 2]
    report = Report([], 0, 0, 0)
    for path in iter_files(paths):
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        decoded = decode(raw, path.name)
        text = decoded.text
        if text is None:
            report.skipped_binary += 1
            continue
        try:
            rel = path.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            rel = path.as_posix()
        report.files += 1
        if decoded.unscannable:             # never allowlisted
            report.hits.append(Hit(rel, 0, UNSCANNABLE_RULE, UNSCANNABLE_TEXT, False))
        found: dict[tuple, tuple[Hit, str]] = {}
        for view in decoded.views:
            lines = view.split("\n")         # newline only: no other character moves a line number
            for hit in scan_lines(rel, lines, identity, path.suffix.lower() in (".json", ".jsonl")):
                found.setdefault((hit.line, hit.rule, hit.match), (hit, lines[hit.line - 1]))
        for hit, line_text in found.values():
            if allowed(hit, line_text):
                report.allowlisted += 1
            else:
                report.hits.append(hit)
    report.hits.sort(key=lambda h: (h.path, h.line, h.rule, h.match))
    return report


def identity_from_env() -> list[str]:
    terms = []
    for getter in (getpass.getuser, platform.node, lambda: Path.home().name):
        try:
            value = getter()
        except Exception:  # noqa: BLE001 - an unknown user or host just adds nothing
            continue
        if value:
            terms.append(value)
            if "." in value:            # a host's short name too
                terms.append(value.split(".")[0])
    return terms


def main(argv: list[str] | None = None, out=sys.stdout) -> int:
    parser = argparse.ArgumentParser(prog="leak_scan", description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", metavar="PATH")
    parser.add_argument("--identity", action="append", default=[], metavar="TERM",
                        help="a name to flag (your user, host, real name); repeatable, never stored")
    parser.add_argument("--identity-from-env", action="store_true",
                        help="add your user name, this machine's name and your home directory's name")
    parser.add_argument("--root", help="report paths relative to this directory")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--digest", action="store_true",
                        help="print each hit's allowlist digest (to add an exception deliberately)")
    args = parser.parse_args(argv)
    terms = list(args.identity) + (identity_from_env() if args.identity_from_env else [])
    try:
        report = scan(args.paths, root=args.root, identity_terms=terms)
    except FileNotFoundError as exc:
        print(f"leak_scan: no such file or directory: {exc}", file=sys.stderr)
        return 2
    for hit in report.hits:
        print(hit.render() + (f"  [{match_digest(hit.match)}]" if args.digest else ""), file=out)
    if args.json:
        print(json.dumps({"summary": report.summary(), "hits": [h.as_dict() for h in report.hits]},
                         indent=2), file=out)
    print(report.summary(), file=out)
    return 1 if report.hits else 0


if __name__ == "__main__":
    sys.exit(main())
