from __future__ import annotations

import json
import sys
from typing import Any

from .server import AGENT, _validate_agent_request

SUPPORTED_PROTOCOLS = ("2025-11-25", "2024-11-05")
TOOL_NAME = "investigate_expense_claim"
TOOL_DEFINITION = {
    "name": TOOL_NAME,
    "title": "Investigate expense claim (local demo)",
    "description": (
        "Run a deterministic expense-policy and evidence investigation against the configured local/demo sources. "
        "This returns a recommendation only; it does not approve or pay a claim."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "claimId": {"type": "string", "minLength": 1, "maxLength": 100},
            "employeeNote": {"type": "string", "minLength": 1, "maxLength": 2000},
            "decisionMode": {"type": "string", "enum": ["authoritative-demo", "simulation"]},
            "claimInput": {
                "type": "object",
                "properties": {
                    "businessPurpose": {"type": "string", "maxLength": 500},
                    "lines": {"type": "array", "minItems": 1, "maxItems": 50, "items": {"type": "object"}},
                },
                "required": ["lines"],
            },
        },
        "required": ["claimId", "employeeNote", "claimInput"],
        "additionalProperties": False,
    },
}


class McpProtocolServer:
    def __init__(self) -> None:
        self.initialized = False
        self.ready = False

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    def handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return self._error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid JSON-RPC request.")
        method = message["method"]
        request_id = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            negotiated = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            self.initialized = True
            return {"jsonrpc": "2.0", "id": request_id, "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "corporate-expense-investigation", "version": "1.0.0"},
                "instructions": "Local demo expense investigation only. Results are recommendations, not approvals or payments.",
            }}
        if method == "notifications/initialized":
            self.ready = self.initialized
            return None
        if method == "ping" and self.initialized:
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        if not self.initialized or not self.ready:
            return self._error(request_id, -32002, "Initialize the MCP connection before tool requests.")
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": [TOOL_DEFINITION]}}
        if method == "tools/call":
            if not isinstance(params, dict) or params.get("name") != TOOL_NAME or not isinstance(params.get("arguments", {}), dict):
                return self._error(request_id, -32602, "Unknown tool or invalid arguments.")
            arguments = dict(params.get("arguments", {}))
            arguments["executionMode"] = "deterministic"
            arguments["provider"] = "deterministic"
            arguments["model"] = "none"
            try:
                result = AGENT.investigate(_validate_agent_request(arguments))
                text = json.dumps(result, ensure_ascii=False)
                return {"jsonrpc": "2.0", "id": request_id, "result": {
                    "content": [{"type": "text", "text": text}],
                    "structuredContent": result,
                    "isError": False,
                }}
            except Exception as error:
                return {"jsonrpc": "2.0", "id": request_id, "result": {
                    "content": [{"type": "text", "text": str(error)[:300]}],
                    "isError": True,
                }}
        if request_id is None:
            return None
        return self._error(request_id, -32601, "Method not found.")


def main() -> None:
    server = McpProtocolServer()
    print("Expense Investigation MCP stdio server started.", file=sys.stderr)
    for raw_line in sys.stdin:
        try:
            message = json.loads(raw_line)
        except json.JSONDecodeError:
            print(json.dumps(server._error(None, -32700, "Parse error.")), flush=True)
            continue
        response = server.handle(message)
        if response is not None:
            print(json.dumps(response, ensure_ascii=False, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
