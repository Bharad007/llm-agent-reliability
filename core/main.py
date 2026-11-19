import json
from pathlib import Path
from AgentA import agentic_code_evaluation
from AgentB import judge_agent_output
from logger import start_run_log, log_iteration, finish_run_log
from llm_json import INPUT_PRICE_PER_MTOK, OUTPUT_PRICE_PER_MTOK, MAX_COST_PER_RUN

MAX_ITERATIONS = 3
PROJECT_ROOT = Path(__file__).resolve().parent.parent

def calc_cost(usage: dict) -> float:
    input_cost = (usage["input_tokens"]/1_000_000) * INPUT_PRICE_PER_MTOK
    output_cost = (usage["output_tokens"]/1_000_000) * OUTPUT_PRICE_PER_MTOK
    return input_cost + output_cost

def run_review_loop(code_str: str, ground_truth: dict, snippet_id: str) -> dict:
    run_log = start_run_log(snippet_id=snippet_id)
    feedback = None
    a_result = None
    b_result = None
    prev_scores = None
    total_cost = 0.0

    for iteration in range(1, MAX_ITERATIONS + 1):
        print(f"Iteration {iteration}: feedback={feedback}")
        a_outcome = agentic_code_evaluation(code_str, feedback=feedback)
        a_result = a_outcome["result"]
        total_cost += calc_cost(a_outcome["usage"])

        if "error" in a_result:
            log_iteration(run_log, iteration, a_result, a_outcome["attempts"], {}, 0)
            finish_run_log(run_log, "agent_a_failed")
            return {
                "status": "agent_a_failed",
                "iterations": iteration,
                "total_cost": total_cost,
                "agent_a_report": a_result,
                "agent_b_review": None,
                "iterations_log": run_log["iterations"],
            }

        b_outcome = judge_agent_output(a_result, ground_truth)
        b_result = b_outcome["result"]
        total_cost += calc_cost(b_outcome["usage"])

        if "error" in b_result:
            log_iteration(run_log, iteration, a_result, a_outcome["attempts"], b_result, b_outcome["attempts"])
            finish_run_log(run_log, "agent_b_failed")
            return {
                "status": "agent_b_failed",
                "iterations": iteration,
                "total_cost": total_cost,
                "agent_a_report": a_result,
                "agent_b_review": b_result,
                "iterations_log": run_log["iterations"],
            }

        print(f"Iteration {iteration}: verdict={b_result.get('verdict')}, running_cost=${total_cost:.4f}")

        log_iteration(run_log, iteration, a_result, a_outcome["attempts"], b_result, b_outcome["attempts"])

        if b_result.get("verdict") == "approve":
            finish_run_log(run_log, "approved")
            return {
                "status": "approved",
                "iterations": iteration,
                "total_cost": total_cost,
                "agent_a_report": a_result,
                "agent_b_review": b_result,
                "iterations_log": run_log["iterations"],
            }

        if total_cost >= MAX_COST_PER_RUN:
            finish_run_log(run_log, "budget_exceeded")
            return {"status": "budget_exceeded", "iterations": iteration, "total_cost": total_cost,
                    "agent_a_report": a_result, "agent_b_review": b_result, "iterations_log": run_log["iterations"]}
        
        current_scores = (b_result.get("correctness_score", 0), b_result.get("completeness_score", 0))
        if prev_scores is not None and current_scores <= prev_scores:
            finish_run_log(run_log, "stalled")
            return {
                "status": "stalled",
                "iterations": iteration,
                "total_cost": total_cost,
                "agent_a_report": a_result,
                "agent_b_review": b_result,
                "iterations_log": run_log["iterations"],
            }

        prev_scores = current_scores
        feedback = b_result.get("feedback")

    finish_run_log(run_log, "max_iterations_reached")
    return {
        "status": "max_iterations_reached",
        "iterations": MAX_ITERATIONS,
        "total_cost": total_cost,
        "agent_a_report": a_result,
        "agent_b_review": b_result,
        "iterations_log": run_log["iterations"],
    }


if __name__ == "__main__":
    snippet_id = "split_001"
    snippet_path = PROJECT_ROOT / "snippets" / f"{snippet_id}.py"
    ground_truth_path = PROJECT_ROOT / "ground_truth.json"

    with snippet_path.open("r", encoding="utf-8") as file:
        code_str = file.read()

    with ground_truth_path.open("r", encoding="utf-8") as file:
        gt_data = json.load(file)
        ground_truth = next(s for s in gt_data["snippets"] if s["snippet_id"] == snippet_id)

    result = run_review_loop(code_str, ground_truth, snippet_id)
    print(json.dumps(result, indent=2))