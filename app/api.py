from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .graph import AutonomousAgentEngine
from .llm import LLMClient
from .sandbox import OpsSandbox
from .schemas import Role
from .storage import Store

store = Store("agent_state.db")
sandbox = OpsSandbox(workspace_root="./sandbox_repo")
llm = LLMClient()
engine = AutonomousAgentEngine(store=store, sandbox=sandbox, llm=llm)

app = FastAPI(title="Autonomous AI Product & Engineering Agent", version="0.1.0")
UI_FILE = Path(__file__).resolve().parent / "static" / "index.html"


class MessageRequest(BaseModel):
    thread_id: str
    message: str
    requester: str = "ops_user"
    role: Role = Role.REQUESTER
    force_test_fail: bool = False
    force_reclassify: bool = False


class ApprovalDecisionRequest(BaseModel):
    thread_id: str
    approval_id: str
    approved: bool
    decided_by: str = "lead_approver"


class TicketCreateRequest(BaseModel):
    thread_id: str
    approved_by: str = "pm_lead"


class KnowledgeAddRequest(BaseModel):
    kind: str
    title: str
    content: str
    tags: list[str] = []


@app.get("/", include_in_schema=False)
def serve_ui() -> FileResponse:
    return FileResponse(UI_FILE)


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "llm_stats": {
            "total_latency_ms": llm.total_latency_ms,
            "total_estimated_tokens": llm.total_estimated_tokens,
            "live_llm_enabled": bool(llm.api_key),
        },
    }


@app.get("/threads")
def list_threads() -> list[dict[str, Any]]:
    return store.list_threads()


@app.get("/threads/{thread_id}")
def get_thread(thread_id: str) -> dict[str, Any]:
    state = store.load_thread(thread_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    return {
        "state": state.model_dump(),
        "audit_trail": store.get_audit_trail(thread_id),
    }


@app.post("/message")
def post_message(req: MessageRequest) -> dict[str, Any]:
    if req.role not in (Role.REQUESTER, Role.STAKEHOLDER, Role.ENGINEER, Role.APPROVER):
        raise HTTPException(status_code=403, detail="Unauthorized role")
    state = engine.handle_message(
        thread_id=req.thread_id,
        user_message=req.message,
        requester=req.requester,
        force_test_fail=req.force_test_fail,
        force_reclassify=req.force_reclassify,
    )
    return {
        "state": state.model_dump(),
        "latest_reply": state.messages[-1]["content"] if state.messages else "",
    }


@app.post("/approvals/decide")
def decide_approval(req: ApprovalDecisionRequest) -> dict[str, Any]:
    try:
        state = engine.decide_approval(
            thread_id=req.thread_id,
            approval_id=req.approval_id,
            approved=req.approved,
            decided_by=req.decided_by,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"state": state.model_dump()}


@app.post("/prd/create-tickets")
def create_tickets(req: TicketCreateRequest) -> dict[str, Any]:
    try:
        state = engine.create_tickets_from_prd(thread_id=req.thread_id, approved_by=req.approved_by)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"state": state.model_dump()}


@app.post("/knowledge")
def add_knowledge(req: KnowledgeAddRequest) -> dict[str, Any]:
    item_id = store.add_knowledge(kind=req.kind, title=req.title, content=req.content, tags=req.tags)
    return {"id": item_id, "status": "stored"}