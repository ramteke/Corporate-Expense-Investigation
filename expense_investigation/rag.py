from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from typing import Any


class PolicyRAG:
    """Date- and category-filtered lexical retrieval over the local FTS5 policy index."""

    def __init__(self, database_path: str) -> None:
        self.database_path = database_path

    def retrieve_evidence(self, category: str, expense_date: str, question: str) -> dict[str, Any]:
        words = list(dict.fromkeys(re.findall(r"[\w]+", f"{category} {question}".lower())))
        match = " OR ".join(word for word in words if len(word) > 1)
        with closing(sqlite3.connect(self.database_path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            applicable = connection.execute(
                """SELECT * FROM policy_clauses
                   WHERE lower(category) = lower(?) AND effective_from <= ? AND effective_to >= ?
                   ORDER BY effective_from DESC, clause_id""",
                (category, expense_date, expense_date),
            ).fetchall()
            if not applicable:
                return {"status": "INSUFFICIENT_EVIDENCE", "reason": "No policy clause applies to this category and date.",
                        "clauses": [], "retriever": "SQLite FTS5 / category-date filter"}

            effective = [_clause(row) for row in applicable]
            policy_fields = ("capAmount", "capCurrency", "capUnit", "reimbursable", "receiptRequired", "approvalRequired", "approvalAuthority")
            signatures = {tuple(item[field] for field in policy_fields) for item in effective}
            if len(signatures) > 1:
                return {"status": "CONTRADICTORY", "reason": "Overlapping effective policy clauses disagree on reimbursement requirements.",
                        "clauses": effective, "retriever": "SQLite category-date conflict check"}

            if match:
                rows = connection.execute(
                    """SELECT c.* FROM policy_clause_fts
                       JOIN policy_clauses AS c ON c.clause_id = policy_clause_fts.clause_id
                       WHERE policy_clause_fts MATCH ? AND lower(c.category) = lower(?)
                         AND c.effective_from <= ? AND c.effective_to >= ?
                       ORDER BY bm25(policy_clause_fts) LIMIT 5""",
                    (match, category, expense_date, expense_date),
                ).fetchall()
                if rows:
                    return {"status": "SUFFICIENT", "reason": None,
                            "clauses": [_clause(row) for row in rows], "retriever": "SQLite FTS5"}

            return {"status": "SUFFICIENT", "reason": "Text search found no clause; the applicable category/date clause was used.",
                    "clauses": effective[:5], "retriever": "SQLite category/date fallback"}

    def retrieve(self, category: str, expense_date: str, question: str) -> tuple[list[dict[str, Any]], str]:
        """Compatibility wrapper retained for callers that only need clauses and source."""
        evidence = self.retrieve_evidence(category, expense_date, question)
        return evidence["clauses"], evidence["retriever"]


def _clause(row: sqlite3.Row) -> dict[str, Any]:
    cap = row["cap_amount"]
    return {
        "clauseId": row["clause_id"],
        "policyId": row["policy_id"],
        "version": row["version"],
        "category": row["category"],
        "effectiveFrom": row["effective_from"],
        "effectiveTo": row["effective_to"],
        "capAmount": str(cap) if cap is not None else None,
        "capCurrency": row["cap_currency"],
        "capUnit": row["cap_unit"],
        "reimbursable": bool(row["reimbursable"]),
        "receiptRequired": bool(row["receipt_required"]),
        "approvalRequired": bool(row["approval_required"]),
        "approvalAuthority": row["approval_authority"],
        "clauseText": row["clause_text"],
    }
