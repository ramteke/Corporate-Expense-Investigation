from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from time import perf_counter
from typing import Any, Callable
from uuid import uuid4


class ToolOutcome(StrEnum):
    SUCCESS = "SUCCESS"
    BUSINESS_REJECTION = "BUSINESS_REJECTION"
    TEMPORARY_FAILURE = "TEMPORARY_FAILURE"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"


TOOL_INPUT_SCHEMAS: dict[str, tuple[dict[str, type], set[str]]] = {
    "load_claim": ({}, set()),
    "policy_search": ({"lineRef": str, "question": str}, {"lineRef"}),
    "receipt_lookup": ({"lineRef": str}, {"lineRef"}),
    "approval_lookup": ({"lineRef": str}, {"lineRef"}),
    "prior_payment_lookup": ({"lineRef": str}, {"lineRef"}),
}
TOOL_DEFINITIONS = [
    {"name": "load_claim", "description": "Load the selected local demo claim", "arguments": {}},
    {"name": "policy_search", "description": "Search date-effective policy clauses using SQLite FTS5", "arguments": {"lineRef": "line-1", "question": "cap, evidence, exception"}},
    {"name": "receipt_lookup", "description": "Look up required receipt evidence", "arguments": {"lineRef": "line-1"}},
    {"name": "approval_lookup", "description": "Look up required exception approval", "arguments": {"lineRef": "line-1"}},
    {"name": "prior_payment_lookup", "description": "Check for a prior reimbursement", "arguments": {"lineRef": "line-1"}},
]


def authorize_tool(name: str, context: dict[str, Any] | None = None) -> bool:
    """Local allowlist/mode hook; it does not authenticate a user or provide RBAC."""
    decision_mode = (context or {}).get("decisionMode", "authoritative-demo")
    return name in TOOL_INPUT_SCHEMAS and decision_mode in {"authoritative-demo", "simulation"}


@dataclass(frozen=True)
class ToolEnvelope:
    outcome: ToolOutcome
    operation_id: str
    effect: str
    source: str
    observed_at: str
    data: Any = None
    error_code: str | None = None
    message: str | None = None
    retryable: bool = False
    retry_policy: str = "NONE"
    attempts: int = 1
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "operationId": self.operation_id,
            "effect": self.effect,
            "source": self.source,
            "observedAt": self.observed_at,
            "data": self.data,
            "error": ({"code": self.error_code, "message": self.message,
                       "retryable": self.retryable, "retryPolicy": self.retry_policy}
                      if self.error_code else None),
            "attempts": self.attempts,
            "durationMs": self.duration_ms,
        }


def validate_tool_arguments(name: str, arguments: Any) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be an object.")
    if name not in TOOL_INPUT_SCHEMAS:
        raise ValueError("Tool is not in the allowlist.")
    types, required = TOOL_INPUT_SCHEMAS[name]
    unknown = set(arguments) - set(types)
    if unknown:
        raise ValueError("Tool arguments contain unsupported fields.")
    if not required.issubset(arguments):
        raise ValueError("Required tool arguments are missing.")
    for key, value in arguments.items():
        if not isinstance(value, types[key]):
            raise ValueError(f"Tool argument '{key}' has an invalid type.")
        if key == "lineRef" and (not value.strip() or len(value) > 100):
            raise ValueError("Expense line reference is invalid.")
        if key == "question" and len(value) > 500:
            raise ValueError("Policy question is too long.")
    return arguments


def execute_tool(name: str, arguments: Any, action: Callable[[], Any], *,
                 source: str, operation_id: str | None = None, max_read_retries: int = 2,
                 authorization_context: dict[str, Any] | None = None) -> ToolEnvelope:
    """Validate, invoke, and classify one allowlisted tool operation."""
    operation = operation_id or str(uuid4())
    started = perf_counter()
    try:
        validate_tool_arguments(name, arguments)
    except (TypeError, ValueError) as error:
        return ToolEnvelope(ToolOutcome.BUSINESS_REJECTION, operation, "READ_ONLY", source,
                            datetime.now(timezone.utc).isoformat(), error_code="INVALID_TOOL_INPUT",
                            message=str(error), retryable=False, attempts=0)
    if not authorize_tool(name, authorization_context):
        return ToolEnvelope(ToolOutcome.BUSINESS_REJECTION, operation, "READ_ONLY", source,
                            datetime.now(timezone.utc).isoformat(), error_code="TOOL_NOT_AUTHORIZED",
                            message="The local authorization policy denied this tool operation.",
                            retryable=False, attempts=0)

    read_only = name in {"load_claim", "policy_search", "receipt_lookup", "approval_lookup", "prior_payment_lookup"}
    for attempt in range(1, (max_read_retries + 2) if read_only else 2):
        try:
            data = action()
            if (not hasattr(data, "visible_result") or not isinstance(data.visible_result, dict)
                    or not isinstance(getattr(data, "summary", None), str)
                    or not isinstance(getattr(data, "actor", None), str)
                    or not isinstance(getattr(data, "component_type", None), str)):
                raise TypeError("Tool returned an invalid result shape.")
            elapsed = int((perf_counter() - started) * 1000)
            return ToolEnvelope(ToolOutcome.SUCCESS, operation, "READ_ONLY", source,
                                datetime.now(timezone.utc).isoformat(), data=data,
                                attempts=attempt, duration_ms=elapsed)
        except (ValueError, KeyError) as error:
            elapsed = int((perf_counter() - started) * 1000)
            return ToolEnvelope(ToolOutcome.BUSINESS_REJECTION, operation, "READ_ONLY", source,
                                datetime.now(timezone.utc).isoformat(), error_code="BUSINESS_REJECTION",
                                message=str(error), attempts=attempt, duration_ms=elapsed)
        except Exception:
            # Validation errors are handled above; unexpected failures are retried only for reads.
            if read_only and attempt <= max_read_retries:
                continue
            elapsed = int((perf_counter() - started) * 1000)
            return ToolEnvelope(ToolOutcome.TEMPORARY_FAILURE, operation, "READ_ONLY", source,
                                datetime.now(timezone.utc).isoformat(), error_code="TOOL_FAILURE",
                                message="The evidence source could not complete the lookup.",
                                retryable=False, retry_policy="NONE", attempts=attempt, duration_ms=elapsed)
    raise AssertionError("Tool execution loop ended unexpectedly.")
