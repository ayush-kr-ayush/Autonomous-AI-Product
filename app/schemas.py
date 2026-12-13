from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RequestType(str, Enum):
    BUG = "bug"
    NEW_FEATURE = "new_feature"
    ENHANCEMENT = "enhancement"
    CONFIG_OR_OPS = "config_or_ops"
    DUPLICATE = "duplicate"
    UNCLASSIFIED = "unclassified"


class ThreadStatus(str, Enum):
    GATHERING_INFO = "gathering_info"
    INVESTIGATING = "investigating"
    AWAITING_APPROVAL = "awaiting_approval"
    IN_PROGRESS = "in_progress"
    ESCALATED = "escalated"
    RESOLVED = "resolved"


class Role(str, Enum):
    REQUESTER = "requester"
    STAKEHOLDER = "stakeholder"
    ENGINEER = "engineer"
    APPROVER = "approver"


class ClassificationRecord(BaseModel):
    category: RequestType
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    is_revision: bool = False
    superseded_by: RequestType | None = None
    created_at: str = Field(default_factory=utc_now)


class RequirementConflict(BaseModel):
    topic: str
    existing_decision: str
    conflicting_statement: str
    stakeholder: str
    resolved: bool = False
    resolution_note: str | None = None


class PRDVersion(BaseModel):
    version: int
    title: str
    business_problem: str
    affected_users: list[str]
    agreed_decisions: list[str]
    open_questions: list[str]
    edge_cases: list[str]
    alternatives_considered: list[str]
    acceptance_criteria: list[str]
    success_metrics: list[str]
    conflicts: list[RequirementConflict] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now)


class BugInvestigation(BaseModel):
    expected_behavior: str = ""
    actual_behavior: str = ""
    evidence_gathered: list[str] = Field(default_factory=list)
    root_cause_hypothesis: str | None = None
    proposed_fix: str | None = None
    test_passed: bool | None = None
    test_output: str = ""
    attempts: int = 0
    escalated: bool = False
    escalation_reason: str | None = None


class ApprovalRequest(BaseModel):
    id: str
    action_type: Literal["create_pr", "apply_config", "create_tickets", "resolve_conflict"]
    summary: str
    payload: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "approved", "rejected"] = "pending"
    decided_by: str | None = None
    decided_at: str | None = None


class FollowUpItem(BaseModel):
    id: str
    owner_role: Role
    target: str
    question_or_check: str
    status: Literal["open", "completed", "reopened"] = "open"
    created_at: str = Field(default_factory=utc_now)


class AuditEvent(BaseModel):
    id: str
    thread_id: str
    actor: str
    role: Role
    event_type: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now)


class AgentThreadState(BaseModel):
    thread_id: str
    requester: str = "ops_user"
    status: ThreadStatus = ThreadStatus.GATHERING_INFO
    messages: list[dict[str, str]] = Field(default_factory=list)
    known_facts: dict[str, Any] = Field(default_factory=dict)
    questions_asked: list[str] = Field(default_factory=list)
    ready_to_act: bool = False
    classification: ClassificationRecord | None = None
    classification_history: list[ClassificationRecord] = Field(default_factory=list)
    bug_investigation: BugInvestigation = Field(default_factory=BugInvestigation)
    prd: PRDVersion | None = None
    prd_history: list[PRDVersion] = Field(default_factory=list)
    approvals: list[ApprovalRequest] = Field(default_factory=list)
    follow_ups: list[FollowUpItem] = Field(default_factory=list)
    tickets_created: list[dict[str, Any]] = Field(default_factory=list)
    pr_created: dict[str, Any] | None = None
    updated_at: str = Field(default_factory=utc_now)
