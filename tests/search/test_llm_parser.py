from datetime import date as real_date
from unittest.mock import MagicMock, patch

import anthropic
import pytest
from django.test import override_settings

from core.models import QueryCache
from search.llm.llm_parser import (
    ANTHROPIC_MAX_RETRIES,
    ANTHROPIC_TIMEOUT_SECONDS,
    ParserUnavailableError,
    _as_table_ref,
    extract_section_references,
    extract_table_references,
    parse_user_query,
    strip_table_references,
)


def _tool_use_response(date_str: str, keywords=("fire",)):
    response = MagicMock()
    block = MagicMock()
    block.type = "tool_use"
    block.input = {"date": date_str, "keywords": list(keywords), "province": "ON"}
    response.content = [block]
    return response


@pytest.mark.django_db
@override_settings(ANTHROPIC_API_KEY="test-key")
def test_parse_user_query_valid():
    """Test parsing a valid query."""
    with patch("anthropic.Anthropic") as mock_anthropic:
        mock_client = mock_anthropic.return_value
        mock_response = MagicMock()

        # Simulate tool use response
        mock_tool_use = MagicMock()
        mock_tool_use.type = "tool_use"
        mock_tool_use.input = {
            "date": "1993-01-01",
            "keywords": ["fire", "safety"],
            "province": "ON",
        }
        mock_response.content = [mock_tool_use]
        mock_client.messages.create.return_value = mock_response

        result = parse_user_query("Fire safety in Ontario 1993")

        assert result["date"] == "1993-01-01"
        assert "fire" in result["keywords"]
        assert result["province"] == "ON"


@pytest.mark.django_db
@override_settings(ANTHROPIC_API_KEY="test-key")
def test_parse_user_query_invalid_keywords():
    """Test validation of keywords."""
    with patch("anthropic.Anthropic") as mock_anthropic:
        mock_client = mock_anthropic.return_value
        mock_response = MagicMock()

        mock_tool_use = MagicMock()
        mock_tool_use.type = "tool_use"
        mock_tool_use.input = {
            "date": "2020-01-01",
            "keywords": ["unknown_very_weird_keyword"],
            "province": "ON",
        }
        mock_response.content = [mock_tool_use]
        mock_client.messages.create.return_value = mock_response

        with pytest.raises(ValueError) as excinfo:
            parse_user_query("Something weird")

        assert "Query does not contain recognized building code keywords" in str(excinfo.value)


@pytest.mark.django_db
@override_settings(ANTHROPIC_API_KEY="test-key")
def test_measurement_year_does_not_freeze_cache():
    """Regression for the _DATE_LIKE_RE cache-freeze bug.

    "1900 mm" reads as a date to a 4-digit-year regex, but the LLM correctly
    falls back to *today*. The parse must therefore be marked relative and
    re-run once the day rolls — not frozen forever serving a stale today-date.
    """
    query = "minimum 1900 mm clearance for fire"
    with patch("anthropic.Anthropic") as mock_anthropic, \
            patch("search.llm.llm_parser.timezone.localdate") as mock_today:
        mock_client = mock_anthropic.return_value

        # Day 1: no real date in the query, so the LLM defaults to today.
        mock_today.return_value = real_date(2026, 6, 3)
        mock_client.messages.create.return_value = _tool_use_response("2026-06-03")
        r1 = parse_user_query(query)
        assert r1["date"] == "2026-06-03"
        assert mock_client.messages.create.call_count == 1
        assert QueryCache.objects.get().date_is_relative is True

        # Same day, same query -> cache hit, no second API call.
        parse_user_query(query)
        assert mock_client.messages.create.call_count == 1

        # The day rolls: the relative parse is stale, so we re-parse and get
        # the new today's date instead of the frozen 2026-06-03.
        mock_today.return_value = real_date(2026, 6, 4)
        mock_client.messages.create.return_value = _tool_use_response("2026-06-04")
        r3 = parse_user_query(query)
        assert r3["date"] == "2026-06-04"
        assert mock_client.messages.create.call_count == 2


@pytest.mark.django_db
@override_settings(ANTHROPIC_API_KEY="test-key")
def test_explicit_date_parse_is_stable_across_days():
    """A query with a real construction year caches indefinitely — its parse
    doesn't depend on today, so a day roll must not trigger a re-parse."""
    query = "fire safety for a house built in 1995"
    with patch("anthropic.Anthropic") as mock_anthropic, \
            patch("search.llm.llm_parser.timezone.localdate") as mock_today:
        mock_client = mock_anthropic.return_value

        mock_today.return_value = real_date(2026, 6, 3)
        mock_client.messages.create.return_value = _tool_use_response("1995-01-01")
        r1 = parse_user_query(query)
        assert r1["date"] == "1995-01-01"
        assert QueryCache.objects.get().date_is_relative is False
        assert mock_client.messages.create.call_count == 1

        # A later day: still a cache hit, no new API call.
        mock_today.return_value = real_date(2027, 1, 1)
        r2 = parse_user_query(query)
        assert r2["date"] == "1995-01-01"
        assert mock_client.messages.create.call_count == 1


class TestTableReferenceExtraction:
    """Regex pre-extraction of table references (no LLM, no DB)."""

    def test_appendix_letter_table(self):
        # The case that returned nothing before: appendix tables are
        # letter-numbered with no dotted core, invisible to SECTION_REF_RE.
        assert extract_table_references("Table A-1 in the year 2000") == ["Table A-1"]

    def test_dotted_space_form_is_a_table_not_a_provision(self):
        # "Table 9.10.14.1" (space, no hyphen) must read as one table reference,
        # not degrade to a bare "9.10.14.1" provision id.
        q = "fire safety Table 9.10.14.1 for a house"
        assert extract_table_references(q) == ["Table 9.10.14.1"]
        assert extract_section_references(strip_table_references(q)) == []

    def test_hyphenated_appendix(self):
        assert extract_table_references("Table-A-12") == ["Table-A-12"]

    def test_plain_provision_is_not_a_table(self):
        assert extract_table_references("section 9.10.14.1 only") == []


def test_as_table_ref_prefixes_bare_ids_only():
    # A bare id the LLM might return gets the marker the engine routes on;
    # an already-prefixed reference passes through unchanged.
    assert _as_table_ref("A-1") == "Table-A-1"
    assert _as_table_ref("9.10.14.1") == "Table-9.10.14.1"
    assert _as_table_ref("Table A-1") == "Table A-1"
    assert _as_table_ref("table-a-12") == "table-a-12"


@pytest.mark.django_db
@override_settings(ANTHROPIC_API_KEY="test-key")
def test_table_only_query_resolves_via_regex_without_llm():
    """A query that is purely a table reference short-circuits the API."""
    with patch("anthropic.Anthropic") as mock_anthropic:
        result = parse_user_query("Table A-1")
        assert result["section_references"] == ["Table A-1"]
        mock_anthropic.return_value.messages.create.assert_not_called()


@pytest.mark.django_db
@override_settings(ANTHROPIC_API_KEY="test-key")
def test_llm_table_reference_added_to_section_references():
    """A table the regex can't see but the LLM names joins the ref channel, and
    a keyword-less table query is not rejected for lacking keywords."""
    with patch("anthropic.Anthropic") as mock_anthropic:
        mock_client = mock_anthropic.return_value
        block = MagicMock()
        block.type = "tool_use"
        block.input = {
            "date": "2000-01-01",
            "keywords": [],
            "province": "ON",
            "table_references": ["Table A-1"],
        }
        response = MagicMock()
        response.content = [block]
        mock_client.messages.create.return_value = response

        result = parse_user_query("the appendix climate table for 2000")

        assert result["section_references"] == ["Table A-1"]
        # The raw tool field is flattened away — downstream reads one channel.
        assert "table_references" not in result


class TestTheQueryIsReadBeforeTheModel:
    """The parser extracts the reader's own words and the model only adds.

    Before this, the model *replaced* the query with terms it inferred, and an
    inferred word could outrank every word the reader typed: "guard height for
    a stair in a house" put eight results matching only "residential" above the
    first result matching "guard".
    """

    @staticmethod
    def _parse(mock_anthropic, keywords):
        block = MagicMock()
        block.type = "tool_use"
        block.input = {"date": "2008-06-01", "keywords": list(keywords), "province": "ON"}
        response = MagicMock()
        response.content = [block]
        mock_anthropic.return_value.messages.create.return_value = response
        return parse_user_query("guard height for a stair in a house")

    @pytest.mark.django_db
    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_a_typed_word_survives_a_model_that_drops_it(self):
        # The union is what makes "supplement, never replace" a property of the
        # code rather than a request the model may or may not honour.
        with patch("anthropic.Anthropic") as mock_anthropic:
            result = self._parse(mock_anthropic, ["residential"])
        for word in ("guard", "height", "stair", "house"):
            assert word in result["keywords"]

    @pytest.mark.django_db
    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_a_typed_word_survives_a_model_that_returns_nothing(self):
        with patch("anthropic.Anthropic") as mock_anthropic:
            result = self._parse(mock_anthropic, [])
        assert result["keywords"][:4] == ["guard", "height", "stair", "house"]

    @pytest.mark.django_db
    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_the_typed_words_come_first(self):
        # A truncation downstream must spend what it has on the reader's words.
        with patch("anthropic.Anthropic") as mock_anthropic:
            result = self._parse(mock_anthropic, ["residential", "dwelling"])
        assert result["keywords"].index("guard") < result["keywords"].index("residential")

    @pytest.mark.django_db
    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_the_direct_terms_are_stated_not_left_to_be_derived(self):
        # The engine used to recover this split by testing each keyword against
        # the raw text.  Stating it is what lets a hyphenated word the reader
        # typed score at full weight.
        with patch("anthropic.Anthropic") as mock_anthropic:
            result = self._parse(mock_anthropic, ["residential"])
        assert result["direct_keywords"] == ["guard", "height", "stair", "house"]
        assert "residential" not in result["direct_keywords"]

    @pytest.mark.django_db
    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_the_model_is_told_which_words_were_found(self):
        with patch("anthropic.Anthropic") as mock_anthropic:
            self._parse(mock_anthropic, [])
            sent = mock_anthropic.return_value.messages.create.call_args
        message = sent.kwargs["messages"][0]["content"]
        assert "Words in the query: guard, height, stair, house" in message

    @pytest.mark.django_db
    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_a_query_with_no_corpus_word_still_reaches_the_model(self):
        # Local extraction is a floor, not a gate: this is the query the model
        # exists to rescue.
        with patch("anthropic.Anthropic") as mock_anthropic:
            mock_client = mock_anthropic.return_value
            mock_client.messages.create.return_value = _tool_use_response(
                "2008-06-01", keywords=("fire",)
            )
            result = parse_user_query("how do I do this in 2008")
        assert mock_client.messages.create.call_count == 1
        assert result["direct_keywords"] == []
        assert "fire" in result["keywords"]


@pytest.mark.django_db
@override_settings(ANTHROPIC_API_KEY="test-key")
def test_llm_table_reference_survives_cache_hit():
    """On a cache hit the LLM-extracted table ref must be preserved, not
    overwritten by the (empty) regex re-extraction of the same query."""
    with patch("anthropic.Anthropic") as mock_anthropic:
        mock_client = mock_anthropic.return_value
        block = MagicMock()
        block.type = "tool_use"
        block.input = {
            "date": "2000-01-01",
            "keywords": [],
            "province": "ON",
            "table_references": ["Table A-1"],
        }
        response = MagicMock()
        response.content = [block]
        mock_client.messages.create.return_value = response

        query = "the appendix climate table for 2000"
        r1 = parse_user_query(query)
        assert r1["section_references"] == ["Table A-1"]
        assert mock_client.messages.create.call_count == 1

        # Identical query -> cache hit, no new API call, ref still present.
        r2 = parse_user_query(query)
        assert r2["section_references"] == ["Table A-1"]
        assert mock_client.messages.create.call_count == 1
        assert QueryCache.objects.get().hits == 2


@pytest.mark.django_db
class TestParserHardening:
    """Timeout/retry bounds, strict tool-call validation, and error chaining."""

    @pytest.fixture(autouse=True)
    def _api_key(self, settings):
        settings.ANTHROPIC_API_KEY = "test-key"

    @staticmethod
    def _mock_tool_payload(mock_anthropic, payload):
        block = MagicMock()
        block.type = "tool_use"
        block.input = payload
        response = MagicMock()
        response.content = [block]
        mock_anthropic.return_value.messages.create.return_value = response

    def test_client_configured_with_timeout_and_retry_cap(self):
        with patch("anthropic.Anthropic") as mock_anthropic:
            mock_anthropic.return_value.messages.create.return_value = (
                _tool_use_response("2020-01-01")
            )
            parse_user_query("fire safety in 2020")
        mock_anthropic.assert_called_once_with(
            api_key="test-key",
            timeout=ANTHROPIC_TIMEOUT_SECONDS,
            max_retries=ANTHROPIC_MAX_RETRIES,
        )

    @pytest.mark.parametrize(
        "bad_payload",
        [
            ["not", "a", "dict"],
            None,
            {"keywords": ["fire"], "province": "ON"},  # missing date
            {"date": 20200101, "keywords": ["fire"], "province": "ON"},
            {"date": "2024-02-30", "keywords": ["fire"], "province": "ON"},
            {"date": "today", "keywords": ["fire"], "province": "ON"},
            {"date": "2020-01-01", "keywords": None, "province": "ON"},
            {"date": "2020-01-01", "keywords": "fire", "province": "ON"},
            {"date": "2020-01-01", "keywords": ["fire", 123], "province": "ON"},
            {
                "date": "2020-01-01",
                "keywords": ["fire"],
                "province": "ON",
                "table_references": "Table A-1",
            },
            {
                "date": "2020-01-01",
                "keywords": ["fire"],
                "province": "ON",
                "table_references": [123],
            },
            {"date": "2020-01-01", "keywords": ["fire"], "province": "XX"},
            {"date": "2020-01-01", "keywords": ["fire"], "province": 123},
        ],
    )
    def test_malformed_tool_payload_raises_value_error_and_never_caches(self, bad_payload):
        with patch("anthropic.Anthropic") as mock_anthropic:
            self._mock_tool_payload(mock_anthropic, bad_payload)
            with pytest.raises(ValueError) as excinfo:
                parse_user_query("fire safety in 2020")
        assert not isinstance(excinfo.value, ParserUnavailableError)
        assert QueryCache.objects.count() == 0

    @pytest.mark.parametrize("bad_occupancy", ["spaceship", 42])
    def test_invalid_model_occupancy_is_ignored(self, bad_occupancy):
        with patch("anthropic.Anthropic") as mock_anthropic:
            self._mock_tool_payload(
                mock_anthropic,
                {
                    "date": "2020-01-01",
                    "keywords": ["fire"],
                    "province": "ON",
                    "occupancy": bad_occupancy,
                },
            )
            result = parse_user_query("fire safety in 2020")
        assert "occupancy" not in result
        assert QueryCache.objects.count() == 1

    def test_missing_tool_use_block_raises_value_error(self):
        with patch("anthropic.Anthropic") as mock_anthropic:
            response = MagicMock()
            text_block = MagicMock()
            text_block.type = "text"
            response.content = [text_block]
            mock_anthropic.return_value.messages.create.return_value = response
            with pytest.raises(ValueError) as excinfo:
                parse_user_query("fire safety in 2020")
        assert not isinstance(excinfo.value, ParserUnavailableError)
        assert QueryCache.objects.count() == 0

    def test_authentication_error_suppresses_cause(self):
        with patch("anthropic.Anthropic") as mock_anthropic:
            mock_anthropic.return_value.messages.create.side_effect = (
                anthropic.AuthenticationError(
                    "bad key", response=MagicMock(status_code=401), body=None,
                )
            )
            with pytest.raises(ParserUnavailableError) as excinfo:
                parse_user_query("fire safety in 2020")
        assert excinfo.value.__cause__ is None
        assert excinfo.value.__suppress_context__ is True

    def test_generic_api_error_chains_original_cause(self):
        boom = RuntimeError("timeout")
        with patch("anthropic.Anthropic") as mock_anthropic:
            mock_anthropic.return_value.messages.create.side_effect = boom
            with pytest.raises(ParserUnavailableError) as excinfo:
                parse_user_query("fire safety in 2020")
        assert excinfo.value.__cause__ is boom

    def test_optional_none_fields_and_whitespace_table_refs_are_normalized(self):
        with patch("anthropic.Anthropic") as mock_anthropic:
            self._mock_tool_payload(
                mock_anthropic,
                {
                    "date": "2020-01-01",
                    "keywords": ["fire"],
                    "province": None,
                    "occupancy": None,
                    "table_references": [" ", "Table A-1"],
                },
            )
            result = parse_user_query("fire safety in 2020")
        assert result["province"] == "ON"
        assert "occupancy" not in result
        assert result["section_references"] == ["Table A-1"]
        assert QueryCache.objects.count() == 1

    def test_cache_misses_when_claude_model_changes_and_resets_hits(self, settings):
        settings.CLAUDE_MODEL = "model-a"
        with patch("anthropic.Anthropic") as mock_anthropic:
            mock_anthropic.return_value.messages.create.return_value = (
                _tool_use_response("2020-01-01", keywords=("fire",))
            )
            parse_user_query("fire safety in 2020")
            parse_user_query("fire safety in 2020")
            assert QueryCache.objects.get().hits == 2
            assert mock_anthropic.return_value.messages.create.call_count == 1

            settings.CLAUDE_MODEL = "model-b"
            parse_user_query("fire safety in 2020")
            assert mock_anthropic.return_value.messages.create.call_count == 2
            row = QueryCache.objects.get()
            assert row.llm_model == "model-b"
            assert row.hits == 1

    def test_anthropic_client_reused_across_cache_misses(self):
        with patch("anthropic.Anthropic") as mock_anthropic:
            mock_anthropic.return_value.messages.create.return_value = (
                _tool_use_response("2020-01-01", keywords=("fire",))
            )
            parse_user_query("fire safety in 2020")
            parse_user_query("fire exits in 2021")
        mock_anthropic.assert_called_once_with(
            api_key="test-key",
            timeout=ANTHROPIC_TIMEOUT_SECONDS,
            max_retries=ANTHROPIC_MAX_RETRIES,
        )
