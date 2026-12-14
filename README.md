# Corporate Expense Investigation

A local learning exercise for agent, model, RAG, and tool workflows, built around a concrete Finance task: investigating an employee's expense claim before recommending reimbursement. The POC starts with an editable claim, retrieves date-effective reimbursement policy clauses, obtains evidence statuses through demo tools, and uses deterministic Python rules to calculate eligible, pending, and rejected amounts. An ordered event history shows the actual component handoffs behind that recommendation.

## The problem Finance is solving

An expense report tells Finance what an employee wants to claim. It does not, by itself, establish what the company should reimburse. The claimed amount must be considered alongside the expense category, the date it was incurred, the policy that applied on that date, the receipt evidence, any required exception approval, and whether the same expense was already reimbursed.

The outcome is not always a simple yes or no. A single expense can contain both an amount that qualifies now and an amount that cannot yet be decided. Finance needs to distinguish:

| Decision bucket | Meaning in this POC | Example |
|---|---|---|
| **Eligible** | The supplied policy and evidence facts support reimbursement now. | The portion of a documented hotel expense within the applicable nightly cap. |
| **Pending** | Required evidence is missing or its source is unavailable; the amount remains unresolved. | A taxi fare without a receipt, or hotel cap excess awaiting written approval. |
| **Rejected** | The supplied facts establish that the amount should not be reimbursed. | A confirmed duplicate payment, a non-reimbursable expense, or excess with a denied exception. |

**Pending is not rejected.** Missing evidence does not establish that an expense is invalid. Likewise, an unavailable evidence source is neither proof of approval nor proof of denial. These distinctions determine both the amount split and Finance's next action.

The investigation must also be explainable: which expense was assessed, which policy applied, what evidence state was used, why the amount falls into each bucket, and what remains to be resolved. The monetary split must reconcile to the claimed amount rather than leave an unexplained remainder.

## What a reviewer does manually—and what this POC automates

The stages below describe the manual investigation being represented in this exercise. Each stage has a corresponding implemented step. Claim and evidence tools operate on submitted facts or synthetic fixtures; they are not connected to company systems and do not independently authenticate documents.

### 1. Open the claim and establish the expense facts

A reviewer begins by reading the expense report and the employee's explanation. They establish the category, amount, currency, and expense date for each line. Business purpose and the employee note provide context, but a statement such as “approval is pending” is not itself a verified approval record.

The reviewer also needs the correct unit of expense. A hotel stay crossing a policy change cannot be treated as one undated total: each night needs its own date and charge. Similarly, this exercise expects a daily meal total where a daily cap applies, rather than assuming every receipt receives a fresh daily allowance.

**In the POC:** the user selects a prefilled example and can edit the visible fields before submission. The server validates the request and the agent calls `load_claim` to obtain the submitted lines as a tool observation. The examples already provide separate hotel nights and daily meal totals. The POC does not automatically break down a stay or combine multiple meal receipts into a shared daily total.

### 2. Find the reimbursement policy that applied on the expense date

A reviewer looks for the policy covering the expense category and checks its effective dates. The relevant date is when the expense was incurred, not simply when Finance reviews the report. Using the newest policy for every line can produce an incorrect decision for older expenses or a stay spanning a policy change.

For example, a hotel expense on 30 September may have a ₹6,000 nightly cap, while the following night's expense has a ₹7,500 cap. Both nights belong to the same claim, but their applicable policy versions differ.

**In the POC:** the model can select `policy_search`. Python retrieves policy clauses using SQLite FTS5 text search with expense-category and effective-date filters. The returned policy includes clause text, policy ID, version, effective dates, cap terms, and evidence requirements. “Hotel” selects reimbursement clauses for the Hotel expense category; it does not search for hotel properties or booking availability.

The form also exposes policy facts for experimentation. Currently, entered cap and eligibility/evidence-requirement fields override corresponding retrieved fields before decision-making; the original retrieved clause text is not rewritten. Keep those values consistent with the policy when reproducing the example decisions. This is a learning feature, not a mechanism for authorizing a policy change.

### 3. Read the policy requirements and decide what to check next

Once a reviewer has the policy, they identify the facts needed to apply it. Does the category qualify? Is a receipt required? Is there a cap? If the amount exceeds it, is an exception possible, and does the policy require written approval? These requirements guide the next lookup rather than every expense following an identical evidence checklist.

For instance, a hotel clause requiring director approval for cap excess creates a reason to check approval. A taxi clause requiring a receipt creates a reason to check the receipt state. Finance should not treat the employee's explanation as a substitute for those checks.

**In the POC:** retrieved clauses and earlier tool results are included in the next model prompt. The model generates one next action, such as `receipt_lookup` or `approval_lookup`. The Python runtime validates that choice against an allowlist and executes the tool. It also computes a list of required lookups still outstanding and rejects premature finish attempts. The agent is therefore guided by explicit completion checks as well as model-selected actions.

### 4. Check receipt evidence

A reviewer checks whether the required receipt evidence has been verified, is missing, has been denied, or cannot currently be obtained from its source. These states have different consequences. When a receipt is required but missing, Finance cannot treat the expense as fully supported merely because its amount is below the policy cap.

**In the POC:** `receipt_lookup` returns the supplied or demo receipt status. The rules leave the full amount pending when the required receipt is missing or its source is unavailable, and reject it when required receipt evidence is denied. This step consumes an evidence status; it does not read receipt images, extract invoice data, or perform an authenticity check.

### 5. Check whether the expense was already reimbursed

A reviewer checks prior reimbursement information before recommending another payment. An otherwise eligible category with a verified receipt can still be a duplicate. Once a prior reimbursement is confirmed, paying the same expense again is not justified by its policy entitlement.

**In the POC:** `prior_payment_lookup` returns a match/no-match result from the submitted duplicate flag or a synthetic prior-payment fixture. The rules reject a confirmed duplicate in full, and the decision includes the available prior-payment reference. The POC represents the result of this check; it does not match invoices against a live payment ledger.

### 6. Check approval for an exception above the cap

When a documented expense exceeds a cap and the applicable policy permits an approved exception, the reviewer checks the required approval evidence. A missing approval is different from a denied request. The standard entitlement can remain eligible even when the excess is unresolved.

For the ₹7,000 hotel night under a ₹6,000 cap, missing written approval leaves ₹6,000 eligible and ₹1,000 pending, assuming the other evidence checks pass. If the required exception approval is verified, the excess can become eligible. If it is denied, the excess is rejected. If no exception applies under the supplied policy terms, the excess is rejected without waiting for approval.

**In the POC:** `approval_lookup` returns the submitted or fixture approval status. Policy retrieval identifies the required authority, and the rules apply the status to the cap excess. The simplified decision assumes verified approval covers the excess; it does not independently validate an approver's identity, signature, or a partial approved amount. It also does not request approval from a person.

### 7. Calculate the line-level reimbursement split

The reviewer combines the policy and evidence findings to determine the amounts. The order matters: a confirmed duplicate is rejected; a non-reimbursable category is rejected; required receipt evidence must be resolved; then the cap and any exception approval determine the covered amount and excess.

**In the POC:** deterministic Python rules own this calculation. The model chooses investigation actions, but it cannot set reimbursement amounts. For the sample scenarios, the rules produce:

| Expense facts | Eligible | Pending | Rejected |
|---|---|---|---|
| ₹7,000 hotel night on 30 September; ₹6,000 cap; receipt verified; no duplicate; written approval missing | ₹6,000 | ₹1,000 | ₹0 |
| ₹8,500 hotel night on 1 October; ₹7,500 cap; receipt verified; no duplicate; written approval missing | ₹7,500 | ₹1,000 | ₹0 |
| ₹1,900 daily meal total; ₹1,500 cap; receipt verified; no duplicate; no excess exception | ₹1,500 | ₹0 | ₹400 |
| ₹1,200 taxi fare; receipt required but missing; no duplicate | ₹0 | ₹1,200 | ₹0 |
| ₹12,000 airfare with a confirmed prior reimbursement | ₹0 | ₹0 | ₹12,000 |

The two hotel nights therefore total **₹13,500 eligible and ₹2,000 pending**. Each night was assessed using its own date-effective cap, not one cap applied to the entire stay.

### 8. Reconcile the claim and prepare the recommendation

A reviewer checks that no amount has disappeared or been counted twice. For every line, and for the claim as a whole:

```text
Eligible + Pending + Rejected = Claimed amount
```

They then record the reason, governing clause, evidence used, and follow-up. For a missing taxi receipt, the next action is to obtain and verify the receipt. For missing hotel exception approval, the next action is to verify written approval. The pending amount stays unresolved until the evidence state changes.

**In the POC:** the rules check line reconciliation and the agent checks aggregate totals. The browser displays the amount split, rule-generated reason and follow-up, policy version/clause, and evidence references. The model may generate an evidence-gathering summary, but the app does not ask it to write the final monetary decision. Follow-up is displayed as a recommendation; the app does not contact the employee or approver. The user can update evidence fields and submit a new investigation run.

### 9. Keep an investigation trail that can be revisited

A reviewer needs to reconstruct how the recommendation was reached: what was checked, which policy was retrieved, which evidence result returned, and where the process failed or required another attempt. The final totals alone do not explain those steps.

**In the POC:** actual request, agent/model, tool, RAG, rules, validation, retry, and outcome events are recorded in order with timestamps and component handoffs. Expandable details show sanitized sent/received information. SQLite persists the event history so prior timelines can be reopened after refresh. History intentionally omits notes, identifiers, and raw claimed amounts; it is not a complete stored copy of the claim or all provider payloads.

### What this exercise automates

The automated path is **submitted claim → policy retrieval → agent-selected evidence lookups → rules-based amount split → reconciliation → recommendation and trace**. The evidence sources are local fixtures or user-entered statuses, and the result is a recommendation for Finance, not a payment instruction. The walkthrough above describes those implemented stages only; it does not imply document verification, real company-system connectivity, or payment execution.

## What happens in an agent run

1. The browser sends a selected demo claim, employee note, provider, and model to the local Python server.
2. The agent asks the selected model for its next action, validates the response against an allowlist, and calls only the chosen local tool.
3. Claim, receipt, approval, and prior-payment tools return synthetic fixture data. Policy search uses SQLite FTS5, filtered by expense type and the expense date.
4. The agent repeats model/tool turns until required lookups are complete. It cannot decide reimbursement amounts.
5. The Python rules calculate the split. The server checks that the amounts reconcile and returns the result with a persisted event timeline.

The visible input form is prefilled from one of five examples and remains editable. Submitting it starts the full agent workflow; the agent loads those submitted facts through the claim tool, checks evidence through tools, retrieves the matching policy with RAG, and then invokes the deterministic Python rules.

## How RAG Works

**RAG means Retrieval-Augmented Generation.** It is a pattern used by the agent, not a separate agent. This POC implements retrieval with custom Python code and SQLite FTS5 keyword search; it does not use embeddings or a vector database. A database query alone is only the retrieval part. RAG also includes adding the retrieved information to a model request and generating a response using that context.

Follow one hotel expense through the workflow. The model actions below illustrate a possible run; their order can vary.

### Starting point: the submitted expense

Select the hotel policy-change example and consider its first line:

| Field | Value |
|---|---|
| Expense ID | `HOTEL-SEP30` |
| Expense category | `Hotel` |
| Expense date | `2026-09-30` |
| Claimed amount | ₹7,000 |
| Receipt status | Verified |
| Written approval status | Missing |

**Hotel is an expense category, not the name of a hotel to book.** The claim-loading tool returns the submitted expense facts to the agent. The policy database contains reimbursement clauses, not hotel properties or booking availability.

### R — Retrieve the applicable reimbursement policy

The model can request the policy-search tool:

```json
{
  "action": "call_tool",
  "tool": "policy_search",
  "arguments": {
    "lineRef": "HOTEL-SEP30",
    "question": "hotel cap and required evidence"
  }
}
```

The agent resolves the line reference to its category and expense date, then calls the retrieval component with:

```text
category     = Hotel
expense_date = 2026-09-30
question     = hotel cap and required evidence
```

The retrieval code searches policy text and filters results to the Hotel category and policies effective on 30 September. It ranks text matches with SQLite FTS5 BM25 and returns up to five clauses. If text search finds no match, it falls back to category/date filtering.

The matching seeded policy contains:

```text
Policy clause: TRAVEL-HOTEL-2026-09
Policy version: 2026.09
Nightly cap: ₹6,000
Receipt required: Yes
Approval for excess: Written director approval
```

Cap and approval requirements appear because they are contents of the retrieved policy record. The ₹7,500 policy starting on 1 October is excluded because it was not effective on this expense date. This answers “Which reimbursement policy applies?”—not “Which hotels can I book?”

Code: [PolicyRAG.retrieve](./expense_investigation/rag.py) executes the search; [ExpenseInvestigator](./expense_investigation/agent.py) calls it when the model selects `policy_search`. The sample policy records are defined in [storage.py](./expense_investigation/storage.py).

### A — Augment the next model request with that policy

The retrieved policy initially exists as Python data; the model has not seen that tool result yet. The agent appends it to `state.observations`, then includes those observations in its next model request.

Here is a shortened, readable representation of the augmented request, not the exact serialized payload:

```text
Employee note:
  Written director approval is pending.

Previous tool results:
  load_claim:
    Expense ID: HOTEL-SEP30
    Category: Hotel
    Expense date: 2026-09-30
    Claimed amount: ₹7,000

  policy_search:
    Applicable clause: TRAVEL-HOTEL-2026-09
    Cap: ₹6,000 per night
    Receipt required: Yes
    Excess requires written director approval

Required lookups remaining:
  Receipt lookup
  Approval lookup
  Prior-payment lookup

Available tools:
  load_claim, policy_search, receipt_lookup,
  approval_lookup, prior_payment_lookup

Instruction:
  Choose one next action. Do not calculate reimbursement amounts.
```

**Augmentation means the expense information is now accompanied by the retrieved policy in the prompt.** There is no model training or model-weight update. Python adds relevant information to this particular model request.

Code: in [agent.py](./expense_investigation/agent.py), `_record_tool_result` appends the result to observations, and `investigate` serializes those observations into the next prompt.

### G — Generate a response using the augmented request

With the expense and applicable policy in context, the model can generate:

```json
{
  "action": "call_tool",
  "tool": "approval_lookup",
  "arguments": {
    "lineRef": "HOTEL-SEP30"
  }
}
```

**This JSON action is the generated output.** It requests evidence relevant to the retrieved policy. The runtime also supplies a required-lookups list, so the model is explicitly guided rather than independently discovering every requirement. The runtime validates the action and executes the tool; the model itself does not execute Python or query SQLite.

Code: `investigate` in [agent.py](./expense_investigation/agent.py) calls `self.models.respond(...)`, parses the generated action, and dispatches it through the tool allowlist.

### Continue from the generated action to the decision

The approval tool returns `MISSING`. That tool result is added to the next model request too. Receipt and prior-payment checks must also complete before the agent accepts a `finish` action.

Assuming the receipt is verified and no prior reimbursement is found, the deterministic Python rules then calculate:

| Eligible | Pending | Rejected |
|---|---|---|
| ₹6,000 | ₹1,000 awaiting written approval | ₹0 |

In this POC, **the model generates investigation actions and an evidence-gathering summary, not the reimbursement amounts or a final Finance narrative**. The Python rules calculate the monetary split.

**Current POC behavior:** editable form policy fields override corresponding retrieved policy fields before they reach the model and rules. This example assumes the form cap remains ₹6,000, matching the retrieved policy. The policy text itself is not rewritten by those overrides.

In one sentence: **retrieve the hotel reimbursement policy → add it to the expense context sent to the model → let the model generate its next investigation action.**

## Components

| Component | What it does |
|---|---|
| Browser UI | Selects a sample, provider, and account-available model; shows decisions and persisted workflow events. |
| Python HTTP server (`http.server`) | Serves the UI and JSON endpoints. No web framework is required. |
| Investigation agent | Builds model context, validates one action at a time, enforces the tool allowlist, and retries incomplete/invalid turns. |
| Model access abstraction | Routes model requests to the configured ChatGPT-plan or Ollama provider. No OpenAI API key is used. |
| Demo tools | Load sample claims and synthetic receipt, approval, and payment evidence. No company systems are connected. |
| Policy RAG | SQLite FTS5 text retrieval with category and effective-date filters. |
| Python reimbursement rules | Deterministically calculate amounts from retrieved policy/evidence facts; model output never controls money. |
| SQLite workflow store | Persists policy fixtures and sanitized run/event history in `data/investigation-history.db`. |
| Electron ChatGPT bridge | Handles supported browser sign-in, encrypted local credentials, refresh, model discovery, and ChatGPT-plan model requests. |

## Technology

- Python 3.11+ standard library for the HTTP server, SQLite, model-provider HTTP calls, and decision rules.
- SQLite with FTS5 for local policy retrieval and event history.
- Electron and Node.js for the separate ChatGPT sign-in bridge.
- Optional Ollama installation for local model access.

There is no Java, Spring Boot, Maven, or Java rules engine in this version.

## Model access and data handling

ChatGPT plan access is the default provider. The app uses the existing Electron bridge for browser sign-in and account-available models; GPT-6 Luna is preferred when the account exposes it, otherwise the first available model is selected. ChatGPT availability depends on account eligibility, consent, workspace policy, and usage limits. Sign out removes the local encrypted credentials; revoke authorization in ChatGPT settings as well if desired.

The bridge keeps OAuth credentials in Electron OS-backed secure storage. The Python app receives only a temporary random local bridge token from the launcher; it does not read or store ChatGPT credentials. No `OPENAI_API_KEY` is required or used. Ollama can be selected instead and is configured through `OLLAMA_BASE_URL` (default `http://127.0.0.1:11434`). Set `MODEL_PROVIDER=ollama` to make it the default.

When an agent run uses a model, the employee note and relevant tool observations are sent to the selected provider. Workflow history stores only event metadata and sanitized details; it does not store prompts, notes, employee identifiers, or claimed amounts. Sample claim and evidence records are synthetic fixtures.

## Requirements

- Windows PowerShell
- Python 3.11 or later
- Node.js and npm (only needed for ChatGPT sign-in; install once with `cd chatgpt-bridge; npm install`)
- For the Ollama provider: Ollama running locally with at least one model downloaded

## Run the app

From the project directory in PowerShell:

```powershell
.\start-local.ps1
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080). The ChatGPT bridge starts in the background and Python serves the app in the current terminal. Press **Ctrl+C** to stop both. No Java or Maven setup is needed.

If using ChatGPT plan access for the first time, select **Continue with ChatGPT**, finish sign-in in the opened browser window, and choose an available model. Then choose one of the five examples, edit any form values, and click **Calculate decision** to run the full agent workflow. The default provider is ChatGPT plan and the preferred default model is GPT-6 Luna.

To run Python without the PowerShell launcher, set a random `CHATGPT_BRIDGE_TOKEN`, start the bridge yourself, and run `python -m expense_investigation`. The launcher handles these steps for normal use.

## Demo claims

1. Hotel across a policy change: ₹13,500 eligible, ₹2,000 pending.
2. Meals above the daily cap: ₹1,500 eligible, ₹400 rejected.
3. Taxi with missing receipt: ₹1,200 pending.
4. Airfare already reimbursed: ₹12,000 rejected as duplicate.
5. Hotel cap excess with denied approval: ₹6,000 eligible, ₹2,000 rejected.

## Event timeline

Each run stores an ordered timeline of actual request, validation, agent/model handoff, tool/RAG invocation and result, rule evaluation, reconciliation, and outcome events. Events identify the component, actor, recipient, status, and timestamp. Expand an event to inspect safe metadata. Failed provider requests and tool calls are distinguishable from completed steps. Recent runs load from SQLite after refresh.

## Checks

Run the built-in Python tests and syntax checks:

```powershell
python -m unittest discover -s tests -v
python -m compileall -q expense_investigation tests
node --check chatgpt-bridge/src/main.mjs
```

The tests use scripted fake model responses; they do not require sign-in or make external model requests.
