"""``--redact``: what is replaced, what stays readable, how tokens behave, and that figures hold."""

from __future__ import annotations

from pathlib import Path

import pytest
from dashboard_conformance import assert_doc_conforms, dense, view
from dashboard_page_support import rec, run, write_jsonl
from dashboard_sets import fixture_files, ledger_export_docs

from alr_emit import jsonl
from alr_emit.dashboard import build_data, site
from alr_emit.dashboard import redact as redact_mod
from alr_emit.dashboard.redact import MIN_KEY_BYTES, Redactor
from alr_emit.viewer import cli

KEY = b"a key held by the test, long enough to be a key"


def docs():
    return [
        rec(agent_id="agent-zq731", session_id="sess-zq731", task_class="kind-zq731",
            tags=["project:proj-zq731", "effort:eff-zq731", "teamx:val-zq731", "free-zq731"],
            credential={"label": "cred-zq731"}, cost_usd=1.5, cost_basis="metered",
            model="model-a", harness="test-cli"),
        rec(agent_id="agent-zq731", session_id="sess-zq731-b",
            tags=["project:proj-zq731", "client:cl-zq731"], model="models/private.gguf",
            finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z"),
        rec(agent_id="agent-other", tags=["project:proj-other"], cost_usd=0.5,
            finished_at="2026-10-03T12:00:00Z", emitted_at="2026-10-03T12:00:01Z"),
    ]


@pytest.fixture
def source(tmp_path):
    return write_jsonl(tmp_path / "records-zq731.jsonl", docs())


def test_redact_key_alone_is_a_refusal_not_a_silent_plain_build(source):
    with pytest.raises(ValueError, match="redact_key"):
        build_data([source], tz="utc", redact_key=KEY)
    with pytest.raises(ValueError, match="empty"):
        build_data([source], tz="utc", redact=True, redact_key=b"")


def test_the_same_value_is_one_token_and_two_values_are_two(source):
    doc = build_data([source], tz="utc", redact=True)
    agents = doc["dicts"]["agent"]
    assert len(agents) == 2 and len(set(agents)) == 2
    plain = build_data([source], tz="utc")
    assert dense(doc)["agent"] == dense(plain)["agent"]
    assert all(a.startswith("agent_") for a in agents)


def test_a_reserved_value_and_its_tag_are_the_same_token(source):
    doc = build_data([source], tz="utc", redact=True)
    value = doc["reserved_dicts"]["project"][0]
    assert f"project:{value}" in doc["tag_dict"]
    assert not any("zq731" in t or "proj-" in t for t in doc["tag_dict"])


def test_the_engines_ambiguous_tag_row_and_an_empty_value_stay_readable(tmp_path):
    """``client:(ambiguous)`` is the engine's wording, not a value, and the empty value is no
    secret; the competing values themselves stay hidden, and the figures still conform."""
    path = write_jsonl(tmp_path / "r.jsonl", [
        rec(tags=["client:cl-zq731", "client:cl-zq732", "project:"], cost_usd=1.0, cost_basis="metered")])
    doc = build_data([path], tz="utc", redact=True, redact_key=KEY)
    assert sorted(doc["tag_dict"]) == ["client:(ambiguous)", "project:"]
    assert doc["reserved_dicts"]["project"] == [""]
    assert "zq73" not in repr(doc["tag_dict"]) + repr(doc["reserved_dicts"])
    mapper = Redactor(KEY)
    assert_doc_conforms(view(doc), [path], "ambiguous", tz="utc", keymap=mapper.summary_key)


def test_tag_keys_of_the_engine_stay_readable_and_others_do_not(source):
    tags = build_data([source], tz="utc", redact=True)["tag_dict"]
    assert any(t.startswith("project:val_") for t in tags)
    assert any(t.startswith("effort:val_") for t in tags)
    assert any(t.startswith("client:val_") for t in tags)
    assert any(t.startswith("key_") and ":val_" in t for t in tags)     # teamx:...
    assert any(t.startswith("tag_") and ":" not in t for t in tags)     # the free tag


def test_plain_product_names_stay_readable_and_a_path_does_not(source):
    doc = build_data([source], tz="utc", redact=True)
    assert "test-cli" in doc["dicts"]["harness"]
    models = doc["dicts"]["model"]
    assert "model-a" in models and not any("/" in m or "gguf" in m for m in models)
    assert any(m.startswith("model_") for m in models)
    assert doc["dicts"]["day"] == build_data([source], tz="utc")["dicts"]["day"]


def test_a_readable_name_shaped_like_a_token_is_hashed_so_it_cannot_pose_as_one(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(model="agent_0123456789abcdef"), rec()])
    models = build_data([path], tz="utc", redact=True)["dicts"]["model"]
    assert "agent_0123456789abcdef" not in models and len(set(models)) == len(models)


def test_every_number_and_index_is_the_plain_documents(source):
    plain = build_data([source], tz="utc")
    red = build_data([source], tz="utc", redact=True)
    assert dense(red) == dense(plain)
    assert red["sparse"] == plain["sparse"] and red["tags"] == plain["tags"]
    assert red["rows"] == plain["rows"]
    assert red["health"]["counts"] == plain["health"]["counts"]
    assert red["header"]["redact"] is True and plain["header"]["redact"] is False


def test_the_default_key_is_random_per_build_and_a_supplied_key_is_stable(source):
    one = build_data([source], tz="utc", redact=True)
    two = build_data([source], tz="utc", redact=True)
    assert one["dicts"]["agent"] != two["dicts"]["agent"]
    assert one["header"]["redact_key"] == "per-build"
    a = build_data([source], tz="utc", redact=True, redact_key=KEY)
    b = build_data([source], tz="utc", redact=True, redact_key=KEY)
    c = build_data([source], tz="utc", redact=True, redact_key=KEY + b"x")
    assert a["dicts"] == b["dicts"] and a["tag_dict"] == b["tag_dict"]
    assert a["dicts"]["agent"] != c["dicts"]["agent"]
    assert a["header"]["redact_key"] == "supplied"
    assert KEY.decode() not in site.script_safe_json(a)


def test_the_header_names_no_file_and_keeps_the_size(source):
    plain = build_data([source], tz="utc")
    red = build_data([source], tz="utc", redact=True)
    [p], [r] = plain["header"]["inputs"], red["header"]["inputs"]
    assert r["path"].startswith("file_") and r["sha256"].startswith("sha_")
    assert r["bytes"] == p["bytes"]


def test_a_supplied_price_book_origin_is_hidden_and_the_bundled_one_is_not(tmp_path, source):
    import json
    book = tmp_path / "private-book.json"
    book.write_text(json.dumps({
        "alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
        "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z", "entries": []}))
    assert build_data([source], tz="utc", redact=True, price_book=book)[
        "header"]["price_book"]["origin"].startswith("file_")
    assert build_data([source], tz="utc", redact=True)["header"]["price_book"][
        "origin"].startswith("bundled")


def _raw_values(fixture: list) -> set[str]:
    """Every value a record of the fixture holds that a reason must never repeat: its
    tags (whole, and each value after the key), agent, model, project and ids."""
    values: set[str] = set()
    for doc in fixture:
        if not isinstance(doc, dict):
            continue
        for tag in doc.get("tags") or []:
            values.add(tag)
            if ":" in tag:
                values.add(tag.split(":", 1)[1])
        for field in ("agent_id", "model", "alr_id", "request_id", "session_id"):
            if isinstance(doc.get(field), str):
                values.add(doc[field])
    return values


def test_problems_are_kept_with_their_counts_and_say_nothing_of_the_input(tmp_path):
    # fails the tag pattern; its agent, model and project are planted too
    bad_tag = rec(tags=["project:secret zq731"], agent_id="agent-zq731", model="model-zq731")
    first = rec(alr_id="00000000-0000-4000-8000-00000000zq73", agent_id="agent-zq731",
                model="model-zq731", tags=["project:proj-zq731"])
    fixture = [bad_tag, first, dict(first, x_second_copy=True), "{not json", "[]"]
    path = write_jsonl(tmp_path / "bad-zq731.jsonl", fixture)
    raw = _raw_values(fixture)
    assert {"project:secret zq731", "secret zq731", "agent-zq731", "model-zq731",
            "proj-zq731", first["alr_id"]} <= raw
    fragment = first["alr_id"][-4:]                     # "zq73", in every planted value
    plain = build_data([path], tz="utc")
    red = build_data([path], tz="utc", redact=True)
    assert red["health"]["counts"] == plain["health"]["counts"]
    assert len(red["health"]["problems"]) == len(plain["health"]["problems"]) >= 4
    # each reason names its category, in the dashboard's own words
    categories = {jsonl.NOT_JSON: "json", jsonl.NOT_OBJECT: "object", " tag ": "tag",
                  "repeated 2 times (": "duplicate"}
    for doc in (plain, red):
        named = [[c for word, c in categories.items() if word in p["reason"]]
                 for p in doc["health"]["problems"]]
        assert all(len(n) == 1 for n in named), named
        assert sorted(c for n in named for c in n) == sorted(categories.values())
    # no raw input value in any reason, in either build (a plain reason may name the
    # file by its path and line, which is how a problem is found; the record's values never)
    for doc, strip in ((plain, str(path)), (red, None)):
        for p in doc["health"]["problems"]:
            reason = p["reason"].replace(strip, "") if strip else p["reason"]
            assert [v for v in raw if v in reason] == [], p
            assert fragment not in reason, p
    assert any(r["reason"].startswith("repeated 2 times (file_") for r in red["health"]["problems"])
    for p in red["health"]["problems"]:
        assert "zq731" not in p["source"] + p["reason"]
        assert "bad-" not in p["source"] + p["reason"]


def test_an_unknown_wording_is_withheld_rather_than_shown():
    redactor = Redactor(KEY)
    assert redactor._reason("something new about 'zq731'") == "withheld by --redact"
    assert redactor._source("surprise zq731") == "withheld by --redact"
    fixed = "invalid alr/0.1: task_class does not match the schema pattern"
    assert redactor._reason(fixed) == fixed


@pytest.mark.parametrize("name", ["ledger", "fixtures"])
def test_the_redacted_document_conforms_to_the_engine(tmp_path, name):
    if name == "ledger":
        paths = [write_jsonl(tmp_path / "ledger.jsonl", ledger_export_docs())]
    else:
        paths = fixture_files()
    doc = build_data(paths, tz="utc", redact=True, redact_key=KEY)
    mapper = Redactor(KEY)
    checked = assert_doc_conforms(view(doc), paths, name, tz="utc", keymap=mapper.summary_key)
    assert checked > 0


def test_the_command_redacts_and_says_so(tmp_path, source):
    out = tmp_path / "site"
    code, text = run("dashboard", "--out", out, "--redact", source)
    assert code == 0 and "redacted" in text
    data = site.read_data_js((out / "data.js").read_text())
    assert data["header"]["redact"] is True
    assert "zq731" not in "".join(p.read_text() for p in out.iterdir())


def test_a_key_file_makes_two_builds_agree_and_a_bad_one_writes_nothing(tmp_path, source, capsys):
    keyfile = tmp_path / "key.txt"
    keyfile.write_bytes(KEY)
    one, two = tmp_path / "one", tmp_path / "two"
    assert run("dashboard", "--out", one, "--redact", "--redact-key-file", keyfile, source)[0] == 0
    assert run("dashboard", "--out", two, "--redact", "--redact-key-file", keyfile, source)[0] == 0
    a, b = (site.read_data_js((d / "data.js").read_text()) for d in (one, two))
    assert a["dicts"] == b["dicts"] and a["header"]["redact_key"] == "supplied"
    for argv in (("--redact-key-file", keyfile),                       # no --redact
                 ("--redact", "--redact-key-file", tmp_path / "absent"),
                 ("--redact", "--redact-key-file", write_jsonl(tmp_path / "empty.txt", []))):
        bad = tmp_path / "bad"
        assert run("dashboard", "--out", bad, *argv, source)[0] == 1
        assert not bad.exists()
    capsys.readouterr()


def test_a_supplied_key_shorter_than_sixteen_bytes_is_refused(source):
    assert MIN_KEY_BYTES == 16
    for short in (b"k", b"QZ", b"x" * 15):
        with pytest.raises(ValueError, match="at least 16 bytes"):
            build_data([source], tz="utc", redact=True, redact_key=short)
    doc = build_data([source], tz="utc", redact=True, redact_key=b"x" * 16)
    assert doc["header"]["redact_key"] == "supplied"


def test_a_short_key_file_writes_nothing_and_says_to_use_random_bytes(tmp_path, source, capsys):
    for n in (1, 2, 15):
        keyfile = tmp_path / f"key{n}.bin"
        keyfile.write_bytes(b"k" * n)
        bad = tmp_path / f"bad{n}"
        assert run("dashboard", "--out", bad, "--redact", "--redact-key-file", keyfile,
                   source) == (1, "")
        assert not bad.exists()
        err = capsys.readouterr().err
        assert f"holds {n} bytes" in err and "at least 16 random bytes" in err
        assert "/dev/urandom" in err and "nothing was written" in err
    keyfile = tmp_path / "key16.bin"
    keyfile.write_bytes(bytes(range(1, 17)))
    good = tmp_path / "good"
    assert run("dashboard", "--out", good, "--redact", "--redact-key-file", keyfile, source)[0] == 0
    assert (good / "index.html").is_file()
    capsys.readouterr()


def test_the_help_and_the_contract_say_to_use_random_bytes(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["dashboard", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "Use random bytes, at least 16" in text and "/dev/urandom" in text
    contract = (Path(redact_mod.__file__).parent / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    contract = " ".join(contract.split())
    assert "refused when shorter than 16 bytes" in contract
    assert "**Use random bytes**" in contract and "/dev/urandom" in contract


def _plain_health(n=10):
    ids = sorted(f"id-{i:02d}" for i in range(n))
    return {
        "problems": [], "unmatched_tag_events": [], "unsafe_integers": [],
        "other_schemas": {f"x-kind{i:02d}/1.0": i + 1 for i in range(n)},
        "ignored_supersedes_links": [{"alr_id": a, "reason": "r"} for a in ids],
        "ambiguous_cost_corrections": [{"correction_id": c, "reason": "r"} for c in ids],
        "ignored_cost_corrections": [{"correction_id": c, "reason": "r"} for c in ids],
    }


def test_redacted_health_lists_are_in_token_order_not_in_the_order_of_the_hidden_values():
    plain = _plain_health()
    mapper = Redactor(KEY)
    out = Redactor(KEY).health(plain)
    schemas = list(out["other_schemas"])
    assert schemas == sorted(schemas)
    in_plain_order = [mapper.summary_key("schema", s) for s in plain["other_schemas"]]
    assert schemas != in_plain_order and sorted(in_plain_order) == schemas
    assert list(out["other_schemas"].values()) != list(plain["other_schemas"].values())
    for name, field, kind in (("ignored_supersedes_links", "alr_id", "alr"),
                              ("ambiguous_cost_corrections", "correction_id", "corr"),
                              ("ignored_cost_corrections", "correction_id", "corr")):
        tokens = [x[field] for x in out[name]]
        assert tokens == sorted(tokens)
        in_plain_order = [mapper.token(kind, x[field]) for x in plain[name]]
        assert tokens != in_plain_order and sorted(in_plain_order) == tokens


def test_a_redacted_build_sorts_its_health_lists_by_token(tmp_path):
    first = [rec(request_id=f"req-{i:02d}", alr_id=f"alr-{i:02d}") for i in range(8)]
    cross = [rec(request_id=f"req-b{i:02d}", alr_id=f"alr-b{i:02d}", supersedes=f"alr-{i:02d}",
                 finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z")
             for i in range(8)]
    other = [{"alr_schema": f"x-kind{i:02d}/1.0"} for i in range(8)]
    source = write_jsonl(tmp_path / "records.jsonl", [*first, *cross, *other])
    plain = build_data([source], tz="utc")["health"]
    assert len(plain["ignored_supersedes_links"]) == 8 and len(plain["other_schemas"]) == 8
    red = build_data([source], tz="utc", redact=True, redact_key=KEY)["health"]
    links = [x["alr_id"] for x in red["ignored_supersedes_links"]]
    assert links == sorted(links) and len(set(links)) == 8
    assert list(red["other_schemas"]) == sorted(red["other_schemas"])


def test_a_readable_name_shaped_like_any_kind_of_token_is_hashed(tmp_path):
    """A model, provider, harness, harness version or outcome spelled like a token of ANY kind
    the redactor writes (``task_class_<hex>``, ``harness_version_<hex>`` included) is hashed:
    no readable value can pose as a token (DATA_CONTRACT.md, Redaction)."""
    kinds = sorted(redact_mod.TOKEN_KINDS)
    mapper = Redactor(KEY)
    for kind in kinds:
        posing = f"{kind}_2a2bb56cea97"
        for column in sorted(redact_mod.READABLE_NAME_COLUMNS):
            assert mapper.dict_value(column, posing) != posing, (kind, column)
    assert mapper.dict_value("harness_version", "2.1.296") == "2.1.296"   # a plain name stays
    source = write_jsonl(tmp_path / "r.jsonl", [
        rec(model=f"{kind}_2a2bb56cea97", harness_version=f"{kind}_0123456789abcdef")
        for kind in kinds])
    dicts = build_data([source], tz="utc", redact=True)["dicts"]
    shown = {*dicts["model"], *dicts["harness_version"]}
    assert not {f"{k}_2a2bb56cea97" for k in kinds} & shown
    assert not {f"{k}_0123456789abcdef" for k in kinds} & shown


def test_a_readable_name_holding_a_token_run_anywhere_is_hashed(tmp_path):
    """A readable name that CONTAINS a run shaped like a token of any kind, in the middle of a
    longer name, is hashed too: no readable value can carry a token (DATA_CONTRACT.md)."""
    kinds = sorted(redact_mod.TOKEN_KINDS)
    mapper = Redactor(KEY)
    for kind in kinds:
        carrying = f"hq-model-{kind}_2a2bb56cea97-v2"
        for column in sorted(redact_mod.READABLE_NAME_COLUMNS):
            assert mapper.dict_value(column, carrying) != carrying, (kind, column)
    assert mapper.dict_value("model", "hq-model-agent_2a2bb5-v2") == "hq-model-agent_2a2bb5-v2"
    source = write_jsonl(tmp_path / "r.jsonl", [
        rec(model=f"hq-model-{kind}_0123456789abcdef-v2", provider=f"hq.{kind}_aabbccddeeff.x")
        for kind in kinds])
    dicts = build_data([source], tz="utc", redact=True)["dicts"]
    shown = {*dicts["model"], *dicts["provider"]}
    assert not any("_0123456789abcdef" in v or "_aabbccddeeff" in v for v in shown), shown
    assert all(v.startswith(("model_", "provider_")) for v in shown), shown


def test_every_kind_of_token_the_redactor_writes_is_listed():
    with pytest.raises(ValueError, match="unlisted"):
        Redactor(KEY).token("unlisted", "x")
    assert {"agent", "session", "task_class", "credential", "harness_version", "val", "tag",
            "key", "file", "sha", "alr", "req", "corr", "tagid", "schema", "principal"} <= \
        redact_mod.TOKEN_KINDS
