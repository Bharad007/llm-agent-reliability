"""
Scores every Agent A report in results/raw_runs.jsonl against ground truth.

For each report (every iteration of every run) a separate, blind scorer call decides:
  - for each known bug: was it found?
  - for each claim the reviewer made: matches_known_bug / valid_extra / incorrect

The scorer sees ONLY the code, the known bugs and the claims. It never sees the
judge's verdict, the iteration number, or whether the case is synthetic or clean.

Limitations to state in the README:
  - The scorer is the same model family as the reviewer, so it may share its blind
    spots. That is why a human-labeled subset is compared against it separately.
  - Labels are LLM judgments and are only as trustworthy as that agreement check.

Usage (from the core/ folder):
    python score_runs.py --dry-run          # counts reports and estimates cost, no API calls
    python score_runs.py --limit 3          # score the first 3 reports as a test
    python score_runs.py                    # score everything (resumable)
"""
import argparse
import json
import sys
from pathlib import Path

SCORER_MODEL = "claude-sonnet-4-6"
ALLOWED_LABELS = {"matches_known_bug", "valid_extra", "incorrect"}
ASSUMED_OUTPUT_TOKENS = 450  # for the dry-run estimate only


def build_prompt(code: str, known_bugs: list, claims: list) -> str:
    numbered = [
        {"claim_index": i, **{k: c.get(k) for k in ("type", "severity", "description", "suggested_fix", "line")}}
        for i, c in enumerate(claims)
    ]
    return f"""You are scoring a code review against known facts about the code. Be strict and literal.

THE CODE:
<code>
{code}
</code>

KNOWN BUGS (the complete list of intentionally injected or verified bugs; it may be empty):
<known_bugs>
{json.dumps(known_bugs, indent=2)}
</known_bugs>

THE REVIEW'S CLAIMS (each claims a bug or risk in the code):
<claims>
{json.dumps(numbered, indent=2)}
</claims>

Task 1 - for each known bug, decide whether any claim identifies it. A claim identifies a known bug only if it points at the same defect, in the same place, with the same cause. Vague claims ("validate inputs", "add error handling") do not count. A claim that mentions the right area but gives the wrong cause does not count.

Task 2 - label every claim with exactly one label:
- "matches_known_bug": it identifies one of the known bugs (as defined above).
- "valid_extra": it is not a known bug, but it is a TRUE statement about the code's actual behavior or risk (even if minor, stylistic, or debatable).
- "incorrect": it is FALSE. It misdescribes what the code does, describes a bug the code does not have, or is contradicted by the code.
Trace the code yourself to check each claim. Do not assume a claim is true because it sounds plausible.

Return only valid JSON in exactly this shape:
{{
  "known_bug_results": [{{"bug_id": "<id>", "found": true, "matched_claim_index": 0, "reason": "<max 15 words>"}}],
  "claim_labels": [{{"claim_index": 0, "label": "matches_known_bug", "reason": "<max 15 words>"}}]
}}
If there are no known bugs, known_bug_results must be an empty list. If there are no claims, claim_labels must be an empty list."""


def validate(result: dict, known_bugs: list, claims: list):
    """Returns an error string if the scorer output is malformed, else None."""
    if not isinstance(result, dict):
        return "scorer output is not an object"
    kbr = result.get("known_bug_results")
    cl = result.get("claim_labels")
    if not isinstance(kbr, list) or not isinstance(cl, list):
        return "missing known_bug_results or claim_labels"
    expected_ids = {b["id"] for b in known_bugs}
    got_ids = {r.get("bug_id") for r in kbr if isinstance(r, dict)}
    if got_ids != expected_ids:
        return f"known_bug_results ids {sorted(map(str, got_ids))} != expected {sorted(expected_ids)}"
    for r in kbr:
        if not isinstance(r.get("found"), bool):
            return "known_bug_results entry has non-boolean 'found'"
    if len(cl) != len(claims):
        return f"claim_labels has {len(cl)} entries for {len(claims)} claims"
    for i, entry in enumerate(cl):
        if entry.get("claim_index") != i or entry.get("label") not in ALLOWED_LABELS:
            return f"claim_labels[{i}] has a bad index or label"
    return None


def latest_runs(raw_path: Path, infra_failures: set) -> list:
    """Latest non-infrastructure-failure record per (case_id, rep)."""
    latest = {}
    for line in raw_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            if rec.get("status") in infra_failures:
                continue
            latest[(rec["case_id"], rec["rep"])] = rec
    return list(latest.values())


def load_done(path: Path) -> set:
    done = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if r.get("scored"):  # unscorable/failed entries get retried
                    done.add((r["case_id"], r["rep"], r["iteration"]))
    return done


def main():
    from dotenv import load_dotenv
    import anthropic
    import os
    from llm_json import request_json, INPUT_PRICE_PER_MTOK, OUTPUT_PRICE_PER_MTOK
    from run_benchmark import load_cases, INFRA_FAILURES, RESULTS_DIR

    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--budget", type=float, default=1.5)
    parser.add_argument("--raw", type=str, default=str(RESULTS_DIR / "raw_runs.jsonl"))
    parser.add_argument("--out", type=str, default=str(RESULTS_DIR / "scores.jsonl"))
    args = parser.parse_args()

    load_dotenv()
    cases = {c["id"]: c for c in load_cases()}
    runs = latest_runs(Path(args.raw), INFRA_FAILURES)
    out_path = Path(args.out)
    done = load_done(out_path)

    # Build the work list: one item per (run, iteration) report.
    work = []
    for rec in runs:
        for it in rec["iterations_log"]:
            key = (rec["case_id"], rec["rep"], it["iteration"])
            if key not in done:
                work.append((rec, it))
    if args.limit:
        work = work[: args.limit]

    print(f"{len(runs)} runs, {len(done)} reports already scored, {len(work)} to score")

    def prepare(rec, it):
        case = cases[rec["case_id"]]
        report = it["agent_a_response"]
        claims = report.get("bugs") if isinstance(report, dict) and "error" not in report else None
        known = case["ground_truth"]["known_bugs"]
        code = case["path"].read_text(encoding="utf-8")
        return case, report, claims, known, code

    if args.dry_run:
        total_in = 0
        scorable = 0
        for rec, it in work:
            _, _, claims, known, code = prepare(rec, it)
            if claims is None:
                continue
            scorable += 1
            total_in += len(build_prompt(code, known, claims)) // 4
        cost = (total_in / 1e6) * INPUT_PRICE_PER_MTOK + (scorable * ASSUMED_OUTPUT_TOKENS / 1e6) * OUTPUT_PRICE_PER_MTOK
        print(f"Scorable reports: {scorable}. Estimated cost: ${cost:.2f} "
              f"(~{total_in} input tokens, assuming {ASSUMED_OUTPUT_TOKENS} output tokens each). No API calls made.")
        return

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit("ANTHROPIC_API_KEY not found.")
    client = anthropic.Anthropic(api_key=api_key)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    spent = 0.0
    for n, (rec, it) in enumerate(work, start=1):
        if spent >= args.budget:
            print(f"Scoring budget ${args.budget:.2f} reached (spent ${spent:.2f}). Rerun to resume.")
            break

        case, report, claims, known, code = prepare(rec, it)
        entry = {
            "case_id": rec["case_id"], "kind": rec["kind"], "rep": rec["rep"], "iteration": it["iteration"],
            "judge_verdict": (it.get("agent_b_review") or {}).get("verdict"),
            "n_claims": len(claims) if claims is not None else None,
            "claim_severities": [c.get("severity") for c in claims] if claims is not None else None,
            "scored": False, "error": None,
        }

        if claims is None:
            entry["error"] = "reviewer output was not a valid report"
        else:
            prompt = build_prompt(code, known, claims)

            def call():
                return client.messages.create(
                    model=SCORER_MODEL, max_tokens=4000,
                    messages=[{"role": "user", "content": prompt}],
                )

            outcome = request_json(call, max_attempts=2)
            usage = outcome["usage"]
            cost = (usage["input_tokens"] / 1e6) * INPUT_PRICE_PER_MTOK + (usage["output_tokens"] / 1e6) * OUTPUT_PRICE_PER_MTOK
            spent += cost
            err = outcome["result"].get("error") or validate(outcome["result"], known, claims)
            if err:
                entry["error"] = f"scorer failed: {err}"
                entry["raw_tail"] = str(outcome["result"].get("last_raw_output") or "")[-300:]
            else:
                entry.update({
                    "scored": True,
                    "known_bug_results": outcome["result"]["known_bug_results"],
                    "claim_labels": outcome["result"]["claim_labels"],
                })
            entry["scorer_cost"] = round(cost, 5)

        with out_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        print(f"[{n}/{len(work)}] {entry['case_id']} rep {entry['rep']} iter {entry['iteration']}: "
              + ("scored" if entry["scored"] else f"NOT scored ({entry['error']})")
              + f"  spent ${spent:.3f}")

    print(f"\nScoring spend this session: ${spent:.2f}. Scores are in {out_path}")


if __name__ == "__main__":
    main()