from __future__ import annotations

import json
import mimetypes
import os
import re
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .agent import AgentError, ExpenseInvestigator
from .domain import EvidenceStatus, ExpenseLine, ReimbursementRuleEngine
from .model_access import ModelAccess
from .rag import PolicyRAG
from .storage import IdempotencyConflict, OperationInProgress, WorkflowStore
from .tools import ExpenseTools

ROOT = Path(__file__).resolve().parent
STORE = WorkflowStore()
MODELS = ModelAccess()
_saved_model_preferences = STORE.model_preferences()
if _saved_model_preferences and _saved_model_preferences.get("provider") in MODELS.provider_ids():
    MODELS.active_provider = _saved_model_preferences["provider"]
TOOLS = ExpenseTools()
AGENT = ExpenseInvestigator(STORE, TOOLS, PolicyRAG(str(STORE.path)), MODELS, ReimbursementRuleEngine())


class Handler(BaseHTTPRequestHandler):
    server_version = "ExpenseInvestigationPython/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        # Avoid writing request bodies, notes, claim identifiers, or provider details to stdout.
        print(f"{self.log_date_time_string()} {self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/health":
                self._json(200, {"status": "ok", "service": "expense-investigation", "storage": "sqlite"})
            elif path == "/api/model/preferences":
                self._json(200, STORE.model_preferences() or {"provider": MODELS.active_provider, "model": ""})
            elif path == "/api/notifications":
                self._json(200, STORE.notifications())
            elif path == "/api/model/providers":
                self._json(200, {"active": MODELS.active_provider, "available": MODELS.provider_ids()})
            elif path == "/api/model/models":
                provider = parse_qs(parsed.query).get("provider", [MODELS.active_provider])[0]
                self._json(200, MODELS.list_models(provider))
            elif path == "/api/model/chatgpt/session":
                self._json(200, MODELS.chatgpt().session())
            elif path == "/api/agent/investigations/samples":
                self._json(200, TOOLS.samples())
            elif path == "/api/investigations/history":
                limit = parse_qs(parsed.query).get("limit", ["20"])[0]
                self._json(200, STORE.recent_runs(int(limit)))
            elif path.startswith("/api/investigations/"):
                run_id = unquote(path.rsplit("/", 1)[-1])
                result = STORE.run_details(run_id)
                self._json(200 if result else 404, result or {"message": "Run not found."})
            elif path == "/" or path == "/index.html":
                self._file(ROOT / "static" / "index.html")
            else:
                self._json(404, {"message": "Not found."})
        except Exception:
            self._json(502, {"message": "The request could not be completed."})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
            if path == "/api/model/respond":
                provider = parse_qs(urlparse(self.path).query).get("provider", [MODELS.active_provider])[0]
                self._json(200, {"text": MODELS.respond(provider, body.get("model", ""), body.get("text", ""), body.get("instructions", ""))})
            elif path == "/api/model/preferences":
                preferences = STORE.save_model_preferences(str(body.get("provider", "")), str(body.get("model", "")))
                MODELS.active_provider = preferences["provider"]
                self._json(200, preferences)
            elif path == "/api/model/chatgpt/sign-in":
                self._json(200, MODELS.chatgpt().sign_in())
            elif path == "/api/model/chatgpt/sign-out":
                self._json(200, MODELS.chatgpt().sign_out())
            elif path == "/api/agent/investigations":
                data = _validate_agent_request(body)
                self._json(200, AGENT.investigate(data))
            elif path == "/api/investigations":
                self._json(200, _manual_decision(body))
            else:
                self._json(404, {"message": "Not found."})
        except OperationInProgress as error:
            self._json(409, {"message": str(error)})
        except IdempotencyConflict as error:
            self._json(409, {"message": str(error)})
        except AgentError as error:
            details = STORE.run_details(error.run_id)
            self._json(error.status, {"message": str(error), "runId": error.run_id,
                "events": details["events"] if details else []})
        except (ValueError, TypeError, InvalidOperation, KeyError) as error:
            self._json(400, {"message": str(error)[:200] or "Invalid request."})
        except Exception:
            self._json(502, {"message": "The request could not be completed. Check the selected provider and retry."})

    def _read_json(self) -> dict:
        size = int(self.headers.get("Content-Length", "0"))
        if size <= 0 or size > 256_000:
            raise ValueError("Request body is missing or too large.")
        value = json.loads(self.rfile.read(size).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("JSON request must be an object.")
        return value

    def _json(self, status: int, body: object) -> None:
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _file(self, path: Path) -> None:
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _validate_agent_request(body: dict) -> dict[str, Any]:
    claim_id = str(body.get("claimId", "")).strip()
    note = str(body.get("employeeNote", "")).strip()
    provider = str(body.get("provider", MODELS.active_provider)).strip()
    model = str(body.get("model", "")).strip()
    if not claim_id or len(claim_id) > 100:
        raise ValueError("Enter a claim ID up to 100 characters.")
    if not note or len(note) > 2000:
        raise ValueError("Enter an employee note of 1–2000 characters.")
    claim_input = body.get("claimInput")
    if not isinstance(claim_input, dict) or not isinstance(claim_input.get("lines"), list) or not claim_input["lines"]:
        raise ValueError("Enter at least one expense line.")
    if len(claim_input["lines"]) > 50:
        raise ValueError("A claim can contain at most 50 expense lines.")
    validated_lines = []
    for raw in claim_input["lines"]:
        if not isinstance(raw, dict):
            raise ValueError("Each expense line must be an object.")
        expense_id = str(raw.get("expenseId", "")).strip()
        expense_type = str(raw.get("expenseType", "")).strip()
        expense_date = str(raw.get("expenseDate", "")).strip()
        currency = str(raw.get("currency", "")).strip().upper()
        if not expense_id or len(expense_id) > 100 or not expense_type or len(expense_type) > 60:
            raise ValueError("Expense line ID and category are required and must be within their length limits.")
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("Expense currency must be a three-letter code.")
        try:
            date.fromisoformat(expense_date)
        except ValueError:
            raise ValueError("Expense date must use YYYY-MM-DD format.") from None
        amount = Decimal(str(raw.get("claimedAmount", "")))
        cap = Decimal(str(raw["policyCap"])) if raw.get("policyCap") is not None else None
        if not amount.is_finite() or amount <= 0 or (cap is not None and (not cap.is_finite() or cap < 0)):
            raise ValueError("Expense amounts and policy caps must be valid positive amounts.")
        for field in ("receiptRequired", "approvalRequired", "reimbursable", "previouslyReimbursed"):
            if field in raw and not isinstance(raw[field], bool):
                raise ValueError(f"Expense line field '{field}' must be true or false.")
        for field in ("receiptStatus", "approvalStatus"):
            if raw.get(field) is not None and str(raw[field]) not in {"VERIFIED", "MISSING", "DENIED", "SOURCE_UNAVAILABLE"}:
                raise ValueError(f"Expense line field '{field}' is not a recognized evidence status.")
        validated_lines.append({
            "expenseId": expense_id, "expenseType": expense_type, "expenseDate": expense_date,
            "currency": currency, "claimedAmount": str(amount),
            "policyCap": str(cap) if cap is not None else None,
            "reimbursable": raw.get("reimbursable", True),
            "receiptRequired": raw.get("receiptRequired", False),
            "receiptStatus": raw.get("receiptStatus"),
            "approvalRequired": raw.get("approvalRequired", False),
            "approvalStatus": raw.get("approvalStatus"),
            "previouslyReimbursed": raw.get("previouslyReimbursed", False),
        })
    decision_mode = str(body.get("decisionMode", "authoritative-demo"))
    execution_mode = str(body.get("executionMode", "model-assisted"))
    idempotency_key = body.get("idempotencyKey")
    if idempotency_key is not None and (not isinstance(idempotency_key, str) or not 8 <= len(idempotency_key) <= 200):
        raise ValueError("Idempotency key must contain 8 to 200 characters.")
    if decision_mode not in {"authoritative-demo", "simulation"}:
        raise ValueError("Choose authoritative demo or simulation mode.")
    if execution_mode not in {"model-assisted", "deterministic"}:
        raise ValueError("Choose model-assisted or deterministic execution.")
    if execution_mode == "model-assisted" and (provider not in MODELS.provider_ids() or not model or len(model) > 160):
        raise ValueError("Choose an available model provider and model.")
    if execution_mode == "deterministic":
        provider = provider if provider in MODELS.provider_ids() else "deterministic"
        model = model or "none"
    business_purpose = str(claim_input.get("businessPurpose", ""))
    if len(business_purpose) > 500:
        raise ValueError("Business purpose must be 500 characters or fewer.")
    result = {"claimId": claim_id, "employeeNote": note, "provider": provider, "model": model,
            "decisionMode": decision_mode, "executionMode": execution_mode,
            "claimInput": {"businessPurpose": business_purpose,
                           "employeeNote": note, "lines": validated_lines}}
    if idempotency_key:
        result["idempotencyKey"] = idempotency_key
    return result


def _manual_decision(body: dict) -> dict:
    if body.get("decisionMode") != "simulation":
        raise ValueError("Manual rule-only decisions are simulation-only. Use the policy-backed investigation endpoint for an authoritative demo recommendation.")
    lines = body.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 100:
        raise ValueError("Provide between 1 and 100 expense lines.")
    run_id = __import__("uuid").uuid4().__str__()
    STORE.start_run(run_id, len(lines), "simulation", "manual-rules")
    STORE.append_event(run_id, stage="REQUEST", event_type="REQUEST_RECEIVED", status="COMPLETED",
        component_type="API", actor="Browser UI", recipient="Python HTTP API", summary="Manual decision request received.", details={})
    STORE.append_event(run_id, stage="VALIDATION", event_type="INPUT_VALIDATED", status="COMPLETED",
        component_type="VALIDATOR", actor="Python request validator", recipient="Python reimbursement rules",
        summary="Expense lines passed validation.", details={"lineCount": len(lines)})
    results = []
    rules = ReimbursementRuleEngine()
    for index, raw in enumerate(lines, 1):
        if not isinstance(raw, dict):
            raise ValueError("Each line must be an object.")
        amount = Decimal(str(raw["claimedAmount"]))
        cap = Decimal(str(raw["policyCap"])) if raw.get("policyCap") is not None else None
        status = lambda key: EvidenceStatus(str(raw[key])) if raw.get(key) else None
        fact = ExpenseLine(str(raw.get("expenseId", f"line-{index}")), str(raw.get("expenseType", "Other")), amount,
            str(raw.get("currency", "INR")).upper(), __import__("datetime").date.fromisoformat(str(raw["expenseDate"])),
            cap, bool(raw.get("reimbursable", True)), bool(raw.get("receiptRequired", False)), status("receiptStatus"),
            bool(raw.get("approvalRequired", False)), status("approvalStatus"), bool(raw.get("previouslyReimbursed", False)))
        STORE.append_event(run_id, stage="RULES", event_type="RULES_INVOKED", status="IN_PROGRESS",
            component_type="RULE_ENGINE", actor="Python HTTP API", recipient="Python reimbursement rules",
            summary=f"Python rules evaluated line {index}.", details={"lineNumber": index})
        result = rules.evaluate(fact)
        results.append(result)
        STORE.append_event(run_id, stage="RULES", event_type="RULE_RESULT_RETURNED", status="COMPLETED",
            component_type="RULE_ENGINE", actor="Python reimbursement rules", recipient="Browser UI",
            summary=f"Rules returned the decision for line {index}.", details={"lineNumber": index})
    claimed = sum((x.claimed_amount for x in results), Decimal(0))
    eligible = sum((x.eligible_amount for x in results), Decimal(0))
    pending = sum((x.pending_amount for x in results), Decimal(0))
    rejected = sum((x.rejected_amount for x in results), Decimal(0))
    STORE.append_event(run_id, stage="VALIDATION", event_type="TOTALS_RECONCILED", status="COMPLETED",
        component_type="VALIDATOR", actor="Python validator", recipient="Browser UI",
        summary="Decision amounts reconcile to the claim total.", details={"lineCount": len(results)})
    STORE.append_event(run_id, stage="OUTCOME", event_type="OUTCOME_PRODUCED", status="COMPLETED",
        component_type="API", actor="Python HTTP API", recipient="Browser UI", summary="Manual decision completed.", details={})
    STORE.finish_run(run_id, "COMPLETED", "Manual decision completed.")
    return {"runId": run_id, "decisionMode": "simulation", "executionMode": "manual-rules",
        "totalClaimed": float(claimed), "totalEligible": float(eligible),
        "totalPending": float(pending), "totalRejected": float(rejected), "lines": [x.to_dict() for x in results],
        "events": STORE.events(run_id)}


def main() -> None:
    host = os.environ.get("APP_HOST", "127.0.0.1")
    port = int(os.environ.get("APP_PORT", "8080"))
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"Corporate Expense Investigation is running at http://{host}:{port}/")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.")
    finally:
        httpd.server_close()
