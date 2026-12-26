from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from .domain import EvidenceStatus, ExpenseLine, ReimbursementRuleEngine
from .contracts import TOOL_DEFINITIONS, ToolOutcome, execute_tool
from .model_access import ModelAccess
from .rag import PolicyRAG
from .storage import WorkflowStore
from .storage import IdempotencyConflict, OperationInProgress
from .tools import ExpenseTools, ToolState

MAX_MODEL_TURNS = 20
INSTRUCTIONS = """You are an expense-investigation agent. Choose one next action as JSON only.
Use the available tools to load the claim, retrieve the date-effective policy for every line,
check prior reimbursement, and check any evidence required by policy. Never calculate amounts
or invent evidence. Return {\"action\":\"call_tool\",\"tool\":\"...\",\"arguments\":{...}}
or {\"action\":\"finish\",\"summary\":\"...\"}. Finish only when required lookups are complete."""

AVAILABLE_TOOLS = TOOL_DEFINITIONS


class AgentError(RuntimeError):
    def __init__(self, run_id: str, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.status = status


class ExpenseInvestigator:
    def __init__(self, store: WorkflowStore, tools: ExpenseTools, rag: PolicyRAG,
                 models: ModelAccess, rules: ReimbursementRuleEngine) -> None:
        self.store, self.tools, self.rag, self.models, self.rules = store, tools, rag, models, rules

    def investigate(self, request: dict[str, str]) -> dict[str, Any]:
        run_id = str(uuid.uuid4())
        state = ToolState(claim_id=request["claimId"], submitted_claim=request.get("claimInput"),
                          decision_mode=request.get("decisionMode", "authoritative-demo"))
        provider, model = request["provider"], request["model"]
        idempotency_key = request.get("idempotencyKey")
        if idempotency_key:
            idempotency_payload = {key: value for key, value in request.items() if key != "idempotencyKey"}
            try:
                cached = self.store.begin_idempotent_request(idempotency_key, idempotency_payload, run_id)
            except (IdempotencyConflict, OperationInProgress):
                raise
            if cached is not None:
                return cached
        self.store.start_run(run_id, 0, state.decision_mode, request.get("executionMode", "model-assisted"))
        self.store.append_event(run_id, stage="REQUEST", event_type="REQUEST_RECEIVED", status="COMPLETED",
            component_type="API", actor="Browser UI", recipient="Python HTTP API",
            summary="Investigation request received.", details={"sent": {
                "claimId": "[redacted]", "employeeNote": "[redacted]", "provider": provider, "model": model,
                "claimLineCount": len((request.get("claimInput") or {}).get("lines", [])),
                "claimFields": ["expenseType", "claimedAmount", "currency", "expenseDate"],
                "decisionMode": state.decision_mode,
                "executionMode": request.get("executionMode", "model-assisted")}})
        self.store.append_event(run_id, stage="VALIDATION", event_type="INPUT_VALIDATED", status="COMPLETED",
            component_type="VALIDATOR", actor="Python request validator", recipient="Investigation agent",
            summary="Claim input and model selection passed validation.", details={"validated": {
                "claimId": "[redacted]", "employeeNote": "[redacted]", "claimLineCount": len((request.get("claimInput") or {}).get("lines", [])),
                "provider": provider, "model": model, "decisionMode": state.decision_mode,
                "executionMode": request.get("executionMode", "model-assisted")}})
        self.store.append_event(run_id, stage="AGENT", event_type="AGENT_STARTED", status="IN_PROGRESS",
            component_type="AGENT", actor="Python HTTP API", recipient="Investigation agent",
            summary="Agent received the validated claim and started choosing policy and evidence lookups.",
            details={"received": _safe_claim_input(request.get("claimInput"))})
        try:
            execution_mode = request.get("executionMode", "model-assisted")
            if execution_mode == "deterministic":
                self._run_deterministic(run_id, state, request["claimId"])
                summary = "Deterministic investigation completed without model-selected actions."
                return self._decide(run_id, request, state, summary)
            summary = ""
            for turn in range(1, MAX_MODEL_TURNS + 1):
                missing = self._missing(state)
                prompt = json.dumps({"employeeNote": request["employeeNote"], "observations": state.observations,
                    "requiredLookupsRemaining": missing, "availableTools": AVAILABLE_TOOLS}, ensure_ascii=False)
                self.store.append_event(run_id, stage="MODEL", event_type="MODEL_REQUEST_SENT", status="IN_PROGRESS",
                    component_type="MODEL", actor="Investigation agent", recipient=f"{provider} / {model}",
                    summary="Agent sent investigation context to the selected model.", details={"turn": turn, "sent": {
                        "instructions": "tool-selection policy", "employeeNote": "[redacted]",
                        "toolObservationCount": len(state.observations), "requiredLookupCount": len(missing),
                        "availableTools": [tool["name"] for tool in AVAILABLE_TOOLS]}})
                started = time.perf_counter()
                try:
                    answer = self.models.respond(provider, model, prompt, INSTRUCTIONS)
                    action = self._parse_action(answer)
                except Exception as error:
                    self.store.append_event(run_id, stage="MODEL", event_type="MODEL_REQUEST_FAILED", status="FAILED",
                        component_type="MODEL", actor=f"{provider} / {model}", recipient="Investigation agent",
                        summary="Model request failed or returned an invalid action.",
                        details={"turn": turn, "attempt": 1,
                                 "durationMs": round((time.perf_counter() - started) * 1000)})
                    if isinstance(error, ValueError):
                        state.observations.append({"error": "Return one valid JSON tool action."})
                        continue
                    raise AgentError(run_id, "The selected model could not complete this investigation.") from None
                self.store.append_event(run_id, stage="MODEL", event_type="MODEL_RESPONSE_RECEIVED", status="COMPLETED",
                    component_type="MODEL", actor=f"{provider} / {model}", recipient="Investigation agent",
                    summary=f"Model returned {'a tool choice' if action['action'] == 'call_tool' else 'a finish action'}.",
                    details={"turn": turn, "received": {"action": action["action"], "tool": action.get("tool", "none"),
                        "arguments": _safe_action_arguments(action.get("arguments", {}), state)},
                        "attempt": 1, "durationMs": round((time.perf_counter() - started) * 1000)})
                if action["action"] == "finish":
                    if self._missing(state):
                        state.observations.append({"requiredLookupsRemaining": self._missing(state)})
                        self.store.append_event(run_id, stage="AGENT", event_type="AGENT_RETRY_REQUESTED", status="IN_PROGRESS",
                            component_type="AGENT", actor="Investigation agent", recipient=f"{provider} / {model}",
                            summary="Required lookups remain; the agent asked the model for another action.",
                            details={"remainingLookupCount": len(self._missing(state))})
                        continue
                    summary = self._safe_text(action.get("summary", ""))
                    break
                self._execute_tool(run_id, action, state, turn, request["claimId"])
                if state.observations and state.observations[-1].get("outcome") in {
                    "BUSINESS_REJECTION", "TEMPORARY_FAILURE", "OUTCOME_UNKNOWN"
                }:
                    raise AgentError(run_id, "A required tool operation did not complete; the agent will not retry it through another model turn.")
            else:
                raise AgentError(run_id, "Agent reached its tool-call limit before finishing.")
            return self._decide(run_id, request, state, summary)
        except AgentError:
            self._fail(run_id)
            raise
        except Exception:
            self._fail(run_id)
            raise AgentError(run_id, "Investigation failed. Check provider availability and try again.") from None

    def _execute_tool(self, run_id: str, action: dict[str, Any], state: ToolState, turn: int, claim_id: str) -> None:
        name, args = action["tool"], action.get("arguments", {})
        if name not in {item["name"] for item in AVAILABLE_TOOLS}:
            state.observations.append({"error": "Tool is not allowlisted."})
            return
        component = "RAG" if name == "policy_search" else "TOOL"
        self.store.append_event(run_id, stage="AGENT", event_type="AGENT_TOOL_SELECTED", status="COMPLETED",
            component_type="AGENT", actor="Selected model", recipient="Investigation agent",
            summary=f"Agent selected {name}.", details={"turn": turn, "received": {"tool": name,
                "arguments": _safe_action_arguments(args, state)}})
        self.store.append_event(run_id, stage=component, event_type="RAG_QUERY_INVOKED" if component == "RAG" else "TOOL_INVOKED",
            status="IN_PROGRESS", component_type=component, actor="Investigation agent",
            recipient="SQLite FTS5 Policy RAG" if component == "RAG" else name,
            summary=f"Agent invoked {name}.", details={"turn": turn, "sent": _safe_tool_input(name, args, state)})
        operation_id = f"{run_id}:{turn}:{name}"
        source = ("SQLite FTS5 Policy RAG" if name == "policy_search"
                  else self.tools.evidence_provider.provider_id if name in {"receipt_lookup", "approval_lookup", "prior_payment_lookup"}
                  else "Local claim catalog")
        envelope = execute_tool(name, args, lambda: self._invoke_tool(name, args, claim_id, state),
                                source=source,
                                operation_id=operation_id,
                                authorization_context={"decisionMode": state.decision_mode})
        event_metadata = {"operationId": envelope.operation_id, "outcome": envelope.outcome.value,
                          "attempts": envelope.attempts, "durationMs": envelope.duration_ms,
                          "retryPolicy": envelope.retry_policy, "observedAt": envelope.observed_at}
        if envelope.outcome != ToolOutcome.SUCCESS:
            state.observations.append({"tool": name, "error": envelope.message or "Lookup failed.",
                                       "outcome": envelope.outcome.value, "operationId": envelope.operation_id})
            self.store.append_event(run_id, stage=component, event_type="TOOL_CALL_FAILED", status="FAILED",
                component_type=component, actor=name, recipient="Investigation agent",
                summary=f"{name} returned {envelope.outcome.value.lower().replace('_', ' ')}.",
                details={"turn": turn, "tool": name, **event_metadata,
                    "sent": _safe_tool_input(name, args, state),
                    "received": {"status": envelope.outcome.value, "errorCode": envelope.error_code,
                                 "error": "[details withheld]"}})
            return
        self._record_tool_result(run_id, name, args, envelope.data, state, component, turn, event_metadata)

    def _invoke_tool(self, name: str, args: dict[str, Any], claim_id: str, state: ToolState) -> Any:
        result = self.tools.call(name, args, claim_id, state)
        if name != "policy_search":
            return result
        line = self.tools._require_line(args, state)
        evidence = self.rag.retrieve_evidence(line.expense_type, line.expense_date,
                                              str(args.get("question", "policy cap and required evidence")))
        state.policy_evidence[line.line_ref] = evidence
        if evidence["status"] == "SUFFICIENT":
            clauses = evidence["clauses"]
            submitted = next((item for item in (state.submitted_claim or {}).get("lines", [])
                              if str(item.get("expenseId")) == line.line_ref), None)
            if state.decision_mode == "simulation" and clauses and submitted:
                clause = dict(clauses[0])
                if "policyCap" in submitted:
                    clause["capAmount"] = str(submitted["policyCap"]) if submitted["policyCap"] is not None else None
                    clause["capUnit"] = "SIMULATION_OVERRIDE" if submitted["policyCap"] is not None else "NONE"
                for field in ("reimbursable", "receiptRequired", "approvalRequired"):
                    if field in submitted:
                        clause[field] = bool(submitted[field])
                clauses[0] = clause
            self.tools.store_policy_result(line.line_ref, clauses, state)
        result = replace(result, visible_result={"lineRef": line.line_ref, **evidence})
        return result

    def _run_deterministic(self, run_id: str, state: ToolState, claim_id: str) -> None:
        self.store.append_event(run_id, stage="AGENT", event_type="DETERMINISTIC_MODE_STARTED", status="COMPLETED",
            component_type="AGENT", actor="Python investigation orchestrator", recipient="Local tools",
            summary="Required lookups will run in deterministic order; no model action selection is used.",
            details={"executionMode": "deterministic"})
        turn = 0
        while True:
            missing = self._missing(state)
            if not missing:
                return
            turn += 1
            line_count = len(state.claim.lines) if state.claim else 0
            if turn > 1 + line_count * 4:
                raise AgentError(run_id, "Deterministic investigation exceeded its lookup bound.")
            lookup, _, line_ref = missing[0].partition(":")
            args = {} if lookup == "load_claim" else {"lineRef": line_ref}
            if lookup == "policy_search":
                args["question"] = "policy cap required receipt and approval evidence"
            self.store.append_event(run_id, stage="AGENT", event_type="DETERMINISTIC_ACTION_SELECTED", status="COMPLETED",
                component_type="AGENT", actor="Python investigation orchestrator", recipient=lookup,
                summary=f"Deterministic workflow selected required lookup {lookup}.",
                details={"turn": turn, "tool": lookup, "lineNumber": _line_number(line_ref, state)})
            self._execute_tool(run_id, {"tool": lookup, "arguments": args}, state, turn, claim_id)
            if state.observations and state.observations[-1].get("outcome") in {"BUSINESS_REJECTION", "TEMPORARY_FAILURE", "OUTCOME_UNKNOWN"}:
                raise AgentError(run_id, "A required lookup failed; no recommendation was produced.")

    def _record_tool_result(self, run_id: str, name: str, args: dict[str, Any], result: Any,
                            state: ToolState, component: str, turn: int,
                            operation_metadata: dict[str, Any] | None = None) -> None:
        if name == "policy_search":
            visible = result.visible_result
            summary = f"Policy retrieval returned {visible['status'].lower().replace('_', ' ')} evidence from {len(visible['clauses'])} clause(s)."
            details = {"query": {"category": visible.get("clauses", [{}])[0].get("category") if visible.get("clauses") else "submitted expense category",
                                 "questionProvided": bool(args.get("question"))},
                       "evidenceStatus": visible["status"], "reason": visible.get("reason"),
                       "received": [{"clauseId": c["clauseId"], "policyId": c["policyId"], "version": c["version"],
                           "effectiveFrom": c["effectiveFrom"], "effectiveTo": c["effectiveTo"], "capAmount": c["capAmount"],
                           "capCurrency": c["capCurrency"], "capUnit": c["capUnit"], "reimbursable": c["reimbursable"],
                           "receiptRequired": c["receiptRequired"], "approvalRequired": c["approvalRequired"],
                           "clauseText": c["clauseText"]} for c in visible["clauses"]], "retriever": visible["retriever"]}
            actor = "SQLite FTS5 Policy RAG"
        else:
            visible, summary, actor = result.visible_result, result.summary, result.actor
            details = _safe_tool_result(name, visible, state)
        state.observations.append({"tool": name, "result": visible})
        if name == "load_claim":
            self.store.update_line_count(run_id, len(state.claim.lines))
        self.store.append_event(run_id, stage=component,
            event_type="RAG_RESULT_RETURNED" if component == "RAG" else "TOOL_RESULT_RETURNED",
            status="COMPLETED", component_type=component, actor=actor, recipient="Investigation agent",
            summary=summary, details={**details, **(operation_metadata or {})})

    def _decide(self, run_id: str, request: dict[str, str], state: ToolState, summary: str) -> dict[str, Any]:
        decisions = []
        rule_decisions = []
        for index, line in enumerate(state.claim.lines, 1):
            policy_result = state.policy_evidence.get(line.line_ref, {})
            if policy_result.get("status") != "SUFFICIENT":
                raise AgentError(run_id, "Policy evidence is insufficient or contradictory; no reimbursement recommendation was produced.")
            clause = state.policies[line.line_ref]
            cap = Decimal(clause["capAmount"]) if clause["capAmount"] is not None else None
            if cap is not None and clause["capCurrency"].upper() != line.currency.upper():
                raise AgentError(run_id, "Policy currency conversion is not configured.")
            facts = ExpenseLine(line.line_ref, line.expense_type, line.amount, line.currency, date.fromisoformat(line.expense_date),
                cap, clause["reimbursable"], clause["receiptRequired"], state.receipts.get(line.line_ref, EvidenceStatus.VERIFIED),
                clause["approvalRequired"], state.approvals.get(line.line_ref, EvidenceStatus.VERIFIED),
                bool(state.prior_matches.get(line.line_ref)))
            self.store.append_event(run_id, stage="RULES", event_type="RULES_INVOKED", status="IN_PROGRESS",
                component_type="RULE_ENGINE", actor="Investigation agent", recipient="Python reimbursement rules",
                summary=f"Python rules evaluated policy facts for line {index}.", details={"sent": {
                    "lineNumber": index, "expenseType": line.expense_type, "expenseDate": line.expense_date,
                    "currency": line.currency, "claimedAmount": "[redacted; amount supplied]", "policyClause": clause["clauseId"],
                    "policyCap": clause["capAmount"], "reimbursable": clause["reimbursable"],
                    "receiptRequired": clause["receiptRequired"],
                    "receiptStatus": state.receipts.get(line.line_ref, EvidenceStatus.VERIFIED).value,
                    "approvalRequired": clause["approvalRequired"],
                    "approvalStatus": state.approvals.get(line.line_ref, EvidenceStatus.VERIFIED).value,
                    "previouslyReimbursed": bool(state.prior_matches.get(line.line_ref))}})
            decision = self.rules.evaluate(facts)
            rule_decisions.append(decision)
            decision_payload = decision.to_dict()
            decision_payload.update({
                "policyId": clause["policyId"],
                "policyVersion": clause["version"],
                "clauseId": clause["clauseId"],
                "clauseText": clause["clauseText"],
                "evidenceReferences": _evidence_references(line.line_ref, clause, state),
            })
            decisions.append(decision_payload)
            self.store.append_event(run_id, stage="RULES", event_type="RULE_RESULT_RETURNED", status="COMPLETED",
                component_type="RULE_ENGINE", actor="Python reimbursement rules", recipient="Investigation agent",
                summary=f"Rules returned eligible, pending, and rejected amounts for line {index}.",
                details={"received": {"lineNumber": index, "hasEligibleAmount": decision.eligible_amount > 0,
                         "hasPendingAmount": decision.pending_amount > 0, "hasRejectedAmount": decision.rejected_amount > 0,
                         "amountsReconciled": True}})
        claimed = sum((d.claimed_amount for d in rule_decisions), Decimal(0))
        eligible = sum((d.eligible_amount for d in rule_decisions), Decimal(0))
        pending = sum((d.pending_amount for d in rule_decisions), Decimal(0))
        rejected = sum((d.rejected_amount for d in rule_decisions), Decimal(0))
        if eligible + pending + rejected != claimed:
            raise AgentError(run_id, "Decision totals did not reconcile.")
        self.store.append_event(run_id, stage="VALIDATION", event_type="TOTALS_RECONCILED", status="COMPLETED",
            component_type="VALIDATOR", actor="Python request validator", recipient="Investigation agent",
            summary="Eligible, pending, and rejected totals reconcile to the claim total.",
            details={"received": {"lineCount": len(decisions), "eligiblePendingRejectedReconcile": True}})
        self.store.append_event(run_id, stage="OUTCOME", event_type="OUTCOME_PRODUCED", status="COMPLETED",
            component_type="API", actor="Investigation agent", recipient="Browser UI",
            summary="Investigation completed; the decision is ready.",
            details={"sent": {"lineCount": len(decisions), "decisionFields": ["eligibleAmount", "pendingAmount",
                "rejectedAmount", "reason", "policyClause", "evidenceReferences", "followUp"]}})
        result = {"runId": run_id, "status": "COMPLETED", "summary": "Investigation completed.",
            "claimId": state.claim.claim_id, "provider": request["provider"], "model": request["model"],
            "decisionMode": state.decision_mode, "executionMode": request.get("executionMode", "model-assisted"),
            "agentSummary": summary, "totalClaimed": float(claimed), "totalEligible": float(eligible),
            "totalPending": float(pending), "totalRejected": float(rejected),
            "lines": decisions, "events": self.store.events(run_id)}
        self.store.finish_run(run_id, "COMPLETED", "Investigation completed.", result)
        return result

    def _missing(self, state: ToolState) -> list[str]:
        if state.claim is None:
            return ["load_claim"]
        missing = []
        for line in state.claim.lines:
            ref = line.line_ref
            evidence = state.policy_evidence.get(ref)
            if evidence is None:
                missing.append(f"policy_search:{ref}")
                continue
            if evidence.get("status") != "SUFFICIENT":
                continue
            clause = state.policies.get(ref)
            if clause is None:
                continue
            if ref not in state.prior_matches:
                missing.append(f"prior_payment_lookup:{ref}")
            if clause["receiptRequired"] and ref not in state.receipts:
                missing.append(f"receipt_lookup:{ref}")
            cap = Decimal(clause["capAmount"]) if clause["capAmount"] is not None else None
            if clause["approvalRequired"] and cap is not None and line.amount > cap and ref not in state.approvals:
                missing.append(f"approval_lookup:{ref}")
        return missing

    def _fail(self, run_id: str) -> None:
        self.store.append_event(run_id, stage="AGENT", event_type="AGENT_RUN_FAILED", status="FAILED",
            component_type="AGENT", actor="Investigation agent", recipient="Python HTTP API",
            summary="Investigation stopped before an outcome was produced.", details={})
        self.store.finish_run(run_id, "FAILED", "Investigation failed.")

    @staticmethod
    def _parse_action(text: str) -> dict[str, Any]:
        candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip(), flags=re.I)
        start, end = candidate.find("{"), candidate.rfind("}")
        if start < 0 or end < start:
            raise ValueError("Model response is not JSON.")
        action = json.loads(candidate[start:end + 1])
        if action.get("action") == "finish":
            return action
        if action.get("action") != "call_tool" or not isinstance(action.get("tool"), str) or not isinstance(action.get("arguments", {}), dict):
            raise ValueError("Model action is invalid.")
        return action

    @staticmethod
    def _safe_text(value: Any) -> str:
        return re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()[:300]


def _evidence_references(line_ref: str, clause: dict[str, Any], state: ToolState) -> list[dict[str, str]]:
    references = [{"type": "policy", "reference": clause["clauseId"]}]
    if clause["receiptRequired"]:
        references.append({"type": "receipt", "status": state.receipts[line_ref].value})
    if clause["approvalRequired"] and line_ref in state.approvals:
        references.append({"type": "approval", "status": state.approvals[line_ref].value})
    if line_ref in state.prior_matches:
        item = {"type": "priorReimbursement", "status": "MATCH" if state.prior_matches[line_ref] else "NO_MATCH"}
        if state.prior_matches[line_ref]:
            item["reference"] = state.prior_matches[line_ref]
        references.append(item)
    return references


def _line_number(line_ref: str, state: ToolState) -> int | None:
    if state.claim is None:
        return None
    return next((index for index, line in enumerate(state.claim.lines, 1) if line.line_ref == line_ref), None)


def _safe_claim_input(claim_input: dict[str, Any] | None) -> dict[str, Any]:
    lines = (claim_input or {}).get("lines", [])
    return {"lineCount": len(lines), "businessPurpose": "[redacted]",
            "lines": [{"lineNumber": index, "expenseType": line.get("expenseType"),
                       "expenseDate": line.get("expenseDate"), "currency": line.get("currency"),
                       "claimedAmount": "[redacted; received by agent]"} for index, line in enumerate(lines, 1)]}


def _safe_action_arguments(arguments: dict[str, Any], state: ToolState) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    if arguments.get("lineRef"):
        safe["lineNumber"] = _line_number(str(arguments["lineRef"]), state)
    if "question" in arguments:
        safe["policyQuestion"] = "[redacted]"
        safe["questionProvided"] = bool(arguments["question"])
    return safe


def _safe_tool_input(name: str, arguments: dict[str, Any], state: ToolState) -> dict[str, Any]:
    if name == "load_claim":
        return {"claimId": "[redacted]", "submittedLineCount": len((state.submitted_claim or {}).get("lines", []))}
    line_ref = str(arguments.get("lineRef", ""))
    line_number = _line_number(line_ref, state)
    line = next((item for item in state.claim.lines if item.line_ref == line_ref), None) if state.claim else None
    details: dict[str, Any] = {"lineNumber": line_number}
    if line:
        details.update({"expenseType": line.expense_type, "expenseDate": line.expense_date})
    if name == "policy_search":
        details["query"] = "policy category/date query; raw model query omitted"
    elif name == "approval_lookup":
        details["requestedEvidence"] = "exception approval status"
    elif name == "receipt_lookup":
        details["requestedEvidence"] = "receipt status"
    elif name == "prior_payment_lookup":
        details["requestedEvidence"] = "prior reimbursement match"
    return details


def _safe_tool_result(name: str, result: dict[str, Any], state: ToolState) -> dict[str, Any]:
    if name == "load_claim":
        lines = result.get("lines", [])
        return {"received": {"lineCount": len(lines), "businessPurpose": "[redacted]",
            "lines": [{"lineNumber": index, "expenseType": line.get("expenseType"),
                       "expenseDate": line.get("expenseDate"), "currency": line.get("currency"),
                       "claimedAmount": "[redacted; amount received]"} for index, line in enumerate(lines, 1)]}}
    if name == "receipt_lookup":
        return {"received": {"lineNumber": _line_number(str(result.get("lineRef", "")), state),
                             "receiptStatus": result.get("status"), "source": result.get("source")}}
    if name == "approval_lookup":
        return {"received": {"lineNumber": _line_number(str(result.get("lineRef", "")), state),
                             "approvalStatus": result.get("status"), "approverRole": result.get("approverRole"),
                             "source": result.get("source")}}
    if name == "prior_payment_lookup":
        return {"received": {"lineNumber": _line_number(str(result.get("lineRef", "")), state),
                             "previouslyReimbursed": result.get("previouslyReimbursed"),
                             "paymentReference": "[redacted]" if result.get("reference") else None,
                             "source": result.get("source")}}
    return {"received": "Result returned to the investigation agent."}
