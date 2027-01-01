#!/usr/bin/env python3
"""Append one workflow run to data/ops/routine_runs.json (keeps the newest 100, plus each routine's latest outcome).

Called from the workflow with `if: always()`, so failures are recorded too. Step outcomes come
from the environment as ROUTINE_<NAME>=<success|failure|skipped|cancelled>.

Usage: python3 scripts/ops_log.py --workflow daily --trigger schedule --started 2026-10-04T23:40:00Z \
         --run-id 123 --url https://github.com/o/r/actions/runs/123 [--note "..."]
       python3 scripts/ops_log.py --trim-only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import DATA, Validator, dump_json, load_json  # noqa: E402

LOG = DATA / "ops" / "routine_runs.json"

KEEP = 100
MAX_BYTES = 300 * 1024  # well below the repo's 512 KB file limit, even if individual entries grow


def _size(log: dict, items: list) -> int:
    return len((json.dumps({**log, "items": items}, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def trim(log: dict) -> list:
    """Newest runs, plus older runs holding a routine's latest non-skipped outcome (shown on the site)."""
    items = log["items"]
    if not items:
        return []
    protected = {len(items) - 1}
    seen = set()
    for i in range(len(items) - 1, -1, -1):
        for step in items[i]["steps"]:
            routine = step["routine"]
            if step["outcome"] != "skipped" and routine not in seen:
                seen.add(routine)
                protected.add(i)

    def select(n: int) -> list:
        start = len(items) - n
        return [e for i, e in enumerate(items) if i >= start or i in protected]

    n = min(KEEP, len(items))
    kept = select(n)
    if _size(log, kept) <= MAX_BYTES:
        return kept

    # Find the largest recent window that fits, while preserving each routine's latest outcome.
    low, high = 1, n
    while low < high:
        mid = (low + high + 1) // 2
        if _size(log, select(mid)) <= MAX_BYTES:
            low = mid
        else:
            high = mid - 1
    kept = select(low)
    # Only possible if the preserved outcomes alone are too large: drop the oldest ones last.
    while len(kept) > 1 and _size(log, kept) > MAX_BYTES:
        kept = kept[1:]
    return kept


def trim_only() -> int:
    if not LOG.exists():
        return 0
    log = load_json(LOG)
    errs = Validator().validate(log, "ops_log.schema.json")
    if not errs:
        kept = trim(log)
        if kept != log["items"]:
            before = len(log["items"])
            log["items"] = kept
            errs = Validator().validate(log, "ops_log.schema.json")
            if not errs:
                dump_json(LOG, log)
                print(f"ops_log: trimmed {before} runs to {len(kept)}")
        else:
            print(f"ops_log: {len(kept)} runs, nothing to trim")
    if errs:
        print("ops_log: schema check failed, not written:", errs[:5], file=sys.stderr)
        return 1
    return 0


def main() -> int:
    if sys.argv[1:] == ["--trim-only"]:
        return trim_only()
    ap = argparse.ArgumentParser()
    ap.add_argument("--trim-only", action="store_true", help="trim the existing log without recording a run")
    ap.add_argument("--workflow", required=True)
    ap.add_argument("--trigger", required=True)
    ap.add_argument("--started", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--note", default="")
    args = ap.parse_args()

    steps = [{"routine": k[len("ROUTINE_"):].lower(), "outcome": v}
             for k, v in sorted(os.environ.items()) if k.startswith("ROUTINE_") and v]
    outcomes = {s["outcome"] for s in steps}
    ran = outcomes - {"skipped"}
    status = ("skipped" if not ran else "failure" if ran <= {"failure", "cancelled"}
              else "partial" if outcomes & {"failure", "cancelled"} else "success")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    entry = {"run_id": str(args.run_id), "workflow": args.workflow,
             "trigger": args.trigger if args.trigger in ("schedule", "workflow_dispatch", "push") else "manual",
             "started_at": args.started, "finished_at": now.isoformat().replace("+00:00", "Z"),
             "status": status, "steps": steps, "url": args.url}
    if args.note:
        entry["note"] = args.note[:300]
    log = load_json(LOG)
    log["items"] = [e for e in log["items"] if e["run_id"] != entry["run_id"]] + [entry]
    log["updated_at"] = now.date().isoformat()
    log["change_note"] = f"Run {entry['run_id']}: {status}."
    log["items"] = trim(log)
    errs = Validator().validate(log, "ops_log.schema.json")
    if errs:
        print("ops_log: schema check failed, not written:", errs[:5], file=sys.stderr)
        return 1
    dump_json(LOG, log)
    print(f"ops_log: {args.workflow} run {entry['run_id']} -> {status} ({len(steps)} steps)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
