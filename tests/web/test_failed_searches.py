"""Two failed searches a day are free; the third is the last."""

import pickle
import time
from unittest.mock import patch

import pytest
from django.core.cache.backends.filebased import FileBasedCache
from django.test import Client

from core.models import EngagementEvent, User
from search.llm.llm_parser import ParserUnavailableError
from web.failed_searches import failed_searches_today, record_outcome

READER = "203.0.113.7"
PARSER = "search.service.parse_user_query"


@pytest.mark.django_db
class TestFailedSearches:
    def _search(self, client: Client, query: str, address: str = READER, **data: str) -> int:
        return client.post(
            "/search-results/", {"query": query, **data},
            HTTP_HX_REQUEST="true", HTTP_CF_CONNECTING_IP=address,
        ).status_code

    def test_the_fourth_search_never_reaches_the_parser(self, client):
        with patch(PARSER, side_effect=ValueError("no keywords")) as parse:
            assert [self._search(client, f"n{i}") for i in range(4)] == [200, 200, 200, 429]
            assert parse.call_count == 3
            assert self._search(client, "n", address="203.0.113.8") == 200
        block = EngagementEvent.objects.get(
            event_type=EngagementEvent.EventType.RATE_LIMIT_BLOCK
        )
        assert block.context == {"failed_searches": 3, "band": "hard"}

    def test_the_same_nonsense_counts_each_time(self, client):
        """It has no stored parse, so each repeat is a new call."""
        with patch(PARSER, side_effect=ValueError("no keywords")):
            assert [self._search(client, "same") for _ in range(4)][-1] == 429

    def test_a_bad_date_override_stops_before_the_parser_and_does_not_count(self, client):
        with patch(PARSER, side_effect=AssertionError("parser should not run")) as parse:
            codes = [self._search(client, f"q{i}", date="never") for i in range(4)]
        assert codes == [200, 200, 200, 200]
        assert parse.call_count == 0

    def test_a_parse_that_ends_in_a_bad_date_counts(self, client, settings):
        settings.ANTHROPIC_API_KEY = "test-key"
        with patch("anthropic.Anthropic") as mock_anthropic:
            tool_block = type("Block", (), {
                "type": "tool_use",
                "input": {"date": "never", "keywords": ["fire"], "province": "ON"},
            })()
            mock_anthropic.return_value.messages.create.return_value.content = [tool_block]
            codes = [self._search(client, f"q{i}") for i in range(4)]
        assert codes == [200, 200, 200, 429]

    def test_a_reload_of_one_out_of_range_question_counts_once(self, client):
        answer = {
            "success": True, "results": [], "error": None, "applicable_codes": [],
            "parsed_params": {"date": "1850-01-01"}, "search_history_id": None,
            "date_out_of_range": "1850-01-01", "not_covered_province": None,
        }
        with patch("web.views.search.run_search", return_value=answer):
            assert {self._search(client, "a house of 1850") for _ in range(5)} == {200}

    def test_our_own_fault_does_not_count(self, client):
        with patch(PARSER, side_effect=ParserUnavailableError("overloaded")):
            assert {self._search(client, f"q{i}") for i in range(5)} == {200}

    def test_a_long_query_does_not_count(self, client):
        assert {self._search(client, "x" * 501) for _ in range(5)} == {200}

    def test_an_account_has_no_such_limit(self, client):
        client.force_login(User.objects.create_user(email="a@example.com", password="pw"))
        with patch(PARSER, side_effect=ValueError("no keywords")):
            assert {self._search(client, f"n{i}") for i in range(5)} == {200}

    def test_record_outcome_preserves_day_ttl_on_file_based_cache(self, tmp_path):
        """Repeated failures on FileBasedCache keep the 24-hour TTL (not 300s)."""
        fb_cache = FileBasedCache(str(tmp_path), {"MAX_ENTRIES": 100})
        ip = "203.0.113.99"
        with (
            patch("web.failed_searches.cache", fb_cache),
            patch("shared.cache_lock.cache", fb_cache),
        ):
            record_outcome(ip, "bad 1", "", {"search_history_id": None})
            record_outcome(ip, "bad 1", "", {"search_history_id": None})
            record_outcome(
                ip,
                "out of range",
                "1850-01-01",
                {"search_history_id": None, "parsed_params": {"date": "1850-01-01"}},
            )
            record_outcome(
                ip,
                "out of range",
                "1850-01-01",
                {"search_history_id": None, "parsed_params": {"date": "1850-01-01"}},
            )
            assert failed_searches_today(ip) == 3

        cache_files = list(tmp_path.glob("*.djcache"))
        assert len(cache_files) == 2
        now = time.time()
        for path in cache_files:
            with path.open("rb") as fh:
                exp = pickle.load(fh)
            assert exp - now > 80_000
