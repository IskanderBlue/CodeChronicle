"""Unit tests for codechronicle-mcp with mocked HTTP responses."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

# Allow running directly from the monorepo without an editable install.
SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from codechronicle_mcp.client import (  # noqa: E402
    DEFAULT_BASE_URL,
    CodeChronicleClient,
    CodeChronicleError,
)
from codechronicle_mcp.server import MCPServer  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class TestCodeChronicleClient:
    def test_requires_api_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("CODECHRONICLE_API_KEY", raising=False)
        with pytest.raises(CodeChronicleError, match="CODECHRONICLE_API_KEY"):
            CodeChronicleClient()

    def test_defaults_base_url_and_strips_trailing_slash(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CODECHRONICLE_API_KEY", "cc_test_123")
        monkeypatch.delenv("CODECHRONICLE_BASE_URL", raising=False)
        client = CodeChronicleClient()
        assert client.base_url == DEFAULT_BASE_URL

        custom = CodeChronicleClient(api_key="cc_test_123", base_url="http://localhost:8000/")
        assert custom.base_url == "http://localhost:8000"

    def test_wraps_all_four_endpoints(self) -> None:
        client = CodeChronicleClient(api_key="cc_live_key", base_url="https://example.test")
        recorded: list[tuple[str, str, dict[str, Any] | None, str | None]] = []

        def fake_urlopen(req: Any, timeout: float = 0.0) -> _FakeResponse:
            body = json.loads(req.data.decode("utf-8")) if req.data else None
            recorded.append((req.get_method(), req.full_url, body, req.get_header("Authorization")))
            return _FakeResponse({"success": True, "ok": True})

        with patch("codechronicle_mcp.client.urlopen", side_effect=fake_urlopen):
            client.search("guard height", on_date="2010-05-15", province="ON")
            client.get_provision("OBC_2006", "3.2.6.4.", division="B", version=1)
            client.compare_versions("OBC_2006/B/3.2.6.8./v0", "OBC_2006/B/3.2.6.4./v1")
            client.check_permit(
                "OBC_2006/B/3.2.6.4./v1",
                applied_on="2010-03-10",
                issued_on="2010-05-15",
                answers={"start:6": True},
            )

        assert len(recorded) == 4
        assert all(auth == "Bearer cc_live_key" for _, _, _, auth in recorded)

        assert recorded[0][0] == "POST"
        assert recorded[0][1] == "https://example.test/api/search"
        assert recorded[0][2] == {"query": "guard height", "date": "2010-05-15", "province": "ON"}

        assert recorded[1][0] == "GET"
        assert "/api/provision?" in recorded[1][1]
        assert "edition=OBC_2006" in recorded[1][1]
        assert "version=1" in recorded[1][1]

        assert recorded[2][0] == "GET"
        assert "/api/compare?" in recorded[2][1]

        assert recorded[3][0] == "POST"
        assert recorded[3][1] == "https://example.test/api/permit-check"
        assert recorded[3][2] == {
            "version_ref": "OBC_2006/B/3.2.6.4./v1",
            "permit_kind": "building",
            "applied_on": "2010-03-10",
            "issued_on": "2010-05-15",
            "answers": {"start:6": True},
        }

    def test_surfaces_http_error_message(self) -> None:
        client = CodeChronicleClient(api_key="cc_bad", base_url="https://example.test")
        err_body = io.BytesIO(json.dumps({"error": "Invalid API key"}).encode("utf-8"))
        http_err = HTTPError(
            "https://example.test/api/search", 401, "Unauthorized", {}, err_body  # type: ignore[arg-type]
        )
        with patch("codechronicle_mcp.client.urlopen", side_effect=http_err):
            with pytest.raises(CodeChronicleError, match="Invalid API key") as exc_info:
                client.search("stairs")
        assert exc_info.value.status_code == 401


class TestMCPServer:
    def test_initialize_list_and_call_over_stdio(self) -> None:
        client = CodeChronicleClient(api_key="cc_live_key", base_url="https://example.test")
        server = MCPServer(client)

        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "compare_versions",
                    "arguments": {
                        "a": "OBC_2006/B/3.2.6.8./v0",
                        "b": "OBC_2006/B/3.2.6.4./v1",
                    },
                },
            },
        ]
        stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        stdout = io.StringIO()

        with patch(
            "codechronicle_mcp.client.urlopen",
            return_value=_FakeResponse({"success": True, "data": {"redline": True}}),
        ):
            server.serve(stdin=stdin, stdout=stdout)

        replies = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        assert len(replies) == 3  # notification emits no reply
        assert replies[0]["result"]["serverInfo"]["name"] == "codechronicle-mcp"
        tool_names = [t["name"] for t in replies[1]["result"]["tools"]]
        assert tool_names == ["search_code", "get_provision", "compare_versions", "check_permit"]
        assert replies[2]["result"]["isError"] is False
        assert '"redline": true' in replies[2]["result"]["content"][0]["text"]

    def test_unknown_tool_returns_mcp_error_result(self) -> None:
        client = CodeChronicleClient(api_key="cc_live_key", base_url="https://example.test")
        server = MCPServer(client)
        reply = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": "does_not_exist", "arguments": {}},
            }
        )
        assert reply is not None
        assert reply["result"]["isError"] is True
        assert "Unknown tool" in reply["result"]["content"][0]["text"]

    def test_ping_returns_empty_result(self) -> None:
        client = CodeChronicleClient(api_key="cc_live_key", base_url="https://example.test")
        server = MCPServer(client)
        reply = server.handle_message({"jsonrpc": "2.0", "id": 42, "method": "ping"})
        assert reply == {"jsonrpc": "2.0", "id": 42, "result": {}}

    def test_timeout_returns_error_result_and_keeps_server_alive(self) -> None:
        client = CodeChronicleClient(
            api_key="cc_live_key", base_url="https://example.test", timeout=60.0
        )
        server = MCPServer(client)
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "search_code", "arguments": {"query": "stairs"}},
            },
            {"jsonrpc": "2.0", "id": 11, "method": "ping"},
        ]
        stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        stdout = io.StringIO()

        with patch("codechronicle_mcp.client.urlopen", side_effect=TimeoutError("timed out")):
            server.serve(stdin=stdin, stdout=stdout)

        replies = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        assert len(replies) == 2
        assert replies[0]["id"] == 10
        assert replies[0]["result"]["isError"] is True
        assert "timed out after 60s" in replies[0]["result"]["content"][0]["text"]
        assert replies[1] == {"jsonrpc": "2.0", "id": 11, "result": {}}
