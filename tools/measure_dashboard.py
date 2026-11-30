#!/usr/bin/env python3
"""measure_dashboard: size, time and memory of the dashboard data document at scale.

Opt-in, never part of the default suite::

    uv run python tools/measure_dashboard.py [--records 200000] [--seed 7] [--json]

Builds a synthetic corpus of realistic cardinalities in a temporary directory
(removed on exit), builds the data document with ``build_data``, and reports:
the corpus size, the document's raw and gzip size, the build wall time split
into the engine's ``load()`` and the builder's own time, and the peak resident
memory of this process (``ru_maxrss``, a high-water mark: read after the build
and after serializing; "unavailable" where there is no ``resource`` module, as on
Windows). Exit status 0.

``synthetic_corpus`` is also imported by ``tests/test_dashboard_data.py``.
"""

from __future__ import annotations

import argparse
import gzip
import json
import random
import sys
import tempfile
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

DEFAULT_RECORDS = 200_000

# The v0 size target (DATA_CONTRACT.md, Size target): the data document for
# DEFAULT_RECORDS records of ``synthetic_corpus`` (seed 7), as compact JSON.
SIZE_TARGET_GZIP_BYTES = 6_000_000
SIZE_TARGET_RAW_BYTES = 23_000_000


def synthetic_corpus(path: Path, count: int, seed: int = 7) -> Path:
    """A test-only corpus: ``count`` records, realistic cardinalities, written as JSONL."""
    rnd = random.Random(seed)
    agents = [f"agent-{i}" for i in range(25)]
    models = ["model-a", "model-b", "model-c", "model-d", "model-e"]
    projects = [f"proj{i}" for i in range(30)]
    sessions = [f"sess-{i:05d}" for i in range(count // 20 + 1)]
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for i in range(count):
            day = (date(2026, 7, 1) + timedelta(days=i * 90 // count)).isoformat()
            basis = rnd.choice(["metered", "api-equivalent", "api-equivalent", None])
            known = rnd.random() > 0.05
            record = {
                "alr_schema": "alr/0.1", "alr_id": str(uuid.UUID(int=rnd.getrandbits(128), version=4)),
                "request_id": str(uuid.UUID(int=rnd.getrandbits(128), version=4)),
                "agent_id": rnd.choice(agents), "outcome": "ok",
                "emitted_at": f"{day}T12:00:{i % 60:02d}Z",
                "finished_at": f"{day}T11:59:{i % 60:02d}Z",
                "cost_usd": round(rnd.random() * 2, 6) if known else None,
                "pricing_source": "harness_reported" if known else "unknown",
                "cost_is_partial": False, "synthetic": False,
                "tokens": {"input": rnd.randint(100, 20000), "output": rnd.randint(10, 3000),
                           "cache_read": rnd.randint(0, 50000), "cache_write": rnd.randint(0, 5000)},
                "model": rnd.choice(models), "harness": rnd.choice(["h1", "h2", "h3"]),
                "session_id": rnd.choice(sessions), "provider": rnd.choice(["p1", "p2"]),
                "tags": [f"project:{rnd.choice(projects)}", f"task:t{rnd.randint(0, 99)}",
                         rnd.choice(["review", "build", "triage"])],
            }
            if known and basis:
                record["cost_basis"] = basis
            fh.write(json.dumps(record) + "\n")
    return path


MEMORY_UNAVAILABLE = "unavailable"


def _peak_rss_mb() -> float | str:
    """The peak resident memory in MB, or "unavailable" where the platform has no
    ``resource`` module (Windows): imported here so the tool imports everywhere."""
    try:
        import resource
    except ImportError:
        return MEMORY_UNAVAILABLE
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0   # Linux: KiB


def _mb(value: float | str) -> float | str:
    return value if isinstance(value, str) else round(value, 1)


def measure(count: int = DEFAULT_RECORDS, seed: int = 7) -> dict:
    """Build the corpus and the document; return the figures (see the module doc)."""
    from alr_emit.dashboard import build_data
    from alr_emit.viewer import corpus as corpus_mod

    load_s = [0.0]
    real_load = corpus_mod.load

    def timed_load(*args, **kwargs):
        t = time.perf_counter()
        try:
            return real_load(*args, **kwargs)
        finally:
            load_s[0] += time.perf_counter() - t

    with tempfile.TemporaryDirectory(prefix="alr-measure-") as tmp:
        path = synthetic_corpus(Path(tmp) / "s.jsonl", count, seed)
        input_bytes = path.stat().st_size
        corpus_mod.load = timed_load
        try:
            t0 = time.perf_counter()
            doc = build_data([path], tz="utc")
            build_s = time.perf_counter() - t0
        finally:
            corpus_mod.load = real_load
        rss_build = _peak_rss_mb()
        raw = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        zipped = gzip.compress(raw)
        rss_end = _peak_rss_mb()
    assert doc["rows"] == count
    return {
        "records": count, "input_bytes": input_bytes,
        "doc_raw_bytes": len(raw), "doc_gzip_bytes": len(zipped),
        "build_s": round(build_s, 2), "engine_load_s": round(load_s[0], 2),
        "builder_s": round(build_s - load_s[0], 2),
        "peak_rss_mb_after_build": _mb(rss_build), "peak_rss_mb_end": _mb(rss_end),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--records", type=int, default=DEFAULT_RECORDS)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--json", action="store_true", help="print one JSON object")
    args = ap.parse_args(argv)
    result = measure(args.records, args.seed)
    if args.json:
        print(json.dumps(result))
    else:
        for key, value in result.items():
            print(f"{key:26} {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
