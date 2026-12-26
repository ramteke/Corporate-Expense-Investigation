# Expense investigation reviewer workflow

This walkthrough describes the local recommendation demo. It does not describe a live expense system.

## 1. Establish the expense facts

Each line contains an expense ID, category, expense date, claimed amount and currency. Hotel nights are separate lines when they fall under different effective policy dates. The API validates the input before starting a run.

## 2. Retrieve the policy in force on the expense date

Policy retrieval filters by category and date. The returned clause carries its ID, version, effective dates and source text. The normal authoritative-demo path ignores cap and eligibility overrides submitted in the form.

## 3. Decide which evidence is required

The policy requirements determine whether receipt and exception-approval lookups are needed. A prior-payment lookup is part of each line investigation. In model-assisted mode, the model selects an available next tool; in deterministic mode, Python selects the next missing required lookup.

## 4. Interpret evidence states

Verified, missing, denied and source-unavailable are distinct evidence results. A missing receipt is not a tool failure; an unavailable evidence connector is not proof that a receipt is absent. The demo provider returns synthetic fixture statuses.

## 5. Check duplicate reimbursement

The demo prior-payment source can return a match and a synthetic reference. This does not query or reconcile with a live financial ledger.

## 6. Check an exception approval

When an effective policy requires an approval for an over-cap amount, the approval lookup returns its fixture or gateway status. The demo does not contact an approver or validate identity/signature.

## 7. Calculate the recommendation

The Python rule engine receives the applicable policy and evidence results. The model cannot set eligible, pending or rejected values.

## 8. Reconcile the totals

The engine verifies that eligible + pending + rejected equals the claimed amount for each line and for the overall claim. Conflicting or absent policy evidence stops the recommendation instead of choosing a clause silently.

## 9. Review and revisit the event trace

The expandable timeline is rendered from persisted execution events: request validation, model decisions (when enabled), tool/RAG calls, policy/evidence results, rules, reconciliation and outcome. Each row shows sequence, component handoff, status and timing/retry metadata where available. Details are sanitized before persistence. Recent runs can be reopened after a page refresh.

## Modes

- **Authoritative demo:** local policy records and configured evidence provider determine policy/evidence facts. This is not company-authoritative data.
- **Simulation:** explicit form policy and evidence fields override demo facts for experiments. Results are labeled non-authoritative.
- **Model-assisted:** the configured provider chooses the next allowlisted tool; completion checks and rules remain in Python.
- **Deterministic:** Python performs required lookups in a fixed order without a model request.
