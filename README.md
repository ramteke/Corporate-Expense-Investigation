# Corporate Expense Investigation

## Introduction

**Corporate Expense Investigation** is an AI-assisted expense review application that turns a submitted claim into an explainable reimbursement recommendation. It addresses a practical Finance problem: determining what can be reimbursed, what needs more evidence, and what should be rejected when policy changes, missing receipts, exception approvals and duplicate payments affect the same claim. Each recommendation separates **eligible, pending and rejected amounts** and connects the result to the policy and evidence used.

The architecture separates **AI orchestration, policy retrieval and financial decision logic**. In model-assisted mode, ChatGPT or Ollama selects allowlisted investigation tools; SQLite FTS5 retrieves policies applicable to each expense category and date; deterministic Python rules calculate and reconcile the monetary outcome. A model-independent execution mode runs the same required checks without an LLM. This boundary keeps reimbursement calculations under application control while using AI to coordinate evidence gathering.

Built with **Python, SQLite and a browser-based interface**, the project demonstrates backend and AI-integration engineering through validated tool contracts, bounded read retries, idempotent submissions, versioned database migrations and replaceable evidence providers. A local **Model Context Protocol (MCP)** adapter exposes the investigation workflow to compatible clients, while an expandable, persisted event timeline makes actual component handoffs and failures inspectable.

The application is a runnable portfolio project using synthetic claims and evidence by default, with a configurable gateway adapter for external evidence sources. It produces recommendations, not payment instructions; live company integrations and production-scale validation are outside its demonstrated scope.

## User flow

The application presents investigation as a single-page review workflow. A reviewer can start from one of five examples, edit the claim facts, and inspect both the recommendation and the execution behind it.

1. **Prepare the claim.** Enter the expense category, date, amount and currency for each line, together with the employee's explanation. Hotel nights crossing a policy change are entered separately so each receives the correct date-effective cap.
2. **Choose the investigation mode.** Use model-assisted execution to let ChatGPT or Ollama select the next lookup, or deterministic execution to perform the same required checks without a model. Authoritative-demo mode uses the policy records and configured evidence provider; simulation mode enables explicitly non-authoritative form overrides.
3. **Calculate the recommendation.** Select **Calculate decision**. The workflow retrieves applicable policy, checks prior reimbursement and required receipt/approval evidence, then applies Python rules. Missing evidence can leave an amount pending; absent or conflicting policy prevents a final recommendation.
4. **Review the result and its trace.** Inspect line-level amounts, reasons, governing clauses and Finance follow-ups. Expand timeline events to see sanitized component handoffs and reopen earlier traces from recent workflow runs after refresh.

The result is a review recommendation, not an approval or payment. See the [reviewer walkthrough](./docs/reviewer-workflow.md) for the evidence states and decision stages.

## Technology stack and components

| Component | Technology | Responsibility |
|---|---|---|
| Browser UI | HTML, CSS and vanilla JavaScript | Editable claims, mode selection, model connection, recommendation details and expandable workflow history. No frontend framework. |
| HTTP backend | Python 3.11+ standard-library HTTP server | Validates submissions and exposes investigation, preferences, history and health endpoints in [server.py](./expense_investigation/server.py). |
| Investigation agent | Python orchestration | Builds model context, validates selected actions and prevents completion before required lookups finish. Deterministic mode uses the same tools and rules. |
| Tool contracts | Runtime argument schemas and a result envelope | Check allowed arguments and result shape; attach outcome, operation ID, source, attempts and duration. Transient read retries are handled here, not chosen by the model. |
| Claim/evidence providers | Python interfaces, demo fixtures and an optional HTTP adapter | Separate workflow logic from claim loading and receipt, approval and prior-payment sources. |
| Model access | ChatGPT bridge or Ollama HTTP API | Routes model-assisted action selection to the chosen provider. Non-secret provider/model preferences persist in SQLite. |
| Policy retrieval | SQLite FTS5 and effective-date filters | Returns applicable clauses, provenance and evidence status; detects conflicting reimbursement terms. |
| Reimbursement rules | Python `Decimal` | Calculate eligible, pending and rejected amounts with explicit line and claim reconciliation. |
| Persistence | SQLite with WAL and tracked migrations | Stores policies, incremental events, retained outcomes, idempotency records and the local notification outbox. |
| External tool interface | MCP over stdio JSON-RPC | Exposes the deterministic investigation workflow to compatible clients using the existing Python implementation. |
| Credential bridge | Electron OS-backed secure storage | Handles ChatGPT browser sign-in separately from Python; OAuth credentials are not stored in the workflow database. |

The main implementation boundaries are [orchestration](./expense_investigation/agent.py), [tool execution](./expense_investigation/contracts.py), [evidence adapters](./expense_investigation/evidence_providers.py), [decision rules](./expense_investigation/domain.py) and [persistence](./expense_investigation/storage.py).

### MCP operation tools

**External MCP tool:** `investigate_expense_claim` accepts claim facts and returns the deterministic recommendation with its event trace. The following are **internal Python operations**, not separately advertised MCP tools. Both browser execution modes share them:

| Operation | What it does | Role in the workflow |
|---|---|---|
| `load_claim` | Loads submitted lines or a seeded claim through the claim provider. | Establishes expense facts without deciding policy entitlement. |
| `policy_search` | Searches category/date-applicable policy and qualifies the evidence. | Establishes caps and requirements before evidence checks. |
| `receipt_lookup` | Reads the required receipt status from the selected evidence provider. | Distinguishes verified, missing, denied and source-unavailable evidence. |
| `approval_lookup` | Reads exception-approval status when the policy requires it for cap excess. | Determines whether the excess is supported, unresolved or denied. |
| `prior_payment_lookup` | Returns a prior-reimbursement match and reference where available. | Supplies the duplicate-payment check before recommendation. |

Evidence tools consume statuses; they do not inspect receipt images or authenticate an approver. The local provider uses synthetic fixtures, while the configurable gateway follows the [evidence contract](./docs/evidence-gateway.md).

## Architecture overview

The boundaries below keep provider connectivity, workflow control and monetary calculations separate. MCP is an alternative entry point for external clients; the browser workflow calls the Python registry directly.

```mermaid
flowchart TB
    UI[Browser UI] <--> API[Python HTTP API]
    API <--> Agent[Investigation orchestrator]
    Client[External MCP client] <--> MCP[Local MCP stdio adapter]
    MCP <--> Agent
    Agent <-->|Model-assisted action selection| Model[ChatGPT bridge or Ollama]
    Agent <--> Runner[Validated Python tool runner]
    Runner <--> Sources[Claim and evidence providers]
    Runner <--> RAG[Policy retrieval]
    Agent <--> Rules[Deterministic reimbursement rules]
    RAG --> DB[(SQLite policies, events and outcomes)]
    Agent --> DB
```

## Sequence diagram: expense investigation

**Submit a claim → check policy and evidence → calculate → review the result.** This is the same business flow in both model-assisted and deterministic modes.

```mermaid
sequenceDiagram
    actor Reviewer
    participant App as Expense app
    participant Sources as Policy and evidence
    participant Rules as Python rules
    Reviewer->>App: Submit expense claim
    App->>Sources: Find applicable policy and check evidence
    Sources-->>App: Policy, receipt, approval and prior-payment results
    alt Checks completed and policy is clear
        App->>Rules: Calculate using policy and evidence
        Rules-->>App: Eligible, pending and rejected amounts
        App-->>Reviewer: Show recommendation, reasons and follow-ups
    else Policy missing or conflicting, or lookup failed
        App-->>Reviewer: Explain what blocked the recommendation
    end
```

**Example:** a missing receipt for the INR 1,200 taxi claim produces **INR 1,200 pending**, not a rejected claim. A missing or conflicting policy blocks the recommendation. The expandable event timeline provides the technical execution details.

## Run locally

For the full ChatGPT-enabled experience, use **Windows PowerShell, Python 3.11+, Node.js and npm**. From the project directory, install the bridge dependencies once and launch:

```powershell
cd chatgpt-bridge
npm install
cd ..
.\start-local.ps1
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080). Choose **Continue with ChatGPT**, finish browser consent, select an account-available model, then run a prefilled example. The launcher starts the bridge in the background; **Ctrl+C** stops both processes.

For a first run without model setup, start only the Python server:

```powershell
python -m expense_investigation
```

Choose **Deterministic lookups (no model call)** before submitting. This path needs neither ChatGPT sign-in nor Electron. To use Ollama, start it with a downloaded model and select **Ollama (local)** in the page; `OLLAMA_BASE_URL` defaults to `http://127.0.0.1:11434`.

**Model connection and privacy:** ChatGPT sign-in authorizes provider access, not employee login. In model-assisted mode, the note and relevant claim/evidence observations are sent to the chosen provider. Credentials stay in the Electron secure store; non-secret preferences stay in SQLite. This is a loopback application with no employee authentication, RBAC or tenant isolation.

## Local MCP endpoint

The [MCP adapter](./expense_investigation/mcp_server.py) uses **stdio**, so there is no MCP HTTP URL or port. Configure a compatible client to launch this command from the repository root:

```powershell
python -m expense_investigation.mcp_server
```

The client initializes the connection, discovers `investigate_expense_claim`, and submits a claim. The adapter validates the request and runs deterministic execution through the existing agent and rules. Results include structured recommendation data and recorded events. See [MCP setup notes](./docs/mcp.md).

## Concepts 1: RAG (Retrieval-Augmented Generation)

### What is RAG?

Retrieval-Augmented Generation combines retrieved source material with a model request. In this project, the retriever finds policy clauses and the agent includes those observations in subsequent model context. The generated output is the next investigation action or evidence summary, not a model-authored monetary decision. Deterministic mode uses retrieval and rules without a generation step.

### Which model does Corporate Expense Investigation use for RAG?

The provider and model selected in the page supply model-assisted action selection. **SQLite FTS5 performs retrieval without an LLM**; no separate retrieval model is required. Retrieved facts can prompt an approval or receipt lookup, but model output cannot replace policy terms or calculate reimbursement amounts.

### How the policy retrieval flow works

1. **Scope the lookup.** Resolve the line's category and expense date; a hotel night is assessed under the policy in force on that night.
2. **Check applicable clauses.** Detect overlapping clauses that disagree on cap, currency, cap unit, eligibility, evidence requirements or approval authority.
3. **Retrieve evidence.** Search matching clauses with FTS5/BM25; use the category/date fallback when text search misses.
4. **Qualify the result.** Return `SUFFICIENT`, `INSUFFICIENT_EVIDENCE` or `CONTRADICTORY`, with clause IDs, versions, effective dates and text.
5. **Continue or stop.** Sufficient policy facts guide subsequent lookups and rules. Missing or conflicting policy stops the recommendation rather than asking the model to invent an answer.

For example, the same hotel claim can retrieve a September cap of INR 6,000 and an October cap of INR 7,500. The rules evaluate each night independently; a newer clause does not automatically apply to an older expense.

### What this implementation does not do

- Retrieval is lexical, not embeddings or vector similarity search.
- Conflict checks compare structured reimbursement terms; they do not interpret every possible contradiction in free text.
- The app displays retrieved clause references, but does not generate and validate a cited policy explanation.
- Seeded policies are demonstration data, not a live corporate policy service. Details are in the [RAG notes](./docs/rag.md).

## Corporate expense baseline (v1)

The baseline pairs date-effective policy records with synthetic evidence for five reproducible Finance scenarios. **Pending is not rejected:** missing or unavailable required evidence keeps the corresponding amount unresolved.

### Demo claim and evidence scenarios

| Seeded scenario | Eligible (INR) | Pending (INR) | Rejected (INR) | What it demonstrates |
|---|---:|---:|---:|---|
| Hotel stay across a policy change | 13,500 | 2,000 | 0 | Different caps by night; excess awaiting approval. |
| Meals above the daily cap | 1,500 | 0 | 400 | Rejection of excess with no applicable exception. |
| Taxi with a missing receipt | 0 | 1,200 | 0 | Missing evidence leaves the amount pending. |
| Airfare already reimbursed | 0 | 0 | 12,000 | A prior-payment match takes precedence over entitlement. |
| Hotel exception denied | 6,000 | 0 | 2,000 | Standard entitlement remains eligible; denied excess is rejected. |

These figures apply to the unmodified seeded examples. Claim facts remain editable; policy and evidence overrides are simulation-only. The demo expects separate hotel nights and daily meal totals rather than automatically splitting stays or aggregating receipts.

### Decision modes

Decision basis and execution are independent choices:

| Setting | Behavior |
|---|---|
| Authoritative demo | Apply local effective policy and the configured evidence provider. Ignore claim-supplied policy/evidence overrides. |
| Simulation | Apply explicit form overrides for experiments and label the result non-authoritative. |
| Model-assisted execution | Let ChatGPT or Ollama choose allowed actions, subject to required-lookup checks and a 20-turn limit. |
| Deterministic execution | Perform required lookups in Python without calling a model; use the same reimbursement rules. |

An optional HTTPS evidence gateway can replace demo receipt, approval and prior-payment sources. No organization endpoint is supplied; configuration and response contracts are in the [gateway notes](./docs/evidence-gateway.md).

### Workflow timeline

The timeline records **request → validation → agent/model → tool/RAG → rules → reconciliation → outcome** as those operations execute. Rows show sequence, timestamp, actor, recipient and status, with duration and attempts where recorded. Expand a row to inspect sanitized input/output metadata and operation IDs.

SQLite saves events incrementally, so recent-run history survives refresh. Reopening a run restores its trace; it is not automatic resumption of interrupted execution. Separately retained result payloads support idempotent replay. They default to 30-day retention (`EXPENSE_RESULT_RETENTION_DAYS`, 1–365); expired payloads are cleared during store initialization while event history remains.

## Expense workflow reliability

- **Deterministic financial decisions.** Python rules calculate the split and check `eligible + pending + rejected = claimed` for each line and the claim total.
- **Explicit failure semantics.** The runner separates invalid inputs/business rejections from temporary lookup failures; a successful lookup reporting a missing receipt is not an infrastructure failure.
- **Bounded recovery.** Transient read failures receive at most two retries after the initial attempt. A failed required lookup stops the run instead of letting the model repeat it indefinitely. Provider requests have configurable timeouts.
- **Repeatable submissions.** Identical requests using the same idempotency key replay the retained result; different payloads or an already-running operation return a conflict. This applies to recommendations, not payment execution.
- **Durable diagnostics.** WAL-enabled SQLite, tracked migrations and incrementally saved events preserve run history. Sensitive event details are shaped and redacted; retained business results are stored separately from diagnostics.
- **Local notification foundation.** Completion saves a deduplicated outbox record and a local demo delivery. A failure recorder supports three attempts with exponential backoff and terminal failure; no external dispatcher or employee messaging is configured.

The test suite covers seeded outcomes, authority/simulation isolation, deterministic execution, policy conflicts, contracts/retries, idempotent replay, redaction, retention, migrations, outbox state and an MCP subprocess round trip:

```powershell
python -m unittest discover -s tests -v
python -m compileall -q expense_investigation tests
node --check chatgpt-bridge/src/main.mjs
```

Tests use synthetic data, a test database and fake models; no sign-in or real gateway is needed. Live provider consent, company integration and production-load behavior require separate validation.

## What is MCP?

**Model Context Protocol (MCP)** gives compatible applications a standard way to discover tools, submit arguments and receive results. Here, it exposes expense investigation as a reusable operation without duplicating its decision logic. MCP carries requests; it does not decide policy entitlement or make the agent autonomous.

### Which component does what?

| Component | Its job |
|---|---|
| MCP client | Starts the local process, negotiates the connection and invokes the advertised investigation tool. |
| MCP adapter | Accepts JSON-RPC, validates the high-level claim request and invokes deterministic execution. |
| Investigation agent | Coordinates the required lookups and rule evaluation. The browser's model-assisted mode additionally asks the selected model for actions. |
| Tool runner and providers | Validate internal calls, apply the local allowlist/mode hook and read the configured sources. The hook is not user identity or RBAC. |
| Policy retriever | Finds applicable clauses and qualifies their evidence status. |
| Python rules | Calculate and reconcile the recommendation independently of model output. |

### Example: an expense investigation through MCP

A client requests investigation of the seeded INR 1,200 taxi claim. After initialization and `tools/list`, it calls `investigate_expense_claim` with the claim ID, employee note and line facts. The adapter selects deterministic execution; the agent retrieves the taxi policy and evidence, then the rules return the full amount as pending because the receipt fixture is missing.

**Request:** MCP client → stdio adapter → investigation agent → internal tools and rules.

**Response:** investigation result → stdio adapter → MCP client, as structured content and a JSON text block, including the recorded trace. The browser does not need this MCP transport to run the same investigation.

## Where the MCP server runs

| Entry point | Where it runs | Who connects |
|---|---|---|
| Browser application | Python HTTP server at `http://127.0.0.1:8080` by default. | Local browser; calls the internal Python workflow directly. |
| MCP adapter | Python child process launched with `python -m expense_investigation.mcp_server`. | External MCP-compatible client over stdin/stdout; no HTTP listener. |

The adapter is separate from the Electron credential bridge. MCP investigation uses deterministic mode and does not require ChatGPT sign-in.

### Why use MCP rather than call a function directly?

Direct Python calls remain appropriate inside this application. MCP adds a discoverable integration boundary so a compatible client can reuse the workflow without importing its modules or creating custom HTTP routes. Both paths share the same policy retrieval and reimbursement rules; transport choice does not change who controls the financial decision.
