# LLM Agent Reliability

This project explores a multi-agent workflow for evaluating code quality with LLMs. It combines:

- Agent A: a reviewer agent that reads source code and explains what it does, identifies likely bugs, and suggests fixes
- Agent B: a judge agent that compares Agent A's review against a known-good ground truth and decides whether the review should be approved or revised
- a shared JSON helper that strips markdown fences, retries malformed LLM responses, retries transient API-level errors, and tracks real token usage and cost per call
- a loop that sends feedback from Agent B back to Agent A for revision until the review is approved, a stall is detected, the per-run cost ceiling is exceeded, or the max iteration limit is reached
- structured per-run logging that captures every iteration's full agent output, retry counts, and timestamps to disk

## Goals

The project aims to test whether an LLM-based reviewer can:

- explain the intent of a code snippet
- identify real security, logic, and correctness issues
- suggest practical fixes
- self-assess confidence in its conclusions
- improve itself using judge feedback and ground truth comparison

## Project structure

- `core/AgentA.py` — code review agent
- `core/AgentB.py` — judge agent
- `core/llm_json.py` — shared JSON extraction, retries, API-error handling, and token/cost tracking
- `core/logger.py` — structured per-run logging with a location-independent default under `core/logs/`
- `core/main.py` — orchestration loop, revision feedback, stall detection, and budget enforcement
- `core/app.py` — FastAPI demo service with asynchronous job start-and-poll endpoints
- `core/run_benchmark.py` — resumable benchmark runner across repeated ground-truth cases
- `core/score_runs.py` — blind post-hoc scorer for Agent A reports
- `core/peek.py` — CLI side-by-side report inspector
- `core/analyze_results.py` — aggregation of run and scorer metrics
- `requirements.txt` — project dependencies
- `ground_truth.json` — `16` benchmark entries: `2` real, `10` mutants, and `4` clean snippets
- `ground_truth_test_stall.json` — test-only fictional bug used to exercise stall detection
- `snippets/` — evaluation source files
- `results/` — `raw_runs.jsonl` benchmark output and `scores.jsonl` scorer output
- `scorer_human_validation.csv` — 19 substantive claims labeled for human/scorer agreement review
- `core/logs/` — per-run JSON logs
- `.gitignore` — excludes local environments, caches, logs, and generated benchmark artifacts
- `.env` — local API credentials; never commit this file

## High-level architecture

```mermaid
flowchart TD
    A[Code file] --> A1[Agent A: Review code]
    A1 --> J[JSON report]
    J --> B[Agent B: Judge against ground truth]
    G[Ground truth JSON] --> B
    B --> V{Verdict}
    V -->|approve| OK[Stop loop: approved]
    V -->|revise, scores improving, under budget| A1
    V -->|revise, scores flat or worse| ST[Stop loop: stalled]
    V -->|revise, cost ceiling exceeded| BE[Stop loop: budget_exceeded]
```

## How the loop works

1. Load the source code and ground-truth data.
2. Run Agent A on the code.
3. Agent B compares Agent A's output against the ground truth.
4. If Agent B says `approve`, the loop stops.
5. If Agent B says `revise`, the loop checks two things before continuing: whether the cumulative cost of the run has crossed the configured ceiling (stop as `budget_exceeded` if so), and whether Agent B's scores improved over the previous iteration (stop as `stalled` if not).
6. If neither condition triggers, feedback is passed back to Agent A and the review is retried.
7. The loop stops at a max iteration count to prevent infinite retries.

## Agent A

Agent A is responsible for reading and analyzing code.

It does the following:

- accepts source code as input
- builds a prompt for Claude
- asks for:
  - a summary of what the code does
  - likely bugs or risky behavior
  - suggested fixes
  - a confidence score from 1 to 10
- returns structured JSON instead of free-form text
- optionally accepts judge feedback to revise a previous review, with an explicit instruction to verify feedback against the actual code rather than assume it is correct (see Known Limitation below for why this instruction is only a partial mitigation)

## Agent B

Agent B acts as the judge.

It compares Agent A's output to the expected results in `ground_truth.json` and returns:

- `correctness_score`
- `completeness_score`
- `verdict` (`approve` or `revise`)
- `feedback` explaining what was correct, missing, or wrong — using explicit definitions for "false positive" (factually wrong or unsupported by the code) versus "additional finding" (accurate but outside the ground-truth scope), to keep this distinction consistent across runs

## Shared helper: `core/llm_json.py`

This module provides one shared reliability layer for Agent A, Agent B, and the scorer:

- extracts an object from a direct response, a JSON/blank Markdown fence, or an unfenced response containing surrounding prose
- validates that extracted text is a JSON object
- retries malformed or truncated model output
- retries connection, timeout, rate-limit, and API-status failures
- accumulates input/output token usage across every attempt
- returns structured usage and attempt metadata with both successful and exhausted results
- reduces API and formatting failures to explicit structured outcomes instead of uncaught exceptions

The current `extract_json()` implementation checks valid JSON and blank/`json` fenced blocks first. When no complete fenced object is found, it uses `json.JSONDecoder.raw_decode()` at every opening brace to locate the first valid JSON object in surrounding text.

This makes both agents more resilient to malformed model output and transient infrastructure failures, keeps the two failure classes distinguishable in the output rather than collapsed into one generic error, and gives the orchestration loop the real data it needs to enforce a cost ceiling.

## Cost and budget control

Every call made by either agent returns real token usage reported by the Anthropic API (not an estimate). `main.py` converts this to a dollar figure using the model's actual per-token pricing and accumulates it across the whole run — every iteration, both agents, including any internally retried attempts.

- **Pricing constants** (`core/llm_json.py`): `INPUT_PRICE_PER_MTOK = 3.00`, `OUTPUT_PRICE_PER_MTOK = 15.00` (USD per million tokens, Claude Sonnet 4.6 rates at time of writing — output tokens cost 5x input tokens, since generation is more computationally expensive than reading the prompt).
- **Ceiling**: `MAX_COST_PER_RUN = 0.35` — chosen by estimating a normal single-iteration run at roughly $0.02 and a worst-case multi-iteration run at roughly $0.10–0.20, then setting the ceiling comfortably above that so it does not trigger during ordinary operation but still catches genuine runaway behavior (e.g. an unexpected extra call, or a bug that bypasses the intended iteration cap).
- **When the check happens**: after each iteration completes, before deciding whether to start another one. The system cannot know a call's exact cost until it returns, so it cannot refuse to make a call in advance — but it can and does refuse to start another iteration once the running total has crossed the ceiling, stopping the loop immediately as `budget_exceeded` rather than continuing to spend.
- **Verified behavior**: tested by temporarily lowering `MAX_COST_PER_RUN` below a single iteration's real cost and forcing a `revise` verdict (via a test-only `FORCE_REVISE` environment variable check in `AgentB.py`); confirmed the loop correctly reported `budget_exceeded` and stopped after iteration 1 rather than proceeding to iteration 2.

## Logging: `core/logger.py`

Every run produces a single JSON log file under `core/logs/`, named `run_<timestamp>_<snippet_id>.json`, containing:

- `run_id`, `snippet_id`, final `status`
- one entry per iteration, each with: iteration number, timestamp, Agent A's full response, how many attempts Agent A's call took, Agent B's full review, and how many attempts Agent B's call took

This exists so a run's full behavior is inspectable after the fact — without it, everything that happened during a run only ever existed in a terminal window, which disappears the moment the session ends. `_log_dir` is tracked internally during a run (prefixed with an underscore so it is filtered out of the final saved file) purely to build the output file path; it is not meaningful information to keep in the saved log itself.

## Evaluation methodology and key design decisions

### Why ground-truth grading, not just an LLM rubric
An LLM judge grading purely on its own reasoning ("does this look right?") is a soft, unverified signal — it can be gamed by confident-sounding but wrong analysis, or drift in what it considers acceptable over time. Agent B grades against a fixed, human-written ground truth for each snippet instead, giving correctness and completeness an actual reference point rather than relying on the judge's unverified opinion alone.

### Why Agent A returns multiple bugs, not one
An earlier design had Agent A return a single `identified_bug`/`fix` pair. This was changed to a `bugs: [...]` list because the completeness metric — "did the reviewer catch everything, not just one thing" — is meaningless against a single-bug schema. A list allows completeness to actually vary and be gradable.

### False positive vs. additional finding
Early testing showed Agent B inconsistently labeling accurate-but-out-of-scope findings (e.g. a valid security observation not in the ground truth) as "false positives" across different runs on identical input — sometimes calling the same category of finding a false positive, sometimes not. The term was undefined in the prompt, so the model's interpretation drifted from run to run. Adding explicit definitions to the prompt — false positive = factually wrong or unsupported by the code; additional finding = accurate but outside the ground-truth scope — was tested across 3 repeated runs on identical input and confirmed to produce consistent labeling afterward.

### Separating technical failures from content failures
Malformed or truncated LLM output and API-level errors (rate limits, connection errors, timeouts) are retried directly at the call level (`llm_json.py`), without consuming an iteration of the approve/revise loop or ever reaching Agent B for grading. Only genuine content disagreements (Agent A's analysis is incomplete or wrong, per Agent B) go through the revise cycle. This keeps the iteration count meaningful — it reflects actual review-quality attempts, not infrastructure retries — and keeps failure logs distinguishable (a run that failed 3 times on API errors looks nothing like a run that genuinely couldn't produce a correct review).

### Stall detection
Rather than comparing Agent A's raw text output across iterations (unreliable, since LLM phrasing varies even when content is stable), the loop tracks Agent B's `correctness_score` and `completeness_score` across iterations. If neither score improves between two consecutive `revise` verdicts, the loop exits early as `stalled` rather than burning the remaining iteration budget. This is a proxy signal, not a direct comparison of Agent A's actual output — a documented simplification made for cost and implementation-complexity reasons, not a claim that it is the most precise possible approach.

### Counting every attempt toward cost, not just successful ones
A failed or retried call still consumes real tokens — the model still processes input and generates output even when that output turns out malformed. `llm_json.py` accumulates token usage across every attempt within a call, not just the final successful one, so the cost ceiling reflects actual spend even in a run that needed several retries to get valid output.

## Recent implementation changes

The benchmark and reliability tooling has been expanded beyond the original review loop:

- **Benchmark runner:** `core/run_benchmark.py` now loads selected cases, performs repeated runs, skips completed `(case_id, rep)` pairs, records infrastructure-failure statuses, and applies a session budget and consecutive-crash limit.
- **Blind scoring:** `core/score_runs.py` scores each iteration independently and resumably, with strict output validation and three claim labels: `matches_known_bug`, `valid_extra`, and `incorrect`.
- **Human audit:** `scorer_human_validation.csv` provides a 19-claim manual audit subset with labels and source-grounded reasons.
- **Result aggregation:** `core/analyze_results.py` computes single-pass and final-loop recall, claim distributions, clean-code false-alarm behavior, Judge-vs-Scorer disagreements, and scorer telemetry.
- **Report inspection:** `core/peek.py` displays source code, ground-truth bugs, Agent A claims, and scorer decisions side by side.
- **JSON resilience:** `core/llm_json.py` now extracts valid fenced or unfenced JSON objects from model prose and retries malformed responses consistently.
- **Location-independent logs:** `core/logger.py` writes run logs to `core/logs/` by default rather than depending on the process working directory.
- **Revise test repair:** `test_revise.py` now resolves the `core/` modules directly and unwraps the structured result returned by Agent B.
- **Agent B wording fix:** a typo in the false-positive/additional-finding prompt terminology was corrected.
- **Ignore rules:** `.gitignore` now excludes `.venv/`, Python caches, local log directories, and other generated artifacts.

## Example run

```bash
cd core
python main.py
```

The program prints iteration details — including running cost — and ultimately returns a final result with a `status` field, one of:

- `approved` — Agent B issued an `approve` verdict
- `max_iterations_reached` — the loop hit its iteration cap without approval
- `stalled` — Agent B's scores stopped improving across consecutive `revise` verdicts, and the loop exited early
- `budget_exceeded` — cumulative run cost crossed `MAX_COST_PER_RUN` after a `revise` verdict, and the loop exited before starting another iteration

A corresponding log file is written to `core/logs/` for every run regardless of outcome.

## Benchmarking, blind scoring, and empirical results

Execution and post-hoc scoring are separate by design:

```mermaid
flowchart LR
    GT[ground_truth.json] --> RB[core/run_benchmark.py]
    RB --> RAW[results/raw_runs.jsonl]
    RAW --> SR[core/score_runs.py]
    SR --> SC[results/scores.jsonl]
    RAW --> AN[core/analyze_results.py]
    SC --> AN
    SC --> PK[core/peek.py]
```

### Corpus and run configuration

- `16` snippets: `2` real, `10` mutants, and `4` clean implementations
- `5` repetitions per case: `80` raw benchmark runs
- Mutants cover off-by-one, operator swap, dropped checks, wrong variables, boundary errors, and API misuse
- Metadata is removed before Agent B sees ground truth, so Agent B does not receive case kind or mutation type
- Scoring receives source code, known bugs, and claims only; it does not receive Agent B's verdict or iteration number

### Verified benchmark results

The current `results/raw_runs.jsonl` and `results/scores.jsonl` contain:

- `80/80` runs with status `approved`
- `69` runs completed in iteration 1
- `11` runs reached iteration 2
- no run reached iteration 3
- total Agent A/Agent B loop cost: `$1.0846`
- mean cost: `$0.0136` per run
- mean wall time: `12.3` seconds per run

The blind scorer contains `91` unique scored reports:

- known-bug recall: `79/80` (`98.75%`)
- claim labels: `70` matched bugs, `52` valid extras, and `3` incorrect claims
- clean iteration-1 reports: `11/20` contained at least one claim
- clean final reports: `0/20` contained claims

Final-iteration breakdown:

| Case kind | Runs | Known-bug recall | Matches | Valid extras | Incorrect |
|---|---:|---:|---:|---:|---:|
| Clean | `20` | n/a | `0` | `0` | `0` |
| Mutant | `50` | `50/50` (`100%`) | `50` | `10` | `3` |
| Real | `10` | `29/30` (`96.7%`) | `20` | `24` | `0` |

Run the verified aggregate locally:

```bash
python core/analyze_results.py
```

### Scorer behavior and human validation

The judge and blind scorer showed distinct failure behavior:

- Agent B approved one report that missed `scraper_001_bug_4`.
- Agent B approved three reports containing claim `#1` on `mut_002`; the blind scorer, with source-code access, labeled those claims `incorrect`.
- All `11` revise verdicts occurred on clean snippets, and they eliminated the iteration-1 extra claims in the final clean reports.

Scoring initially accumulated failed JSON entries because model responses mixed explanatory prose with fenced JSON. The shared parser was hardened to handle fenced blocks and unfenced objects.

`scorer_human_validation.csv` contains `19` rows: `8` matched-bug claims, `8` valid-extra claims, and `3` incorrect claims. It is labeled with human decisions and reasons. There are `19` substantive rows plus one trailing separator row in the latest CSV export; label agreement is `19/19` across the substantive rows. This is an AI-assisted manual spot check, not a large-scale independently replicated human study.

## Known limitation: feedback-induced fabrication

### Observed behavior

When Agent B's feedback names a specific issue that Agent A missed, Agent A may fail to verify that claim against the source code. In testing, a fictional Unicode-normalization bug was planted in the ground truth (`ground_truth_test_stall.json`). Agent A then produced a detailed, plausible bug report and suggested fix for an issue that was not present in the code — including a fabricated code snippet using `unicodedata.normalize`.

### Attempted mitigation and result

Agent A's prompt was updated to tell it to verify feedback against the code before including a claim, and to state explicitly when it cannot verify one. This was insufficient: Agent A produced verification-shaped language (for example, claiming "the function performs no normalization" as "evidence" of a bug) without establishing that the supposed issue was actually a defect. The absence of a feature was misrepresented as evidence that the feature's absence constituted a bug.

### Root cause

An LLM can follow the surface form of an instruction — such as writing text that sounds like verification — without reliably performing the intended evidence-based reasoning. Prompt-level self-verification is therefore not a dependable guardrail against feedback-induced fabrication on its own.

### Possible stronger mitigations (not implemented; out of scope for v1)

- Strip specific bug descriptions from Agent B's feedback so Agent A must re-analyze the code independently, rather than being told what is supposedly missing. This may reduce anchoring but also makes legitimate missed issues harder to guide Agent A toward, since feedback becomes less actionable.
- Require line-level source citations for each claimed bug and verify those citations programmatically against the actual source file. This would add an external, model-independent check rather than relying on the model's own assertion that it verified a claim.

## Deployment: FastAPI demo service

`core/app.py` wraps the review loop in a small FastAPI service with two endpoints, following an asynchronous job pattern rather than a direct synchronous response.

- `POST /review` — accepts `{"snippet_id": "..."}`, validates it against a fixed list of known, ground-truth-backed snippets, generates a UUID job ID, and starts `run_review_loop` on a background thread. Returns `{"job_id": ..., "status": "processing"}` immediately, without waiting for the loop to finish.
- `GET /runs/{job_id}` — returns the current state of a job: `"processing"` while the background thread is still running, or `"done"` (with the full result, matching `run_review_loop`'s normal output) once it finishes. A failed run reports `"status": "failed"` with the error, rather than crashing silently in the background.
- `GET /` — a landing route listing available endpoints and known snippets.

Interactive testing is available via FastAPI's auto-generated Swagger UI at `/docs` once the server is running.

### Why the API only serves known snippets, not arbitrary submitted code

This system's value comes from grading Agent A's output against hand-verified ground truth — without that, Agent B would fall back to an ungrounded LLM-judge, which is exactly the weaker, unverifiable design this project was built to avoid (see "Why ground-truth grading" above). Ground truth only exists for snippets that have been manually sourced and verified; it cannot be generated for arbitrary code a caller submits. Rather than silently degrading to ungrounded judging for unknown code, the API restricts requests to a fixed set of known `snippet_id`s. This makes the deployed service a demonstration and evaluation surface for the system's methodology, not a general-purpose "review any code" product — a deliberate scope decision, not an oversight. A real product offering unrestricted code review would need a fundamentally different grading strategy for unknown code, which is out of scope here.

### Why async instead of a direct synchronous response

A full review loop (up to 3 iterations, 2 LLM calls each) can take anywhere from ~5 to 30+ seconds. A synchronous endpoint would hold the caller's connection open for that entire duration. Given this is a demo/evaluation surface rather than a product under real concurrent load, a synchronous response would have been simpler to build and sufficient for the actual usage pattern. Async was chosen anyway as a deliberate portfolio decision: job-start-then-poll is the pattern most real production LLM-backed services use (batch and async APIs are standard for long-running model calls), and demonstrating it — background execution via a worker thread, shared in-memory job state, a polling endpoint — is more representative of production system design than a simpler synchronous call would be.

### Known limitations of the current deployment

- **In-memory job store**: `jobs` is a plain Python dictionary living in the server process's memory. Restarting the server clears all job history, including finished ones. A production version would back this with a database or a proper job queue (e.g. Redis, Celery) so job state survives restarts and can be shared across multiple server instances.
- **Background threads, not a task queue**: jobs run on plain Python threads started per-request. This is sufficient for low, demo-level request volume, but does not provide the retry, prioritization, or resource-limiting guarantees a real task queue would. Because `run_review_loop`'s own LLM calls are blocking (synchronous), running them on a separate thread rather than directly in the request handler is what keeps the FastAPI server responsive to other requests (including polling) while a job is in progress.
- **No authentication or rate limiting**: the API is open to any caller who can reach it. Fine for a local/demo deployment, not suitable for a public-facing service without adding both.

## Local setup

1. Create a virtual environment.
2. Install dependencies — see `requirements.txt` for exact versions (generated via `pip freeze`):

```bash
pip install -r requirements.txt
```

3. Add your Anthropic API key to `.env`:

```env
ANTHROPIC_API_KEY=your_key_here
```

4. Run the CLI loop:

```bash
cd core
python main.py
```

To run the benchmark, scoring, or inspection tools:

```bash
cd core
python run_benchmark.py --reps 5
python score_runs.py --dry-run
python score_runs.py
python peek.py mut_002 1 1
```

From the repo root, you can aggregate metrics or audit the validation CSV:

```bash
python core/analyze_results.py
```

To run the FastAPI demo service instead of the CLI:

```bash
cd core
uvicorn app:app --reload
```

Then visit `http://127.0.0.1:8000/docs` for interactive testing.

## Commit history and functionality

This timeline uses the commit subjects, dates, and abbreviated hashes from this repository's Git history.

| Date | Commit | Functionality |
| --- | --- | --- |
| 2026-09-21 | `7280a06` — `Basic framework` | Created the initial README. |
| 2026-09-21 | `0265af4` — `Basic framework` | Added the initial Agent A and Agent B implementations, JSON helper, source examples, ground truth, and `.gitignore`. |
| 2026-09-22 | `e4c08ab` — `Added multi-agent code review pipeline with judge loop` | Added the first orchestration loop and scraper snippet; Agent A was adjusted to accept judge feedback. |
| 2026-09-23 | `1631e1e` — `Major Commit #1 refer to the README.md` | Reorganized the project into `core/` and `initial_testing/`, added the shared JSON helper and review loop under `core/`, and added a revision test. Also identified and fixed an inconsistency in Agent B's "false positive" terminology across runs, root-caused to an undefined term in the prompt; verified the fix produced consistent labeling across repeated runs on identical input. |
| 2026-09-27 | `a4df96e` — `Added Snippet #2` | Updated the core runner and agent integration for the second evaluation snippet. |
| 2026-09-27 | `d589480` — `Added Snippet #2` | Added `split_001.py` and its ground-truth entry. |
| 2026-09-27 | `0385cab` — `tested api_error handling` | Improved shared LLM JSON/API error handling and added an API-error test. |
| 2026-09-29 | `Add feedback verification and stalled-loop detection` | Updated Agent A's prompt to require checking judge feedback against the source code before incorporating it. Updated the review loop to detect when judge scores stop improving across iterations. Added `ground_truth_test_stall.json` to exercise stall detection, which also surfaced the feedback-induced fabrication limitation documented above. |
| 2026-09-30 | `Add structured per-run logging` | Added `core/logger.py`, capturing run-level and per-iteration detail (agent outputs, retry counts, timestamps) to a JSON file per run. |
| 2026-09-30 | `Add per-run cost tracking and budget ceiling` | Updated `llm_json.py` to accumulate real token usage across all attempts per call and return it alongside each result. Updated `main.py` to compute running cost per iteration against real Claude Sonnet pricing and stop the loop as `budget_exceeded` once a configured ceiling is crossed. Verified via a forced-revise test with a temporarily lowered ceiling. |

## Notes

This project is a prototype for an LLM-based reliability workflow. The design intentionally keeps Agent A and Agent B separate so the evaluation process can be measured and improved over time.

The overall goal is not just to generate guesses, but to compare model-generated analysis against a known-good benchmark and iterate on the result.