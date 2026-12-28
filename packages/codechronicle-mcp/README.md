# codechronicle-mcp

Official Model Context Protocol (MCP) server for [CodeChronicle](https://www.codechronicle.ca), exposing historical Canadian Building Code search, provision retrieval, version comparisons, and permit transition checks over stdio.

## Installation

```bash
pip install ./packages/codechronicle-mcp
```

## Configuration

Set your CodeChronicle Pro API key (issued at `https://www.codechronicle.ca/settings/#api`):

- `CODECHRONICLE_API_KEY` (required): Bearer token for the CodeChronicle API.
- `CODECHRONICLE_BASE_URL` (optional): API origin, defaults to `https://www.codechronicle.ca`.

### Claude Desktop / Cursor

```json
{
  "mcpServers": {
    "codechronicle": {
      "command": "codechronicle-mcp",
      "env": {
        "CODECHRONICLE_API_KEY": "cc_live_..."
      }
    }
  }
}
```

## Tools

| Tool | Endpoint | Purpose |
|---|---|---|
| `search_code` | `POST /api/search` | Search historical building code provisions by natural-language query and optional as-of date. |
| `get_provision` | `GET /api/provision` | Fetch the full text, tables, and transition rules for one provision on a date or version number. |
| `compare_versions` | `GET /api/compare` | Compare any two provision versions with pairing basis and HTML diff. |
| `check_permit` | `POST /api/permit-check` | Evaluate transition rules to see whether an earlier text governs a permit. |
