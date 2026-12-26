# Optional evidence gateway contract

The default provider is `demo`. To opt into the adapter, configure:

- `EXPENSE_EVIDENCE_PROVIDER=gateway`
- `EXPENSE_EVIDENCE_GATEWAY_URL` (HTTPS except loopback development)
- `EXPENSE_EVIDENCE_GATEWAY_TOKEN` (sent as a Bearer token; keep it outside source control)
- `EXPENSE_EVIDENCE_TIMEOUT` (seconds, from 0.1 through 60; default 5)

The adapter POSTs JSON `{ "claimId": "…", "lineRef": "…" }` with `Accept: application/json` and `Content-Type: application/json` to:

| Path | Expected response |
|---|---|
| `/v1/receipts/status` | `{ "status": "VERIFIED" }`, with `MISSING`, `DENIED` or `SOURCE_UNAVAILABLE` also accepted |
| `/v1/approvals/status` | `{ "status": "VERIFIED" }`, with `MISSING`, `DENIED` or `SOURCE_UNAVAILABLE` also accepted |
| `/v1/prior-payments/lookup` | `{ "matched": false }` or `{ "matched": true, "reference": "…" }` |

Successful HTTP responses are shape-checked. HTTP 4xx is a non-retryable lookup rejection; transient/network/5xx failures are retried by the read-only tool runner, at most twice after the initial attempt. Responses are not treated as authenticated evidence merely because they conform to the schema. No real gateway URL or company integration is included.
