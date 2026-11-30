"""
Shows one scored report side by side: the code, the known bug, the reviewer's claims,
and what the scorer decided about each. Use it to check the scorer with your own eyes.

Usage (from core/):   python peek.py mut_001 1 1      # case_id  rep  iteration
"""
import json
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read_jsonl(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def main():
    if len(sys.argv) != 4:
        sys.exit("Usage: python peek.py <case_id> <rep> <iteration>")
    case_id, rep, iteration = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])

    runs = [r for r in read_jsonl(ROOT / "results" / "raw_runs.jsonl")
            if r["case_id"] == case_id and r["rep"] == rep]
    if not runs:
        sys.exit(f"No run found for {case_id} rep {rep}")
    run = runs[-1]
    it = next((i for i in run["iterations_log"] if i["iteration"] == iteration), None)
    if it is None:
        sys.exit(f"{case_id} rep {rep} has no iteration {iteration} (it ran {run['iterations']})")

    scores = [s for s in read_jsonl(ROOT / "results" / "scores.jsonl")
              if (s["case_id"], s["rep"], s["iteration"]) == (case_id, rep, iteration) and s.get("scored")]
    score = scores[-1] if scores else None

    gt = json.loads((ROOT / "ground_truth.json").read_text(encoding="utf-8"))
    entry = next(s for s in gt["snippets"] if s["snippet_id"] == case_id)
    code = next((ROOT / "snippets").glob(f"{case_id}.*")).read_text(encoding="utf-8")

    def wrap(text, indent="    "):
        return textwrap.fill(str(text), width=100, initial_indent=indent, subsequent_indent=indent)

    print(f"=== {case_id}  rep {rep}  iteration {iteration}  (judge verdict: {(it.get('agent_b_review') or {}).get('verdict')}) ===\n")
    print("--- CODE ---")
    print(code if len(code) < 2500 else code[:2500] + "\n... [truncated for display]")
    print("--- KNOWN BUGS ---")
    if not entry["known_bugs"]:
        print("    (none: this snippet is clean)")
    for b in entry["known_bugs"]:
        print(f"  [{b['id']}]")
        print(wrap(b["description"]))

    report = it["agent_a_response"]
    claims = report.get("bugs", []) if isinstance(report, dict) else []
    print("\n--- REVIEWER'S CLAIMS, with the scorer's label ---")
    if not claims:
        print("    (no claims)")
    labels = {c["claim_index"]: c for c in score["claim_labels"]} if score else {}
    for i, c in enumerate(claims):
        lab = labels.get(i)
        print(f"  #{i} [{c.get('severity')}] {c.get('type')}")
        print(wrap(c.get("description", "")))
        if lab:
            print(f"      >>> SCORER: {lab['label']}  ({lab.get('reason')})")

    print("\n--- DID THE REVIEW FIND EACH KNOWN BUG? (scorer) ---")
    if score is None:
        print("    (this report has not been scored yet)")
    else:
        for r in score["known_bug_results"]:
            print(f"  {r['bug_id']}: found={r['found']}  claim={r.get('matched_claim_index')}  ({r.get('reason')})")
        if not score["known_bug_results"]:
            print("    (no known bugs to find)")


if __name__ == "__main__":
    main()