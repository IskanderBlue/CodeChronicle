"""Whose address a request counts against, and the limits that use it."""

import json
from unittest.mock import patch

import pytest
from allauth.core.internal.httpkit import get_client_ip
from django.contrib.auth.models import AnonymousUser
from django.test import Client, RequestFactory

from core.models import EngagementEvent, SearchHistory, User
from data.search_limits import (
    ANONYMOUS_QUERY_MAX_CHARS,
    AUTHENTICATED_QUERY_MAX_CHARS,
)
from search.service import run_search
from shared.ip import extract_client_ip, visitor_range
from web.api.views import BEACON_CONTEXT_MAX_CHARS
from web.middleware import RateLimitMiddleware

READER = "203.0.113.7"


class TestExtractClientIp:
    def test_cloudflare_header_wins_over_the_peer(self):
        meta = {"HTTP_CF_CONNECTING_IP": READER, "REMOTE_ADDR": "127.0.0.1"}
        assert extract_client_ip(meta) == READER

    def test_forwarded_for_is_never_read(self):
        meta = {"HTTP_X_FORWARDED_FOR": "198.51.100.1", "REMOTE_ADDR": "127.0.0.1"}
        assert extract_client_ip(meta) == "127.0.0.1"

    @pytest.mark.parametrize("value", ["", "not-an-address"])
    def test_a_bad_header_falls_back_to_the_peer(self, value: str):
        meta = {"HTTP_CF_CONNECTING_IP": value, "REMOTE_ADDR": "127.0.0.1"}
        assert extract_client_ip(meta) == "127.0.0.1"

    def test_no_address_is_none(self):
        assert extract_client_ip({}) is None


@pytest.mark.django_db
def test_a_false_forwarded_address_buys_no_new_allowance(settings):
    settings.RATE_LIMIT_ANONYMOUS = 1
    settings.RATE_LIMIT_ANONYMOUS_TEASER = 1
    SearchHistory.objects.create(
        ip_address=READER, query="earlier", parsed_params={}, result_count=0,
    )
    middleware = RateLimitMiddleware(lambda request: None)
    for false_address in ("198.51.100.1", "198.51.100.2"):
        request = RequestFactory().post(
            "/search-results/", {"query": "new"},
            HTTP_CF_CONNECTING_IP=READER, HTTP_X_FORWARDED_FOR=false_address,
        )
        request.user = AnonymousUser()
        response = middleware.check_rate_limit(request)
        assert response is not None and response.status_code == 429


class TestVisitorRange:
    def test_ipv4_is_one_address(self):
        assert visitor_range(READER) == (READER, READER)

    def test_ipv6_is_the_network(self):
        assert visitor_range("2001:db8:1:2:aaaa::1") == (
            "2001:db8:1:2::", "2001:db8:1:2:ffff:ffff:ffff:ffff",
        )


@pytest.mark.django_db
def test_an_ipv6_network_gets_three_searches():
    middleware = RateLimitMiddleware(lambda request: None)

    def ask(address: str, query: str) -> int:
        request = RequestFactory().post(
            "/search-results/", {"query": query}, HTTP_CF_CONNECTING_IP=address,
        )
        request.user = AnonymousUser()
        response = middleware.check_rate_limit(request)
        if response is not None:
            return response.status_code
        SearchHistory.objects.create(
            ip_address=address, query=query, parsed_params={}, result_count=0,
        )
        return 200

    # A new address in the same network for each search.
    codes = [ask(f"2001:db8:1:2::{n}", f"q{n}") for n in range(1, 5)]
    assert codes == [200, 200, 200, 429]
    assert ask("2001:db8:1:3::1", "q") == 200


@pytest.mark.django_db
class TestQueryLength:
    LONG = "x" * (ANONYMOUS_QUERY_MAX_CHARS + 1)

    @patch("search.service.parse_user_query", side_effect=ValueError("parser ran"))
    def test_a_long_anonymous_query_never_reaches_the_parser(self, parse):
        result = run_search(self.LONG, ip_address=READER)
        assert result["success"] is False
        assert str(ANONYMOUS_QUERY_MAX_CHARS) in result["error"]
        parse.assert_not_called()

    @patch("search.service.parse_user_query", side_effect=ValueError("parser ran"))
    def test_the_limit_itself_is_allowed(self, parse):
        run_search("x" * ANONYMOUS_QUERY_MAX_CHARS, ip_address=READER)
        parse.assert_called_once()

    @patch("search.service.parse_user_query", side_effect=ValueError("parser ran"))
    def test_an_account_may_send_a_long_query(self, parse):
        user = User.objects.create_user(email="long@example.com", password="pw")
        run_search(self.LONG, user=user)
        parse.assert_called_once()

    @patch("search.service.parse_user_query", side_effect=ValueError("parser ran"))
    def test_an_account_query_over_authenticated_limit_never_reaches_the_parser(self, parse):
        user = User.objects.create_user(email="too-long@example.com", password="pw")
        over = "x" * (AUTHENTICATED_QUERY_MAX_CHARS + 1)
        result = run_search(over, user=user)
        assert result["success"] is False
        assert result["not_charged"] is True
        assert str(AUTHENTICATED_QUERY_MAX_CHARS) in result["error"]
        parse.assert_not_called()

    @patch("search.service.parse_user_query", side_effect=ValueError("parser ran"))
    def test_the_authenticated_limit_itself_is_allowed(self, parse):
        user = User.objects.create_user(email="at-limit@example.com", password="pw")
        run_search("x" * AUTHENTICATED_QUERY_MAX_CHARS, user=user)
        parse.assert_called_once()

    @patch("search.service.parse_user_query", side_effect=ValueError("parser ran"))
    def test_invalid_date_override_fails_before_llm_parse(self, parse):
        user = User.objects.create_user(email="baddate@example.com", password="pw")
        result = run_search("fire safety", user=user, date_override="2024-02-30")
        assert result["success"] is False
        assert result["invalid_date"] == "2024-02-30"
        assert result["not_charged"] is True
        parse.assert_not_called()

    def test_search_history_accepts_queries_longer_than_btree_limit(self):
        # Regression for P1-5: the old (user, query) B-tree index crashed
        # Postgres on TextField values > ~2,704 bytes.
        user = User.objects.create_user(email="history@example.com", password="pw")
        row = SearchHistory.objects.create(
            user=user, query="a" * 4000, parsed_params={}, result_count=0,
        )
        assert row.pk is not None

    def test_the_page_shows_the_reason(self, client: Client):
        response = client.post("/search-results/", {"query": self.LONG})
        assert "characters at most" in response.content.decode()


class TestAllauthClientAddress:
    """The setting ``production.py`` makes, against the installed allauth."""

    def test_two_readers_behind_nginx_are_two_addresses(self, settings):
        settings.ALLAUTH_TRUSTED_CLIENT_IP_HEADER = "CF-Connecting-IP"
        seen = [
            get_client_ip(RequestFactory().get(
                "/", HTTP_CF_CONNECTING_IP=address, REMOTE_ADDR="127.0.0.1",
                HTTP_X_FORWARDED_FOR="198.51.100.1",
            ))
            for address in (READER, "203.0.113.8")
        ]
        assert seen == [READER, "203.0.113.8"]


@pytest.mark.django_db
class TestBeaconLimits:
    def _send(self, client: Client, address: str = READER, **body: object) -> int:
        return client.post(
            "/api/event",
            data=json.dumps({"event_type": "result_link_click", **body}),
            content_type="application/json",
            HTTP_CF_CONNECTING_IP=address,
        ).status_code

    @pytest.mark.parametrize("event_type", sorted(
        set(EngagementEvent.EventType.values)
        - {"result_link_click", "provision_version_view"}
    ))
    def test_an_event_the_server_records_is_refused(self, client, event_type: str):
        """``api_throttle`` is the one that matters: it silences a notice."""
        client.force_login(User.objects.create_user(email="a@example.com", password="pw"))
        assert self._send(client, event_type=event_type) == 400
        assert not EngagementEvent.objects.exists()

    def test_a_large_context_is_refused(self, client):
        context = {"href": "x" * BEACON_CONTEXT_MAX_CHARS}
        assert self._send(client, context=context) == 400
        assert not EngagementEvent.objects.exists()

    def test_one_address_has_an_hourly_limit(self, client):
        with patch("web.api.views.BEACON_EVENTS_PER_HOUR", 2):
            assert [self._send(client) for _ in range(3)] == [200, 200, 429]
            assert self._send(client, address="203.0.113.8") == 200
        assert EngagementEvent.objects.count() == 3
