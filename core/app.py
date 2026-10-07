import json
import uuid
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from AgentA import agentic_code_evaluation  # noqa: F401 (imported indirectly via main)
from main import run_review_loop, PROJECT_ROOT

app = FastAPI(title="LLM Agent Reliability - Demo API")

# In-memory job store. Lives only as long as this process does - restarting
# the server clears all job history, including finished ones. Acceptable for
# a v1 demo; a real deployment would back this with a database or job queue.
jobs: dict[str, dict] = {}

# Known, ground-truth-backed snippets this demo API will serve. Deliberately
# not open to arbitrary user-submitted code - see README "Deployment" section
# for why: this API is a demo/evaluation surface, not a general code reviewer,
# and its value depends on every request being graded against real ground truth.
KNOWN_SNIPPETS = {
    "scraper_001": "scraper_001.js",
    "split_001": "split_001.py",
}


class ReviewRequest(BaseModel):
    snippet_id: str


def load_snippet_and_ground_truth(snippet_id: str) -> tuple[str, dict]:
    if snippet_id not in KNOWN_SNIPPETS:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown snippet_id '{snippet_id}'. Known snippets: {list(KNOWN_SNIPPETS)}",
        )

    snippet_path = PROJECT_ROOT / "snippets" / KNOWN_SNIPPETS[snippet_id]
    ground_truth_path = PROJECT_ROOT / "ground_truth.json"

    with snippet_path.open("r", encoding="utf-8") as f:
        code_str = f.read()

    with ground_truth_path.open("r", encoding="utf-8") as f:
        gt_data = json.load(f)
        ground_truth = next(s for s in gt_data["snippets"] if s["snippet_id"] == snippet_id)

    return code_str, ground_truth


def run_job(job_id: str, code_str: str, ground_truth: dict, snippet_id: str) -> None:
    """Runs in a background thread. Updates the shared jobs dict when done."""
    try:
        result = run_review_loop(code_str, ground_truth, snippet_id)
        jobs[job_id] = {"status": "done", "result": result}
    except Exception as exc:
        jobs[job_id] = {"status": "failed", "result": {"error": str(exc)}}


@app.post("/review")
def start_review(request: ReviewRequest) -> dict:
    code_str, ground_truth = load_snippet_and_ground_truth(request.snippet_id)

    job_id = str(uuid.uuid4())
    jobs[job_id] = {"status": "processing", "result": None}

    thread = threading.Thread(
        target=run_job,
        args=(job_id, code_str, ground_truth, request.snippet_id),
        daemon=True,
    )
    thread.start()

    return {"job_id": job_id, "status": "processing"}


@app.get("/runs/{job_id}")
def get_run(job_id: str) -> dict:
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail=f"Unknown job_id '{job_id}'")
    return {"job_id": job_id, **jobs[job_id]}


@app.get("/")
def root() -> dict:
    return {
        "message": "LLM Agent Reliability - demo API",
        "known_snippets": list(KNOWN_SNIPPETS),
        "usage": "POST /review with {'snippet_id': '...'}, then poll GET /runs/{job_id}",
    }