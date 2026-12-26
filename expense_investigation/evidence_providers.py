from __future__ import annotations

import json
import math
import os
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .domain import EvidenceStatus


class EvidenceProvider(Protocol):
    provider_id: str

    def receipt_status(self, claim_id: str, line_ref: str) -> EvidenceStatus: ...

    def approval_status(self, claim_id: str, line_ref: str) -> EvidenceStatus: ...

    def prior_payment(self, claim_id: str, line_ref: str) -> str | None: ...


class DemoEvidenceProvider:
    provider_id = "demo"

    def __init__(self) -> None:
        self.receipts = {
            "DEMO-HOTEL-CHANGE:line-1": EvidenceStatus.VERIFIED,
            "DEMO-HOTEL-CHANGE:line-2": EvidenceStatus.VERIFIED,
            "DEMO-MEALS-CAP:line-1": EvidenceStatus.VERIFIED,
            "DEMO-TAXI-RECEIPT:line-1": EvidenceStatus.MISSING,
            "DEMO-AIRFARE-DUP:line-1": EvidenceStatus.VERIFIED,
            "DEMO-HOTEL-DENIED:line-1": EvidenceStatus.VERIFIED,
        }
        self.approvals = {
            "DEMO-HOTEL-CHANGE:line-1": EvidenceStatus.MISSING,
            "DEMO-HOTEL-CHANGE:line-2": EvidenceStatus.MISSING,
            "DEMO-HOTEL-DENIED:line-1": EvidenceStatus.DENIED,
        }
        self.payments = {"DEMO-AIRFARE-DUP:line-1": "DEMO-PAYMENT-2026-044"}

    def receipt_status(self, claim_id: str, line_ref: str) -> EvidenceStatus:
        return self.receipts.get(f"{claim_id}:{line_ref}", EvidenceStatus.SOURCE_UNAVAILABLE)

    def approval_status(self, claim_id: str, line_ref: str) -> EvidenceStatus:
        return self.approvals.get(f"{claim_id}:{line_ref}", EvidenceStatus.SOURCE_UNAVAILABLE)

    def prior_payment(self, claim_id: str, line_ref: str) -> str | None:
        return self.payments.get(f"{claim_id}:{line_ref}")


class EvidenceGatewayProvider:
    """Validated HTTP adapter; no company endpoint is configured by this project."""

    provider_id = "gateway"

    def __init__(self, base_url: str, token: str, timeout_seconds: float = 5.0) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}):
            raise ValueError("Evidence gateway must use HTTPS except on loopback development hosts.")
        if not parts.netloc or not token:
            raise ValueError("Evidence gateway URL and service token are required.")
        if parts.username or parts.password or not math.isfinite(timeout_seconds) or not 0.1 <= timeout_seconds <= 60:
            raise ValueError("Evidence gateway credentials and timeout configuration are invalid.")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_seconds = timeout_seconds

    def _request(self, path: str, claim_id: str, line_ref: str) -> dict[str, Any]:
        body = json.dumps({"claimId": claim_id, "lineRef": line_ref}).encode("utf-8")
        request = Request(self.base_url + path, data=body, method="POST", headers={
            "Accept": "application/json", "Content-Type": "application/json",
            "Authorization": f"Bearer {self.token}",
        })
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read(64_000).decode("utf-8"))
        except HTTPError as error:
            if 400 <= error.code < 500:
                raise ValueError(f"Evidence gateway rejected the lookup (HTTP {error.code}).") from None
            raise RuntimeError(f"Evidence gateway returned HTTP {error.code}.") from None
        except (URLError, TimeoutError, OSError, json.JSONDecodeError):
            raise RuntimeError("Evidence gateway request failed or returned invalid JSON.") from None
        if not isinstance(payload, dict):
            raise RuntimeError("Evidence gateway returned an invalid response shape.")
        return payload

    def receipt_status(self, claim_id: str, line_ref: str) -> EvidenceStatus:
        value = self._request("/v1/receipts/status", claim_id, line_ref).get("status")
        try:
            return EvidenceStatus(value)
        except ValueError:
            raise RuntimeError("Evidence gateway returned an invalid receipt status.") from None

    def approval_status(self, claim_id: str, line_ref: str) -> EvidenceStatus:
        value = self._request("/v1/approvals/status", claim_id, line_ref).get("status")
        try:
            return EvidenceStatus(value)
        except ValueError:
            raise RuntimeError("Evidence gateway returned an invalid approval status.") from None

    def prior_payment(self, claim_id: str, line_ref: str) -> str | None:
        payload = self._request("/v1/prior-payments/lookup", claim_id, line_ref)
        matched = payload.get("matched")
        reference = payload.get("reference")
        if not isinstance(matched, bool) or (matched and (not isinstance(reference, str) or not reference)):
            raise RuntimeError("Evidence gateway returned invalid prior-payment data.")
        return reference if matched else None


def configured_evidence_provider() -> EvidenceProvider:
    provider = os.environ.get("EXPENSE_EVIDENCE_PROVIDER", "demo").strip().lower()
    if provider == "demo":
        return DemoEvidenceProvider()
    if provider == "gateway":
        return EvidenceGatewayProvider(os.environ.get("EXPENSE_EVIDENCE_GATEWAY_URL", ""),
                                       os.environ.get("EXPENSE_EVIDENCE_GATEWAY_TOKEN", ""),
                                       float(os.environ.get("EXPENSE_EVIDENCE_TIMEOUT", "5")))
    raise ValueError("EXPENSE_EVIDENCE_PROVIDER must be 'demo' or 'gateway'.")
