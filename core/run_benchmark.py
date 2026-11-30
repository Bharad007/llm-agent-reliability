"""
Collects raw benchmark runs. Does NOT score them.

For every case in ground_truth.json it runs the full review loop (up to 3
iterations) REPS times and appends one JSON line per run to results/raw_runs.jsonl,
including every iteration's Agent A report and Agent B review.

Design notes
- One 3-iteration run per (case, rep) supplies the ablation data: iteration 1's
  report is the "single-pass" result, later iterations show what revision adds.
- Resumable: finished (case, rep) pairs are skipped, so Ctrl+C is safe.
- Ground truth passed to the loop has metadata (kind, mutation_type, source,
  language) stripped, so the judge never sees which cases are synthetic or clean.
- Scoring (recall / fabrication / precision) is a separate step on purpose: it
  lets us re-score without paying to re-run, and lets a human check the scorer.

Usage (from the core/ folder):
    python run_benchmark.py --reps 1 --cases mut_001,clean_001     # smoke test
    python run_benchmark.py                                          # full run
"""
import argparse
import inspect
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from main import run_review_loop, PROJECT_ROOT

META_FIELDS = {"kind", "mutation_type", "source", "language"}
RESULTS_DIR = PROJECT_ROOT / "results"
MAX_CONSECUTIVE_CRASHES = 3
INFRA_FAILURES = {"agent_a_failed", "agent_b_failed", "crashed"}


def load_cases(only=None):
    gt = json.loads((PROJECT_ROOT / "ground_truth.json").read_text(encoding="utf-8"))
    cases = []
    for entry in gt["snippets"]:
        cid = entry["snippet_id"]
        if only and cid not in only:
            continue
        matches = sorted((PROJECT_ROOT / "snippets").glob(f"{cid}.*"))
        if len(matches) != 1:
            raise SystemExit(
                f"Expected exactly one file for '{cid}' in snippets/, found {len(matches)}: {matches}"
            )
        cases.append({
            "id": cid,
            "kind": entry.get("kind", "real"),
            "mutation_type": entry.get("mutation_type"),
            "path": matches[0],
            "ground_truth": {k: v for k, v in entry.items() if k not in META_FIELDS},
        })
    if only:
        missing = set(only) - {c["id"] for c in cases}
        if missing:
            raise SystemExit(f"Unknown case ids: {sorted(missing)}")
    return cases


def load_done(path):
    done = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                record = json.loads(line)
                done.add((record["case_id"], record["rep"]))
    return done


def run_one(case, rep):
    code = case["path"].read_text(encoding="utf-8")
    record = {
        "case_id": case["id"],
        "kind": case["kind"],
        "mutation_type": case["mutation_type"],
        "rep": rep,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    started = time.time()
    try:
        result = run_review_loop(code, case["ground_truth"], case["id"])
        record.update({
            "status": result["status"],
            "iterations": result["iterations"],
            "total_cost": result["total_cost"],
            "iterations_log": result["iterations_log"],
            "error": None,
        })
    except Exception as exc:  # record and continue; one bad run should not kill the batch
        record.update({
            "status": "crashed",
            "iterations": 0,
            "total_cost": 0.0,
            "iterations_log": [],
            "error": f"{type(exc).__name__}: {exc}",
        })
    record["elapsed_seconds"] = round(time.time() - started, 1)
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--cases", type=str, default=None, help="comma-separated case ids")
    parser.add_argument("--budget", type=float, default=8.0, help="stop if this session's spend exceeds this (USD)")
    parser.add_argument("--out", type=str, default=str(RESULTS_DIR / "raw_runs.jsonl"))
    args = parser.parse_args()

    if os.getenv("FORCE_REVISE"):
        sys.exit("FORCE_REVISE is set in this shell. Unset it (Remove-Item Env:FORCE_REVISE) before benchmarking.")

    if "iterations_log" not in inspect.getsource(run_review_loop):
        sys.exit(
            "main.py's run_review_loop does not return 'iterations_log'. Add\n"
            "    \"iterations_log\": run_log[\"iterations\"],\n"
            "to each of its four return dicts, then rerun."
        )

    only = set(args.cases.split(",")) if args.cases else None
    cases = load_cases(only)
    kinds = Counter(c["kind"] for c in cases)
    print(f"Loaded {len(cases)} cases: " + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())))

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = load_done(out_path)

    todo = [(rep, case) for rep in range(1, args.reps + 1) for case in cases if (case["id"], rep) not in done]
    print(f"{len(done)} runs already recorded; {len(todo)} to do; budget ${args.budget:.2f}\n")

    spent = 0.0
    crashes_in_a_row = 0
    statuses = Counter()

    for i, (rep, case) in enumerate(todo, start=1):
        if spent >= args.budget:
            print(f"Session budget ${args.budget:.2f} reached (spent ${spent:.2f}). Stopping; rerun to resume.")
            break

        record = run_one(case, rep)
        with out_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

        spent += record["total_cost"]
        statuses[record["status"]] += 1
        print(f"[{i}/{len(todo)}] {case['id']} rep {rep}: {record['status']}, "
              f"{record['iterations']} iter, ${record['total_cost']:.4f}, {record['elapsed_seconds']}s"
              + (f"  ERROR: {record['error']}" if record["error"] else ""))

        crashes_in_a_row = crashes_in_a_row + 1 if record["status"] == "crashed" else 0
        if crashes_in_a_row >= MAX_CONSECUTIVE_CRASHES:
            sys.exit(f"{MAX_CONSECUTIVE_CRASHES} crashes in a row; stopping. Check the last error above.")

    print(f"\nSession spend: ${spent:.2f}")
    print("Statuses this session: " + ", ".join(f"{k}={v}" for k, v in sorted(statuses.items())))
    print(f"Raw runs are in {out_path}")


if __name__ == "__main__":
    main()