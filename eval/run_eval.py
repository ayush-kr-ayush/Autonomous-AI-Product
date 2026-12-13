from app.graph import AutonomousAgentEngine
from app.llm import LLMClient
from app.sandbox import OpsSandbox
from app.storage import Store


def run_all_scenarios() -> list[dict]:
    store = Store(":memory:")
    sandbox = OpsSandbox()
    engine = AutonomousAgentEngine(store=store, sandbox=sandbox, llm=LLMClient())
    results = []

    # Scenario 1: Ambiguous Bug -> clarifies, investigates, patches, tests, and requests HITL approval
    s1_t1 = engine.handle_message("sc1", "The collection dashboard is showing incorrect numbers.")
    q1 = s1_t1.messages[-1]["content"]
    s1_t2 = engine.handle_message("sc1", "Today's collected total shows pending payments too.")
    has_approval_s1 = len(s1_t2.approvals) == 1 and s1_t2.bug_investigation.test_passed is True
    results.append({
        "scenario": "Scenario 1: Ambiguous Bug",
        "passed": bool(q1) and has_approval_s1,
        "details": f"Asked clarifying Q, status={s1_t2.status.value}, test_passed={s1_t2.bug_investigation.test_passed}, approvals={len(s1_t2.approvals)}",
    })

    # Scenario 2: Ambiguous Requirement -> asks targeted Qs without assumptions, drafts PRD
    s2_t1 = engine.handle_message("sc2", "We need AI to improve agent productivity.")
    q2 = s2_t1.messages[-1]["content"]
    s2_t2 = engine.handle_message("sc2", "Agents waste time looking up past payment status during live calls.")
    has_prd = s2_t2.prd is not None and s2_t2.prd.version >= 1
    results.append({
        "scenario": "Scenario 2: Ambiguous Requirement",
        "passed": bool(q2) and has_prd,
        "details": f"PRD v{s2_t2.prd.version if s2_t2.prd else 0}, status={s2_t2.status.value}",
    })

    # Scenario 3: 7 PM Calling Restriction -> recognizes compliance rule rather than assuming bug
    s3 = engine.handle_message("sc3", "The system is not allowing agents to call customers after 7 PM. Please fix this.")
    cat_s3 = s3.classification.category.value if s3.classification else None
    results.append({
        "scenario": "Scenario 3: Calling After 7 PM (Compliance vs Bug)",
        "passed": cat_s3 == "config_or_ops" and "19:00" in s3.messages[-1]["content"],
        "details": f"final_category={cat_s3}, status={s3.status.value}",
    })

    # Scenario 4: Conflicting Requirements -> preserves prior decision without silent overwrite
    engine.handle_message("sc4", "Build a real-time call summary assistant for all agents.", requester="ops_lead")
    s4_conflict = engine.handle_message("sc4", "Actually make it batch mode instead of real-time.", requester="product_lead")
    prd_s4 = s4_conflict.prd
    has_conflict = bool(prd_s4 and len(prd_s4.conflicts) >= 1 and not prd_s4.conflicts[0].resolved)
    results.append({
        "scenario": "Scenario 4: Conflicting Requirements",
        "passed": has_conflict,
        "details": f"PRD v{prd_s4.version if prd_s4 else 0}, conflicts={len(prd_s4.conflicts) if prd_s4 else 0}",
    })

    # Scenario 5: Failed Autonomous Resolution -> rolls back and escalates cleanly
    s5 = engine.handle_message("sc5", "Dashboard collection numbers are wrong.", force_test_fail=True)
    results.append({
        "scenario": "Scenario 5: Failed Autonomous Resolution & Escalation",
        "passed": s5.status.value == "escalated" and s5.bug_investigation.escalated is True,
        "details": f"status={s5.status.value}, attempts={s5.bug_investigation.attempts}",
    })

    sandbox.cleanup()
    return results


if __name__ == "__main__":
    all_res = run_all_scenarios()
    for r in all_res:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"[{mark}] {r['scenario']} -> {r['details']}")
