# Autonomous AI Product & Engineering Agent

## Setup & Quick Start

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. (Optional) Enable live LLM calls:
   ```bash
   export OPENAI_API_KEY="your_key_here"
   export LLM_FAST_MODEL="gpt-4o-mini"
   export LLM_STRONG_MODEL="gpt-4o"
   ```
3. Run the evaluation suite (all 5 mandatory scenarios):
   ```bash
   python -m eval.run_eval
   ```
4. Start the API server:
   ```bash
   uvicorn app.api:app --reload
   ```

## Architecture & Key Components

* `app/schemas.py`: Typed state models (`AgentThreadState`, `ClassificationRecord`, `PRDVersion`, `RequirementConflict`, `BugInvestigation`, `ApprovalRequest`, `FollowUpItem`, `AuditEvent`).
* `app/storage.py`: SQLite persistence for threads, immutable audit trail, and a searchable knowledge store (`business_rule`, `product_doc`, `resolved_bug`).
* `app/sandbox.py`: Isolated ops telemetry/policy simulator (collections ledger, 7:00 PM / `19:00` calling compliance rule, service logs) and code/test runner with automatic rollback on failure.
* `app/llm.py`: Tiered model routing (`fast` vs. `strong`), latency/token counters, and deterministic fallback mode.
* `app/graph.py`: State-driven workflow handling non-redundant follow-up questions, dynamic reclassification, bug investigation/patch/test/escalation, versioned PRDs with conflict preservation, and HITL approval gates.
* `app/api.py`: REST endpoints for chat turns, thread/audit inspection, HITL approvals, PRD ticket creation, and knowledge ingestion.
* `eval/run_eval.py`: Automated scenario runner for Scenarios 1–5.

## Decision Log (Considered, Rejected, Implemented)

* **SQLite + JSON State vs. External DB / Heavy Graph Engine:** Implemented SQLite + explicit Python state transitions for 1-day build speed, zero external service dependencies, and full debuggability.
* **Deterministic Fallback Alongside LLM Calls:** Implemented automatic fallback when `OPENAI_API_KEY` is unset or remote calls fail so evaluation and live demos never stall on network/rate limits.
* **HITL Gates Before PRs & Conflict Resolution:** Implemented explicit `ApprovalRequest` states before opening PRs or resolving conflicting stakeholder requirements, and preserved prior PRD decisions without silent overwrite.
* **Automatic Rollback & Escalation on Failed Tests:** Implemented working-tree rollback + `escalated` status + engineering follow-up when `unittest` fails rather than retrying blindly or shipping broken code.

## Known Limitations & Unresolved Problems

* **Mocked External Integrations:** Logs, payment ledger, compliance policy, and PR creation are simulated locally in `OpsSandbox` rather than connected to live Jira/GitHub/production telemetry APIs.
* **Lexical Knowledge Search:** `Store.search_knowledge()` uses token overlap rather than dense embeddings/hybrid vector search.
* **Conflict Heuristics:** Contradiction detection checks key contrast cues (`instead`, `batch` vs. `real-time`, `all agents` vs. `pilot`) and can be refined with structured NLI/LLM conflict checks.
* **Background Follow-Up Scheduler:** `FollowUpItem` records are tracked in state/audit logs but do not yet run on a cron/background worker.
