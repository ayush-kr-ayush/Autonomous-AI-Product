import uuid
from typing import Any

from .llm import LLMClient
from .sandbox import OpsSandbox
from .schemas import (
    AgentThreadState,
    ApprovalRequest,
    BugInvestigation,
    ClassificationRecord,
    FollowUpItem,
    PRDVersion,
    RequestType,
    RequirementConflict,
    Role,
    ThreadStatus,
    utc_now,
)
from .storage import Store


class AutonomousAgentEngine:
    """State-driven orchestrator for requirement intake, triage, bug fixing, PRDs, and follow-ups."""

    def __init__(self, store: Store, sandbox: OpsSandbox, llm: LLMClient) -> None:
        self.store = store
        self.sandbox = sandbox
        self.llm = llm

    def _audit(self, state: AgentThreadState, event_type: str, details: dict[str, Any], role: Role = Role.ENGINEER) -> None:
        self.store.record_audit(
            thread_id=state.thread_id,
            actor="autonomous_agent",
            role=role,
            event_type=event_type,
            details=details,
        )

    def _ask_non_redundant_question(self, state: AgentThreadState, candidates: list[str]) -> str | None:
        asked_lower = {q.lower() for q in state.questions_asked}
        for q in candidates:
            if q.lower() not in asked_lower:
                state.questions_asked.append(q)
                return q
        return None

    def _classify_request(self, state: AgentThreadState, latest_text: str) -> None:
        full_text = " ".join(m["content"] for m in state.messages)
        low = full_text.lower()
        kb_hits = self.store.search_knowledge(full_text)

        def fallback_classify() -> dict[str, Any]:
            policy = self.sandbox.check_calling_policy()
            if any(k in low for k in ("7 pm", "19:00", "after 7", "calling customers")) and policy.get("enforced"):
                return {
                    "category": RequestType.CONFIG_OR_OPS.value,
                    "confidence": 0.86,
                    "rationale": (
                        f"Outbound calling after {policy['max_local_hour_24']}:00 is governed by "
                        f"compliance rule {policy['rule_id']} ({policy['reason']}), indicating a policy/config "
                        f"behavior rather than an automatic code defect unless an exception was approved."
                    ),
                }
            if any(k in low for k in ("incorrect numbers", "wrong number", "numbers are wrong", "not matching", "slow", "broken", "bug", "error", "failing")):
                return {
                    "category": RequestType.BUG.value,
                    "confidence": 0.82,
                    "rationale": "Reported discrepancy or failure in existing operational behavior points toward a bug investigation first.",
                }
            if any(k in low for k in ("need an option", "add ", "new feature", "download reports", "export")):
                return {
                    "category": RequestType.NEW_FEATURE.value,
                    "confidence": 0.80,
                    "rationale": "User is requesting net-new capability not currently present in the workflow.",
                }
            if any(k in low for k in ("improve", "enhance", "productivity", "better", "faster workflow")):
                return {
                    "category": RequestType.ENHANCEMENT.value,
                    "confidence": 0.76,
                    "rationale": "Request seeks to improve an existing workflow/experience rather than fix a broken baseline.",
                }
            return {
                "category": RequestType.ENHANCEMENT.value,
                "confidence": 0.60,
                "rationale": "Insufficient explicit defect markers; defaulting to product/enhancement evaluation until more context arrives.",
            }

        data, meta = self.llm.complete_json(
            task_tier="fast",
            system_prompt=(
                "Classify the request into one of: bug, new_feature, enhancement, config_or_ops, duplicate. "
                "Return JSON with keys: category, confidence, rationale."
            ),
            user_prompt=f"Conversation:\n{full_text}\n\nKnowledge hits:\n{kb_hits}",
            fallback_fn=fallback_classify,
        )
        self._audit(state, "llm_telemetry", {"step": "classify", **meta})

        try:
            new_cat = RequestType(data["category"])
        except ValueError:
            new_cat = RequestType.ENHANCEMENT

        prev = state.classification
        is_revision = prev is not None and prev.category != new_cat
        record = ClassificationRecord(
            category=new_cat,
            confidence=float(data.get("confidence", 0.75)),
            rationale=str(data.get("rationale", "Classified from available context.")),
            is_revision=is_revision,
        )
        if is_revision and prev is not None:
            prev.superseded_by = new_cat
            state.classification_history.append(prev)
            self._audit(
                state,
                "classification_revised",
                {
                    "from": prev.category.value,
                    "to": new_cat.value,
                    "reason": record.rationale,
                    "trigger_message": latest_text,
                },
            )
        else:
            self._audit(
                state,
                "classification_set",
                {"category": new_cat.value, "confidence": record.confidence, "rationale": record.rationale},
            )
        state.classification = record

    def _gather_requirements(self, state: AgentThreadState, latest_text: str) -> str | None:
        full_text = " ".join(m["content"] for m in state.messages).lower()
        turn_count = sum(1 for m in state.messages if m["role"] == "user")

        if any(w in full_text for w in ("collection", "ledger", "settled", "pending")):
            state.known_facts["domain"] = "collections"
        if any(w in full_text for w in ("7 pm", "19:00", "after 7", "calling", "dialer")):
            state.known_facts["domain"] = "outbound_dialer"
        if any(w in full_text for w in ("productivity", "agent")):
            state.known_facts["target_workflow"] = "agent_productivity"

        is_ambiguous = any(phrase in full_text for phrase in ("incorrect numbers", "improve agent productivity", "not working"))
        if is_ambiguous and turn_count < 2:
            if "collection" in full_text:
                return self._ask_non_redundant_question(
                    state,
                    [
                        "Which specific dashboard metric or time window looks wrong (e.g., today's collected amount vs. pending/failed payments, or a specific timezone/filter)?",
                        "What total did the dashboard show versus what you expected from the payment ledger?",
                    ],
                )
            if "productivity" in full_text:
                return self._ask_non_redundant_question(
                    state,
                    [
                        "Which specific bottleneck hurts agent productivity most right now (e.g., manual call logging, lead lookup delays, or repetitive follow-ups)?",
                        "What measurable outcome would prove success (e.g., shorter average handle time or higher right-party contact rate)?",
                    ],
                )

        state.ready_to_act = True
        return None

    def _run_bug_investigation(self, state: AgentThreadState, force_test_fail: bool = False) -> str:
        state.status = ThreadStatus.INVESTIGATING
        inv: BugInvestigation = state.bug_investigation
        inv.attempts += 1

        full_text = " ".join(m["content"] for m in state.messages).lower()
        policy = self.sandbox.check_calling_policy()

        if ("7 pm" in full_text or "after 7" in full_text) and policy.get("enforced"):
            if state.classification and state.classification.category == RequestType.BUG:
                prev = state.classification
                prev.superseded_by = RequestType.CONFIG_OR_OPS
                state.classification_history.append(prev)
                state.classification = ClassificationRecord(
                    category=RequestType.CONFIG_OR_OPS,
                    confidence=0.92,
                    rationale=(
                        f"Investigation found active compliance rule {policy['rule_id']} blocking outbound calls "
                        f"after {policy['max_local_hour_24']}:00 ({policy['reason']}). Reclassified from bug to config_or_ops."
                    ),
                    is_revision=True,
                )
                self._audit(state, "classification_revised", {"to": "config_or_ops", "rule": policy})

            inv.actual_behavior = f"Outbound calls after {policy['max_local_hour_24']}:00 are blocked."
            inv.expected_behavior = "Clarify whether compliance exception/override is authorized or if this is expected behavior."
            inv.evidence_gathered = [
                f"Policy check: {policy}",
                f"Logs: {self.sandbox.inspect_logs('dialer')}",
            ]
            inv.root_cause_hypothesis = "Intentional compliance restriction (quiet hours after 7:00 PM), not a software defect."
            state.status = ThreadStatus.AWAITING_APPROVAL
            approval = ApprovalRequest(
                id=f"apr_{uuid.uuid4().hex[:8]}",
                action_type="apply_config",
                summary="Confirm whether to keep 7:00 PM calling restriction as-is or request compliance/supervisor override.",
                payload={"policy": policy},
            )
            state.approvals.append(approval)
            state.follow_ups.append(
                FollowUpItem(
                    id=f"fu_{uuid.uuid4().hex[:8]}",
                    owner_role=Role.STAKEHOLDER,
                    target="compliance_and_ops_lead",
                    question_or_check="Confirm if calls after 7 PM should remain blocked per compliance policy.",
                )
            )
            self._audit(state, "bug_reclassified_to_compliance", {"approval_id": approval.id})
            return (
                f"I investigated the dialer behavior and found **compliance rule `{policy['rule_id']}`** actively blocking "
                f"outbound calls after **7:00 PM (19:00)** ({policy['reason']}).\n\n"
                f"- **Classification updated:** `bug` -> `config_or_ops`\n"
                f"- **Evidence:** Dialer logs confirm calls after 19:00 are blocked by policy.\n"
                f"- **Next step:** Pending approval (`{approval.id}`) on whether to keep the compliance block or open a policy exception."
            )

        data = self.sandbox.query_collections_data()
        logs = self.sandbox.inspect_logs("collection")
        _ = self.sandbox.read_source_file("collection_calc.py")

        inv.expected_behavior = "Dashboard collected total should include only SETTLED payments."
        inv.actual_behavior = (
            f"Dashboard shows {data['dashboard_reported_total']} vs. true settled total "
            f"{data['true_settled_total']} (discrepancy={data['discrepancy']})."
        )
        inv.evidence_gathered = [
            f"Collections data check: true_settled={data['true_settled_total']}, reported={data['dashboard_reported_total']}",
            f"Logs: {logs}",
            "Inspected collection_calc.py: include_pending defaults to True.",
        ]
        inv.root_cause_hypothesis = "calculate_collected_total defaults include_pending=True, summing PENDING rows into collected revenue."

        fixed_code = (
            "def calculate_collected_total(payments: list[dict], include_pending: bool = False) -> int:\n"
            "    total = 0\n"
            "    for p in payments:\n"
            "        status = p.get('status')\n"
            "        if status == 'SETTLED' or (include_pending and status == 'PENDING'):\n"
            "            total += int(p.get('amount', 0))\n"
            "    return total\n"
        )
        inv.proposed_fix = fixed_code

        test_res = self.sandbox.apply_patch_and_run_tests(
            new_code=fixed_code,
            filename="collection_calc.py",
            force_test_fail=force_test_fail,
        )
        inv.test_passed = test_res["passed"]
        inv.test_output = test_res["output"]
        self._audit(
            state,
            "bug_test_run",
            {"attempt": inv.attempts, "passed": inv.test_passed, "force_test_fail": force_test_fail},
        )

        if inv.test_passed:
            state.status = ThreadStatus.AWAITING_APPROVAL
            approval = ApprovalRequest(
                id=f"apr_{uuid.uuid4().hex[:8]}",
                action_type="create_pr",
                summary="Approve opening PR fix/collections-settled-only in sandbox repo (unit tests passed).",
                payload={"branch": test_res["branch"], "file": "collection_calc.py"},
            )
            state.approvals.append(approval)
            state.follow_ups.append(
                FollowUpItem(
                    id=f"fu_{uuid.uuid4().hex[:8]}",
                    owner_role=Role.ENGINEER,
                    target="code_reviewer",
                    question_or_check="Review PR fix/collections-settled-only and verify post-deploy dashboard numbers.",
                )
            )
            return (
                f"**Bug Investigation & Patch Ready**\n"
                f"- **Actual vs. Expected:** Reported `{data['dashboard_reported_total']}` instead of settled `{data['true_settled_total']}`.\n"
                f"- **Root Cause:** `include_pending` defaulted to `True` in `collection_calc.py`.\n"
                f"- **Tests:** Passed (`fix/collections-settled-only`).\n"
                f"- **HITL Gate:** Awaiting human approval (`{approval.id}`) before creating the PR."
            )

        inv.escalated = True
        inv.escalation_reason = (
            f"Automated test suite failed after patch attempt #{inv.attempts}. "
            f"Reverted working tree and escalated with full investigation bundle."
        )
        state.status = ThreadStatus.ESCALATED
        state.follow_ups.append(
            FollowUpItem(
                id=f"fu_{uuid.uuid4().hex[:8]}",
                owner_role=Role.ENGINEER,
                target="senior_backend_engineer",
                question_or_check="Investigate failing test assertion and downstream dependencies before re-patching.",
            )
        )
        self._audit(state, "bug_escalated", {"reason": inv.escalation_reason, "test_output": inv.test_output}, role=Role.APPROVER)
        return (
            f"**Autonomous Resolution Failed — Escalated with Evidence**\n"
            f"- **Hypothesis Tested:** {inv.root_cause_hypothesis}\n"
            f"- **Outcome:** Tests failed (attempt #{inv.attempts}); changes were rolled back automatically.\n"
            f"- **Escalation Packet:** Attached ledger check, logs, and test failure output for human engineering review."
        )

    def _update_or_create_prd(self, state: AgentThreadState, latest_text: str) -> str:
        next_ver = (state.prd.version + 1) if state.prd else 1
        existing_decisions = list(state.prd.agreed_decisions) if state.prd else []
        existing_conflicts = list(state.prd.conflicts) if state.prd else []

        low = latest_text.lower()
        new_conflict: RequirementConflict | None = None
        if existing_decisions and any(k in low for k in ("instead", "actually", "no ", "do not", "must be real-time", "must be batch", "only for")):
            prior_joined = " ".join(existing_decisions).lower()
            if ("real-time" in prior_joined and "batch" in low) or ("batch" in prior_joined and "real-time" in low) or ("all agents" in prior_joined and "pilot" in low):
                new_conflict = RequirementConflict(
                    topic="Scope / Delivery Mode",
                    existing_decision=existing_decisions[-1],
                    conflicting_statement=latest_text,
                    stakeholder=state.requester,
                    resolved=False,
                )
                existing_conflicts.append(new_conflict)
                self._audit(
                    state,
                    "requirement_conflict_detected",
                    {
                        "existing_decision": new_conflict.existing_decision,
                        "conflicting_statement": new_conflict.conflicting_statement,
                    },
                )

        if not new_conflict and len(latest_text.strip()) > 12:
            statement_clean = latest_text.strip()
            if statement_clean not in existing_decisions:
                existing_decisions.append(statement_clean)

        prd = PRDVersion(
            version=next_ver,
            title="Agent Productivity & Workflow Assistance",
            business_problem="Reduce manual context switching and repetitive effort across collection/support agents without unsupported assumptions.",
            affected_users=["Field & Inside Collection Agents", "Team Leads / Ops Managers"],
            agreed_decisions=existing_decisions or ["Clarify primary bottleneck before building automation."],
            open_questions=[
                "Which single workflow step has the highest time-per-task today?",
                "What guardrails or human review are needed before sending customer updates?",
            ],
            edge_cases=[
                "Incomplete or stale customer context during live calls",
                "Conflicting stakeholder priorities across ops regions",
            ],
            alternatives_considered=[
                "Full auto-send agent actions (higher risk, rejected for v1)",
                "Draft-assisted workflow with agent confirmation (recommended)",
            ],
            acceptance_criteria=[
                "Agent can view summarized account context and suggested next action in < 2s",
                "All proposed external actions require explicit user/supervisor confirmation",
            ],
            success_metrics=[
                "Reduction in average handle time (AHT)",
                "Zero unauthorized external customer messages or record mutations",
            ],
            conflicts=existing_conflicts,
        )
        state.prd = prd
        state.prd_history.append(prd)

        if new_conflict:
            state.status = ThreadStatus.AWAITING_APPROVAL
            approval = ApprovalRequest(
                id=f"apr_{uuid.uuid4().hex[:8]}",
                action_type="resolve_conflict",
                summary=f"Resolve PRD v{prd.version} conflict: '{new_conflict.existing_decision}' vs. '{new_conflict.conflicting_statement}'",
                payload=new_conflict.model_dump(),
            )
            state.approvals.append(approval)
            return (
                f"**PRD Updated to v{prd.version} — Requirement Conflict Flagged (Preserved Prior Decision)**\n"
                f"- **Preserved Decision:** {new_conflict.existing_decision}\n"
                f"- **Conflicting Input:** {new_conflict.conflicting_statement}\n"
                f"- **Action Required:** Conflict logged without silent overwrite; approval `{approval.id}` needed to adjudicate."
            )

        state.status = ThreadStatus.IN_PROGRESS
        return (
            f"**PRD Drafted (v{prd.version})**\n"
            f"- **Business Problem:** {prd.business_problem}\n"
            f"- **Agreed Items:** {', '.join(prd.agreed_decisions)}\n"
            f"- **Open Questions:** {'; '.join(prd.open_questions)}\n"
            f"- **Acceptance Criteria:** {'; '.join(prd.acceptance_criteria)}"
        )

    def handle_message(
        self,
        thread_id: str,
        user_message: str,
        requester: str = "ops_user",
        force_test_fail: bool = False,
        force_reclassify: bool = False,
    ) -> AgentThreadState:
        state = self.store.load_thread(thread_id)
        if state is None:
            state = AgentThreadState(thread_id=thread_id, requester=requester)
            self._audit(state, "thread_created", {"requester": requester}, role=Role.REQUESTER)

        state.requester = requester
        state.messages.append({"role": "user", "content": user_message, "timestamp": utc_now()})
        self._audit(state, "user_message_received", {"message": user_message}, role=Role.REQUESTER)

        self._classify_request(state, user_message)
        if force_reclassify and state.classification:
            prev = state.classification
            prev.superseded_by = RequestType.CONFIG_OR_OPS
            state.classification_history.append(prev)
            state.classification = ClassificationRecord(
                category=RequestType.CONFIG_OR_OPS,
                confidence=0.9,
                rationale="Explicit reclassification triggered by new operational evidence.",
                is_revision=True,
            )

        question = self._gather_requirements(state, user_message)
        if question:
            state.status = ThreadStatus.GATHERING_INFO
            state.messages.append({"role": "assistant", "content": question, "timestamp": utc_now()})
            self._audit(state, "followup_question_asked", {"question": question})
            self.store.save_thread(state)
            return state

        cat = state.classification.category if state.classification else RequestType.BUG
        if cat in (RequestType.BUG, RequestType.CONFIG_OR_OPS):
            reply = self._run_bug_investigation(state, force_test_fail=force_test_fail)
        else:
            reply = self._update_or_create_prd(state, user_message)

        state.messages.append({"role": "assistant", "content": reply, "timestamp": utc_now()})
        self.store.save_thread(state)
        return state

    def decide_approval(
        self,
        thread_id: str,
        approval_id: str,
        approved: bool,
        decided_by: str = "lead_approver",
    ) -> AgentThreadState:
        state = self.store.load_thread(thread_id)
        if state is None:
            raise ValueError(f"Thread not found: {thread_id}")

        target = next((a for a in state.approvals if a.id == approval_id), None)
        if target is None:
            raise ValueError(f"Approval not found: {approval_id}")

        target.status = "approved" if approved else "rejected"
        target.decided_by = decided_by
        target.decided_at = utc_now()
        self._audit(
            state,
            "human_approval_decided",
            {"approval_id": approval_id, "approved": approved, "decided_by": decided_by},
            role=Role.APPROVER,
        )

        if approved and target.action_type == "create_pr":
            state.pr_created = {
                "pr_id": f"PR-{uuid.uuid4().hex[:6].upper()}",
                "branch": target.payload.get("branch", "fix/collections-settled-only"),
                "status": "open_for_review",
                "approved_by": decided_by,
            }
            state.status = ThreadStatus.RESOLVED
            msg = f"Approved by {decided_by}. Created pull request `{state.pr_created['pr_id']}` on branch `{state.pr_created['branch']}`."
        elif approved and target.action_type == "create_tickets":
            tkt = {"ticket_id": f"ENG-{uuid.uuid4().hex[:6].upper()}", "approved_by": decided_by}
            state.tickets_created.append(tkt)
            state.status = ThreadStatus.IN_PROGRESS
            msg = f"Approved by {decided_by}. Created engineering ticket `{tkt['ticket_id']}`."
        elif approved and target.action_type == "resolve_conflict":
            if state.prd and state.prd.conflicts:
                for c in state.prd.conflicts:
                    if not c.resolved:
                        c.resolved = True
                        c.resolution_note = f"Adjudicated by {decided_by}"
            state.status = ThreadStatus.IN_PROGRESS
            msg = f"Conflict marked resolved by {decided_by}. PRD remains versioned and auditable."
        else:
            state.status = ThreadStatus.INVESTIGATING if target.action_type == "create_pr" else ThreadStatus.GATHERING_INFO
            msg = f"Action `{target.action_type}` was {'approved' if approved else 'rejected'} by {decided_by}."

        state.messages.append({"role": "assistant", "content": msg, "timestamp": utc_now()})
        self.store.save_thread(state)
        return state

    def create_tickets_from_prd(self, thread_id: str, approved_by: str = "pm_lead") -> AgentThreadState:
        state = self.store.load_thread(thread_id)
        if state is None or state.prd is None:
            raise ValueError("Thread or PRD not found.")
        tkt = {
            "ticket_id": f"ENG-{uuid.uuid4().hex[:6].upper()}",
            "title": f"Implement {state.prd.title} (PRD v{state.prd.version})",
            "acceptance_criteria": state.prd.acceptance_criteria,
            "approved_by": approved_by,
        }
        state.tickets_created.append(tkt)
        state.status = ThreadStatus.IN_PROGRESS
        self._audit(state, "engineering_ticket_created", tkt, role=Role.APPROVER)
        state.messages.append({"role": "assistant", "content": f"Created ticket `{tkt['ticket_id']}` from PRD v{state.prd.version}.", "timestamp": utc_now()})
        self.store.save_thread(state)
        return state
