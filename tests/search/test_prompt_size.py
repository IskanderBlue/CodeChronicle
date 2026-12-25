"""The parser prompt is paid for on every new question."""

from search.llm.llm_parser import PARSE_QUERY_TOOL, SYSTEM_PROMPT


def test_the_prompt_does_not_carry_the_vocabulary():
    """About 1,700 tokens today.  The word list alone was 70,000 characters."""
    assert len(SYSTEM_PROMPT) + len(str(PARSE_QUERY_TOOL)) < 10_000
