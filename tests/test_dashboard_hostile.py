"""A hostile corpus: every record-derived string is an attack, and none of them lands as markup."""

from __future__ import annotations

import json
import re
import shutil

import pytest
from dashboard_page_support import (
    rec,
    require_node,
    run,
    run_page,
    texts,
    unsafe_nodes,
    walk,
    write_jsonl,
)
from hostile_names import for_this_os
from test_dashboard_escaping import FORBIDDEN_JS

from alr_emit.dashboard import site

ATTACKS = {
    "script_close": "</script>",
    "script_close_upper": "</SCRIPT ><script>alert(1)</script>",
    "img": "<img src=x onerror=alert(1)>",
    "svg": '"><svg/onload=alert(1)>',
    "js_url": "javascript:alert(document.domain)",
    "line_sep": "before\u2028after",
    "para_sep": "before\u2029after",
    "comment": "<!-- -->",
    "entity": "&lt;script&gt;&amp;",
    "quote": "'\"`${alert(1)}",
}
# File names: the markup ones need " < > or : and exist on POSIX only (hostile_names);
# the legal-everywhere ones prove the same on Windows: an attribute break-out with
# single quotes and an entity, template text, and bidi plus zero-width characters.
POSIX_ONLY_FILE_NAMES = ['x"><svg onload=alert(1)>.jsonl', "javascript:alert(1).jsonl",
                         "<img src=x onerror=alert(1)>.jsonl"]
LEGAL_FILE_NAMES = ["x' onmouseover='alert(1)' &amp; y=.jsonl", "`${alert(1)}`.jsonl",
                    "a\u202eb\u200bc.jsonl"]
FILE_NAMES = for_this_os([*POSIX_ONLY_FILE_NAMES, *LEGAL_FILE_NAMES])


def rejected_docs():
    """Records the loader refuses: each is a problem line naming its file, its line and
    the rule it breaks, never a value it holds, so the hostile text it carries does not
    arrive through it (the file names it sits in do)."""
    return [rec(request_id=f"bad-{key}", tags=[attack]) for key, attack in ATTACKS.items()] + [
        rec(request_id=f"badclass-{key}", task_class=attack) for key, attack in ATTACKS.items()]


def hostile_docs():
    docs = []
    for i, (key, attack) in enumerate(ATTACKS.items()):
        docs.append(rec(
            request_id=f"req-{key}",
            agent_id=f"agent-{attack}", model=f"model-{attack}", harness=f"h-{attack}",
            harness_version=f"v-{attack}",
            tags=["project:onerror.alert", "javascript:alert.1", "x.onload.y"],
            task_class="javascript:alert.1",
            session_id=f"session-{attack}", provider=f"prov-{attack}",
            credential={"label": f"cred-{attack}"},
            cost_usd=0.1 * (i + 1), cost_basis="metered" if i % 2 else "api-equivalent",
            finished_at=f"2026-10-{i + 1:02d}T12:00:00Z", emitted_at=f"2026-10-{i + 1:02d}T12:00:01Z"))
    return docs


@pytest.fixture(scope="module")
def hostile_site(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("hostile")
    files = []
    docs = hostile_docs()
    for i, name in enumerate(FILE_NAMES):
        chunk = docs[i::len(FILE_NAMES)]
        if i == 0:   # lines the loader cannot use: their texts become problem lines
            chunk = [*chunk, *rejected_docs(), "{not json " + ATTACKS["script_close"] + ATTACKS["img"],
                     json.dumps({"alr_schema": "alr/0.1", "agent_id": ATTACKS["svg"]})]
        files.append(write_jsonl(tmp / name, chunk))
    out = tmp / "site"
    code, text = run("dashboard", "--out", out, "--include-synthetic", *files)
    assert code == 0, text
    return out


def all_hostile():
    return [*ATTACKS.values(), *FILE_NAMES]


def test_data_js_cannot_terminate_its_script_and_keeps_every_string(hostile_site):
    text = (hostile_site / "data.js").read_text(encoding="utf-8")
    assert text.count("\n") == 1 and text.isascii()
    for char in "<>&\u2028\u2029":
        assert char not in text
    assert not re.search(r"</\s*script|<!--", text, re.IGNORECASE)
    doc = site.read_data_js(text)
    held = json.dumps(doc, ensure_ascii=False)
    for attack in ATTACKS.values():
        assert json.dumps(attack, ensure_ascii=False)[1:-1] in held, attack
    assert any(ATTACKS["img"] in a for a in doc["dicts"]["agent"])
    assert doc["rows"] == len(ATTACKS)
    problems = " ".join(p["source"] + " " + p["reason"] for p in doc["health"]["problems"])
    assert FILE_NAMES[0] in problems                        # the file name, in the source
    assert not [a for a in ATTACKS.values() if a in problems]  # a refused value is never echoed
    inputs = " ".join(i["path"] for i in doc["header"]["inputs"])
    for name in FILE_NAMES:
        assert name in inputs


def test_the_html_holds_no_record_derived_string(hostile_site):
    html = (hostile_site / "index.html").read_text(encoding="utf-8")
    assert html == site.INDEX_HTML           # the page is the fixed template, byte for byte
    for attack in all_hostile():
        assert attack not in html.replace("</script>", ""), attack
    for fragment in ("agent-", "model-", "session-", "cred-", "onerror", "onload", "alert"):
        assert fragment not in html, fragment
    for name in ("dashboard.js", "dashboard.css"):
        text = (hostile_site / name).read_text(encoding="utf-8")
        for attack in all_hostile():
            assert attack not in text, (name, attack)


@pytest.mark.parametrize("pattern", FORBIDDEN_JS)
def test_the_emitted_script_has_no_unsafe_sink(hostile_site, pattern):
    assert re.search(pattern, (hostile_site / "dashboard.js").read_text()) is None


def test_on_the_page_hostile_strings_are_text_only(hostile_site):
    require_node()
    page = run_page(hostile_site)
    assert page["error"] is None
    # no element the data could have made, and only the fixed attributes the script sets
    # (no handler, no style, one in-page link): see SAFE_ATTRS
    assert unsafe_nodes(page["tree"]) == []
    shown = "\n".join(texts(page["tree"]))
    for name in FILE_NAMES:                                 # file names reach the header as text
        assert name in shown
    assert any(FILE_NAMES[0] in t and "not JSON" in t for t in texts(page["tree"]))  # problem lines, as text
    assert any("problem line" in t for t in texts(page["tree"]))


def test_a_hostile_price_book_date_is_refused_and_nothing_is_written(tmp_path, capsys):
    records = write_jsonl(tmp_path / "r.jsonl", [rec(cost_usd=1.0, cost_basis="metered")])
    book = tmp_path / "book.json"
    book.write_text(json.dumps({
        "alr_schema": "alr-prices/0.1", "as_of": ATTACKS["img"], "currency": "USD",
        "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z", "entries": []}))
    out = tmp_path / "site"
    assert run("dashboard", "--out", out, "--price-book", book, records)[0] == 1
    assert not out.exists()
    assert "as_of" in capsys.readouterr().err


# ---- the Overview: strings that reach it as text, by way of a tampered data document

def tampered_site(tmp_path, hostile_site):
    """The hostile site with a hostile string in every place the Overview prints from."""
    out = tmp_path / "tampered"
    shutil.copytree(hostile_site, out)
    doc = site.read_data_js((out / "data.js").read_text(encoding="utf-8"))
    attacks = list(ATTACKS.values())
    doc["reserved_dicts"]["project"] = ["".join(attacks)] * len(doc["reserved_dicts"]["project"])
    doc["dicts"]["day"] = [f"{a}-{i}" for i, a in enumerate(attacks)][:len(doc["dicts"]["day"])]
    doc["header"]["tz"] = ATTACKS["svg"]
    doc["header"]["price_book"]["label"] = ATTACKS["img"]
    (out / "data.js").write_text(site.data_js(doc), encoding="utf-8")
    return out, doc


def test_overview_strings_from_a_tampered_document_land_as_text_only(tmp_path, hostile_site):
    require_node()
    out, doc = tampered_site(tmp_path, hostile_site)
    assert any("<" in p for p in doc["reserved_dicts"]["project"])
    assert any("<" in d for d in doc["dicts"]["day"])
    page = run_page(out)
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    shown = texts(page["tree"])
    assert any(ATTACKS["img"] in t for t in shown)                       # the price book label
    assert any("Time zone: " + ATTACKS["svg"] == t for t in shown)       # the zone, as typed
    assert any(ATTACKS["script_close"] in t for t in shown)              # a project, a day
    assert all("<" not in value for n in walk(page["tree"]) for value in n.get("attrs", {}).values())
    assert not any(n.get("tag") in ("script", "img", "iframe", "style") for n in walk(page["tree"]))


@pytest.mark.parametrize("period", [
    {"mode": "all"}, {"mode": "month", "anchor": "2026-10-03"}, {"mode": "custom", "from": "2026-10-01", "to": "2026-10-09"},
    {"mode": "week", "anchor": ATTACKS["img"]}, {"mode": "custom", "from": ATTACKS["svg"], "to": ATTACKS["script_close"]}])
def test_a_hostile_period_selection_is_refused_as_text_or_filters_nothing_unsafe(tmp_path, hostile_site, period):
    require_node()
    out, _ = tampered_site(tmp_path, hostile_site)
    page = run_page(out, period)
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    for text in texts(page["tree"]):
        assert "innerHTML" not in text
    if period.get("anchor") == ATTACKS["img"] or period.get("from") == ATTACKS["svg"]:
        assert page["overview"] is None
        assert "Enter a day as YYYY-MM-DD." in texts(page["tree"]) or \
            "Enter both days as YYYY-MM-DD." in texts(page["tree"])
