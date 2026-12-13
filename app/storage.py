import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any
from .schemas import AgentThreadState, AuditEvent, Role, utc_now

 
class Store:
    def __init__(self, db_path: str = "agent_state.db") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn_shared = sqlite3.connect(":memory:", check_same_thread=False) if db_path == ":memory:" else None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        if self._conn_shared is not None:
            self._conn_shared.row_factory = sqlite3.Row
            return self._conn_shared
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS threads (
                thread_id TEXT PRIMARY KEY,
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                actor TEXT NOT NULL,
                role TEXT NOT NULL,
                event_type TEXT NOT NULL,
                details_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS knowledge_items (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        self._seed_defaults(conn)
        conn.commit()
        if self._conn_shared is None:
            conn.close()

    def _seed_defaults(self, conn: sqlite3.Connection) -> None:
        defaults = [
            (
                "rule-calling-hours",
                "business_rule",
                "Outbound Calling Compliance Window",
                "Outbound customer calls are blocked after 19:00 (7:00 PM) local time due to telecom compliance policy unless a manual supervisor override is enabled.",
                ["calling", "dialer", "7 pm", "compliance", "policy"],
            ),
            (
                "doc-collections-calc",
                "product_doc",
                "Collection Dashboard Metric Definition",
                "Collected Amount sums settled payments with status='SETTLED' in payment_ledger; pending/initiated payments must not be counted as collected.",
                ["collections", "dashboard", "numbers", "ledger", "settled"],
            ),
            (
                "past-bug-timezone",
                "resolved_bug",
                "Dashboard Date Boundary UTC vs IST Shift",
                "Daily dashboard totals previously shifted by 5.5 hours when querying timestamps without normalizing to business timezone.",
                ["dashboard", "timezone", "collection", "mismatch"],
            ),
        ]
        for item_id, kind, title, content, tags in defaults:
            conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_items (id, kind, title, content, tags_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (item_id, kind, title, content, json.dumps(tags), utc_now()),
            )

    def save_thread(self, state: AgentThreadState) -> None:
        state.updated_at = utc_now()
        conn = self._connect()
        conn.execute(
            """
            INSERT INTO threads (thread_id, state_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                state_json = excluded.state_json,
                updated_at = excluded.updated_at
            """,
            (state.thread_id, state.model_dump_json(), state.updated_at),
        )
        conn.commit()
        if self._conn_shared is None:
            conn.close()

    def load_thread(self, thread_id: str) -> AgentThreadState | None:
        conn = self._connect()
        row = conn.execute(
            "SELECT state_json FROM threads WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        if self._conn_shared is None:
            conn.close()
        if not row:
            return None
        return AgentThreadState.model_validate_json(row["state_json"])

    def list_threads(self) -> list[dict[str, Any]]:
        conn = self._connect()
        rows = conn.execute(
            "SELECT thread_id, state_json, updated_at FROM threads ORDER BY updated_at DESC"
        ).fetchall()
        if self._conn_shared is None:
            conn.close()
        out = []
        for r in rows:
            st = AgentThreadState.model_validate_json(r["state_json"])
            out.append(
                {
                    "thread_id": st.thread_id,
                    "status": st.status.value,
                    "category": st.classification.category.value if st.classification else None,
                    "updated_at": r["updated_at"],
                }
            )
        return out

    def record_audit(
        self,
        thread_id: str,
        actor: str,
        role: Role,
        event_type: str,
        details: dict[str, Any],
    ) -> AuditEvent:
        ev = AuditEvent(
            id=f"aud_{uuid.uuid4().hex[:10]}",
            thread_id=thread_id,
            actor=actor,
            role=role,
            event_type=event_type,
            details=details,
        )
        conn = self._connect()
        conn.execute(
            """
            INSERT INTO audit_events (id, thread_id, actor, role, event_type, details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ev.id,
                ev.thread_id,
                ev.actor,
                ev.role.value,
                ev.event_type,
                json.dumps(ev.details),
                ev.created_at,
            ),
        )
        conn.commit()
        if self._conn_shared is None:
            conn.close()
        return ev

    def get_audit_trail(self, thread_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        rows = conn.execute(
            "SELECT * FROM audit_events WHERE thread_id = ? ORDER BY created_at ASC",
            (thread_id,),
        ).fetchall()
        if self._conn_shared is None:
            conn.close()
        return [dict(r) for r in rows]

    def add_knowledge(self, kind: str, title: str, content: str, tags: list[str]) -> str:
        item_id = f"kb_{uuid.uuid4().hex[:8]}"
        conn = self._connect()
        conn.execute(
            """
            INSERT INTO knowledge_items (id, kind, title, content, tags_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (item_id, kind, title, content, json.dumps(tags), utc_now()),
        )
        conn.commit()
        if self._conn_shared is None:
            conn.close()
        return item_id

    def search_knowledge(self, query: str, limit: int = 4) -> list[dict[str, Any]]:
        tokens = {t.strip(".,?!").lower() for t in query.split() if len(t) > 2}
        conn = self._connect()
        rows = conn.execute("SELECT * FROM knowledge_items").fetchall()
        if self._conn_shared is None:
            conn.close()
        scored = []
        for r in rows:
            haystack = f"{r['title']} {r['content']} {r['tags_json']}".lower()
            score = sum(1 for tok in tokens if tok in haystack)
            if score > 0:
                scored.append((score, {"id": r["id"], "kind": r["kind"], "title": r["title"], "content": r["content"]}))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:limit]]
