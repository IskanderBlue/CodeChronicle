"""Stdio Model Context Protocol (MCP) server for CodeChronicle."""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from codechronicle_mcp.client import CodeChronicleClient, CodeChronicleError

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "codechronicle-mcp", "version": "0.1.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_code",
        "description": (
            "Search historical Ontario/Canadian Building Code provisions by "
            "natural-language query and optional as-of date (YYYY-MM-DD)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural-language building code query."},
                "date": {"type": "string", "description": "Optional as-of date (YYYY-MM-DD)."},
                "province": {"type": "string", "description": "Optional province code (e.g. ON)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_provision",
        "description": (
            "Fetch the full text, tables, and transition rules for one provision "
            "as it read on a date or at a specific version number."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "edition": {"type": "string", "description": "Edition key, e.g. OBC_2006."},
                "id": {"type": "string", "description": "Provision number, e.g. 3.2.6.4."},
                "division": {"type": "string", "description": "Division letter (A, B, C) or empty."},
                "on": {"type": "string", "description": "As-of date (YYYY-MM-DD). Omit if version is set."},
                "version": {"type": "integer", "description": "Exact version number. Omit if on is set."},
            },
            "required": ["edition", "id"],
        },
    },
    {
        "name": "compare_versions",
        "description": (
            "Compare two provision versions by permalink reference "
            "(e.g. OBC_2006/B/3.2.6.8./v0 vs OBC_2006/B/3.2.6.4./v1)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "a": {"type": "string", "description": "First version reference."},
                "b": {"type": "string", "description": "Second version reference."},
                "force_redline": {
                    "type": "boolean",
                    "description": "Draw a redline even if similarity is below the redline floor.",
                },
            },
            "required": ["a", "b"],
        },
    },
    {
        "name": "check_permit",
        "description": (
            "Evaluate transition rules for a provision version to determine whether "
            "an earlier Building Code text governs a specific permit."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "version_ref": {"type": "string", "description": "Version reference, e.g. OBC_2006/B/3.2.6.4./v1."},
                "permit_kind": {
                    "type": "string",
                    "enum": ["building", "demolition", "plumbing"],
                    "description": "Kind of permit (default: building).",
                },
                "applied_on": {"type": "string", "description": "Permit application date (YYYY-MM-DD)."},
                "issued_on": {"type": "string", "description": "Permit issue date (YYYY-MM-DD)."},
                "answers": {
                    "type": "object",
                    "description": "Optional step answers, e.g. {\"start:6\": true}.",
                },
                "facts": {"type": "string", "description": "Optional compact permit facts string."},
            },
            "required": ["version_ref"],
        },
    },
]


class MCPServer:
    """JSON-RPC 2.0 stdio server implementing the MCP tool surface."""

    def __init__(self, client: CodeChronicleClient) -> None:
        self.client = client

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "search_code":
            return self.client.search(
                query=str(arguments["query"]),
                on_date=arguments.get("date"),
                province=arguments.get("province"),
            )
        if name == "get_provision":
            return self.client.get_provision(
                edition=str(arguments["edition"]),
                provision_id=str(arguments["id"]),
                division=str(arguments.get("division", "")),
                on_date=arguments.get("on"),
                version=arguments.get("version"),
            )
        if name == "compare_versions":
            return self.client.compare_versions(
                a=str(arguments["a"]),
                b=str(arguments["b"]),
                force_redline=bool(arguments.get("force_redline", False)),
            )
        if name == "check_permit":
            return self.client.check_permit(
                version_ref=str(arguments["version_ref"]),
                permit_kind=str(arguments.get("permit_kind", "building")),
                applied_on=arguments.get("applied_on"),
                issued_on=arguments.get("issued_on"),
                answers=arguments.get("answers"),
                facts=str(arguments.get("facts", "")),
            )
        raise CodeChronicleError(f"Unknown tool: {name}")

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC message and return a response, or ``None`` for notifications."""
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}

        if method == "notifications/initialized":
            return None

        if method == "ping":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {},
            }

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            }

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"tools": TOOLS},
            }

        if method == "tools/call":
            tool_name = str(params.get("name", ""))
            arguments = params.get("arguments") or {}
            try:
                payload = self._call_tool(tool_name, arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(payload, indent=2)}
                        ],
                        "isError": False,
                    },
                }
            except (CodeChronicleError, KeyError, ValueError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                }

        if msg_id is None:
            return None

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve(self, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
        """Read newline-delimited JSON-RPC messages from ``stdin`` and write replies."""
        for line in stdin:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                message = json.loads(stripped)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                stdout.write(json.dumps(err) + "\n")
                stdout.flush()
                continue
            response = self.handle_message(message)
            if response is not None:
                stdout.write(json.dumps(response) + "\n")
                stdout.flush()


def main() -> None:
    """CLI entry point for ``codechronicle-mcp``."""
    client = CodeChronicleClient()
    MCPServer(client).serve()


if __name__ == "__main__":
    main()
