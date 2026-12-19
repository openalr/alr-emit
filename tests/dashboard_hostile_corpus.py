"""The hostile corpus: record files whose every free string is an attack on the page or the redactor.

The attacks (``ATTACKS``) are markup (``<script>``, an attribute break-out ``"><img onerror=...>``),
a ``javascript:`` URL, a bare ``</script>``, a right-to-left override (U+202E), a line separator
(U+2028), a NUL (U+0000), a lone surrogate (written in the file as the JSON escape backslash-u-d800,
which a JSON reader turns into an unpaired UTF-16 half), a 10 kB value, and values that look like
the redactor's own output (a token ``<kind>_<hex>`` and the ``withheld by --redact`` wording).

They ride on every string a record file can carry into the dashboard: agent ids, session ids,
credential labels, request and record ids, models, providers, harnesses and their versions, grader,
tagger and correction texts, a schema name, a line that is not JSON, and the input file and
directory names. A tag value and a task class are pattern-bound in the schema, so the attacks
reach them only on records the loader refuses (each becomes a problem line) and as the
pattern-legal attacks: a ``javascript:`` value, a token-shaped value, a 128-character tag. The
loader refuses a line that holds a lone surrogate ("holds text that is not valid Unicode"), so that
attack reaches a build only as a problem line, which names its file and line and never its text.

Non-ASCII and control characters are written as ``chr(0x...)`` so this source stays plain ASCII.
File names keep to characters every supported platform allows.
"""

from __future__ import annotations

import json
from pathlib import Path

from dashboard_page_support import rec

from alr_emit.amendments import build_cost_correction, build_grade, build_tag

RLO = chr(0x202E)
LINE_SEP = chr(0x2028)
NUL = chr(0x0000)
LONE_SURROGATE = chr(0xD800)
TEN_KB = 10 * 1024

ATTACKS = {
    "script": "<script>alert(1)</script>",
    "img": '"><img src=x onerror=alert(1)>',
    "js_url": "javascript:alert(1)",
    "script_close": "</script>",
    "rlo": RLO + "hq-txt-exe",
    "line_sep": "hq-before" + LINE_SEP + "hq-after",
    "nul": "hq-nul" + NUL + "hq-after",
    "surrogate": "hq-half" + LONE_SURROGATE + "hq-after",
    "ten_kb": "hq-long-" + "L" * TEN_KB,
    "token_shaped": "agent_0123456789abcdef",
    "withheld": "withheld by --redact",
}

# Tag-legal attacks ([A-Za-z0-9:_.-], at most 128 characters in the whole tag).
TAG_LEGAL = [
    "project:javascript:alert.1",
    "client:val_0123456789abcdef",
    "task:" + "T" * 123,
    "cost_center:hq-cc-one",
    "effort:hq-effort-one",
    "hqkey:hq-free-value",
    "hq-free-tag",
]

DIR_NAME = "hq private dir"
FILE_NAMES = ("hq records.jsonl", "hq &amp; more.jsonl", "hq%3Cscript%3E.jsonl")
GONE_NAME = "hq-gone.jsonl"
BOOK_NAME = "hq book.json"

BOOK = {
    "alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
    "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z",
    "entries": [{"vendor": "test", "model": "model-a", "input": 1.0, "output": 10.0,
                 "cache_read": 0.1, "cache_write": 2.0, "higher_tier_above_prompt_tokens": None,
                 "source_url": "https://example.invalid/prices", "accessed": "2026-10-01",
                 "verified_by": "maintainer"}],
}


def _at(i: int) -> dict:
    return {"finished_at": f"2026-10-{i % 27 + 1:02d}T12:{i % 60:02d}:00Z",
            "emitted_at": f"2026-10-{i % 27 + 1:02d}T12:{i % 60:02d}:01Z"}


def accepted_docs() -> list[dict]:
    """One record the loader reads for each attack, the attack in every free string field."""
    docs = []
    for i, (key, attack) in enumerate(ATTACKS.items()):
        docs.append(rec(
            request_id=f"hq-req-{key}-{attack}", alr_id=f"hq-alr-{key}-{attack}",
            agent_id=attack if i % 2 == 0 else f"hq-agent-{key}-{attack}",
            session_id=f"hq-sess-{key}-{attack}" if i % 2 == 0 else attack,
            credential={"label": f"hq-cred {key} {attack}"},
            model=f"hq-model-{key}-{attack}", provider=f"hq-prov-{key}-{attack}",
            harness=f"hq-harness-{key}-{attack}", harness_version=f"hq-v-{key}-{attack}",
            task_class="javascript:alert.1" if i % 2 else f"hq-class-{i}",
            tags=[*TAG_LEGAL[:4], TAG_LEGAL[4 + i % 3]],
            cost_usd=0.5 * (i + 1), cost_basis="metered" if i % 2 else "api-equivalent",
            turns=2, **_at(i)))
    return docs


def child_docs(parents: list[dict]) -> list[dict]:
    """A turn under each of the first three records, so a drill-down has rows under a hostile parent."""
    return [rec(request_id=f"hq-turn-{i}-{p['request_id']}", agent_id=p["agent_id"],
                session_id=p["session_id"], parent_request_id=p["request_id"],
                parent_inclusion="cost_in_parent", turn_index=1, model=p["model"],
                tokens={"input": 10, "output": 2}, **_at(i))
            for i, p in enumerate(parents[:3])]


def refused_docs() -> list:
    """Lines the loader refuses: a hostile tag value, a hostile task class, an attack that is not
    JSON, a schema the engine does not read, and a repeated record id."""
    docs: list = []
    for key, attack in ATTACKS.items():
        docs.append(rec(request_id=f"hq-badtag-{key}", agent_id=f"hq-badtag-agent-{attack}",
                        tags=[f"project:{attack}"]))
        docs.append(rec(request_id=f"hq-badclass-{key}", task_class=attack))
    docs.append("{not json " + ATTACKS["script_close"] + ATTACKS["img"])
    docs.append({"alr_schema": "x-hq<script>/1.0", "note": ATTACKS["img"]})
    twice = rec(request_id="hq-req-twice", alr_id="hq-alr-twice" + ATTACKS["script"])
    docs += [twice, dict(twice, x_second_copy=True)]   # two different records, one id
    return docs


def amendment_docs(held: list[dict]) -> list[dict]:
    """Grades, corrections and tag events: on held records, crossed between two records (each
    becomes an ignored item in the health lists), and for a request nobody holds."""
    first, second = held[0], held[1]
    out = []
    for i, record in enumerate(held):
        out.append(build_grade(request_id=record["request_id"], grade=i % 5 + 1,
                               grader=f"hq-grader {ATTACKS['img']}",
                               comment=f"hq-comment {ATTACKS['script']}",
                               grade_id=f"hq-grade-{i}"))
    out.append(build_cost_correction(
        request_id=first["request_id"], alr_id=first["alr_id"], cost_usd=2.0,
        reason=f"hq-reason {ATTACKS['line_sep']}", source=f"hq-source {ATTACKS['js_url']}",
        correction_id=f"hq-corr-{ATTACKS['img']}", cost_basis="metered"))
    out.append(build_cost_correction(
        request_id=second["request_id"], alr_id=first["alr_id"], cost_usd=1.0,
        reason="hq-reason-crossed", correction_id="hq-corr-crossed" + ATTACKS["script_close"]))
    out.append(build_tag(request_id=second["request_id"], tag="project:hq-retag",
                         tagged_by=f"hq-tagger {ATTACKS['img']}", tag_id="hq-tagid-held"))
    out.append(build_tag(request_id="hq-req-orphan" + ATTACKS["rlo"], tag="client:val_fedcba987654",
                         tagged_by="hq-tagger-orphan", reason=f"hq-why {ATTACKS['line_sep']}",
                         tag_id="hq-tagid-orphan" + ATTACKS["nul"]))
    return out


def crossed_supersedes_doc(held: list[dict]) -> dict:
    """A record that names another request's record as the one it supersedes (an ignored link)."""
    return rec(request_id="hq-req-crossed" + ATTACKS["img"], alr_id="hq-alr-crossed",
               supersedes=held[0]["alr_id"], agent_id="hq-agent-crossed", **_at(31))


def unsafe_integer_doc() -> dict:
    return rec(request_id="hq-req-huge" + ATTACKS["js_url"], agent_id="hq-agent-huge",
               tokens={"input": 10**20, "output": 1}, **_at(30))


def evens(docs: list) -> list:
    return [d for i, d in enumerate(docs) if i % 2 == 0]


def odds(docs: list) -> list:
    return [d for i, d in enumerate(docs) if i % 2 == 1]


def write_lines(path: Path, docs) -> Path:
    """Each doc as one JSON line (ASCII: every non-ASCII character a backslash-u escape)."""
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for doc in docs:
            fh.write((doc if isinstance(doc, str) else json.dumps(doc)) + "\n")
    return path


def write_corpus(directory: Path) -> dict:
    """Write the corpus under ``directory``; return its ``files`` (inputs, a missing one last)
    and its ``book`` (a price book file in the same hostile directory)."""
    private = directory / DIR_NAME
    private.mkdir(parents=True)
    held = accepted_docs()
    one = write_lines(private / FILE_NAMES[0], [*evens(held), *child_docs(held), unsafe_integer_doc()])
    two = write_lines(private / FILE_NAMES[1],
                      [*odds(held), *amendment_docs(held), crossed_supersedes_doc(held)])
    three = write_lines(private / FILE_NAMES[2], refused_docs())
    book = private / BOOK_NAME
    book.write_text(json.dumps(BOOK), encoding="utf-8")
    return {"files": [one, two, three, private / GONE_NAME], "book": book}
