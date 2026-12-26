from __future__ import annotations

import json
import hashlib
import re
import sqlite3
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "investigation-history.db"


class IdempotencyConflict(ValueError):
    pass


class OperationInProgress(RuntimeError):
    pass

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
        connection.execute("PRAGMA busy_timeout = 10000")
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
            connection.execute("PRAGMA journal_mode = WAL")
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
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    migration_id TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                """
            )
            self._apply_migrations(connection)
            self._seed_policies(connection)
        self.purge_expired_outcomes()

    @staticmethod
    def result_retention_days() -> int:
        raw = os.environ.get("EXPENSE_RESULT_RETENTION_DAYS", "30")
        try:
            days = int(raw)
        except ValueError:
            raise ValueError("EXPENSE_RESULT_RETENTION_DAYS must be an integer from 1 to 365.") from None
        if not 1 <= days <= 365:
            raise ValueError("EXPENSE_RESULT_RETENTION_DAYS must be an integer from 1 to 365.")
        return days

    def purge_expired_outcomes(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.result_retention_days())
        cutoff_text = cutoff.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        with self.connect() as connection:
            connection.execute("UPDATE workflow_runs SET outcome_json=NULL WHERE completed_at < ?", (cutoff_text,))
            connection.execute("UPDATE idempotent_requests SET result_json=NULL WHERE status='COMPLETED' AND updated_at < ?",
                               (cutoff_text,))

    @staticmethod
    def _apply_migrations(connection: sqlite3.Connection) -> None:
        migrations = ["001_initial_schema", "002_operation_metadata_and_idempotency", "003_notification_outbox", "004_model_preferences"]
        applied = {row[0] for row in connection.execute("SELECT migration_id FROM schema_migrations")}
        if not applied:
            # Existing databases predate the ledger; record their established schema as the baseline.
            connection.execute("INSERT INTO schema_migrations(migration_id, applied_at) VALUES (?, ?)",
                               (migrations[0], _now()))
            applied.add(migrations[0])
        if migrations[1] not in applied:
            event_columns = {row["name"].lower() for row in connection.execute("PRAGMA table_info(workflow_events)")}
            for name, definition in {
                "component_type": "TEXT NOT NULL DEFAULT 'API'",
                "actor": "TEXT NOT NULL DEFAULT 'Legacy workflow event'",
                "recipient": "TEXT NOT NULL DEFAULT 'Python HTTP API'",
                "recorded_by": "TEXT NOT NULL DEFAULT 'SQLite WorkflowEventStore'",
            }.items():
                if name not in event_columns:
                    connection.execute(f"ALTER TABLE workflow_events ADD COLUMN {name} {definition}")
            run_columns = {row["name"].lower() for row in connection.execute("PRAGMA table_info(workflow_runs)")}
            for name, definition in {
                "decision_mode": "TEXT NOT NULL DEFAULT 'authoritative-demo'",
                "execution_mode": "TEXT NOT NULL DEFAULT 'model-assisted'",
                "outcome_json": "TEXT",
            }.items():
                if name not in run_columns:
                    connection.execute(f"ALTER TABLE workflow_runs ADD COLUMN {name} {definition}")
            connection.execute("""CREATE TABLE IF NOT EXISTS idempotent_requests (
                idempotency_key TEXT PRIMARY KEY,
                request_hash TEXT NOT NULL,
                run_id TEXT NOT NULL,
                status TEXT NOT NULL,
                result_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            connection.execute("INSERT INTO schema_migrations(migration_id, applied_at) VALUES (?, ?)",
                               (migrations[1], _now()))
        if migrations[2] not in applied:
            connection.execute("""CREATE TABLE IF NOT EXISTS notification_outbox (
                notification_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                dedupe_key TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES workflow_runs(run_id)
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS notification_deliveries (
                notification_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                message_type TEXT NOT NULL,
                delivered_at TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES workflow_runs(run_id)
            )""")
            connection.execute("INSERT INTO schema_migrations(migration_id, applied_at) VALUES (?, ?)",
                               (migrations[2], _now()))
        if migrations[3] not in applied:
            connection.execute("""CREATE TABLE IF NOT EXISTS app_settings (
                setting_key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            connection.execute("INSERT INTO schema_migrations(migration_id, applied_at) VALUES (?, ?)",
                               (migrations[3], _now()))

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

    def start_run(self, run_id: str, line_count: int, decision_mode: str = "authoritative-demo",
                  execution_mode: str = "model-assisted") -> None:
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO workflow_runs(run_id, started_at, status, line_count, summary, event_count, decision_mode, execution_mode) VALUES (?, ?, 'RUNNING', ?, ?, 0, ?, ?)",
                (run_id, _now(), line_count, "Investigation in progress.", decision_mode, execution_mode),
            )

    def update_line_count(self, run_id: str, line_count: int) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE workflow_runs SET line_count=? WHERE run_id=?", (line_count, run_id))

    def append_event(self, run_id: str, *, stage: str, event_type: str, status: str,
                     component_type: str, actor: str, recipient: str, summary: str,
                     details: dict[str, Any] | None = None) -> dict[str, Any]:
        safe_details = _sanitize_event_details(details or {})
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

    def finish_run(self, run_id: str, status: str, summary: str, result: dict[str, Any] | None = None) -> None:
        if status not in {"COMPLETED", "FAILED"}:
            raise ValueError("Workflow can only finish as completed or failed.")
        with self.connect() as connection:
            current = connection.execute("SELECT status FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if current is None or current["status"] != "RUNNING":
                raise ValueError("Workflow can only transition from running to a terminal state.")
            connection.execute(
                "UPDATE workflow_runs SET completed_at=?, status=?, summary=?, outcome_json=? WHERE run_id=?",
                (_now(), status, summary, json.dumps(result, separators=(",", ":")) if result else None, run_id),
            )
            connection.execute("UPDATE idempotent_requests SET status=?, result_json=?, updated_at=? WHERE run_id=?",
                               (status, json.dumps(result, separators=(",", ":")) if result else None, _now(), run_id))
            if status == "COMPLETED" and result is not None:
                notification_id = f"recommendation:{run_id}"
                now = _now()
                connection.execute("""INSERT OR IGNORE INTO notification_outbox(
                    notification_id, run_id, dedupe_key, status, attempts, created_at, updated_at)
                    VALUES (?, ?, ?, 'QUEUED', 0, ?, ?)""",
                    (notification_id, run_id, notification_id, now, now))
                # This project has no email or messaging integration; local delivery is an explicit demo sink.
                connection.execute("""INSERT OR IGNORE INTO notification_deliveries(
                    notification_id, run_id, message_type, delivered_at)
                    VALUES (?, ?, 'RECOMMENDATION_READY', ?)""", (notification_id, run_id, now))
                connection.execute("""UPDATE notification_outbox SET status='DELIVERED_LOCAL', attempts=1,
                    next_attempt_at=NULL, last_error=NULL, updated_at=? WHERE notification_id=?""",
                    (now, notification_id))

    def notifications(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("""SELECT notification_id, run_id, status, attempts,
                next_attempt_at, last_error, created_at, updated_at FROM notification_outbox
                ORDER BY created_at DESC LIMIT ?""", (max(1, min(int(limit), 100)),)).fetchall()
        return [{"notificationId": row["notification_id"], "runId": row["run_id"],
                 "status": row["status"], "attempts": row["attempts"],
                 "nextAttemptAt": row["next_attempt_at"], "lastError": row["last_error"],
                 "createdAt": row["created_at"], "updatedAt": row["updated_at"]} for row in rows]

    def record_notification_failure(self, notification_id: str, safe_error_code: str) -> dict[str, Any]:
        """Record one failed delivery attempt with bounded exponential backoff."""
        with self.connect() as connection:
            row = connection.execute("SELECT attempts, status FROM notification_outbox WHERE notification_id=?",
                                     (notification_id,)).fetchone()
            if row is None:
                raise KeyError("Notification operation was not found.")
            if row["status"] in {"DELIVERED_LOCAL", "FAILED"}:
                return {"status": row["status"], "attempts": int(row["attempts"]), "nextAttemptAt": None}
            attempts = int(row["attempts"]) + 1
            terminal = attempts >= 3
            next_attempt = None if terminal else (datetime.now(timezone.utc) + timedelta(seconds=2 ** attempts)).isoformat()
            status = "FAILED" if terminal else "RETRY"
            connection.execute("""UPDATE notification_outbox SET status=?, attempts=?, next_attempt_at=?,
                last_error=?, updated_at=? WHERE notification_id=?""",
                (status, attempts, next_attempt, re.sub(r"[^A-Z0-9_:-]", "_", safe_error_code.upper())[:80],
                 _now(), notification_id))
        return {"status": status, "attempts": attempts, "nextAttemptAt": next_attempt}

    def model_preferences(self) -> dict[str, str] | None:
        with self.connect() as connection:
            row = connection.execute("SELECT value_json FROM app_settings WHERE setting_key='model_preferences'").fetchone()
        return json.loads(row["value_json"]) if row else None

    def save_model_preferences(self, provider: str, model: str) -> dict[str, str]:
        if provider not in {"chatgpt-plan", "ollama"} or not isinstance(model, str) or len(model) > 160:
            raise ValueError("Model preferences are invalid.")
        value = {"provider": provider, "model": model}
        with self.connect() as connection:
            connection.execute("""INSERT INTO app_settings(setting_key, value_json, updated_at)
                VALUES ('model_preferences', ?, ?) ON CONFLICT(setting_key) DO UPDATE
                SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                (json.dumps(value, separators=(",", ":")), _now()))
        return value

    def begin_idempotent_request(self, idempotency_key: str, payload: dict[str, Any], run_id: str) -> dict[str, Any] | None:
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute("SELECT * FROM idempotent_requests WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if existing:
                if existing["request_hash"] != fingerprint:
                    raise IdempotencyConflict("Idempotency key was already used for a different investigation request.")
                if existing["status"] == "COMPLETED" and existing["result_json"]:
                    return json.loads(existing["result_json"])
                if existing["status"] == "RUNNING":
                    raise OperationInProgress("An investigation with this idempotency key is already running.")
                connection.execute("UPDATE idempotent_requests SET run_id=?, status='RUNNING', result_json=NULL, updated_at=? WHERE idempotency_key=?",
                                   (run_id, _now(), idempotency_key))
                return None
            connection.execute("INSERT INTO idempotent_requests(idempotency_key, request_hash, run_id, status, created_at, updated_at) VALUES (?, ?, ?, 'RUNNING', ?, ?)",
                               (idempotency_key, fingerprint, run_id, _now(), _now()))
            return None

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


def _sanitize_event_details(value: Any, key: str = "") -> Any:
    if re.search(r"access.?token|refresh.?token|id.?token|authorization|password|secret|employee.?id|employee.?note|business.?purpose|claimed.?amount", key, re.I):
        return "[redacted]"
    if isinstance(value, dict):
        return {str(child_key): _sanitize_event_details(child, str(child_key)) for child_key, child in value.items()}
    if isinstance(value, list):
        return [_sanitize_event_details(child, key) for child in value]
    if isinstance(value, str):
        value = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}\b", "[redacted token]", value)
        value = re.sub(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", "[redacted email]", value, flags=re.I)
    return value


def _run_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "runId": row["run_id"], "startedAt": row["started_at"], "completedAt": row["completed_at"],
        "status": row["status"], "lineCount": row["line_count"], "eventCount": row["event_count"],
        "summary": row["summary"],
        "decisionMode": row["decision_mode"] if "decision_mode" in row.keys() else "authoritative-demo",
        "executionMode": row["execution_mode"] if "execution_mode" in row.keys() else "model-assisted",
    }


def _event_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "runId": row["run_id"], "sequence": row["sequence"], "timestamp": row["occurred_at"],
        "stage": row["stage"], "type": row["event_type"], "status": row["status"],
        "componentType": row["component_type"], "actor": row["actor"], "recipient": row["recipient"],
        "recordedBy": row["recorded_by"], "summary": row["summary"],
        "details": json.loads(row["details_json"] or "{}"),
    }
