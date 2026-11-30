"""
Aggregates benchmark runs (results/raw_runs.jsonl) and blind scores (results/scores.jsonl)
into reproducible summary metrics for single-pass vs. multi-agent loop evaluation.

Usage (from anywhere or core/):
    python core/analyze_results.py
"""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INFRA_FAILURES = {"agent_a_failed", "agent_b_failed", "crashed"}


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_latest_runs(raw_path: Path) -> list[dict]:
    latest: dict[tuple[str, int], dict] = {}
    for rec in read_jsonl(raw_path):
        if rec.get("status") in INFRA_FAILURES:
            continue
        latest[(rec["case_id"], rec["rep"])] = rec
    return list(latest.values())


def load_latest_scores(scores_path: Path) -> tuple[dict[tuple[str, int, int], dict], list[dict]]:
    all_entries = read_jsonl(scores_path)
    latest_scored: dict[tuple[str, int, int], dict] = {}
    for entry in all_entries:
        if entry.get("scored"):
            latest_scored[(entry["case_id"], entry["rep"], entry["iteration"])] = entry
    return latest_scored, all_entries


def summarize_pass(runs: list[dict], scores: dict[tuple[str, int, int], dict], pick_iter) -> dict:
    found_bugs = 0
    total_bugs = 0
    labels: Counter[str] = Counter()
    clean_runs = 0
    clean_with_claims = 0
    clean_with_incorrect = 0
    missing_scores = 0

    for run in runs:
        it_num = pick_iter(run)
        sc = scores.get((run["case_id"], run["rep"], it_num))
        if sc is None:
            missing_scores += 1
            continue

        for kb in sc["known_bug_results"]:
            total_bugs += 1
            if kb["found"]:
                found_bugs += 1

        run_incorrect = 0
        for cl in sc["claim_labels"]:
            labels[cl["label"]] += 1
            if cl["label"] == "incorrect":
                run_incorrect += 1

        if run["kind"] == "clean":
            clean_runs += 1
            if sc["n_claims"]:
                clean_with_claims += 1
            if run_incorrect:
                clean_with_incorrect += 1

    total_claims = sum(labels.values())
    return {
        "found_bugs": found_bugs,
        "total_bugs": total_bugs,
        "recall": (found_bugs / total_bugs) if total_bugs else 0.0,
        "labels": labels,
        "total_claims": total_claims,
        "incorrect_rate": (labels["incorrect"] / total_claims) if total_claims else 0.0,
        "clean_runs": clean_runs,
        "clean_with_claims": clean_with_claims,
        "clean_with_incorrect": clean_with_incorrect,
        "missing_scores": missing_scores,
    }


def print_pass_summary(title: str, stats: dict) -> None:
    labels = stats["labels"]
    total_claims = stats["total_claims"]
    print(f"=== {title} ===")
    print(f"  Known-bug recall      : {stats['found_bugs']}/{stats['total_bugs']} ({stats['recall']:.2%})")
    print(
        f"  Claims ({total_claims:3d} total)   : "
        f"matches_known_bug={labels['matches_known_bug']}, "
        f"valid_extra={labels['valid_extra']}, "
        f"incorrect={labels['incorrect']} ({stats['incorrect_rate']:.2%})"
    )
    if stats["clean_runs"]:
        print(
            f"  Clean-code claims     : {stats['clean_with_claims']}/{stats['clean_runs']} runs raised >=1 claim "
            f"({stats['clean_with_incorrect']} with incorrect claims)"
        )
    if stats["missing_scores"]:
        print(f"  [warning] missing scores: {stats['missing_scores']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Aggregate benchmark runs and blind scores.")
    parser.add_argument("--raw", type=Path, default=ROOT / "results" / "raw_runs.jsonl")
    parser.add_argument("--scores", type=Path, default=ROOT / "results" / "scores.jsonl")
    args = parser.parse_args()

    runs = load_latest_runs(args.raw)
    scores, all_score_entries = load_latest_scores(args.scores)

    if not runs:
        raise SystemExit(f"No valid runs found in {args.raw}")

    statuses = Counter(r["status"] for r in runs)
    iters = Counter(r["iterations"] for r in runs)
    total_cost = sum(r["total_cost"] for r in runs)
    total_time = sum(r.get("elapsed_seconds", 0.0) for r in runs)

    print("=== RUN OVERVIEW ===")
    print(f"  Completed runs        : {len(runs)}")
    print(f"  Statuses              : {dict(sorted(statuses.items()))}")
    print(f"  Iterations            : {dict(sorted(iters.items()))}")
    print(f"  Total agent loop cost : ${total_cost:.4f} (mean ${total_cost / len(runs):.4f}/run)")
    print(f"  Total wall time       : {total_time:.1f}s (mean {total_time / len(runs):.1f}s/run)")
    print()

    iter1 = summarize_pass(runs, scores, lambda _r: 1)
    final = summarize_pass(runs, scores, lambda r: r["iterations"])
    print_pass_summary("ITERATION 1 (SINGLE-PASS BASELINE)", iter1)
    print()
    print_pass_summary("FINAL ITERATION (WITH AGENT B LOOP)", final)
    print()

    # Breakdown by kind (final iteration)
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for r in runs:
        by_kind[r["kind"]].append(r)

    print("=== FINAL ITERATION BY KIND ===")
    for kind in sorted(by_kind):
        st = summarize_pass(by_kind[kind], scores, lambda r: r["iterations"])
        labs = st["labels"]
        recall_str = f"{st['found_bugs']}/{st['total_bugs']} ({st['recall']:.1%})" if st["total_bugs"] else "n/a (0 bugs)"
        print(
            f"  {kind:8s} ({len(by_kind[kind]):2d} runs) : recall={recall_str:16s} | "
            f"matches={labs['matches_known_bug']:2d}, valid_extra={labs['valid_extra']:2d}, incorrect={labs['incorrect']}"
        )
    print()

    # Judge vs Blind Scorer alignment
    approved_with_miss = []
    approved_with_incorrect = []
    revisions = []
    for r in runs:
        for it in r["iterations_log"]:
            key = (r["case_id"], r["rep"], it["iteration"])
            sc = scores.get(key)
            if not sc:
                continue
            verdict = (it.get("agent_b_review") or {}).get("verdict")
            missed = [kb["bug_id"] for kb in sc["known_bug_results"] if not kb["found"]]
            inc = [cl["claim_index"] for cl in sc["claim_labels"] if cl["label"] == "incorrect"]
            if verdict == "approve" and missed:
                approved_with_miss.append((key, missed))
            if verdict == "approve" and inc:
                approved_with_incorrect.append((key, inc))
            if verdict == "revise":
                revisions.append((key, r["kind"], dict(Counter(c["label"] for c in sc["claim_labels"]))))

    print("=== JUDGE (AGENT B) VS BLIND SCORER ===")
    print(f"  Approved despite missed bug(s)     : {len(approved_with_miss)} -> {approved_with_miss}")
    print(f"  Approved despite incorrect claim(s): {len(approved_with_incorrect)} -> {approved_with_incorrect}")
    print(f"  Total 'revise' verdicts issued     : {len(revisions)}")
    for key, kind, lab_counts in revisions:
        print(f"    {key} ({kind}): claims={lab_counts}")
    print()

    # Scorer overhead
    failed_attempts = sum(1 for e in all_score_entries if not e.get("scored"))
    scorer_spend = sum(e.get("scorer_cost", 0.0) for e in all_score_entries)
    print("=== SCORER TELEMETRY ===")
    print(f"  Scored unique reports : {len(scores)} (raw log entries: {len(all_score_entries)}, failed retries: {failed_attempts})")
    print(f"  Total scorer spend    : ${scorer_spend:.4f}")


if __name__ == "__main__":
    main()
