"""Tests for building-code query synonyms (data/synonyms.py + engine expansion)."""

from unittest.mock import patch

from data.query_keywords import KEYWORD_SET
from data.synonyms import SYNONYMS
from search.engine.engine import _expand_query_with_synonyms


def test_every_synonym_is_a_single_corpus_token():
    """No multi-word or hyphenated phrases in SYNONYMS; all exist in KEYWORD_SET."""
    for key, values in SYNONYMS.items():
        assert " " not in key and "-" not in key, f"invalid synonym key: {key!r}"
        assert key in KEYWORD_SET, f"synonym key missing from KEYWORD_SET: {key!r}"
        assert values, f"empty synonym list for {key!r}"
        for value in values:
            assert " " not in value and "-" not in value, (
                f"multi-word/hyphenated synonym {value!r} for {key!r}"
            )
            assert value in KEYWORD_SET, (
                f"synonym {value!r} for {key!r} missing from KEYWORD_SET"
            )


def test_expand_query_with_synonyms_filters_non_corpus_or_compound_values():
    """Engine expansion skips multi-word, hyphenated, and unknown tokens."""
    fake_synonyms = {
        "exit": ["egress", "means of egress", "barrier-free", "nonexistentxyz"],
    }
    with patch("search.engine.engine.SYNONYMS", fake_synonyms):
        expanded = _expand_query_with_synonyms({"exit"})
    assert expanded == {"exit", "egress"}
