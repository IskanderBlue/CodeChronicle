"""
Building-code query synonyms used to expand a user's search terms.

Originally vendored (2026-07-28) from ``building_code_mcp.mcp_server.SYNONYMS``
in Canada_building_code_mcp (https://github.com/DavidCho1999/Canada_building_code_mcp),
MIT-licensed, © David Cho, with multi-word and hyphenated phrases pruned so
every entry matches a single corpus token.

Copied rather than imported because ``building_code_mcp/__init__.py`` executes
its whole MCP server module on import — including ``@server.list_tools()``,
which raises ``AttributeError`` against current ``mcp`` releases. This table was
the only thing CodeChronicle still used from that package, so vendoring it drops
the dependency (and the import-time crash) altogether. It is a small, stable
hand-curated word list, not generated data — unlike ``data.keywords``, edit
this file directly.
"""

# Every value must be a single non-hyphenated corpus token present in
# ``data.query_keywords.KEYWORD_SET``.  CCM's tokenizer splits on spaces and
# hyphens, so multi-word or hyphenated phrases never exist in
# ``keyword_counts`` and would only emit dead JSONB ``has_key`` predicates and
# deflate synonym/fuzzy scores.
SYNONYMS: dict[str, list[str]] = {
    "restroom": ["washroom", "toilet", "lavatory", "bathroom"],
    "washroom": ["restroom", "toilet", "lavatory", "bathroom"],
    "stairs": ["stairway", "staircase", "stair"],
    "stairway": ["stairs", "staircase", "stair"],
    "exit": ["egress"],
    "egress": ["exit"],
    "garage": ["parking", "carport"],
    "window": ["glazing", "fenestration"],
    "door": ["doorway", "entrance"],
    "wall": ["partition", "barrier"],
    "ceiling": ["soffit"],
    "floor": ["storey", "story"],
    "storey": ["floor", "story"],
    "handicap": ["accessible", "accessibility"],
    "accessible": ["handicap", "accessibility"],
    "ramp": ["slope", "incline"],
    "handrail": ["guardrail", "railing", "guard"],
    "guardrail": ["handrail", "railing", "guard"],
}
