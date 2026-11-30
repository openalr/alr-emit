"""Write the demo's plan file with its tasks dated around the run day (./show.sh).

    python -I dated_plan.py PLAN OUT [--day YYYY-MM-DD]

plan.json, beside this file, is dated around ANCHOR: the design task ends two days
before it, the build task spans it, the review task is two days after it. This
reads PLAN and writes OUT, the same plan with every planned date moved by the same
number of days so that ANCHOR becomes the run day, so the demo's plan is never
stale. The run day is today in UTC, because a plan's planned days are UTC days;
--day names another. It reads PLAN, writes OUT, and touches nothing else.
"""

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone

ANCHOR = date(2026, 2, 26)
DATE_FIELDS = ("planned_start", "planned_finish")


def run_day(now=None):
    """The UTC day of ``now`` (an aware datetime; default: the current instant)."""
    moment = datetime.now(timezone.utc) if now is None else now
    return moment.astimezone(timezone.utc).date()


def dated(plan, day):
    """``plan`` with every planned date moved by ``day - ANCHOR`` days."""
    shift = timedelta(days=(day - ANCHOR).days)
    out = json.loads(json.dumps(plan))
    for task in out["tasks"]:
        for field in DATE_FIELDS:
            if task.get(field) is not None:
                task[field] = (date.fromisoformat(task[field]) + shift).isoformat()
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dated_plan.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("plan", help="the plan file to read (plan.json)")
    parser.add_argument("out", help="the plan file to write")
    parser.add_argument("--day", type=date.fromisoformat,
                        help="the run day, YYYY-MM-DD (default: today in UTC)")
    args = parser.parse_args(argv)
    with open(args.plan, encoding="utf-8") as fh:
        plan = json.load(fh)
    day = args.day if args.day is not None else run_day()
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(dated(plan, day), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
