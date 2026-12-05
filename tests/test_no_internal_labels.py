"""Public code, tests and fixtures carry no work-tracking labels.

Work-item ids, numbered plan items and the like mean nothing to a reader of the
package, so the text names the behaviour instead. The patterns are built from
parts so this file does not match itself.
"""

from __future__ import annotations

import ast
import fnmatch
import functools
import hashlib
import re
import subprocess
from pathlib import Path

import pytest
from capture_support import is_real_capture
from checkout_support import (
    assert_git_is_this_tree,
    has_git_at_or_above,
    needs_checkout,
)

ROOT = Path(__file__).resolve().parent.parent
SCANNED = ("alr_emit", "tests", "kit", "plugins", "fixtures", "tools")
# Exempt BY RULE: the maintainers' hygiene scan, its allowlist and its test are
# tooling that the published source leaves out (`.gitattributes` export-ignore and the
# sdist excludes). The scan's test plants real label shapes to prove its rules, which a
# fictional label would not, so this guard does not read those three files.
INTERNAL_TOOLING = ("tools/hygiene_scan.py", "tools/hygiene_allowlist.txt", "tests/test_hygiene.py")
WORK_ID = re.compile("F-" + r"R\d{2}-\d+")
SLICE_WORD = re.compile(r"\bslice " + r"s\d+[a-z]?\b")
SLICE_LABEL = re.compile(r"(?<![\w.-])" + "s" + r"\d+[a-z](?=[\s,:)])")
SLICE_NAME = re.compile(r"(^|_)" + "s" + r"\d+[a-z](_|\.|$)")
# Serial-style labels (a bare C-0nnn / c0nnn), also inside a snake_case name
# (an underscore is a separator here, not part of a word).
SERIAL = re.compile(r"(?<![A-Za-z0-9-])" + "[Cc]" + r"-?0\d{3}(?![A-Za-z0-9])")
# A serial with a prefix and a year (PREFIX-26-C-nnnn) is a label too, in any
# letter case and with "-" or "_" between its parts, unless its prefix is a
# fictional example: ACME (the tag grammar's own example) or a run of the
# alphabet from A that is at least ALPHABET_RUN_MIN long (the grammar's
# prefix-length cases need the 16-letter maximum prefix; a shorter run such
# as "AB" or "ABCD" is a real-looking prefix and is not let through).
PREFIXED = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,})[-_]\d{2}[-_][A-Za-z][-_]" + r"\d{4}")
EXAMPLE_PREFIXES = frozenset({"ACME"})
ALPHABET_RUN_MIN = 16
# Amendment codes used as labels (a letter A and a number).
AMENDMENT = re.compile(r"(?<![\w-])" + "A" + r"\d{1,3}(?!\w)")


def _example_prefix(prefix: str) -> bool:
    prefix = prefix.upper()
    return prefix in EXAMPLE_PREFIXES or (
        len(prefix) >= ALPHABET_RUN_MIN and "ABCDEFGHIJKLMNOPQRSTUVWXYZ".startswith(prefix))


def _prefixed_label(text: str) -> bool:
    return any(not _example_prefix(m.group(1)) for m in PREFIXED.finditer(text))


def _is_label(text: str) -> bool:
    return bool(SERIAL.search(text) or AMENDMENT.search(text) or _prefixed_label(text))


def _files():
    for top in SCANNED:
        base = ROOT / top
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if (path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
                    and path.relative_to(ROOT).as_posix() not in INTERNAL_TOOLING):
                yield path


def test_the_exempt_tooling_is_exactly_what_the_export_leaves_out_by_path():
    # the exemption holds only while the export really leaves each file out
    rules = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    ignored = {line.split()[0] for line in rules
               if line.strip() and not line.startswith("#") and line.split()[1:] == ["export-ignore"]}
    assert [p for p in INTERNAL_TOOLING if p not in ignored] == []
    sdist = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert [p for p in INTERNAL_TOOLING if f'"/{p}",' not in sdist] == []
    assert [p for p in _files() if p.relative_to(ROOT).as_posix() in INTERNAL_TOOLING] == []


def _checked_files():
    yield from [*_files(), ROOT / "README.md", ROOT / "MANUAL.md"]


def _is_label_name(stem: str) -> bool:
    return bool(SLICE_NAME.search(stem) or SERIAL.search(stem) or _prefixed_label(stem))


def test_no_file_is_named_after_a_slice():
    bad = [str(p.relative_to(ROOT)) for p in _files() if _is_label_name(p.stem)]
    assert bad == []


# The one exemption: the OpenALR disc logo the dashboard inlines (LOGO_SVG in this file) is the docs
# site's SVG file byte for byte, and its path data reads like a label (an SVG arc command is the
# letter A followed by its radii). Only the lines of that one constant are passed over, and only while every piece of
# them is logo text and together they are the pinned file (its sha256); any other text on those
# lines, or any change to the logo, ends the exemption.
LOGO_SOURCE = "alr_emit/dashboard/site.py"
LOGO_SHA256 = "6ab7e8c09d87a14a4dacd36599fddedff5d018f4a8ae93297235dd1daedbae51"
_LOGO_NAMESPACE = "http" + "://www.w3.org/2000/svg"
_PY_LITERAL = re.compile(r"'((?:[^'\\\n]|\\.)*)'")


def _logo_lines(text: str) -> set[int]:
    """The line numbers of site.py's LOGO_SVG constant, when it is the pinned logo and nothing else."""
    lines = text.splitlines()
    if lines.count("LOGO_SVG = (") != 1:
        return set()
    first = lines.index("LOGO_SVG = (") + 1
    pieces, numbers = [], set()
    for n in range(first, len(lines)):
        line = lines[n]
        if line == ")":
            break
        rest = _PY_LITERAL.sub("\0", line).strip()
        literals = [ast.literal_eval("'" + lit + "'") for lit in _PY_LITERAL.findall(line)]
        if rest == "\0":
            pieces += literals
        elif rest == "\0 + _SVG_NAMESPACE + \0":
            pieces += [literals[0], _LOGO_NAMESPACE, literals[1]]
        else:
            return set()
        numbers.add(n + 1)
    else:
        return set()
    logo = "".join(pieces)
    if not logo.isascii() or hashlib.sha256(logo.encode("ascii")).hexdigest() != LOGO_SHA256:
        return set()
    return numbers


def _text_hits(rel: str, text: str) -> list[str]:
    exempt = _logo_lines(text) if rel == LOGO_SOURCE else set()
    return [f"{rel}:{n}" for n, line in enumerate(text.splitlines(), 1)
            if n not in exempt
            and (any(p.search(line) for p in (WORK_ID, SLICE_WORD, SLICE_LABEL)) or _is_label(line))]


def test_no_text_carries_a_finding_or_slice_label():
    bad = []
    for path in _checked_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        bad += _text_hits(path.relative_to(ROOT).as_posix(), text)
    assert bad == []


def test_the_logo_exemption_covers_the_pinned_logo_and_nothing_else():
    text = (ROOT / LOGO_SOURCE).read_text(encoding="utf-8")
    exempt = _logo_lines(text)
    if not exempt:
        return                                   # no inlined logo in this tree: nothing is exempt
    # a real label anywhere else in the file is still caught
    planted = text + "\n# see C-" + "0999 here\n"
    assert _text_hits(LOGO_SOURCE, planted) == [f"{LOGO_SOURCE}:{len(planted.splitlines())}"]
    lines = text.splitlines()
    inside = sorted(exempt)[1]
    # a label added on a logo line, after the logo text, ends the exemption
    commented = lines[:inside - 1] + [lines[inside - 1] + "  # A" + "17"] + lines[inside:]
    assert _logo_lines("\n".join(commented)) == set()
    # a changed logo (one arc altered) is no longer the pinned file: every label in it is caught
    changed = text.replace("A" + "200,200 0 0 1", "A" + "201,200 0 0 1", 1)
    assert changed != text and _logo_lines(changed) == set()
    assert _text_hits(LOGO_SOURCE, changed) != []
    # the same lines in another file are not exempt
    assert _text_hits("alr_emit/dashboard/other.py", text) != []


def test_the_guard_catches_serial_and_amendment_labels():
    for label in ("C-" + "0999", "c" + "0999", "see C-" + "0998 here", "A" + "17",
                  "(A" + "1 provider)", "A" + "5:"):
        assert _is_label(label), label
    for fine in ("effort:ACME-26-C-" + "0002", "ACME-26-C-" + "0001.1", "ABCA" + "17",
                 "a0999x", "hash c" + "01234f", "effort:ABCDEFGHIJKLMNOP-26-C-" + "0002"):
        assert not _is_label(fine), fine


def test_the_guard_catches_a_serial_in_a_snake_case_name():
    for name in ("test_c" + "0999_x", "c" + "0999_x", "x_C-" + "0999"):
        assert _is_label(name), name
        assert _is_label_name(name), name
    # tests/test_c0nnn_x.py, the usual shape of a Python file name
    assert _is_label_name(Path("tests/test_c" + "0999_x.py").stem)


def test_the_guard_catches_a_serial_with_a_prefix_that_is_not_an_example():
    for label in ("ZZTOP-26-C-" + "0001", "effort:ZZTOP-26-C-" + "0001.1",
                  "see QQ-25-H-" + "0042 here"):
        assert _is_label(label), label
    assert _is_label_name("ZZTOP-26-C-" + "0001_notes")


def test_the_guard_reads_a_prefix_in_any_case_and_with_either_separator():
    for label in ("zztop-26-c-" + "0001", "ZzTop-26-C-" + "0001", "ZZTOP_26_C_" + "0001",
                  "zztop_26-h_" + "0001", "test_zztop_26_c_" + "0001"):
        assert _is_label(label), label
    assert _is_label_name("zztop_26_c_" + "0001_notes")
    for fine in ("acme-26-c-" + "0002", "ACME_26_C_" + "0002"):
        assert not _is_label(fine), fine


def test_a_short_alphabet_run_is_not_an_example_prefix():
    for label in ("AB-26-C-" + "0001", "ABCD-26-C-" + "0001", "ABCDEFGHIJKLMNO-26-C-" + "0001"):
        assert _is_label(label), label
    for fine in ("ABCDEFGHIJKLMNOP-26-C-" + "0001", "abcdefghijklmnop_26_c_" + "0001",
                 "ABCDEFGHIJKLMNOPQRSTUVWXYZ-26-C-" + "0001"):
        assert not _is_label(fine), fine


# ----------------------------------------------------------- the export's public text
# The published source is `git archive` of this repository: every tracked file except
# the paths .gitattributes marks export-ignore (the release notes, docs/qa/, the
# maintainer tooling above and the real captures). The rules below read that set, so a
# label in any file that ships fails here. Outside a checkout (an unpacked archive or
# sdist) the tree itself is the export. Patterns are built from parts so this file does
# not match itself.

EXPORT_TOPS = (*SCANNED, "spec", ".github")


def _left_out(name: str) -> bool:
    return (fnmatch.fnmatchcase(name.rsplit("/", 1)[-1], "RELEASE-rc-*.md")
            or name == "uv.lock" or name.startswith("docs/qa/") or name in INTERNAL_TOOLING
            or is_real_capture(name))


def _git_names(*args: str) -> list[str]:
    assert_git_is_this_tree(ROOT)
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True, timeout=120,
                         stdin=subprocess.DEVNULL).stdout
    return [n.decode("utf-8") for n in out.split(b"\0") if n]


def _export_names() -> list[str]:
    if has_git_at_or_above(ROOT):
        names = _git_names("ls-files", "-z")
    else:
        names = [p.relative_to(ROOT).as_posix() for top in EXPORT_TOPS if (ROOT / top).is_dir()
                 for p in (ROOT / top).rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        names += [p.name for p in ROOT.iterdir() if p.is_file()]
    return sorted(n for n in names if not _left_out(n))


def _export_lines():
    for name in _export_names():
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):  # a binary, or deleted in the working tree
            continue
        for number, line in enumerate(text.splitlines(), 1):
            yield name, number, line


def _p(*parts: str) -> re.Pattern[str]:
    return re.compile("".join(parts))


# Copied unchanged from the public OpenALR specification repository and pinned by hash
# (spec/PROVENANCE.json, tests/test_vendored_openalr_tools.py,
# tests/test_dashboard_spec_examples.py): their text is the specification's own, so no
# rule reads them.
VENDORED = ("spec/", "tests/fixtures/openalr_tools/", "tests/fixtures/openalr_examples/")

# A decision label (a capital O and a digit) as prose cites it.
DECISION = _p(r"\bru" + "ling ", "O", r"[1-9]\b|\(", "O", r"[1-9]\b|# ", "O", r"[1-9]\b")
# In package code and tests any such token is one.
DECISION_TOKEN = _p(r"\b", "O", r"[1-9]\b")
# A numbered section reference. The SPEC and an RFC are public: a reference is cited when
# "SPEC" or "RFC <n>" stands right before it, or when it continues such a list in the same
# sentence ("SPEC <n>, <m> and <k>"). Any other section number points at a document the
# package does not ship.
SECTION = _p("\u00a7", r"\d+(?:\.\d+)*")
CITATION = _p(r"(?:SPEC(?:\.md)?|RFC \d+)\s+$")
SENTENCE_END = _p(r"[.;:]\s")
# A numbered rule, a lower-case "spec" section or an acceptance item: numbers from a
# document the package does not ship (the SPEC is cited in capitals; "spec 0.1" is its
# version).
NUMBERED = _p(r"(?i:\brules? \d+\b)|\b[Ss]pec [1-9]\d*(?:\.\d+)+\b|\bSpec \d|(?i:\bacceptance item \d)")
# Work-tracking rounds and ids: an R and two digits, a quality-assurance label, a numbered
# hand-off.
ROUND = _p(r"\b", "R", r"\d{2}\b")
QA_LABEL = _p(r"\b", "Q", r"A\b")
HANDOFF = _p(r"(?i)\bhand-", r"off \d")
# Work-process wording a reader has no context for.
PROCESS = _p(r"(?i)\bthe bri", r"ef\b|\bin rev", r"iew\b|\bru", r"led\b(?! out)|\bru", r"ling\b|",
             r"\buser te", r"st\b|(?-i:\bFIN", r"DING\b)")
# Work-item labels: an id in a test file name, the failing-first marker, an id in front of
# a test's name (the release names, test_rc01a_..., are public), "the s<n>" item.
SLICE_FILE = _p(r"\btest_", "b", r"\d_")
RED_FIRST = _p(r"(?i)\bred-", r"first\b")
LABELLED_TEST = _p(r"\bdef test_(?!rc)[a-z]{1,2}", r"\d+[a-z]?_")
ITEM = _p(r"\bthe ", "s", r"\d+\b|\b", "s", r"\d+ (?:probe|slice|block)\b")
# A numbered work block (the word, three digits and a letter), also inside a test's name.
BLOCK = _p(r"(?i)\bblo", r"ck \d{3}[a-e]?\b|\bdef test_\w*?_\d{3}[a-e]_")
# Plan and option labels: a capital D, E, F, G, H, N, W, X or Y and one digit, and
# "option" with a capital letter.
PLAN = _p(r"\b[DEFGHNWXY]", r"\d[a-z]?\b|\bopti", r"on [A-Z]\b")
# The same kind of label with a capital P, S, B, Q or T and one or two digits, standing
# alone in prose (not inside a word, a number such as 3.14, a path, a tag value or a
# quoted string). Such a token is also a common test datum (a project code, a constant
# named like a tag), so a token the same file assigns or writes in quotes is that file's
# data, not a label.
LABEL_TOKEN = r"[PSBQT]\d{1,2}[a-z]?"
LETTER_LABEL = _p(r"(?<![\w\"'.:/=$#{\[-])(", LABEL_TOKEN, r")(?![\w\"'.:/\]}-])")
QUOTED = _p(r"\"[^\"\n]*\"|'[^'\n]*'")
ASSIGNED = re.compile(r"^\s*(" + LABEL_TOKEN + r")\s*=", re.MULTILINE)


@functools.cache
def _data_tokens(name: str) -> frozenset[str]:
    try:
        text = (ROOT / name).read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):  # a binary, or a plant's made-up name
        return frozenset()
    found = set(ASSIGNED.findall(text))
    for quoted in QUOTED.findall(text):
        found.update(re.findall(LABEL_TOKEN, quoted))
    return frozenset(found)


def _plan_hit(name: str, line: str) -> bool:
    if PLAN.search(line):
        return True
    return any(m.group(1) not in _data_tokens(name) for m in LETTER_LABEL.finditer(line))
# Words this package does not use.
WORDS = _p(r"(?i)\b(?:", "doo", r"rs?|", "sea", r"ts?|", "sag", r"es?|", "fab", r"ric|",
           "phase", r"\s+service|", "route", r"\s+hops?|", "camp", r"aigns?)\b")
# The two allowed uses. The deprecated profile alias is a public compatibility name for
# "managed" that README documents; it is always written as a quoted string. The other
# phrase is the plain sense of a paid plan.
WORDS_ALLOWED = (_p(r'(?i)"', "fab", r'ric"'), _p("subscription ", "se", "at"))


def _exported(name: str) -> bool:
    return not name.startswith(VENDORED)


def _in(*tops: str):
    return lambda name: _exported(name) and any(name == t or name.startswith(t + "/") for t in tops)


def _section_hit(line: str) -> bool:
    cited, last = False, 0
    for m in SECTION.finditer(line):
        before = line[last:m.start()]
        if CITATION.search(line[:m.start()]):
            cited = True
        elif not cited or SENTENCE_END.search(before):
            return True
        last = m.end()
    return False


def _word_hit(name: str, line: str) -> bool:
    for allowed in WORDS_ALLOWED:
        line = allowed.sub("", line)
    return bool(WORDS.search(line))


def _any(*patterns: re.Pattern[str]):
    return lambda name, line: any(p.search(line) for p in patterns)


# rule id -> (which exported files it reads, whether a line breaks it)
RULES = {
    "decision-label": (_exported, _any(DECISION)),
    "decision-token": (_in("alr_emit", "tests"), _any(DECISION_TOKEN)),
    "section-ref": (_exported, lambda name, line: _section_hit(line)),
    "numbered-ref": (_exported, _any(NUMBERED)),
    "review-round": (_in("alr_emit", "tests"), _any(ROUND)),
    "qa-label": (_exported, _any(QA_LABEL, HANDOFF)),
    "process-word": (_exported, _any(PROCESS)),
    "slice-label": (_exported, _any(SLICE_FILE, RED_FIRST, LABELLED_TEST, ITEM)),
    "block-label": (_exported, _any(BLOCK)),
    "plan-label": (_exported, _plan_hit),
    "private-word": (_exported, _word_hit),
}


def _hits(rule: str, lines) -> list[str]:
    scope, broken = RULES[rule]
    return [f"{name}:{number}: {line.strip()[:120]}" for name, number, line in lines
            if scope(name) and broken(name, line)]


@pytest.mark.parametrize("rule", sorted(RULES))
def test_no_exported_text_breaks_the_rule(rule):
    assert _hits(rule, _export_lines()) == []


def test_no_exported_file_is_named_after_a_work_item():
    assert [n for n in _export_names() if SLICE_FILE.search(n.rsplit("/", 1)[-1])] == []


@needs_checkout
def test_the_export_set_is_what_git_archive_gives():
    # what the rules read is exactly the archive of the committed tree
    import io
    import tarfile
    archive = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, capture_output=True, check=True,
                             timeout=120, stdin=subprocess.DEVNULL).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
        archived = sorted(m.name for m in tf.getmembers() if not m.isdir())
    assert archived == sorted(n for n in _git_names("ls-tree", "-r", "-z", "--name-only", "HEAD")
                              if not _left_out(n))


S = "\u00a7"
# Each rule against plants: (rule, file, line, breaks it)
PLANTS = [
    ("decision-label", "README.md", "the keyed model (ru" + "ling " + "O" + "1)", True),
    ("decision-label", "kit/TRY.md", "configuration (" + "O" + "2).", True),
    ("decision-label", "plugins/x.py", "DEFAULT = 5  # " + "O" + "3", True),
    ("decision-label", "README.md", "an O-ring and Ohio", False),
    ("decision-label", "spec/VERSIONING.md", "(" + "O" + "2)", False),
    ("decision-token", "alr_emit/x.py", "turn start (" + "O" + "6 eager index)", True),
    ("decision-token", "tests/test_x.py", "per " + "O" + "5, the answer", True),
    ("decision-token", "alr_emit/x.py", "O(n) time, an O10 size", False),
    ("section-ref", "alr_emit/x.py", "the session state (" + S + "1.5)", True),
    ("section-ref", "tests/test_x.py", "Grok delivered it (" + S + "3.5)", True),
    ("section-ref", "README.md", "SPEC " + S + "4.1 says so. See " + S + "1.3 too", True),
    ("section-ref", "alr_emit/x.py", "a SPEC example (" + S + "1.2)", True),
    ("section-ref", "alr_emit/x.py", "SPEC " + S + "4.1 (supersession), " + S + "3.2.1 and " + S + "3.3", False),
    ("section-ref", "alr_emit/x.py", "RFC 8259 " + S + "8.2", False),
    ("section-ref", "spec/VERSIONING.md", "Per " + S + "5 of the spec", False),
    ("section-ref", "tests/fixtures/openalr_tools/totals.py", "per basis (" + S + "3.2.1)", False),
    ("numbered-ref", "alr_emit/x.py", "nothing is dropped (rule " + "6)", True),
    ("numbered-ref", "tests/test_x.py", '"""Rule ' + '4 for the Overview."""', True),
    ("numbered-ref", "tests/test_x.py", "conformance (sp" + "ec 7.1, accept" + "ance item 4)", True),
    ("numbered-ref", "tests/test_x.py", "the spec 0.1 freeze; SPEC 2.3; a rule of thumb; spec 12 + review 4", False),
    ("review-round", "tests/test_x.py", "# R" + "25's case: a NaN cost", True),
    ("review-round", "alr_emit/x.py", "see R" + "40", True),
    ("review-round", "tests/test_x.py", "an R2 score, R100", False),
    ("review-round", "README.md", "R" + "25", False),
    ("qa-label", "tests/test_x.py", "# Q" + "A round 1 (hand-" + "off 1)", True),
    ("qa-label", "tests/test_x.py", "# Q" + "A r1 findings", True),
    ("qa-label", "README.md", "Hand-" + "off 2 of the plan", True),
    ("qa-label", "tests/test_x.py", "a quality score, a hand-off between harnesses", False),
    ("process-word", "tests/test_x.py", "paths the bri" + "ef names", True),
    ("process-word", "tests/test_x.py", "# found in rev" + "iew and ru" + "led", True),
    ("process-word", "README.md", "the bare-host ru" + "ling", True),
    ("process-word", "alr_emit/x.py", '"""FIN' + 'DING (2.1.296): the usage"""', True),
    ("process-word", "alr_emit/x.py", "the rc-0.1b us" + "er test", True),
    ("process-word", "README.md", "so a repeat is not ru" + "led out; a reviewer, a finding, a brief note", False),
    ("slice-label", "tests/conftest.py", "RENAMED = ['test_" + "b1_commands']", True),
    ("slice-label", "tests/test_x.py", "Eager turn index (RED-" + "FIRST).", True),
    ("slice-label", "tests/test_x.py", "def test_" + "f4_concurrent_first_emits(tmp_path):", True),
    ("slice-label", "tests/conftest.py", "acts out the " + "s" + "11 probe's Hermes", True),
    ("slice-label", "tests/test_x.py", "def test_" + "rc01a_aliases(ctx):", False),
    ("slice-label", "tests/test_x.py", 'def test_a_subagent(tmp_path): sid = "s1"; the session s1', False),
    ("block-label", "fixtures/README.md", "a capture (Blo" + "ck 155a, 2026-10-12)", True),
    ("block-label", "tests/test_x.py", "def test_grok_hook_real_" + "168b_payload(env):", True),
    ("block-label", "tests/test_x.py", "a blocked prompt; block 12; 155 blocks", False),
    ("plan-label", "tests/test_kit.py", "# the emitters (" + "E" + "1, " + "E" + "2, " + "E" + "4)", True),
    ("plan-label", "tests/test_x.py", "# once each (" + "W" + "6)", True),
    ("plan-label", "alr_emit/x.py", "the turns it may book (opti" + "on B)", True),
    ("plan-label", "tests/test_x.py", "the project list (" + "D" + "4, " + "D" + "5)", True),
    ("plan-label", "tests/test_x.py", 'project="P1", "e1", C0 controls, an option b', False),
    ("plan-label", "alr_emit/x.py", "# labels (" + "P" + "4) and " + "S" + "16 and " + "B" + "2", True),
    ("plan-label", "README.md", "as " + "Q" + "2 asked; see " + "T" + "3 and " + "P" + "07", True),
    ("plan-label", "README.md", 'Python 3.14, SHA-256, a T-shirt, "Q' + '1" as a code, phase:X:' + 'T8, B2B', False),
    ("private-word", "alr_emit/x.py", "What a " + "doo" + "r client passes", True),
    ("private-word", "tests/test_x.py", "asks the " + "phase" + " service", True),
    ("private-word", "README.md", "the " + "Fab" + "ric profile", True),
    ("private-word", "fixtures/README.md", "one " + "sag" + "e or " + "sea" + "ts", True),
    ("private-word", "alr_emit/x.py", "(a " + "route" + " hop's binding)", True),
    ("private-word", "alr_emit/x.py", "a message, usage, the door_verb cause, a subscription " + "se" + "at", False),
    ("private-word", "alr_emit/x.py", "is open on its camp" + "aign", True),
    ("private-word", "README.md", "two camp" + "aigns", True),
    ("private-word", "alr_emit/config.py", 'PROFILE_ALIASES = {"' + "fab" + 'ric": "managed"}', False),
    ("private-word", "alr_emit/viewer/x.py", "a " + "fab" + "ric install", True),
    ("private-word", "tests/fixtures/openalr_examples/x.json", '"label": "team-a-' + 'se' + 'at"', False),
]


@pytest.mark.parametrize("rule,name,line,breaks", PLANTS)
def test_each_rule_catches_its_plants_and_passes_their_neighbours(rule, name, line, breaks):
    assert bool(_hits(rule, [(name, 1, line)])) is breaks


def test_every_rule_has_a_plant_that_breaks_it_and_one_that_does_not():
    assert {r for r, *_, b in PLANTS if b} == set(RULES) == {r for r, *_, b in PLANTS if not b}
