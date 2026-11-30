import json
import os
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LOG_DIR = str(Path(__file__).resolve().parent / "logs")


def start_run_log(snippet_id: str, log_dir: str = DEFAULT_LOG_DIR) -> dict:
    """Call once at the start of a run. Returns a log object to build up."""
    os.makedirs(log_dir, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return {
        "_log_dir": log_dir,
        "run_id": run_id,
        "snippet_id": snippet_id,
        "status": None,
        "iterations": [],
    }


def log_iteration(
    run_log: dict,
    iteration: int,
    agent_a_response: dict,
    agent_a_retry_count: int,
    agent_b_review: dict,
    agent_b_retry_count: int,
) -> None:
    """Call once per loop iteration, after both agents have run."""
    run_log["iterations"].append({
        "iteration": iteration,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "agent_a_response": agent_a_response,
        "agent_a_retry_count": agent_a_retry_count,
        "agent_b_review": agent_b_review,
        "agent_b_retry_count": agent_b_retry_count,
    })


def finish_run_log(run_log: dict, status: str) -> str:
    """Call once at the end of the run. Writes the file, returns the path."""
    run_log["status"] = status
    filename = f"run_{run_log['run_id']}_{run_log['snippet_id']}.json"
    filepath = os.path.join(run_log["_log_dir"], filename)

    output = {k: v for k, v in run_log.items() if not k.startswith("_")}

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    return filepath