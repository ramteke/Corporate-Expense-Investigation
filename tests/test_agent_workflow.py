from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from expense_investigation.agent import ExpenseInvestigator
from expense_investigation.contracts import ToolOutcome, execute_tool
from expense_investigation.domain import ReimbursementRuleEngine
from expense_investigation.evidence_providers import EvidenceGatewayProvider
from expense_investigation.rag import PolicyRAG
from expense_investigation.storage import IdempotencyConflict, WorkflowStore
from expense_investigation.tools import ExpenseTools


class ScriptedModel:
    def respond(self, provider: str, model: str, text: str, instructions: str) -> str:
        context = json.loads(text)
        remaining = context["requiredLookupsRemaining"]
        if not remaining:
            return json.dumps({"action": "finish", "summary": "All evidence lookups completed."})
        item = remaining[0]
        if item == "load_claim":
            return json.dumps({"action": "call_tool", "tool": "load_claim", "arguments": {}})
        tool, line_ref = item.split(":", 1)
        args = {"lineRef": line_ref}
        if tool == "policy_search":
            args["question"] = "cap approval receipt evidence"
        return json.dumps({"action": "call_tool", "tool": tool, "arguments": args})


class NoModel:
    def respond(self, provider: str, model: str, text: str, instructions: str) -> str:
        raise AssertionError("Deterministic execution must not call a model.")


class AgentWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.test_db = Path(__file__).parent / "workflow-test.db"
        self.test_db.unlink(missing_ok=True)
        self.store = WorkflowStore(self.test_db)
        self.tools = ExpenseTools()
        self.rag = PolicyRAG(str(self.store.path))
        self.agent = ExpenseInvestigator(self.store, self.tools, self.rag, ScriptedModel(), ReimbursementRuleEngine())

    def tearDown(self) -> None:
        self.test_db.unlink(missing_ok=True)

    def test_five_sample_claims_return_expected_splits_and_component_trace(self) -> None:
        expected = {
            "DEMO-HOTEL-CHANGE": (13500, 2000, 0),
            "DEMO-MEALS-CAP": (1500, 0, 400),
            "DEMO-TAXI-RECEIPT": (0, 1200, 0),
            "DEMO-AIRFARE-DUP": (0, 0, 12000),
            "DEMO-HOTEL-DENIED": (6000, 0, 2000),
        }
        for claim_id, totals in expected.items():
            with self.subTest(claim_id=claim_id):
                result = self.agent.investigate({"claimId": claim_id, "employeeNote": "Synthetic test request",
                    "provider": "test", "model": "scripted"})
                self.assertEqual((result["totalEligible"], result["totalPending"], result["totalRejected"]), totals)
                self.assertEqual(result["totalClaimed"], sum(totals))
                self.assertTrue(result["lines"][0]["clauseId"])
                self.assertTrue(result["lines"][0]["evidenceReferences"])
                components = {event["componentType"] for event in result["events"]}
                self.assertTrue({"AGENT", "MODEL", "TOOL", "RAG", "RULE_ENGINE"}.issubset(components))
                self.assertEqual(result["events"][-1]["type"], "OUTCOME_PRODUCED")

    def test_run_history_persists_after_completion(self) -> None:
        result = self.agent.investigate({"claimId": "DEMO-TAXI-RECEIPT", "employeeNote": "receipt missing",
            "provider": "test", "model": "scripted"})
        history = self.store.run_details(result["runId"])
        self.assertIsNotNone(history)
        self.assertEqual(history["run"]["status"], "COMPLETED")
        self.assertEqual(len(history["events"]), len(result["events"]))

    def test_authoritative_mode_ignores_claim_policy_and_evidence_overrides(self) -> None:
        request = {"claimId": "DEMO-MEALS-CAP", "employeeNote": "Synthetic test request",
            "provider": "test", "model": "scripted", "decisionMode": "authoritative-demo",
            "claimInput": {"lines": [{"expenseId": "line-1", "expenseType": "Meals",
                "expenseDate": "2026-10-02", "claimedAmount": "1900", "currency": "INR",
                "policyCap": "0", "reimbursable": False, "receiptRequired": True,
                "receiptStatus": "DENIED"}]}}
        result = self.agent.investigate(request)
        self.assertEqual((result["totalEligible"], result["totalPending"], result["totalRejected"]), (1500, 0, 400))
        self.assertEqual(result["decisionMode"], "authoritative-demo")

    def test_simulation_mode_uses_explicit_claim_overrides(self) -> None:
        request = {"claimId": "DEMO-MEALS-CAP", "employeeNote": "Synthetic test request",
            "provider": "test", "model": "scripted", "decisionMode": "simulation",
            "claimInput": {"lines": [{"expenseId": "line-1", "expenseType": "Meals",
                "expenseDate": "2026-10-02", "claimedAmount": "1900", "currency": "INR",
                "policyCap": "0", "reimbursable": False, "receiptRequired": True,
                "receiptStatus": "DENIED"}]}}
        result = self.agent.investigate(request)
        self.assertEqual((result["totalEligible"], result["totalPending"], result["totalRejected"]), (0, 0, 1900))
        self.assertEqual(result["decisionMode"], "simulation")

    def test_deterministic_mode_completes_without_model_calls(self) -> None:
        agent = ExpenseInvestigator(self.store, self.tools, PolicyRAG(str(self.store.path)), NoModel(), ReimbursementRuleEngine())
        result = agent.investigate({"claimId": "DEMO-TAXI-RECEIPT", "employeeNote": "Synthetic test request",
            "provider": "deterministic", "model": "none", "executionMode": "deterministic",
            "claimInput": {"lines": [{"expenseId": "line-1", "expenseType": "Taxi",
                "expenseDate": "2026-10-03", "claimedAmount": "1200", "currency": "INR"}]}})
        self.assertEqual(result["totalPending"], 1200)
        self.assertFalse(any(event["type"].startswith("MODEL_") for event in result["events"]))

    def test_policy_retrieval_reports_overlapping_conflicts(self) -> None:
        with self.store.connect() as connection:
            connection.execute("""INSERT INTO policy_clauses VALUES
                ('TAXI-CONFLICT', 'TRAVEL', '2026-X', 'Taxi', '2020-01-01', '9999-12-31',
                 '100', 'INR', 'PER_TRIP', 1, 1, 0, 'None', 'Conflicting taxi cap.')""")
            connection.execute("INSERT INTO policy_clause_fts(clause_id, clause_text) VALUES (?, ?)",
                               ("TAXI-CONFLICT", "Conflicting taxi cap."))
        result = self.rag.retrieve_evidence("Taxi", "2026-10-03", "receipt and cap")
        self.assertEqual(result["status"], "CONTRADICTORY")
        self.assertEqual(len(result["clauses"]), 2)

    def test_tool_contract_rejects_extra_fields_and_bounds_transient_retries(self) -> None:
        invalid = execute_tool("receipt_lookup", {"lineRef": "line-1", "claimId": "private"},
                               lambda: self.fail("invalid input must not execute"), source="demo")
        self.assertEqual(invalid.outcome, ToolOutcome.BUSINESS_REJECTION)
        denied = execute_tool("receipt_lookup", {"lineRef": "line-1"},
                              lambda: self.fail("denied operation must not execute"), source="demo",
                              authorization_context={"decisionMode": "unknown"})
        self.assertEqual(denied.error_code, "TOOL_NOT_AUTHORIZED")
        attempts = 0

        class Result:
            visible_result = {"status": "VERIFIED"}
            summary = "Test lookup succeeded."
            actor = "Test source"
            component_type = "TOOL"

        def flaky_tool():
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise OSError("temporary local transport error")
            return Result()

        completed = execute_tool("receipt_lookup", {"lineRef": "line-1"}, flaky_tool, source="demo")
        self.assertEqual(completed.outcome, ToolOutcome.SUCCESS)
        self.assertEqual(completed.attempts, 3)
        self.assertGreaterEqual(completed.duration_ms, 0)

    def test_idempotent_replay_returns_cached_result_and_rejects_changed_payload(self) -> None:
        request = {"claimId": "DEMO-TAXI-RECEIPT", "employeeNote": "Synthetic test request",
            "provider": "test", "model": "scripted", "idempotencyKey": "stable-request-001"}
        first = self.agent.investigate(request)
        second = self.agent.investigate(request)
        self.assertEqual(second["runId"], first["runId"])
        self.assertEqual(len(self.store.recent_runs(10)), 1)
        changed = {**request, "employeeNote": "A different request"}
        with self.assertRaises(IdempotencyConflict):
            self.agent.investigate(changed)

    def test_outbox_is_deduplicated_and_uses_only_local_demo_delivery(self) -> None:
        result = self.agent.investigate({"claimId": "DEMO-TAXI-RECEIPT", "employeeNote": "Synthetic test request",
            "provider": "test", "model": "scripted"})
        outbox = self.store.notifications()
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox[0]["runId"], result["runId"])
        self.assertEqual(outbox[0]["status"], "DELIVERED_LOCAL")
        retry_id = "retry-demo-operation"
        with self.store.connect() as connection:
            connection.execute("""INSERT INTO notification_outbox(notification_id, run_id, dedupe_key, status,
                attempts, created_at, updated_at) VALUES (?, ?, ?, 'QUEUED', 0, 'now', 'now')""",
                (retry_id, result["runId"], retry_id))
        first = self.store.record_notification_failure(retry_id, "gateway_timeout")
        second = self.store.record_notification_failure(retry_id, "gateway_timeout")
        third = self.store.record_notification_failure(retry_id, "gateway_timeout")
        self.assertEqual(first["status"], "RETRY")
        self.assertIsNotNone(first["nextAttemptAt"])
        self.assertEqual(second["status"], "RETRY")
        self.assertEqual(third["status"], "FAILED")
        self.assertIsNone(third["nextAttemptAt"])

    def test_event_history_redacts_sensitive_values_and_migrations_are_tracked(self) -> None:
        run_id = "privacy-test-run"
        self.store.start_run(run_id, 0)
        self.store.append_event(run_id, stage="REQUEST", event_type="REQUEST_RECEIVED", status="COMPLETED",
            component_type="API", actor="Test", recipient="Test", summary="Privacy check",
            details={"employeeNote": "private note", "claimedAmount": "1200", "email": "user@example.test",
                     "authorization": "Bearer private-token", "publicLabel": "safe"})
        saved = self.store.events(run_id)[0]["details"]
        self.assertEqual(saved["employeeNote"], "[redacted]")
        self.assertEqual(saved["claimedAmount"], "[redacted]")
        self.assertEqual(saved["email"], "[redacted email]")
        self.assertEqual(saved["authorization"], "[redacted]")
        self.assertEqual(saved["publicLabel"], "safe")
        with self.store.connect() as connection:
            migrations = [row[0] for row in connection.execute("SELECT migration_id FROM schema_migrations ORDER BY migration_id")]
        self.assertEqual(migrations, ["001_initial_schema", "002_operation_metadata_and_idempotency", "003_notification_outbox", "004_model_preferences"])

    def test_expired_result_payloads_are_cleared_without_deleting_event_history(self) -> None:
        result = self.agent.investigate({"claimId": "DEMO-TAXI-RECEIPT", "employeeNote": "Synthetic test request",
            "provider": "test", "model": "scripted", "idempotencyKey": "retention-check-001"})
        with self.store.connect() as connection:
            connection.execute("UPDATE workflow_runs SET completed_at='2020-01-01T00:00:00.000Z' WHERE run_id=?", (result["runId"],))
            connection.execute("UPDATE idempotent_requests SET updated_at='2020-01-01T00:00:00.000Z' WHERE run_id=?", (result["runId"],))
        self.store.purge_expired_outcomes()
        with self.store.connect() as connection:
            run = connection.execute("SELECT outcome_json FROM workflow_runs WHERE run_id=?", (result["runId"],)).fetchone()
            replay = connection.execute("SELECT result_json FROM idempotent_requests WHERE run_id=?", (result["runId"],)).fetchone()
        self.assertIsNone(run["outcome_json"])
        self.assertIsNone(replay["result_json"])
        self.assertTrue(self.store.events(result["runId"]))

    def test_evidence_gateway_requires_https_except_for_loopback(self) -> None:
        with self.assertRaises(ValueError):
            EvidenceGatewayProvider("http://evidence.example.test", "token")
        provider = EvidenceGatewayProvider("http://127.0.0.1:8000", "test-token")
        self.assertEqual(provider.provider_id, "gateway")

    def test_mcp_stdio_initializes_discovers_and_invokes_the_shared_workflow(self) -> None:
        env = os.environ.copy()
        env["INVESTIGATION_DB"] = str(self.test_db)
        messages = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "investigate_expense_claim", "arguments": {
                    "claimId": "DEMO-TAXI-RECEIPT", "employeeNote": "Synthetic MCP test",
                    "claimInput": {"lines": [{"expenseId": "line-1", "expenseType": "Taxi", "expenseDate": "2026-10-03", "claimedAmount": "1200", "currency": "INR"}]}}}},
            ]
        completed = subprocess.run([sys.executable, "-m", "expense_investigation.mcp_server"],
            input="\n".join(json.dumps(message) for message in messages) + "\n", text=True,
            capture_output=True, cwd=Path(__file__).parents[1], env=env, timeout=30, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(responses[1]["result"]["tools"][0]["name"], "investigate_expense_claim")
        self.assertFalse(responses[2]["result"]["isError"])
        self.assertEqual(responses[2]["result"]["structuredContent"]["totalPending"], 1200)


if __name__ == "__main__":
    unittest.main()
