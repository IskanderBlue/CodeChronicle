from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import JsonResponse
from django.test import RequestFactory
from django.utils import timezone

from core.models import EngagementEvent, SearchHistory, User
from web.middleware import RateLimitMiddleware, SecurityHeadersMiddleware


@pytest.mark.django_db
class TestRateLimitMiddleware:
    def setup_method(self):
        self.get_response = MagicMock(return_value=JsonResponse({"status": "ok"}))
        self.middleware = RateLimitMiddleware(self.get_response)
        self.factory = RequestFactory()

    def test_middleware_ignores_non_api(self, settings):
        """Middleware should not interfere with non-search requests."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 2
        self._spend(2)
        request = self.factory.get("/", REMOTE_ADDR="127.0.0.1")
        request.user = AnonymousUser()

        response = self.middleware(request)
        assert response.status_code == 200
        self.get_response.assert_called_once_with(request)

    def test_middleware_ignores_api_search_post(self, settings):
        """API endpoint is not rate-limited in middleware."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 2
        self._spend(2)
        request = self.factory.post("/api/search", REMOTE_ADDR="127.0.0.1")
        request.user = AnonymousUser()

        response = self.middleware(request)
        assert response.status_code == 200
        self.get_response.assert_called_once_with(request)

    def test_middleware_checks_limit_for_htmx_search_results_post(self, settings):
        """Middleware runs rate-limit check on POST /search-results/."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        self._spend(1)
        request = self._anonymous_htmx_request()

        response = self.middleware(request)
        assert response.status_code == 200
        assert getattr(request, "search_teaser_only", False) is True
        self.get_response.assert_called_once_with(request)

    def test_middleware_ignores_search_results_get(self, settings):
        """GET requests should not be rate limited on search endpoints."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 2
        self._spend(2)
        request = self.factory.get("/search-results/", REMOTE_ADDR="127.0.0.1")
        request.user = AnonymousUser()

        response = self.middleware(request)
        assert response.status_code == 200
        self.get_response.assert_called_once_with(request)

    def test_middleware_blocks_on_limit(self, settings):
        """Middleware should return 429 and skip view when hard limit is hit."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 2
        self._spend(2)
        request = self._anonymous_htmx_request()

        response = self.middleware(request)
        assert response.status_code == 429
        self.get_response.assert_not_called()

    def _anonymous_htmx_request(self):
        request = self.factory.post(
            "/search-results/",
            HTTP_HX_REQUEST="true",
            REMOTE_ADDR="127.0.0.1",
        )
        request.user = AnonymousUser()
        return request

    def _spend(self, count):
        """Use up ``count`` of the allowance.

        Each row is a *different* question, and different from every question
        an earlier call wrote.  The allowance counts distinct questions, so
        identical rows would spend one search however many were written — and
        every test below that means "N searches used" would quietly be testing
        one.  Numbering from the rows already there is what makes two
        ``_spend(1)`` calls spend two.
        """
        start = SearchHistory.objects.count()
        for n in range(start, start + count):
            SearchHistory.objects.create(
                user=None,
                ip_address="127.0.0.1",
                query=f"q{n}",
                parsed_params={"date": "2010-06-01"},
                result_count=0,
                top_results=[],
            )

    def test_second_search_falls_into_the_teaser_band(self, settings):
        """Past the full-result allowance the search still runs, flagged."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        self._spend(1)
        request = self._anonymous_htmx_request()

        assert self.middleware.check_rate_limit(request) is None
        assert getattr(request, "search_teaser_only", False) is True

    def test_first_search_is_not_flagged(self, settings):
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        request = self._anonymous_htmx_request()

        assert self.middleware.check_rate_limit(request) is None
        assert getattr(request, "search_teaser_only", False) is False

    def test_check_rate_limit_returns_html_partial_for_htmx(self, settings):
        """Past the teaser band the search does not run; HTMX gets HTML."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 2
        self._spend(2)
        request = self._anonymous_htmx_request()

        response = self.middleware.check_rate_limit(request)

        assert response is not None
        assert response.status_code == 429
        assert response["Content-Type"].startswith("text/html")
        assert b"Daily limit reached for anonymous visitors" in response.content
        assert getattr(request, "search_teaser_only", False) is False

    def test_both_walls_record_a_block_event(self, settings):
        """The conversion denominator counts intent, not which wall it met."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 2
        self._spend(1)
        self.middleware.check_rate_limit(self._anonymous_htmx_request())
        self._spend(1)
        self.middleware.check_rate_limit(self._anonymous_htmx_request())

        blocks = EngagementEvent.objects.filter(
            event_type=EngagementEvent.EventType.RATE_LIMIT_BLOCK
        ).order_by("id")
        assert [b.context["band"] for b in blocks] == ["teaser", "hard"]

    def _asking(self, query: str, day: str = ""):
        """An anonymous request that carries a question, the way the form does."""
        data = {"query": query}
        if day:
            data["date"] = day
        request = self.factory.post(
            "/search-results/", data, HTTP_HX_REQUEST="true", REMOTE_ADDR="127.0.0.1"
        )
        request.user = AnonymousUser()
        return request

    def _ask(self, query: str, day: str = ""):
        """Run one search the whole way: the check, then the row it writes."""
        request = self._asking(query, day)
        response = self.middleware.check_rate_limit(request)
        if response is None:
            SearchHistory.objects.create(
                user=None,
                ip_address="127.0.0.1",
                query=query,
                parsed_params={"date": day} if day else {},
                result_count=0,
                top_results=[],
            )
        return request, response

    def test_reading_one_answer_twice_costs_one_search(self, settings):
        """A reload, Back, or the reader's own link returns them to a search
        they already ran.  The address bar carries the search now, so this is
        one keystroke away — and it used to drop them into the teaser band
        holding results they had already been shown."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        self._ask("guards", "2010-06-01")

        again, response = self._ask("guards", "2010-06-01")

        assert response is None
        assert getattr(again, "search_teaser_only", False) is False

    def test_a_second_question_still_spends_the_allowance(self, settings):
        """The allowance is not removed, only measured properly."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        self._ask("guards", "2010-06-01")

        other, _ = self._ask("fire separation", "2010-06-01")

        assert getattr(other, "search_teaser_only", False) is True

    def test_the_same_words_at_another_date_are_another_question(self, settings):
        """Asking what the code said in 2005 and again in 2015 is most of what
        this product is for.  It must not be free."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        self._ask("guards", "2005-01-01")

        later, _ = self._ask("guards", "2015-01-01")

        assert getattr(later, "search_teaser_only", False) is True

    def test_a_repeat_records_no_block_event(self, settings):
        """A reader re-reading one answer has not formed a second intent, and
        the conversion denominator counts intent."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        self._ask("guards", "2010-06-01")
        self._ask("guards", "2010-06-01")

        assert not EngagementEvent.objects.filter(
            event_type=EngagementEvent.EventType.RATE_LIMIT_BLOCK
        ).exists()

    def test_repeats_do_not_open_the_tap(self, settings):
        """The hard band exists because the teaser costs an LLM parse per
        request.  Distinct questions still reach it."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 2
        self._ask("one", "2010-06-01")
        self._ask("two", "2010-06-01")

        _, response = self._ask("three", "2010-06-01")

        assert response is not None
        assert response.status_code == 429

    def test_authenticated_free_user_not_rate_limited(self):
        """Authenticated free users should never be rate limited."""
        user = User.objects.create_user(email="free@example.com", password="testpass")
        # Create more searches than the old limit
        for _ in range(10):
            SearchHistory.objects.create(
                user=user,
                query="q",
                parsed_params={},
                result_count=0,
                top_results=[],
            )
        request = self.factory.post(
            "/search-results/",
            HTTP_HX_REQUEST="true",
        )
        request.user = user
        response = self.middleware.check_rate_limit(request)
        assert response is None

    def test_yesterdays_searches_do_not_count(self, settings):
        """The daily window starts at UTC midnight; older rows are ignored."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        history = SearchHistory.objects.create(
            user=None,
            ip_address="127.0.0.1",
            query="q",
            parsed_params={},
            result_count=0,
            top_results=[],
        )
        # timestamp is auto_now_add; backdate via update()
        SearchHistory.objects.filter(pk=history.pk).update(
            timestamp=timezone.now() - timedelta(days=1)
        )
        request = self.factory.post(
            "/search-results/",
            HTTP_HX_REQUEST="true",
            REMOTE_ADDR="127.0.0.1",
        )
        request.user = AnonymousUser()

        response = self.middleware.check_rate_limit(request)
        assert response is None

    def test_invalid_forwarded_for_does_not_crash(self, settings):
        """Invalid proxy IP values should not cause DB inet errors."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        request = self.factory.post(
            "/search-results/",
            HTTP_HX_REQUEST="true",
            HTTP_X_FORWARDED_FOR="unknown",
        )
        request.user = AnonymousUser()

        response = self.middleware.check_rate_limit(request)
        assert response is None

    def test_missing_ip_fails_closed_when_debug_is_false(self, settings):
        """Production must not let anonymous traffic bypass rate limits on missing IP."""
        settings.DEBUG = False
        request = self.factory.post(
            "/search-results/",
            HTTP_HX_REQUEST="true",
            REMOTE_ADDR="",
        )
        request.user = AnonymousUser()

        response = self.middleware.check_rate_limit(request)
        assert response is not None
        assert response.status_code == 429
        assert "Unable to verify your client address" in response.content.decode()

    def test_missing_ip_allowed_when_debug_is_true(self, settings):
        """Local development preserves permissive behavior when IP is absent."""
        settings.DEBUG = True
        request = self.factory.post(
            "/search-results/",
            HTTP_HX_REQUEST="true",
            REMOTE_ADDR="",
        )
        request.user = AnonymousUser()

        response = self.middleware.check_rate_limit(request)
        assert response is None

    def test_concurrent_anonymous_search_is_blocked_while_first_is_in_flight(self, settings):
        """A second concurrent POST from the same IP cannot slip past before
        SearchHistory is written."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        nested_responses = []

        def slow_view(req):
            # Simulate a second request from the same IP arriving mid-flight.
            second = self._asking("second question", "2010-06-01")
            nested_responses.append(self.middleware(second))
            return JsonResponse({"status": "ok"})

        middleware = RateLimitMiddleware(slow_view)
        self.middleware = middleware
        first = self._asking("first question", "2010-06-01")

        first_response = middleware(first)

        assert first_response.status_code == 200
        assert len(nested_responses) == 1
        assert nested_responses[0].status_code == 429

        # Once the first request finishes, the in-flight slot is released.
        third = self._asking("third question", "2010-06-01")
        third_response = RateLimitMiddleware(
            MagicMock(return_value=JsonResponse({"status": "ok"}))
        )(third)
        assert third_response.status_code == 200

    def test_inflight_slot_is_released_when_view_raises(self, settings):
        """An unhandled view exception must still release the IP's slot."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10

        def failing_view(req):
            raise RuntimeError("boom")

        middleware = RateLimitMiddleware(failing_view)
        with pytest.raises(RuntimeError, match="boom"):
            middleware(self._asking("first", "2010-06-01"))

        ok_middleware = RateLimitMiddleware(
            MagicMock(return_value=JsonResponse({"status": "ok"}))
        )
        response = ok_middleware(self._asking("second", "2010-06-01"))
        assert response.status_code == 200


class TestSecurityHeadersMiddleware:
    def setup_method(self):
        self.factory = RequestFactory()

    def test_emits_csp_report_only_and_permissions_policy_when_configured(self, settings):
        settings.CONTENT_SECURITY_POLICY_REPORT_ONLY = (
            "default-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        )
        settings.PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=()"
        middleware = SecurityHeadersMiddleware(lambda req: JsonResponse({"ok": True}))

        response = middleware(self.factory.get("/"))

        csp = response["Content-Security-Policy-Report-Only"]
        assert "object-src 'none'" in csp
        assert "base-uri 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert response["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"

    def test_omits_headers_when_unconfigured(self, settings):
        settings.CONTENT_SECURITY_POLICY_REPORT_ONLY = ""
        settings.PERMISSIONS_POLICY = ""
        middleware = SecurityHeadersMiddleware(lambda req: JsonResponse({"ok": True}))

        response = middleware(self.factory.get("/"))

        assert "Content-Security-Policy-Report-Only" not in response
        assert "Permissions-Policy" not in response
