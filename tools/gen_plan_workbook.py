"""Write the kit's planning workbook template, ``kit/plan-template.xlsx``, and check it.

The template is GENERATED, never edited by hand: ``alr_emit.plan_workbook.build`` with
the spec's starter lists only (the starter work types; the baseline methods, changes and
dropped values every workbook carries), no client and no cost center. The writer is
deterministic, so ``tests/test_plan_workbook.py`` regenerates it and compares the bytes.

Usage::

    python tools/gen_plan_workbook.py            # write kit/plan-template.xlsx
    python tools/gen_plan_workbook.py --check    # exit 1 when the file differs
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from alr_emit import plan_workbook
from alr_emit.reserved import WORK_TYPE_STARTER

KIT_WORKBOOK = Path(__file__).resolve().parent.parent / "kit" / "plan-template.xlsx"


def template() -> bytes:
    """The template's bytes: the starter lists only."""
    return plan_workbook.build(work_types=WORK_TYPE_STARTER)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare, write nothing")
    args = parser.parse_args(argv)
    data = template()
    if args.check:
        if not KIT_WORKBOOK.is_file() or KIT_WORKBOOK.read_bytes() != data:
            print(f"{KIT_WORKBOOK.name} differs from the generator's output", file=sys.stderr)
            return 1
        return 0
    KIT_WORKBOOK.write_bytes(data)
    print(f"wrote {KIT_WORKBOOK}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
