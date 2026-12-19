"""A ``--redact`` build holds none of the input's names, in any emitted file, in any spelling.

Distinctive values go in as tag values, agent ids, session ids, task classes, credential
labels, request and record ids, correction and tag-event ids, schema names, grader names,
comments and input file and directory names, hostile ones among them. The built directory is
searched, file by file, for each value in its plain form, its JSON-escaped forms, its
``\\uXXXX``-escaped form and the form a JavaScript string literal gives it; the decoded
document and the rendered page are searched too. The same search over the same build without
``--redact`` must find them, or the search proves nothing.
"""

from __future__ import annotations

import json

import pytest
from dashboard_page_support import rec, require_node, run, run_page, texts, write_jsonl
from hostile_names import for_this_os

from alr_emit.amendments import build_cost_correction, build_grade, build_tag
from alr_emit.dashboard import site

MARK = "qzx"
HOSTILE_AGENT = "</script><img src=x onerror=alert('qzx')> \"q\" é\u2028qzx"
# The second input's name: the markup one is POSIX only (hostile_names); on Windows a
# legal-everywhere one (single quotes, an attribute, an entity) proves the same.
SECOND_FILE = for_this_os(['x"><svg qzx>.jsonl', "x' onload='qzx' &amp;.jsonl"])[0]
# The lone hostile value's input: likewise.
LONE_FILE = for_this_os(["qzx<img>.jsonl", "qzx'&amp;.jsonl"])[0]
HOSTILE_SESSION = "sess</SCRIPT ><!-- qzx \\ 😀".encode("utf-8", "surrogatepass").decode(
    "utf-8", "replace")
SECRETS = [
    "agent-qzx-alice", HOSTILE_AGENT, "sess-qzx-1", HOSTILE_SESSION, "task-qzx", "cred-qzx",
    "qzx-proj", "QZX-effort-1", "teamqzx", "teamqzx:val-qzx", "qzx-free", "qzx-orphan",
    "req-qzx-1", "req-qzx-orphan", "req-qzx-other", "alr-qzx-1", "alr-qzx-2", "alr-qzx-dup",
    "corr-qzx", "tagid-qzx", "x-qzx/1.0", "grader-qzx", "comment qzx", "tagger-qzx",
    "reason qzx", "source-qzx", "dir-qzx-private", "qzx-team-notes.jsonl", "gone-qzx.jsonl",
    SECOND_FILE, "project:qzx-proj", "effort:QZX-effort-1",
]


def docs_and_files(tmp_path):
    private = tmp_path / "dir-qzx-private"
    private.mkdir()
    first = rec(request_id="req-qzx-1", alr_id="alr-qzx-1", agent_id="agent-qzx-alice",
                session_id="sess-qzx-1", task_class="task-qzx", credential={"label": "cred-qzx"},
                tags=["project:qzx-proj", "effort:QZX-effort-1", "teamqzx:val-qzx", "qzx-free"],
                tokens={"input": 10**20, "output": 5}, cost_usd=1.0, cost_basis="metered")
    hostile = rec(agent_id=HOSTILE_AGENT, session_id=HOSTILE_SESSION, tags=["project:qzx-proj"],
                  finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z")
    cross = rec(request_id="req-qzx-other", alr_id="alr-qzx-2", supersedes="alr-qzx-1",
                agent_id="agent-qzx-alice", finished_at="2026-10-03T12:00:00Z",
                emitted_at="2026-10-03T12:00:01Z")
    duplicate = rec(request_id="req-qzx-dup", alr_id="alr-qzx-dup")
    bad_tag = rec(tags=["project:qzx bad"])
    extras = [
        build_grade(request_id="req-qzx-1", grade=4, grader="grader-qzx", comment="comment qzx"),
        build_tag(request_id="req-qzx-orphan", tag="project:qzx-orphan", tagged_by="tagger-qzx",
                  tag_id="tagid-qzx", reason="reason qzx"),
        build_cost_correction(request_id="req-qzx-other", alr_id="alr-qzx-1", cost_usd=2.0,
                              reason="reason qzx", source="source-qzx", correction_id="corr-qzx"),
        {"alr_schema": "x-qzx/1.0", "note": "qzx"},
    ]
    one = write_jsonl(private / "qzx-team-notes.jsonl", [first, hostile, cross, *extras])
    two = write_jsonl(private / SECOND_FILE,
                      [duplicate, dict(duplicate, x_second_copy=True), bad_tag, "{not json qzx", "[]"])
    gone = private / "gone-qzx.jsonl"
    return [one, two, gone]


def spellings(text: str) -> set[str]:
    """``text`` as each emitted file could spell it."""
    all_u = "".join(f"\\u{ord(c):04x}" for c in text)
    json_ascii = json.dumps(text)[1:-1]
    literal = site.script_safe_string(text)[1:-1]
    twice = site.script_safe_string(literal)[1:-1]
    forms = {text, text.lower(), json_ascii, json.dumps(text, ensure_ascii=False)[1:-1], literal,
             twice, all_u, all_u.upper(), json_ascii.lower(), literal.lower()}
    return {f for f in forms if f}


def emitted(out):
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(out.iterdir())}


def found_in(files: dict[str, str], needles) -> list[tuple[str, str]]:
    return [(name, needle) for name, text in files.items() for needle in needles
            if needle in text or needle.lower() in text.lower()]


def all_needles():
    needles = {MARK, MARK.upper()}
    for secret in SECRETS:
        needles |= spellings(secret)
    return needles


@pytest.fixture
def builds(tmp_path):
    files = docs_and_files(tmp_path)
    plain, red = tmp_path / "plain", tmp_path / "red"
    assert run("dashboard", "--out", plain, "--include-synthetic", *files)[0] == 0
    assert run("dashboard", "--out", red, "--include-synthetic", "--redact", *files)[0] == 0
    return plain, red


def test_the_input_exercises_every_health_list(builds):
    plain, _ = builds
    health = site.read_data_js((plain / "data.js").read_text())["health"]
    for name in ("problems", "other_schemas", "ignored_supersedes_links",
                 "ignored_cost_corrections", "unmatched_tag_events", "unsafe_integers"):
        assert health[name], name
    reasons = " ".join(p["reason"] for p in health["problems"])
    assert "repeated 2 times" in reasons and "does not match" in reasons
    assert "cannot read" in reasons and "not JSON" in reasons


def test_the_search_finds_every_value_in_a_plain_build(builds):
    plain, _ = builds
    assert found_in(emitted(plain), all_needles())
    plain_doc = json.dumps(site.read_data_js(emitted(plain)["data.js"]), ensure_ascii=False)
    for secret in ("agent-qzx-alice", "sess-qzx-1", "task-qzx", "cred-qzx", "qzx-proj",
                   "QZX-effort-1", "qzx-free", "req-qzx-orphan", "alr-qzx-1", "corr-qzx",
                   "tagid-qzx", "x-qzx/1.0", "dir-qzx-private", "gone-qzx.jsonl"):
        assert secret in plain_doc, secret


def test_no_emitted_file_of_a_redacted_build_holds_any_value_in_any_spelling(builds):
    _, red = builds
    files = emitted(red)
    assert set(files) == {"index.html", "dashboard.js", "dashboard.css", "data.js"}
    assert found_in(files, all_needles()) == []


def test_the_decoded_document_holds_no_value(builds):
    _, red = builds
    doc = site.read_data_js(emitted(red)["data.js"])
    decoded = json.dumps(doc, ensure_ascii=False)
    for needle in (*SECRETS, MARK):
        assert needle.lower() not in decoded.lower(), needle
    assert doc["header"]["redact"] is True


def test_the_health_and_problem_texts_are_still_there_but_say_nothing(builds):
    plain, red = builds
    p = site.read_data_js(emitted(plain)["data.js"])["health"]
    r = site.read_data_js(emitted(red)["data.js"])["health"]
    assert r["counts"] == p["counts"]
    assert len(r["problems"]) == len(p["problems"]) and r["problems"]
    for name in ("ignored_supersedes_links", "ignored_cost_corrections",
                 "unmatched_tag_events", "unsafe_integers"):
        assert len(r[name]) == len(p[name]) > 0
    assert sorted(r["other_schemas"].values()) == sorted(p["other_schemas"].values())
    assert all(x["value"] == str(10**20) for x in r["unsafe_integers"])    # a count is not a name


def test_the_page_shows_no_value(builds):
    _, red = builds
    require_node()
    page = run_page(red)
    assert page["error"] is None
    shown = "\n".join(texts(page["tree"]))
    assert "problem line" in shown
    for needle in (*SECRETS, MARK):
        assert needle.lower() not in shown.lower(), needle


def test_a_hostile_value_alone_leaves_no_trace_and_no_markup(tmp_path):
    hostile = ["</script>", "<!-- -->", "\u2028\u2029", "'\"`${alert(1)}", "a\\u0041b", "\x00\x1f"]
    good = [rec(agent_id=f"{h}{MARK}", session_id=f"{MARK}{h}", task_class="task-ok",
                credential={"label": f"{MARK}{h}"}, model=f"{MARK}{h}", harness=f"{MARK}{h}",
                finished_at=f"2026-10-{i + 1:02d}T12:00:00Z",
                emitted_at=f"2026-10-{i + 1:02d}T12:00:01Z") for i, h in enumerate(hostile)]
    path = write_jsonl(tmp_path / LONE_FILE, good)
    out = tmp_path / "site"
    assert run("dashboard", "--out", out, "--redact", path)[0] == 0
    files = emitted(out)
    assert found_in(files, {MARK, *[s for h in hostile for s in spellings(h + MARK)]}) == []
    data = files["data.js"]
    assert data.isascii() and data.count("\n") == 1 and "</" not in data
    doc = site.read_data_js(data)
    assert doc["rows"] == len(hostile)
    for column in ("agent", "session", "credential", "model", "harness"):
        values = doc["dicts"][column]
        assert len(values) == len(set(values)) == len(hostile), column
