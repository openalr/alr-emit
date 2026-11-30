"""The vendored OpenALR spec tools are byte-for-byte the spec repository's.

``tests/fixtures/openalr_tools/`` holds test-only copies of the OpenALR
reference validator and totals consumer and of the schemas the validator
loads. They are fixtures, not part of the package: the turn-grain tests run
the spec's own tools against the emitter's records without a second checkout.

Each ``.py`` copy opens with a provenance header (source repository, path,
commit) that ends at ``END_MARKER``; everything after it must hash to the
pinned source sha256. The JSON schemas cannot carry comments, so their
provenance is ``PROVENANCE.json`` alone and the whole file is pinned.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

VENDOR = Path(__file__).resolve().parent / "fixtures" / "openalr_tools"
END_MARKER = b"# --- end of provenance header; the source bytes follow unchanged ---\n"

SOURCE_REPO = "openalr"
SOURCE_COMMIT = "09dee8ba3873bd258d749715ae441c5a1953fc4b"

# vendored path (relative to VENDOR) -> (source path, source sha256)
PINS = {
    "validate.py": ("tools/validate.py",
                    "313e34cb05d0921ca4fb933bba421fd3951b819c10e7e957e33cac0f0dfa3fe4"),
    "totals.py": ("tools/totals.py",
                  "68d69aba2870b2e078e5f87d9a760248b0ca28f934110157d79e783fc021bc64"),
    "schema/alr-0.1.schema.json": ("schema/alr-0.1.schema.json",
        "6a1bf1a4d36be3047e8e76c35e7f4ee2a2c18b50b6be5f5d586ce3fd95ae9a8a"),
    "schema/alr-acceptance-0.1.schema.json": ("schema/alr-acceptance-0.1.schema.json",
        "7027caae659d104cc220b757aca8ef5916dce1a50342b91130999e4d9b7ceaad"),
    "schema/alr-cost-0.1.schema.json": ("schema/alr-cost-0.1.schema.json",
        "bbf42a55ab495c86d323a4d1ec9ffe0a22b183bd69e465faa8b115b5731525b5"),
    "schema/alr-grade-0.1.schema.json": ("schema/alr-grade-0.1.schema.json",
        "37e421ad759598a2207f0f46c9601595acac0e7dd8511c7d939f865b5efc56e3"),
    "schema/alr-plan-0.1.schema.json": ("schema/alr-plan-0.1.schema.json",
        "e44f0a6765942c5165645ebf85bdcf4ab520f252081ddb4288a6460dcf9a85d1"),
    "schema/alr-session-0.1.schema.json": ("schema/alr-session-0.1.schema.json",
        "faf1ef38a744e809d23e93cbf7955d7b3e0f858bc0eba8b71e59ebca95f9228f"),
    "schema/alr-tag-0.1.schema.json": ("schema/alr-tag-0.1.schema.json",
        "75943063b72cfa6a78a9b1349f1c91730e6b20bf9516144271f04557e9a3d0a1"),
}


def source_bytes(rel: str) -> bytes:
    """The vendored file's bytes with any provenance header removed."""
    data = (VENDOR / rel).read_bytes()
    if rel.endswith(".py"):
        head, sep, body = data.partition(END_MARKER)
        assert sep, f"{rel}: provenance header has no end marker"
        return body
    return data


@pytest.mark.parametrize("rel", sorted(PINS))
def test_vendored_file_is_the_source_bytes(rel):
    _, sha = PINS[rel]
    assert hashlib.sha256(source_bytes(rel)).hexdigest() == sha, rel


@pytest.mark.parametrize("rel", sorted(r for r in PINS if r.endswith(".py")))
def test_python_copy_names_its_source(rel):
    head = (VENDOR / rel).read_bytes().partition(END_MARKER)[0].decode()
    src, sha = PINS[rel]
    for needed in (SOURCE_REPO, src, SOURCE_COMMIT, sha):
        assert needed in head, (rel, needed)


def test_provenance_manifest_lists_every_vendored_file_and_nothing_else():
    manifest = json.loads((VENDOR / "PROVENANCE.json").read_text(encoding="utf-8"))
    assert manifest["source_repository"] == SOURCE_REPO
    assert manifest["source_commit"] == SOURCE_COMMIT
    assert {f["vendored"]: (f["source"], f["sha256"]) for f in manifest["files"]} == PINS
    on_disk = {p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*")
               if p.is_file() and p.name != "PROVENANCE.json"
               and "__pycache__" not in p.parts}
    assert on_disk == set(PINS)


def test_the_fixture_schemas_are_the_schemas_the_wheel_ships():
    """Fixtures and shipped schemas come from the same spec commit, byte for byte."""
    shipped = Path(__file__).resolve().parent.parent / "spec"
    shipped_manifest = json.loads((shipped / "PROVENANCE.json").read_text(encoding="utf-8"))
    assert shipped_manifest["source_commit"] == SOURCE_COMMIT
    for rel in (r for r in PINS if r.startswith("schema/")):
        assert (VENDOR / rel).read_bytes() == (shipped / rel).read_bytes(), rel
