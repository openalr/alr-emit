"""Input sets for the dashboard conformance suite.

Each set is ``(id, build)``: ``build(directory)`` writes the set's record files under
``directory`` and returns their paths. Sets are deterministic (fixed seeds, fixed ids).
"""

from __future__ import annotations

import json
import random
import uuid
from pathlib import Path

from reserved_key_support import as_written_tags
from test_dashboard_data import _random_corpus, synthetic_corpus

from alr_emit.amendments import build_cost_correction, build_grade, build_tag
from alr_emit.record import build_record

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE_ROOT / "fixtures"
OPENALR_EXAMPLES = Path(__file__).resolve().parent / "fixtures" / "openalr_examples"

BOOK = {
    "alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
    "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z",
    "entries": [
        {"vendor": "test", "model": m, "input": 1.0, "output": 10.0, "cache_read": 0.1,
         "cache_write": 2.0, "higher_tier_above_prompt_tokens": None,
         "source_url": "https://example.invalid/prices", "accessed": "2026-10-01",
         "verified_by": "maintainer"}
        for m in ("model-a", "model-b", "claude-x", "grok-x", "hermes-x")],
}


def uid(rnd: random.Random) -> str:
    return str(uuid.UUID(int=rnd.getrandbits(128), version=4))


def write_jsonl(path: Path, docs) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for doc in docs:
            fh.write(json.dumps(doc) + "\n")
    return path


def record(**kw) -> dict:
    defaults = dict(  # noqa: C408
        request_id=str(uuid.uuid4()), agent_id="agent-1", outcome="ok",
        finished_at="2026-10-01T12:00:00Z", emitted_at="2026-10-01T12:00:01Z",
        cost_usd=None, pricing_source="unknown", harness="test-cli", model="model-a",
        tokens={"input": 1000, "output": 200},
    )
    written = as_written_tags(kw)       # tags exactly as a record file may hold them
    defaults.update(kw)
    # The record shape of SPEC 2.2: a cost_in_parent child carries cost_usd null and states
    # its part of the parent's cost as cost_share_usd. A set names that part as cost_usd,
    # and it goes where the shape puts it; build_record writes the record.
    if defaults.get("parent_inclusion") == "cost_in_parent" and defaults["cost_usd"] is not None:
        defaults["cost_share_usd"] = defaults.pop("cost_usd")
        defaults["cost_usd"] = None
    stated = defaults["cost_usd"] is not None or defaults.get("cost_share_usd") is not None
    if stated and defaults["pricing_source"] == "unknown":
        defaults["pricing_source"] = "harness_reported"
    return {**build_record(**defaults), **written}


def fixture_files() -> list[Path]:
    return [p for p in sorted(FIXTURES.rglob("*.jsonl"))
            if '"alr_schema"' in p.read_text(encoding="utf-8", errors="replace")]


def ledger_export_docs(seed: int = 17, count: int = 60) -> list[dict]:
    """A synthetic file shaped like an exported multi-agent ledger: one ALR file
    holding the records of several agents that share one ledger.

    The fields the emitter writes on such a record: several agents,
    several harnesses and models, sessions, task classes, batch and project tags, a mix
    of bases, unknown costs, partial figures, cost corrections, supersession (a retry that
    supersedes its placeholder), parent links (a hop's children under a chain parent), a
    grade, and tag events (an add, a remove, and one for a request nobody holds).
    """
    rnd = random.Random(seed)
    agents = ["agent-a", "agent-b", "agent-c", "agent-d", "agent-e"]
    stacks = [("hermes", "hermes-x", "provider-h"), ("claude-code", "claude-x", "provider-c"),
              ("grok", "grok-x", "provider-g"), ("sdk", "model-a", None)]
    projects = ["alpha", "beta", "gamma"]
    docs: list[dict] = []
    held: list[dict] = []
    for i in range(count):
        harness, model, provider = rnd.choice(stacks)
        basis = rnd.choice(["metered", "api-equivalent", None])
        known = rnd.random() > 0.15
        day = rnd.randint(1, 9)
        finished = f"2026-10-{day:02d}T{rnd.randint(0, 23):02d}:{rnd.randint(0, 59):02d}:00Z"
        kw = dict(  # noqa: C408
            request_id=uid(rnd), alr_id=uid(rnd), agent_id=rnd.choice(agents), harness=harness, model=model,
            provider=provider, session_id=f"fx-sess-{rnd.randint(1, 8)}",
            task_class=rnd.choice(["review", "build", None]),
            finished_at=finished, emitted_at=finished.replace(":00Z", ":05Z"),
            cost_usd=round(rnd.random() * 4, 4) if known else None,
            cost_basis=basis if known else None, cost_is_partial=known and rnd.random() < 0.1,
            outcome=rnd.choice(["ok", "ok", "error", "interrupted"]),
            wall_ms=rnd.randint(500, 90_000), llm_calls=rnd.randint(1, 9),
            tokens={"input": rnd.randint(0, 50_000), "output": rnd.randint(0, 9_000),
                    "cache_read": rnd.randint(0, 80_000), "reasoning": rnd.randint(0, 400)},
            tags=[f"project:{rnd.choice(projects)}", f"batch:b{rnd.randint(100, 103)}"]
            + (["client:client-a"] if rnd.random() < 0.3 else []))
        if held and rnd.random() < 0.25:
            parent = rnd.choice(held)
            kw.update(parent_request_id=parent["request_id"], turn_index=i,
                      parent_inclusion=rnd.choice(["separate", "cost_in_parent",
                                                   "included_in_parent"]))
        docs.append(record(**kw))
        held.append(docs[-1])
        if rnd.random() < 0.12:        # a retry supersedes its (placeholder) predecessor
            docs.append(record(**{**kw, "request_id": kw["request_id"], "alr_id": uid(rnd),
                                  "supersedes": docs[-1]["alr_id"],
                                  "emitted_at": kw["emitted_at"].replace(":05Z", ":09Z")}))
    for target in rnd.sample(held, 6):
        docs.append(build_cost_correction(
            request_id=target["request_id"], cost_usd=round(rnd.random() * 3, 3),
            reason="invoice reconciliation", alr_id=target["alr_id"], correction_id=uid(rnd),
            cost_basis=rnd.choice([None, "metered", "api-equivalent"]),
            occurred_at="2026-10-12T00:00:00Z"))
    for target in rnd.sample(held, 4):
        docs.append(build_grade(request_id=target["request_id"], grade=rnd.randint(1, 5),
                                grader="grader-a", grade_id=uid(rnd),
                                graded_at="2026-10-13T00:00:00Z"))
    docs.append(build_tag(request_id=held[0]["request_id"], tag="project:alpha",
                          tagged_by="tagger-a", action="add", tagged_at="2026-10-11T00:00:00Z",
                          tag_id=uid(rnd)))
    docs.append(build_tag(request_id=held[1]["request_id"], tag="project:beta",
                          tagged_by="tagger-a", action="add", tagged_at="2026-10-11T00:00:00Z",
                          tag_id=uid(rnd)))
    docs.append(build_tag(request_id=held[2]["request_id"], tag="client:client-a",
                          tagged_by="tagger-a", action="remove", tagged_at="2026-10-11T00:00:00Z",
                          tag_id=uid(rnd)))
    docs.append(build_tag(request_id=uid(rnd), tag="project:alpha", tagged_by="tagger-a",
                          action="add", tagged_at="2026-10-11T00:00:00Z", tag_id=uid(rnd)))
    rnd.shuffle(docs)
    return docs


def every_other(docs: list, start: int) -> list:
    """``docs`` from ``start`` taking every second one (a split of a file in two)."""
    return [d for i, d in enumerate(docs) if i % 2 == start]


def spec_example_files() -> list[Path]:
    """The vendored OpenALR spec examples (``tests/fixtures/openalr_examples/*.json``)."""
    return sorted(p for p in OPENALR_EXAMPLES.glob("*.json") if p.name != "SOURCE.json")


def examples_as_jsonl(source: Path, directory: Path) -> Path:
    """A vendored example (a JSON document or a list) as JSON Lines; the vendored file is untouched."""
    data = json.loads(source.read_text(encoding="utf-8"))
    return write_jsonl(directory / (source.stem + ".jsonl"),
                       data if isinstance(data, list) else [data])


def turn_shares_docs(rnd: random.Random) -> list[dict]:
    """The turn-shares shape: a session record and its turn records, four ways.

    (a) a parent with a known figure and ``cost_in_parent`` turns that carry tokens;
    (b) a parent with an unknown figure and ``cost_in_parent`` turns (an estimate in its place);
    (c) a parent with a figure and ``included_in_parent`` turns that carry their own figures;
    (d) an interrupted turn: a partial figure on a turn, the parent unknown.
    """
    docs: list[dict] = []
    for family in "abcd":
        parent = record(
            request_id=uid(rnd), agent_id=f"agent-{family}", session_id=f"sess-{family}",
            finished_at="2026-10-02T09:00:00Z", emitted_at="2026-10-02T09:00:01Z",
            cost_usd=3.0 if family in "ac" else None,
            cost_basis="metered" if family == "a" else "api-equivalent" if family == "c" else None,
            tags=[f"project:ts-{family}", "turn-shares"], turns=4, tokens={})
        docs.append(parent)
        for turn in range(1, 5):
            kw = dict(  # noqa: C408
                request_id=uid(rnd), agent_id=f"agent-{family}", session_id=f"sess-{family}",
                finished_at=f"2026-10-02T09:{turn:02d}:00Z",
                emitted_at=f"2026-10-02T09:{turn:02d}:01Z", turn_index=turn,
                parent_request_id=parent["request_id"],
                parent_inclusion="included_in_parent" if family == "c" else "cost_in_parent",
                tokens={"input": 100 * turn, "output": 20 * turn, "cache_read": 50},
                model="model-a" if turn % 2 else "model-b")
            if family == "c":
                kw.update(cost_usd=0.1 * turn, cost_basis="api-equivalent")
            if family == "d" and turn == 4:
                kw.update(cost_usd=0.2, cost_basis="metered", cost_is_partial=True,
                          outcome="interrupted")
            docs.append(record(**kw))
    return docs


def share_id(name: str) -> str:
    """A fixed record id for a record of the cost-shares set."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "cost-shares/" + name))


def cost_shares_docs() -> list[dict]:
    """Cost shares (SPEC 2.2), the engine's every case, each child unlike its carrier.

    Carriers finish in September and their children in October, on other days, weeks and a
    month of their own, with another agent, model, provider, harness and version, task class,
    outcome, session, credential and reserved values, so a share moved in any dimension but
    the tag one shows. Cases: shares in each basis (metered, api-equivalent, unstated); a share
    of zero; a share whose carrier is itself a cost_in_parent child (its own share); shares above
    their parent's cost (a negative remainder); a carrier whose figure is corrected; a share of a
    basis its parent does not book, a share whose parent has not arrived, and one under a
    synthetic parent (each left out by the engine, the last unless synthetic records are
    included); a child whose project is ambiguous.
    """
    def carrier(rid, day, cost, basis, project, **kw):
        return record(
            request_id=rid, alr_id=share_id(rid), agent_id="agent-p", model="model-a",
            provider="prov-p", harness="h-p", harness_version="1.0", task_class="build",
            outcome="ok", session_id="sess-p", credential={"label": "cred-p"},
            finished_at=f"2026-09-{day}T10:00:00Z", emitted_at=f"2026-09-{day}T10:00:01Z",
            cost_usd=cost, cost_basis=basis, tokens={"input": 500, "output": 50},
            tags=[f"project:{project}", "task:t-p", "client:c-p", "cost_center:cc-p", "role:carrier"],
            **kw)

    def child(rid, parent, day, share, basis, tags=None, **kw):
        return record(
            request_id=rid, alr_id=share_id(rid), agent_id="agent-c", model="model-b",
            provider="prov-c", harness="h-c", harness_version="2.0", task_class="review",
            outcome="error", session_id="sess-c", credential={"label": "cred-c"},
            finished_at=f"2026-10-{day}T10:00:00Z", emitted_at=f"2026-10-{day}T10:00:01Z",
            parent_request_id=parent, parent_inclusion="cost_in_parent", turn_index=int(day),
            cost_usd=share, cost_basis=basis, tokens={"input": 100, "output": 10},
            tags=tags or ["project:sh-c", "task:t-c", "client:c-c", "cost_center:cc-c", "role:child"],
            **kw)

    docs = [
        carrier("sh-p1", "21", 3.0, "metered", "sh-p1"),
        child("sh-c1", "sh-p1", "05", 1.25, "metered"),
        child("sh-g1", "sh-c1", "06", 0.25, "metered", tags=["project:sh-g", "role:grandchild"]),
        child("sh-c2", "sh-p1", "07", 0.0, "metered",
              tags=["project:sh-c", "project:sh-x", "role:child"]),
        child("sh-c3", "sh-p1", "08", 0.5, "api-equivalent"),       # the parent books no such basis
        carrier("sh-p2", "22", 0.5, "api-equivalent", "sh-p2"),
        child("sh-c4", "sh-p2", "12", 0.4, "api-equivalent"),
        child("sh-c5", "sh-p2", "13", 0.3, "api-equivalent"),       # 0.7 of 0.5: remainder -0.2
        carrier("sh-p3", "23", 2.0, None, "sh-p3"),
        child("sh-c6", "sh-p3", "14", 0.75, None),
        child("sh-c7", "sh-missing", "15", 0.6, "metered"),         # the parent has not arrived
        carrier("sh-p4", "24", 1.0, "metered", "sh-p4", synthetic=True),
        child("sh-c8", "sh-p4", "16", 0.2, "metered"),
        carrier("sh-p5", "25", 1.0, "metered", "sh-p5"),
        child("sh-c9", "sh-p5", "19", 0.5, "metered"),
    ]
    docs.append(build_cost_correction(
        request_id="sh-p5", cost_usd=1.5, reason="invoice", alr_id=share_id("sh-p5"),
        cost_basis="metered", correction_id="sh-fix-1", occurred_at="2026-10-20T00:00:00Z"))
    return docs


def included_shares_docs() -> list[dict]:
    """``included_in_parent`` children that carry tags, beside cost shares on the same rows.

    A carrier books a metered figure and has one ``cost_in_parent`` child stating a share, and
    two ``included_in_parent`` children: one in the same tag rows as the sharing child, one that
    also carries a figure and a tag of its own. An included child moves no share on its tag rows
    (``summary.tag_shares``), adds no cost or tokens, and is one included record there. A
    ``cost_in_parent`` grandchild under an included child has no carrier (an included record
    books nothing), so its share is left out.
    """
    def one(rid, day, **kw):
        return record(
            request_id=rid, alr_id=share_id("included/" + rid), agent_id="agent-i",
            finished_at=f"2026-10-{day}T10:00:00Z", emitted_at=f"2026-10-{day}T10:00:01Z",
            tokens={"input": 300, "output": 30}, **kw)

    return [
        one("in-p1", "01", cost_usd=2.0, cost_basis="metered",
            tags=["project:in-p", "role:carrier"]),
        one("in-c1", "02", parent_request_id="in-p1", parent_inclusion="cost_in_parent",
            cost_usd=0.5, cost_basis="metered", tags=["project:in-c", "role:share"]),
        one("in-i1", "03", parent_request_id="in-p1", parent_inclusion="included_in_parent",
            tags=["project:in-c", "role:included"]),
        one("in-i2", "04", parent_request_id="in-p1", parent_inclusion="included_in_parent",
            cost_usd=0.3, cost_basis="metered", tags=["project:in-i", "role:included"]),
        one("in-g1", "05", parent_request_id="in-i2", parent_inclusion="cost_in_parent",
            cost_usd=0.1, cost_basis="metered", tags=["project:in-g"]),
    ]


def mixed_docs(rnd: random.Random) -> list[dict]:
    """Partial, unknown and synthetic records, a correction, a placeholder and its successor."""
    docs = [
        record(request_id="mix-partial", cost_usd=1.0, cost_basis="metered", cost_is_partial=True),
        record(request_id="mix-partial-fixed", cost_usd=2.0, cost_basis="metered",
               cost_is_partial=True),
        record(request_id="mix-unknown", cost_usd=None, model="unpriced-model"),
        record(request_id="mix-unknown-notokens", cost_usd=None, tokens={}),
        record(request_id="mix-synth", synthetic=True, cost_usd=0.5, cost_basis="api-equivalent"),
        record(request_id="mix-synth-unknown", synthetic=True, model="model-b"),
        record(request_id="mix-nomodel", model=None, harness=None, agent_id="agent-2",
               cost_usd=0.75),
    ]
    docs.append(build_cost_correction(
        request_id="mix-partial-fixed", cost_usd=2.5, reason="complete figure",
        alr_id=docs[1]["alr_id"], cost_basis="metered", occurred_at="2026-10-04T00:00:00Z"))
    placeholder = record(request_id="mix-retry", cost_usd=None, tokens={}, model="<synthetic>")
    docs += [placeholder, record(request_id="mix-retry", supersedes=placeholder["alr_id"],
                                 cost_usd=1.25, cost_basis="api-equivalent",
                                 emitted_at="2026-10-01T12:00:09Z")]
    return docs


def build_sets() -> list[tuple[str, object]]:
    """Every named set: ``(id, build(directory) -> list[Path])``."""
    sets: list[tuple[str, object]] = []
    for path in fixture_files():
        sets.append((f"fixture:{path.relative_to(FIXTURES)}", lambda d, p=path: [p]))
    sets.append(("fixtures:all-together", lambda d: fixture_files()))
    for seed in range(8):
        def build(d, seed=seed):
            return [write_jsonl(d / "r.jsonl", _random_corpus(random.Random(seed)))]
        sets.append((f"random:seed{seed}", build))
    sets.append(("synthetic-corpus:300", lambda d: [synthetic_corpus(d / "s.jsonl", 300)]))
    sets.append(("turn-shares", lambda d: [write_jsonl(d / "t.jsonl",
                                                       turn_shares_docs(random.Random(3)))]))
    sets.append(("cost-shares", lambda d: [write_jsonl(d / "cs.jsonl", cost_shares_docs())]))
    sets.append(("included-beside-shares",
                 lambda d: [write_jsonl(d / "is.jsonl", included_shares_docs())]))
    sets.append(("partial-unknown-synthetic-mix",
                 lambda d: [write_jsonl(d / "m.jsonl", mixed_docs(random.Random(5)))]))
    sets.append(("ledger-export", lambda d: [write_jsonl(d / "ledger.jsonl", ledger_export_docs())]))
    sets.append(("ledger-export:split-in-two", lambda d: [
        write_jsonl(d / "a.jsonl", every_other(ledger_export_docs(), 0)),
        write_jsonl(d / "b.jsonl", every_other(ledger_export_docs(), 1))]))
    for path in spec_example_files():
        sets.append((f"openalr-example:{path.name}",
                     lambda d, p=path: [examples_as_jsonl(p, d)]))
    sets.append(("openalr-examples:all-together", lambda d: [
        examples_as_jsonl(p, d) for p in spec_example_files()]))
    sets.append(("everything-together", lambda d: [
        *fixture_files(), write_jsonl(d / "t.jsonl", turn_shares_docs(random.Random(3))),
        write_jsonl(d / "m.jsonl", mixed_docs(random.Random(5))),
        write_jsonl(d / "ledger.jsonl", ledger_export_docs()),
        *[examples_as_jsonl(p, d) for p in spec_example_files()]]))
    return sets
