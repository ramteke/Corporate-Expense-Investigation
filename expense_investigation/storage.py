from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "investigation-history.db"

POLICY_SEEDS = [
    {
        "clause_id": "TRAVEL-HOTEL-2026-09", "policy_id": "TRAVEL", "version": "2026.09",
        "category": "Hotel", "effective_from": "2020-01-01", "effective_to": "2026-09-30",
        "cap_amount": "6000", "cap_currency": "INR", "cap_unit": "PER_NIGHT",
        "reimbursable": 1, "receipt_required": 1, "approval_required": 1, "approval_authority": "Director",
        "clause_text": "Hotel accommodation is reimbursable up to INR 6000 per night. Amounts above the nightly cap require written director approval. Apply the cap to each hotel night under its effective policy date.",
    },
    {
        "clause_id": "TRAVEL-HOTEL-2026-10", "policy_id": "TRAVEL", "version": "2026.10",
        "category": "Hotel", "effective_from": "2026-10-01", "effective_to": "9999-12-31",
        "cap_amount": "7500", "cap_currency": "INR", "cap_unit": "PER_NIGHT",
        "reimbursable": 1, "receipt_required": 1, "approval_required": 1, "approval_authority": "Director",
        "clause_text": "Hotel accommodation is reimbursable up to INR 7500 per night. Amounts above the nightly cap require written director approval. Apply the cap to each hotel night under its effective policy date.",
    },
    {
        "clause_id": "TRAVEL-MEALS-2026", "policy_id": "TRAVEL", "version": "2026.01",
        "category": "Meals", "effective_from": "2026-01-01", "effective_to": "9999-12-31",
        "cap_amount": "1500", "cap_currency": "INR", "cap_unit": "PER_DAY",
        "reimbursable": 1, "receipt_required": 1, "approval_required": 0, "approval_authority": "None",
        "clause_text": "Meals are reimbursable up to INR 1500 per day. The daily cap applies across meal items for that day. A receipt is required.",
    },
    {
        "clause_id": "TRAVEL-TAXI-2026", "policy_id": "TRAVEL", "version": "2026.01",
        "category": "Taxi", "effective_from": "2026-01-01", "effective_to": "9999-12-31",
        "cap_amount": None, "cap_currency": "INR", "cap_unit": "NONE",
        "reimbursable": 1, "receipt_required": 1, "approval_required": 0, "approval_authority": "None",
        "clause_text": "Business taxi fares are reimbursable when supported by a verified receipt. No fixed monetary cap applies in this sample policy.",
    },
    {
        "clause_id": "TRAVEL-AIRFARE-2026", "policy_id": "TRAVEL", "version": "2026.01",
        "category": "Airfare", "effective_from": "2026-01-01", "effective_to": "9999-12-31",
        "cap_amount": None, "cap_currency": "INR", "cap_unit": "NONE",
        "reimbursable": 1, "receipt_required": 1, "approval_required": 0, "approval_authority": "None",
        "clause_text": "Business airfare is reimbursable with a receipt. A transaction already reimbursed must be rejected as a duplicate.",
    },
]


class WorkflowStore:
    """SQLite store for policy fixtures and sanitized workflow events only."""

    def __init__(self, path: Path | None = None) -> None:
        configured = path or Path(__import__("os").environ.get("INVESTIGATION_DB", str(DEFAULT_DB)))
        self.path = configured.expanduser().resolve()
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    status TEXT NOT NULL,
                    line_count INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL,
                    event_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS workflow_events (
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    occurred_at TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    component_type TEXT NOT NULL DEFAULT 'API',
                    actor TEXT NOT NULL DEFAULT 'Legacy workflow event',
                    recipient TEXT NOT NULL DEFAULT 'Python API',
                    recorded_by TEXT NOT NULL DEFAULT 'SQLite WorkflowStore',
                    summary TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (run_id, sequence),
                    FOREIGN KEY (run_id) REFERENCES workflow_runs(run_id)
                );
                CREATE INDEX IF NOT EXISTS idx_workflow_events_run_sequence
                    ON workflow_events(run_id, sequence);
                CREATE TABLE IF NOT EXISTS policy_clauses (
                    clause_id TEXT PRIMARY KEY,
                    policy_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    category TEXT NOT NULL,
                    effective_from TEXT NOT NULL,
                    effective_to TEXT NOT NULL,
                    cap_amount TEXT,
                    cap_currency TEXT NOT NULL,
                    cap_unit TEXT NOT NULL,
                    reimbursable INTEGER NOT NULL,
                    receipt_required INTEGER NOT NULL,
                    approval_required INTEGER NOT NULL,
                    approval_authority TEXT NOT NULL,
                    clause_text TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS policy_clause_fts
                    USING fts5(clause_id UNINDEXED, clause_text);
                """
            )
            self._upgrade_event_columns(connection)
            self._seed_policies(connection)

    @staticmethod
    def _upgrade_event_columns(connection: sqlite3.Connection) -> None:
        columns = {row["name"].lower() for row in connection.execute("PRAGMA table_info(workflow_events)")}
        migrations = {
            "component_type": "TEXT NOT NULL DEFAULT 'API'",
            "actor": "TEXT NOT NULL DEFAULT 'Legacy workflow event'",
            "recipient": "TEXT NOT NULL DEFAULT 'Python HTTP API'",
            "recorded_by": "TEXT NOT NULL DEFAULT 'SQLite WorkflowEventStore'",
        }
        for name, definition in migrations.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE workflow_events ADD COLUMN {name} {definition}")

    @staticmethod
    def _seed_policies(connection: sqlite3.Connection) -> None:
        for clause in POLICY_SEEDS:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO policy_clauses(
                       clause_id, policy_id, version, category, effective_from, effective_to,
                       cap_amount, cap_currency, cap_unit, reimbursable, receipt_required,
                       approval_required, approval_authority, clause_text)
                   VALUES (:clause_id, :policy_id, :version, :category, :effective_from, :effective_to,
                       :cap_amount, :cap_currency, :cap_unit, :reimbursable, :receipt_required,
                       :approval_required, :approval_authority, :clause_text)""",
                clause,
            )
            if cursor.rowcount == 1:
                connection.execute(
                    "INSERT INTO policy_clause_fts(clause_id, clause_text) VALUES (?, ?)",
                    (clause["clause_id"], clause["clause_text"]),
                )
        # Rebuild the small demo FTS index if it was added after policy rows existed.
        fts_count = connection.execute("SELECT COUNT(*) FROM policy_clause_fts").fetchone()[0]
        policy_count = connection.execute("SELECT COUNT(*) FROM policy_clauses").fetchone()[0]
        if fts_count == 0 and policy_count:
            connection.execute(
                "INSERT INTO policy_clause_fts(clause_id, clause_text) SELECT clause_id, clause_text FROM policy_clauses"
            )

    def start_run(self, run_id: str, line_count: int) -> None:
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO workflow_runs(run_id, started_at, status, line_count, summary, event_count) VALUES (?, ?, 'RUNNING', ?, ?, 0)",
                (run_id, _now(), line_count, "Investigation in progress."),
            )

    def update_line_count(self, run_id: str, line_count: int) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE workflow_runs SET line_count=? WHERE run_id=?", (line_count, run_id))

    def append_event(self, run_id: str, *, stage: str, event_type: str, status: str,
                     component_type: str, actor: str, recipient: str, summary: str,
                     details: dict[str, Any] | None = None) -> dict[str, Any]:
        safe_details = details or {}
        with self.connect() as connection:
            row = connection.execute("SELECT event_count FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("Workflow run was not found.")
            sequence = int(row["event_count"]) + 1
            timestamp = _now()
            recorded_by = "SQLite WorkflowStore"
            connection.execute(
                """INSERT INTO workflow_events(
                       run_id, sequence, occurred_at, stage, event_type, status, component_type,
                       actor, recipient, recorded_by, summary, details_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_id, sequence, timestamp, stage, event_type, status, component_type,
                 actor, recipient, recorded_by, summary, json.dumps(safe_details, separators=(",", ":"))),
            )
            connection.execute("UPDATE workflow_runs SET event_count=? WHERE run_id=?", (sequence, run_id))
        return {
            "runId": run_id, "sequence": sequence, "timestamp": timestamp, "stage": stage,
            "type": event_type, "status": status, "componentType": component_type,
            "actor": actor, "recipient": recipient, "recordedBy": recorded_by,
            "summary": summary, "details": safe_details,
        }

    def finish_run(self, run_id: str, status: str, summary: str) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE workflow_runs SET completed_at=?, status=?, summary=? WHERE run_id=?",
                (_now(), status, summary, run_id),
            )

    def events(self, run_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM workflow_events WHERE run_id=? ORDER BY sequence", (run_id,)
            ).fetchall()
        return [_event_row(row) for row in rows]

    def recent_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 50))
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM workflow_runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_run_row(row) for row in rows]

    def run_details(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        return {"run": _run_row(row), "events": self.events(run_id)}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _run_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "runId": row["run_id"], "startedAt": row["started_at"], "completedAt": row["completed_at"],
        "status": row["status"], "lineCount": row["line_count"], "eventCount": row["event_count"],
        "summary": row["summary"],
    }


def _event_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "runId": row["run_id"], "sequence": row["sequence"], "timestamp": row["occurred_at"],
        "stage": row["stage"], "type": row["event_type"], "status": row["status"],
        "componentType": row["component_type"], "actor": row["actor"], "recipient": row["recipient"],
        "recordedBy": row["recorded_by"], "summary": row["summary"],
        "details": json.loads(row["details_json"] or "{}"),
    }
