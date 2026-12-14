from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from typing import Any


class PolicyRAG:
    """Date- and category-filtered lexical retrieval over the local FTS5 policy index."""

    def __init__(self, database_path: str) -> None:
        self.database_path = database_path

    def retrieve(self, category: str, expense_date: str, question: str) -> tuple[list[dict[str, Any]], str]:
        words = list(dict.fromkeys(re.findall(r"[\w]+", f"{category} {question}".lower())))
        match = " OR ".join(word for word in words if len(word) > 1)
        with closing(sqlite3.connect(self.database_path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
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
                    return [_clause(row) for row in rows], "SQLite FTS5"

            # Effective-date/category filtering is a deterministic fallback when a query has no text match.
            rows = connection.execute(
                """SELECT * FROM policy_clauses
                   WHERE lower(category) = lower(?) AND effective_from <= ? AND effective_to >= ?
                   ORDER BY effective_from DESC LIMIT 5""",
                (category, expense_date, expense_date),
            ).fetchall()
            return [_clause(row) for row in rows], "SQLite category/date fallback"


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
