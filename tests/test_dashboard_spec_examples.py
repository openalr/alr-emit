"""Conformance on the OpenALR spec's own examples, vendored unedited.

The example record files are copies of the openalr repository's ``examples/`` at
commit 867991a77, the spec 0.1 freeze (``tests/fixtures/openalr_examples/SOURCE.json``
names each file's path there). The sha256 of each is pinned below, so a changed or
missing copy fails. The sixteen files held from commit 43d0c9c6e are byte-identical at
that commit; six were added since and are vendored with them.
The conformance run over them is in ``test_dashboard_conformance_suite.py``
(sets ``openalr-example:*``); this module pins the files and what the dashboard makes
of them.
"""

from __future__ import annotations

import hashlib
import json

from dashboard_conformance import assert_conforms
from dashboard_sets import OPENALR_EXAMPLES, examples_as_jsonl, spec_example_files

SOURCE_REPOSITORY = "openalr"
SOURCE_COMMIT = "867991a77ba29a6167bb2324ee31d346ee03f24a"

# examples/<name> at the source commit: sha256 of the file's bytes.
PINNED = {
    "allocated-turns.json": "747a8f83d259f79e0a6b8bf332d500c4769c9ce8ae18e7642f3f0f63366b10b2",
    "attempts-summed.json": "3431868beb132767b555739350476d3617beb0a044080b3b0b7918910629ceed",
    "child-cost-in-parent.json": "83268edfa17083df79c5f68e9da5b4ad97f8d197962d40b603b3ab59bdcf61aa",
    "child-included.json": "53637fde8d7dff913ba16a7d172d61cdfa9d876500aeb398bea164e600781fac",
    "cost-corrected-lineage.json": "d9d37fe1b4002e20f547a792f388a9835b623391322b7125cedd5b018ef1a2d6",
    "empty-session.json": "504f51f33128ca909c2d4e24558ada1477b260df3b04ebdd611d784ad2aa044a",
    "forked-lineage.json": "fdcdb22eab06de02681637a5fba2c91b79475d798ec74892c339922d9b03ed24",
    "full-record.json": "f4c3241c1c1859ff30a91360cc2f995ca5ed02dd009bf4e8fefdb48e0ed0172c",
    "graded-lineage.json": "2a5b5b1dc4458544a2f62c04d3b36d23117174bb5fcdfb5fdc52fe1a34b44adf",
    "interrupted-no-usage.json": "28e42df5fe3dafe7facfc825f135af0fcd9809e074993ca3f5a31c10cb000889",
    "interrupted-turn.json": "b47272eb0b64760fc54dd9f792ae0b5ddb1de7dd7be2e1f88622a60e2f9590c1",
    "minimal-record.json": "1c4a5c25c3a09e41fb4a99f3aab50374eb6930dbd3f04aa41ad9ab1a9dbdbb8e",
    "plan-accepted.json": "eae7bcb6bc925418ec4ded42bc7b228c494e735bfcb527f1e05166ed4197291c",
    "plan-no-human-effort.json": "3ef474f8710dfbc5b478ccd3e4fb9f3eb0afe774db1d4acb0fd8ac865ab59758",
    "replan-withdrawal.json": "bf7c4cf350cfa92ba6b591800515991ee3c8c836fe0ea781aa56c095e653f14b",
    "reserved-key-retag.json": "6e6591a03dbfc3b74440986ffc718bad07a5f586a66d1b77f7ece637b210688c",
    "session-gap.json": "6feafb7904238a3fa80ddc5767685345a5edf22140dd4a15ceb725d931476aa9",
    "subagent-parent-turn.json": "05ea24da6c210b1d633caa7fe042a486265bafae1c30e2aad5ea698a8f361f3d",
    "superseded-lineage.json": "f04be47d7e30023017ab18aa5e60b08a47e13c55cb14ebc7ff00a54824d86529",
    "tag-amendments.json": "ed7c54f5fca195b5d74c52a0e894a5983b71d7daaaa38821221f93dbde74dbfa",
    "turn-chain.json": "d3494de4c7d8fcef87299e6213da28c70a528f2ea9508492b021c10507c89aef",
    "turn-shares.json": "b98009461d20a83dfd68bc511dcb194918fbed6d94bce25becba7b6e51061c7c",
}


def sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_vendored_examples_are_exactly_the_pinned_list_and_unedited():
    held = {p.name: sha256(p) for p in spec_example_files()}
    assert held == PINNED


def test_the_sidecar_names_the_source_of_every_file():
    side = json.loads((OPENALR_EXAMPLES / "SOURCE.json").read_text(encoding="utf-8"))
    assert side["source_repository"] == SOURCE_REPOSITORY
    assert side["source_commit"] == SOURCE_COMMIT
    assert {n: f["sha256"] for n, f in side["files"].items()} == PINNED
    assert all(f["path"] == "examples/" + n for n, f in side["files"].items())


def test_no_readme_or_other_file_is_vendored_beside_the_examples():
    names = {p.name for p in OPENALR_EXAMPLES.iterdir()}
    assert names == set(PINNED) | {"SOURCE.json"}


def test_every_example_is_read_without_a_problem_and_conforms(tmp_path):
    for path in spec_example_files():
        jsonl = examples_as_jsonl(path, tmp_path)
        doc = assert_conforms([jsonl], tz="utc")
        assert doc["health"]["counts"]["problems"] == 0, path.name
        # A file of plans alone holds no record: plans and acceptances are read
        # beside the records and are not documents of another schema.
        held = json.loads(path.read_text(encoding="utf-8"))
        only_plans = all(d.get("alr_schema") in ("alr-plan/0.1", "alr-acceptance/0.1")
                         for d in (held if isinstance(held, list) else [held]))
        assert doc["health"]["counts"]["records_read"] > 0 or doc["health"]["other_schemas"] \
            or only_plans, path.name
        assert "alr-plan/0.1" not in doc["health"]["other_schemas"], path.name


def test_the_examples_with_records_make_rows(tmp_path):
    for name in ("minimal-record.json", "full-record.json", "turn-chain.json"):
        doc = assert_conforms([examples_as_jsonl(OPENALR_EXAMPLES / name, tmp_path)], tz="utc")
        assert doc["rows"] > 0, name
