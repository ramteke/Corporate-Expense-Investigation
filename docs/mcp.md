# MCP stdio adapter

The optional MCP process exposes the expense workflow over newline-delimited JSON-RPC on stdio. It negotiates the 2025-11-25 protocol (and accepts 2024-11-05), implements initialization, `tools/list`, `tools/call` and `ping`, and exposes one deterministic tool: `investigate_expense_claim`.

The adapter imports and invokes the existing Python investigation agent. It is a separate transport boundary, not a second reimbursement implementation. It returns an MCP text content block and structured content for the completed recommendation.

Start from the repository root:

```powershell
python -m expense_investigation.mcp_server
```

Configure an MCP-compatible client to spawn that command. The adapter is local process I/O and has no HTTP listener or remote-user authorization. MCP tool access is not employee login, RBAC or tenant isolation. Claims use the configured demo/gateway data sources; the tool does not approve or pay expenses.

The stdio integration test sends `initialize`, `notifications/initialized`, `tools/list` and `tools/call`, then verifies the returned deterministic recommendation.
