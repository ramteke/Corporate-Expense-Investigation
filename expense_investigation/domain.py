from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum


class EvidenceStatus(StrEnum):
    VERIFIED = "VERIFIED"
    MISSING = "MISSING"
    DENIED = "DENIED"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"


@dataclass(frozen=True)
class ExpenseLine:
    expense_id: str
    expense_type: str
    claimed_amount: Decimal
    currency: str
    expense_date: date
    policy_cap: Decimal | None
    reimbursable: bool
    receipt_required: bool
    receipt_status: EvidenceStatus | None
    approval_required: bool
    approval_status: EvidenceStatus | None
    previously_reimbursed: bool


@dataclass(frozen=True)
class LineDecision:
    expense_id: str
    expense_type: str
    expense_date: date
    currency: str
    claimed_amount: Decimal
    eligible_amount: Decimal
    pending_amount: Decimal
    rejected_amount: Decimal
    reason: str
    follow_up: str

    def to_dict(self) -> dict[str, object]:
        return {
            "expenseId": self.expense_id,
            "expenseType": self.expense_type,
            "expenseDate": self.expense_date.isoformat(),
            "currency": self.currency,
            "claimedAmount": float(self.claimed_amount),
            "eligibleAmount": float(self.eligible_amount),
            "pendingAmount": float(self.pending_amount),
            "rejectedAmount": float(self.rejected_amount),
            "reason": self.reason,
            "followUp": self.follow_up,
        }


class ReimbursementRuleEngine:
    """Deterministic amount calculator; model output never sets amounts."""

    def evaluate(self, line: ExpenseLine) -> LineDecision:
        zero = Decimal("0")
        eligible = pending = rejected = zero
        follow_up = "No follow-up required."

        if line.previously_reimbursed:
            rejected = line.claimed_amount
            reason = "A prior reimbursement is marked for this expense; the full amount is rejected as a duplicate."
            follow_up = "Review the prior reimbursement reference before closing the claim."
        elif not line.reimbursable:
            rejected = line.claimed_amount
            reason = "The supplied policy facts mark this expense type as non-reimbursable."
        elif line.receipt_required and line.receipt_status != EvidenceStatus.VERIFIED:
            if line.receipt_status == EvidenceStatus.DENIED:
                rejected = line.claimed_amount
                reason = "Required receipt evidence was denied; the full amount is rejected."
            else:
                pending = line.claimed_amount
                reason = (
                    "Receipt verification is unavailable; the amount remains unresolved."
                    if line.receipt_status == EvidenceStatus.SOURCE_UNAVAILABLE
                    else "Required receipt evidence is missing; the amount remains pending."
                )
                follow_up = "Obtain and verify the receipt before reimbursement."
        else:
            covered = line.claimed_amount if line.policy_cap is None else min(line.claimed_amount, line.policy_cap)
            excess = line.claimed_amount - covered
            eligible = covered
            if excess > zero:
                if not line.approval_required:
                    rejected = excess
                    reason = "The amount above the applicable cap is rejected because no exception approval applies."
                elif line.approval_status == EvidenceStatus.VERIFIED:
                    eligible += excess
                    reason = "The cap excess is covered by verified approval."
                elif line.approval_status == EvidenceStatus.DENIED:
                    rejected = excess
                    reason = "The cap excess is rejected because the required exception approval was denied."
                else:
                    pending = excess
                    reason = (
                        "Approval verification is unavailable; the cap excess remains unresolved."
                        if line.approval_status == EvidenceStatus.SOURCE_UNAVAILABLE
                        else "The required exception approval is missing; the cap excess remains pending."
                    )
                    follow_up = "Verify written approval and its amount scope."
            else:
                reason = "The expense is reimbursable and within the supplied policy cap."

        if eligible + pending + rejected != line.claimed_amount:
            raise ValueError(f"Decision amounts do not reconcile for line {line.expense_id}.")
        return LineDecision(
            line.expense_id, line.expense_type, line.expense_date, line.currency,
            line.claimed_amount, eligible, pending, rejected, reason, follow_up,
        )
