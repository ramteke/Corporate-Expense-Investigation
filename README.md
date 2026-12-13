# Corporate Expense Investigation

## Problem

Finance needs to determine, for every expense line, how much is **eligible for reimbursement**, how much is **pending evidence or approval**, and how much should be **rejected**. Each decision must be traceable to the policy version that applied on the expense date and to the evidence on file.

Given an employee's expense report, the system investigates the claim, applicable policy, receipts, approvals, and prior reimbursement records. It returns a recommendation with the eligible, pending, and rejected amounts, the reason for each outcome, policy clause and evidence references, and the next action Finance should take.

## Example decisions

| Claim | Expected decision |
|---|---|
| **Hotel spanning a policy change:** ₹7,000 for the night of 30 September and ₹8,500 for 1 October. The nightly cap changes from ₹6,000 to ₹7,500 on 1 October; required written director approval is missing. | **₹13,500 eligible, ₹2,000 pending.** Apply the cap separately to each night's charge. If the required approval is verified and covers the excess, move the ₹2,000 from pending to eligible. |
| **Meals:** ₹1,900 against a ₹1,500 daily cap. | **₹1,500 eligible, ₹400 rejected.** |
| **Taxi:** ₹1,200 with a missing receipt. | **₹1,200 pending.** Request the receipt. |
| **Airfare:** ₹12,000 already reimbursed. | **₹12,000 rejected.** Cite the earlier reimbursement record confirming the duplicate. |

## What we're building

The investigation agent gathers facts and evidence, chooses the next lookup based on what it learns, and explains the recommendation. **A policy rules engine applies the deterministic rules and calculates the amounts.** The model does not decide reimbursement amounts: it interprets the employee's note, coordinates evidence gathering, and explains the result returned by the rules engine.

For each line, the rules engine needs enough verified facts to answer three questions:

1. Does this expense qualify under the applicable policy?
2. How much does the policy cover?
3. Is evidence or approval still missing?

## Decision variables and evidence

| Group | Facts needed | Purpose |
|---|---|---|
| Claim and expense line | `claim_id`, `expense_id`, `employee_id`, `expense_type`, `claimed_amount`, `currency`, `expense_date` | Identify the expense, select applicable rules, and establish the amount to split. |
| Employee and trip | `employee_grade`, `destination`, `trip_id`, `trip_approval_status`, `business_purpose` | Determine applicable entitlements and travel restrictions. |
| Expense breakdown | Hotel date and charge **per night**, meal date and amount **per day**, and itemized charges where needed | Apply caps to the correct unit. Split stays across policy changes by night. |
| Applicable policy | `policy_id`, `version`, `clause_id`, `effective_from`, `effective_to`, scope and precedence | Select the policy in force on the expense date and resolve overlapping policies. |
| Rule terms | Reimbursable status, cap amount/currency/unit, required evidence, exception conditions, required approval authority | Calculate standard entitlement and determine whether an exception can apply. |
| Receipt evidence | `receipt_id`, status, merchant, date, amount, currency | Check documentation and match the receipt to the claim. |
| Approval and exception evidence | Exception request and reason, supporting evidence (such as a booking cancellation), `approval_status`, written approval reference, approver role, amount covered | Determine whether excess can be approved or remains pending. |
| Prior reimbursement | Prior claim/payment reference, matching invoice or transaction, `duplicate_status` | Detect and prevent duplicate payment. |
| Corporate card | Payment method, transaction ID, payer, transaction amount/currency, match status | Reconcile the claim to a card transaction when applicable. |
| Currency conversion | Source and reimbursement currencies, exchange rate, rate date and source | Compare claims with caps stated in another currency. |
| Shared limits | Amount already counted against the same daily or trip cap and contributing lines | Apply a shared cap, such as one meal limit across multiple receipts on the same day. |

Keep evidence states explicit—for example, `VERIFIED`, `MISSING`, `DENIED`, and `SOURCE_UNAVAILABLE`. An unavailable approval-service lookup leaves approval unresolved; it must not be treated as a denial or as proof of approval.

For the hotel example, the minimum decision inputs are each night's date and charge, the nightly cap applicable on each date, and the director approval status and scope. These yield ₹13,500 eligible and ₹2,000 pending while approval is missing.

## What the rules engine returns

For each expense line, return:

- Eligible, pending, and rejected amounts, which must add up to the claimed amount.
- Decision reason, policy ID/version and clause.
- Supporting evidence references and any unresolved evidence state.
- Follow-up needed from Finance, such as requesting a receipt or verifying written approval.

## Agentic AI components

This exercise builds on a model-assisted agent that calls tools and adds policy retrieval plus evidence-driven tool selection. The agent starts with a claim ID and the employee's note. Records live behind tools; the agent reads each result and chooses the next lookup. For example, a policy clause requiring written director approval prompts a lookup for the approval and its scope.

| Component | Role |
|---|---|
| Investigation agent and model | Interpret the note, choose the next evidence lookup, and explain the final recommendation. |
| Tool-calling runtime | Execute approved tools, return results to the model, and enforce run limits. |
| Evidence tools | Fetch claims, receipts, booking history, approvals, and prior reimbursements. |
| Policy retrieval (RAG| Filter policy versions by date and scope, then retrieve relevant clauses with citations. |
| Decision API and rules engine | Apply rules to verified facts and return reproducible amounts and rule references. |
| Evidence trace | Record tool calls and the sources supporting each finding. |

## Technology stack

| Technology | Role |
|---|---|
| Java + Spring Boot | Application API, investigation orchestration, and expense, evidence, and decision services. |
| Local Node.js model-access bridge | Runs OpenAI's Sign in with ChatGPT DevKit locally for browser sign-in, protected credentials, token refresh, account model discovery, and ChatGPT-plan requests. |
| Ollama | Local model provider, accessed through its HTTP API. |
| Jakarta Bean Validation | Validate structured request and response data, including dates, amounts, and evidence statuses. |
| SQLite + FTS5 | Store and search policy clauses locally, with date and scope filtering. |
| Drools | Keep reimbursement rules outside the model; apply them to verified facts and produce reproducible decisions. |

## Model access

The agent uses a provider-neutral model interface so its investigation workflow does not depend on one model host. The initial providers are:

| Provider | Authentication | Model selection |
|---|---|---|
| Ollama | Local Ollama server; no hosted account credential | Configure a model installed in Ollama. |
| ChatGPT plan | **Sign in with ChatGPT** in the system browser and approve ChatGPT plan usage | Fetch the models available to the signed-in account and let the user choose one. |

Provider and model are application settings, not hard-coded agent behavior. Keep provider-specific request and response handling behind the model interface. Do not require, read, or fall back to `OPENAI_API_KEY`; the ChatGPT plan provider uses the dedicated Sign in with ChatGPT OAuth flow, not API-key authentication.

For ChatGPT plan access, use OpenAI's [Sign in with ChatGPT DevKit](https://github.com/openai/sign-in-with-chatgpt-devkit) in a local Node.js process. Its local SDK owns browser sign-in, per-account profiles, protected local credential storage, token refresh, available-model discovery, and Responses requests. Keep credentials out of the Spring Boot service's logs and user interface. Show a clear connected account, selected model, and sign-out action in settings. Sign-out must remove the selected local credential profile; users can also revoke the app's access from ChatGPT settings.

Example configuration:

```toml
[model]
provider = "ollama" # or "chatgpt-plan"
model = "qwen3"

[providers.ollama]
base_url = "http://localhost:11434"
```

For `chatgpt-plan`, the model picker is populated from the active account rather than a static model list. Sign-in and model availability depend on account eligibility, user consent, and current plan limits. See OpenAI's [open-source sign-in guide](https://developers.openai.com/siwc/token-sharing-open-source) and [model and inference guide](https://developers.openai.com/siwc/models-and-inference).

## Architecture

```mermaid
flowchart TD
    F["Finance reviewer"] --> API["API: Spring Boot application endpoint"]
    API --> A["AGENT: investigation orchestrator"]
    A <-->|"prompt and tool requests / response"| I["MODEL ACCESS: provider interface"]
    I --> O["PROVIDER: Ollama"]
    I --> C["PROVIDER: ChatGPT plan via local Node.js DevKit"]
    O --> OM["Model served by Ollama"]
    C --> CM["Account-available ChatGPT model"]
    A <-->|"retrieve policy clauses"| RAG["RAG TOOL: policy retrieval"]
    RAG --> DB[("SQLite + FTS5 policy store")]
    A -->|"invoke evidence tools"| ET["TOOLS: receipts, approvals, bookings, prior payments"]
    ET <--> S["Spring Boot evidence APIs"]
    A -->|"invoke decision tool with verified facts"| DT["DECISION TOOL: API"]
    DT --> RE["RULES ENGINE: calculate amounts"]
    A --> T["Evidence trace and recommendation"]
```

## Request sequence

This sequence shows how one submitted claim moves through investigation. The agent may perform several evidence lookups; it sends only normalized facts to the rules engine for the monetary decision.

```mermaid
sequenceDiagram
    actor User as Finance user
    participant API as Spring Boot API
    participant Agent as Agent orchestrator
    participant Model as Selected model
    participant RAG as RAG policy tool
    participant Evidence as Evidence tools
    participant Decision as Decision tool API
    participant Rules as Rules engine

    User->>API: Submit claim ID and employee note
    API->>Agent: Start investigation
    Agent->>RAG: Retrieve policy versions by date and scope
    RAG-->>Agent: Applicable clauses and citations
    Agent->>Model: Request next action with available tools
    Model-->>Agent: Tool selection and arguments
    loop Until required evidence is gathered or unavailable
        Agent->>Evidence: Call selected evidence tool
        Evidence-->>Agent: Evidence result and explicit status
        Agent->>Model: Provide findings and request next action
        Model-->>Agent: Another tool selection or ready to decide
    end
    Agent->>Decision: Submit verified facts and policy references
    Decision->>Rules: Evaluate each expense line
    Rules-->>Decision: Eligible, pending, rejected amounts and rule references
    Decision-->>Agent: Structured decision result
    Agent->>Model: Explain the decision and remaining follow-up
    Model-->>Agent: Finance-facing explanation
    Agent->>API: Recommendation, evidence trace, and next actions
    API-->>User: Return decision with amounts and citations
```

## Investigation workflow

1. **Open the claim.** Receive the claim ID and employee note; fetch and validate the expense lines.
2. **Find the applicable policy.** Retrieve clauses by expense date, employee/trip scope, and policy precedence.
3. **Gather evidence.** Use the claim and policy requirements to choose lookups—for example, verify a cancellation and written approval for a hotel exception.
4. **Apply the rules.** Send structured, verified facts and applicable policy references to the rules engine; receive eligible, pending, and rejected amounts per line.
5. **Explain the recommendation.** Reconcile the amounts, cite policy clauses and evidence, and tell Finance what remains to be done.

The exercise succeeds when the agent finds the right evidence, adapts its next lookup to what it learns, and clearly explains the decision returned by the rules engine. Evaluate both the tool trace and the final amounts.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).