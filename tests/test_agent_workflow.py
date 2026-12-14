from __future__ import annotations

import json
import unittest
from pathlib import Path

from expense_investigation.agent import ExpenseInvestigator
from expense_investigation.domain import ReimbursementRuleEngine
from expense_investigation.rag import PolicyRAG
from expense_investigation.storage import WorkflowStore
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


class AgentWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.test_db = Path(__file__).parent / "workflow-test.db"
        self.test_db.unlink(missing_ok=True)
        self.store = WorkflowStore(self.test_db)
        self.tools = ExpenseTools()
        self.agent = ExpenseInvestigator(self.store, self.tools, PolicyRAG(str(self.store.path)), ScriptedModel(), ReimbursementRuleEngine())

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


if __name__ == "__main__":
    unittest.main()
