from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from .domain import EvidenceStatus
from .evidence_providers import EvidenceProvider, configured_evidence_provider
from .contracts import TOOL_INPUT_SCHEMAS
from .storage import POLICY_SEEDS


@dataclass(frozen=True)
class SampleLine:
    line_ref: str
    expense_type: str
    amount: Decimal
    currency: str
    expense_date: str


@dataclass(frozen=True)
class SampleClaim:
    claim_id: str
    label: str
    sample_note: str
    business_purpose: str
    lines: tuple[SampleLine, ...]


class ClaimProvider(Protocol):
    provider_id: str

    def get_claim(self, claim_id: str) -> SampleClaim | None: ...


class DemoClaimProvider:
    provider_id = "demo"

    def __init__(self, claims: dict[str, SampleClaim]) -> None:
        self._claims = claims

    def get_claim(self, claim_id: str) -> SampleClaim | None:
        return self._claims.get(claim_id)


@dataclass
class ToolState:
    claim_id: str = ""
    submitted_claim: dict[str, Any] | None = None
    claim: SampleClaim | None = None
    policies: dict[str, dict[str, Any]] | None = None
    receipts: dict[str, EvidenceStatus] | None = None
    approvals: dict[str, EvidenceStatus] | None = None
    prior_matches: dict[str, str | None] | None = None
    observations: list[dict[str, Any]] | None = None
    decision_mode: str = "authoritative-demo"
    policy_evidence: dict[str, dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        self.policies = {} if self.policies is None else self.policies
        self.receipts = {} if self.receipts is None else self.receipts
        self.approvals = {} if self.approvals is None else self.approvals
        self.prior_matches = {} if self.prior_matches is None else self.prior_matches
        self.observations = [] if self.observations is None else self.observations
        self.policy_evidence = {} if self.policy_evidence is None else self.policy_evidence


@dataclass(frozen=True)
class ToolResult:
    tool: str
    component_type: str
    actor: str
    recipient: str
    summary: str
    visible_result: dict[str, Any]
    event_details: dict[str, Any]


class ExpenseTools:
    """Allowlisted local demo claim and evidence tools used by the agent loop."""

    def __init__(self, evidence_provider: EvidenceProvider | None = None) -> None:
        self.evidence_provider = evidence_provider or configured_evidence_provider()
        self._claims = {
            "DEMO-HOTEL-CHANGE": SampleClaim(
                "DEMO-HOTEL-CHANGE", "Hotel across a policy change",
                "The stay crossed the nightly cap change; written director approval is pending.",
                "Two-night client visit across a policy change",
                (SampleLine("line-1", "Hotel", Decimal("7000"), "INR", "2026-09-30"),
                 SampleLine("line-2", "Hotel", Decimal("8500"), "INR", "2026-10-01")),
            ),
            "DEMO-MEALS-CAP": SampleClaim(
                "DEMO-MEALS-CAP", "Meals above daily cap", "Meal total may exceed the daily cap.",
                "Customer meeting", (SampleLine("line-1", "Meals", Decimal("1900"), "INR", "2026-10-02"),),
            ),
            "DEMO-TAXI-RECEIPT": SampleClaim(
                "DEMO-TAXI-RECEIPT", "Taxi with missing receipt", "The taxi receipt has not been uploaded.",
                "Airport transfer", (SampleLine("line-1", "Taxi", Decimal("1200"), "INR", "2026-10-03"),),
            ),
            "DEMO-AIRFARE-DUP": SampleClaim(
                "DEMO-AIRFARE-DUP", "Airfare already reimbursed", "Check whether a prior payment matches this airfare.",
                "Business trip airfare", (SampleLine("line-1", "Airfare", Decimal("12000"), "INR", "2026-10-04"),),
            ),
            "DEMO-HOTEL-DENIED": SampleClaim(
                "DEMO-HOTEL-DENIED", "Hotel exception denied", "The director denied the requested cap exception.",
                "Hotel stay requiring an exception", (SampleLine("line-1", "Hotel", Decimal("8000"), "INR", "2026-09-30"),),
            ),
        }
        self.claim_provider: ClaimProvider = DemoClaimProvider(self._claims)

    def samples(self) -> list[dict[str, str]]:
        return [{"claimId": claim.claim_id, "label": claim.label, "employeeNote": claim.sample_note}
                for claim in self._claims.values()]

    def call(self, name: str, args: dict[str, Any], claim_id: str, state: ToolState) -> ToolResult:
        if name not in TOOL_INPUT_SCHEMAS:
            raise ValueError("Tool is not in the allowlist.")
        handlers = {
            "load_claim": lambda: self._load_claim(claim_id, state),
            "policy_search": lambda: self._policy_search(args, state),
            "receipt_lookup": lambda: self._receipt_lookup(args, claim_id, state),
            "approval_lookup": lambda: self._approval_lookup(args, claim_id, state),
            "prior_payment_lookup": lambda: self._prior_lookup(args, claim_id, state),
        }
        return handlers[name]()

    def _load_claim(self, claim_id: str, state: ToolState) -> ToolResult:
        if state.claim is not None:
            raise ValueError("Claim was already loaded.")
        claim = self.claim_provider.get_claim(claim_id)
        if state.submitted_claim:
            source = state.submitted_claim
            lines = tuple(SampleLine(str(item["expenseId"]), str(item["expenseType"]), Decimal(str(item["claimedAmount"])),
                str(item["currency"]), str(item["expenseDate"])) for item in source["lines"])
            claim = SampleClaim(claim_id, "Submitted expense claim", str(source.get("employeeNote", "")),
                str(source.get("businessPurpose", "")), lines)
            state.claim_id = claim_id
        if claim is None:
            raise ValueError("Claim is not in the local demo catalog.")
        state.claim = claim
        lines = [{"lineRef": line.line_ref, "expenseType": line.expense_type,
                  "claimedAmount": str(line.amount), "currency": line.currency,
                  "expenseDate": line.expense_date} for line in claim.lines]
        visible = {"businessPurpose": claim.business_purpose, "lines": lines}
        return ToolResult(tool="load_claim", component_type="TOOL", actor="SampleClaimCatalog",
                          recipient="InvestigationAgent", summary=f"Claim lookup returned {len(lines)} line(s).",
                          visible_result=visible, event_details={"lineCount": len(lines)})

    def _policy_search(self, args: dict[str, Any], state: ToolState) -> ToolResult:
        line = self._require_line(args, state)
        question = str(args.get("question") or "policy cap and required evidence")
        # The agent attaches the search result to context after the RAG service returns it.
        return ToolResult(tool="policy_search", component_type="RAG", actor="SQLiteFTS5PolicyRAG",
                          recipient="InvestigationAgent", summary=f"RAG query prepared for {line.expense_type} on {line.expense_date}.",
                          visible_result={"lineRef": line.line_ref, "category": line.expense_type,
                                          "expenseDate": line.expense_date, "question": question},
                          event_details={"category": line.expense_type})

    def store_policy_result(self, line_ref: str, clauses: list[dict[str, Any]], state: ToolState) -> None:
        if clauses:
            state.policies[line_ref] = clauses[0]

    def _receipt_lookup(self, args: dict[str, Any], claim_id: str, state: ToolState) -> ToolResult:
        line = self._require_line(args, state)
        submitted = _submitted_line(line.line_ref, state)
        fixture_ref = _fixture_line_ref(claim_id, line.line_ref, state, self.evidence_provider, "receipt_status")
        status = (EvidenceStatus(submitted["receiptStatus"])
                  if state.decision_mode == "simulation" and submitted and submitted.get("receiptRequired") and submitted.get("receiptStatus")
                  else self.evidence_provider.receipt_status(claim_id, fixture_ref))
        state.receipts[line.line_ref] = status
        return ToolResult(tool="receipt_lookup", component_type="TOOL", actor="SampleReceiptTool",
                          recipient="InvestigationAgent", summary=f"Receipt tool returned {status.value} for {line.line_ref}.",
                          visible_result={"lineRef": line.line_ref, "status": status.value, "source": "Local demo fixture"},
                          event_details={"lineRef": line.line_ref, "evidenceStatus": status.value})

    def _approval_lookup(self, args: dict[str, Any], claim_id: str, state: ToolState) -> ToolResult:
        line = self._require_line(args, state)
        submitted = _submitted_line(line.line_ref, state)
        fixture_ref = _fixture_line_ref(claim_id, line.line_ref, state, self.evidence_provider, "approval_status")
        status = (EvidenceStatus(submitted["approvalStatus"])
                  if state.decision_mode == "simulation" and submitted and submitted.get("approvalRequired") and submitted.get("approvalStatus")
                  else self.evidence_provider.approval_status(claim_id, fixture_ref))
        state.approvals[line.line_ref] = status
        return ToolResult(tool="approval_lookup", component_type="TOOL", actor="SampleApprovalTool",
                          recipient="InvestigationAgent", summary=f"Approval tool returned {status.value} for {line.line_ref}.",
                          visible_result={"lineRef": line.line_ref, "status": status.value, "approverRole": "Director", "source": "Local demo fixture"},
                          event_details={"lineRef": line.line_ref, "evidenceStatus": status.value})

    def _prior_lookup(self, args: dict[str, Any], claim_id: str, state: ToolState) -> ToolResult:
        line = self._require_line(args, state)
        submitted = _submitted_line(line.line_ref, state)
        fixture_ref = _fixture_line_ref(claim_id, line.line_ref, state, self.evidence_provider, "prior_payment")
        reference = (f"Simulation prior-payment override for line {line.line_ref}"
                     if state.decision_mode == "simulation" and submitted and submitted.get("previouslyReimbursed")
                     else None if state.decision_mode == "simulation" and submitted
                     else self.evidence_provider.prior_payment(claim_id, fixture_ref))
        state.prior_matches[line.line_ref] = reference
        result: dict[str, Any] = {"lineRef": line.line_ref, "previouslyReimbursed": reference is not None, "source": "Local demo fixture"}
        if reference:
            result["reference"] = reference
        return ToolResult(tool="prior_payment_lookup", component_type="TOOL", actor="SamplePriorPaymentTool",
                          recipient="InvestigationAgent", summary=f"Prior-payment lookup {'found a match' if reference else 'found no match'} for {line.line_ref}.",
                          visible_result=result, event_details={"lineRef": line.line_ref, "duplicateFound": reference is not None})

    def _require_line(self, args: dict[str, Any], state: ToolState) -> SampleLine:
        if state.claim is None:
            raise ValueError("Load the claim before looking up a line.")
        line_ref = str(args.get("lineRef") or "")
        for line in state.claim.lines:
            if line.line_ref == line_ref:
                return line
        raise ValueError("Expense line is not part of the current claim.")


def _submitted_line(line_ref: str, state: ToolState) -> dict[str, Any] | None:
    if not state.submitted_claim:
        return None
    return next((line for line in state.submitted_claim.get("lines", []) if str(line.get("expenseId")) == line_ref), None)


def _fixture_line_ref(claim_id: str, line_ref: str, state: ToolState, provider: EvidenceProvider, method: str) -> str:
    if provider.provider_id != "demo":
        return line_ref
    try:
        result = getattr(provider, method)(claim_id, line_ref)
    except Exception:
        return line_ref
    if result is not EvidenceStatus.SOURCE_UNAVAILABLE and result is not None:
        return line_ref
    if state.claim is None or state.submitted_claim is None:
        return line_ref
    index = next((i for i, line in enumerate(state.claim.lines, 1) if line.line_ref == line_ref), None)
    canonical = f"line-{index}" if index is not None else line_ref
    try:
        result = getattr(provider, method)(claim_id, canonical)
    except Exception:
        return line_ref
    return canonical if result is not EvidenceStatus.SOURCE_UNAVAILABLE and result is not None else line_ref
