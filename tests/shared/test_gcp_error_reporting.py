"""Tests for ``shared.gcp_error_reporting.GcpErrorReportingHandler``."""

from __future__ import annotations

import logging
import sys
from unittest.mock import MagicMock

from django.test import RequestFactory

from shared.gcp_error_reporting import GcpErrorReportingHandler


def _make_record(
    msg: str = "boom",
    *,
    exc_info: object = None,
    request: object = None,
    status_code: int | None = None,
    name: str = "web.views.search",
) -> logging.LogRecord:
    record = logging.LogRecord(
        name=name,
        level=logging.ERROR,
        pathname="/app/web/views/search.py",
        lineno=42,
        msg=msg,
        args=(),
        exc_info=exc_info,  # type: ignore[arg-type]
    )
    if request is not None:
        record.request = request
    if status_code is not None:
        record.status_code = status_code
    return record


def test_exception_record_includes_traceback_and_omits_report_location():
    handler = GcpErrorReportingHandler("my-proj", service="codechronicle", async_send=False)
    try:
        raise ValueError("bad input")
    except ValueError:
        exc_info = sys.exc_info()

    payload = handler.build_payload(_make_record("Internal Server Error", exc_info=exc_info))

    assert payload["serviceContext"] == {"service": "codechronicle"}
    assert "ValueError: bad input" in payload["message"]
    assert "Traceback (most recent call last):" in payload["message"]
    assert "reportLocation" not in payload.get("context", {})


def test_non_exception_error_includes_report_location():
    handler = GcpErrorReportingHandler("my-proj", version="abc123", async_send=False)
    payload = handler.build_payload(_make_record("Stripe price missing"))

    assert payload["serviceContext"] == {"service": "codechronicle", "version": "abc123"}
    assert payload["context"]["reportLocation"] == {
        "filePath": "/app/web/views/search.py",
        "lineNumber": 42,
        "functionName": None,
    }


def test_django_request_attaches_method_path_and_status_without_querystring_or_pii():
    rf = RequestFactory()
    req = rf.get(
        "/search-results/?q=secret+query&email=user@example.com",
        HTTP_USER_AGENT="SecretAgent/1.0",
        REMOTE_ADDR="203.0.113.10",
    )
    handler = GcpErrorReportingHandler("my-proj", async_send=False)
    payload = handler.build_payload(
        _make_record("Internal Server Error", request=req, status_code=500, name="django.request")
    )

    http_ctx = payload["context"]["httpRequest"]
    assert http_ctx == {
        "method": "GET",
        "url": "/search-results/",
        "responseStatusCode": 500,
    }
    assert "secret" not in str(payload)
    assert "user@example.com" not in str(payload)
    assert "203.0.113.10" not in str(payload)
    assert "SecretAgent" not in str(payload)


def test_sensitive_token_paths_are_redacted_in_url_and_message():
    rf = RequestFactory()
    handler = GcpErrorReportingHandler("my-proj", async_send=False)
    cases = [
        ("/team/join/TOKENSECRET/", "/team/join/<redacted>/", "TOKENSECRET"),
        ("/accounts/confirm-email/abc123key/", "/accounts/confirm-email/<redacted>/", "abc123key"),
        (
            "/accounts/password/reset/key/1a-reset-secret/",
            "/accounts/password/reset/key/<redacted>/",
            "1a-reset-secret",
        ),
    ]
    for raw_path, expected_path, secret in cases:
        req = rf.get(raw_path)
        payload = handler.build_payload(
            _make_record(
                f"Internal Server Error: {raw_path}",
                request=req,
                status_code=500,
                name="django.request",
            )
        )
        assert payload["context"]["httpRequest"]["url"] == expected_path
        assert payload["message"] == f"Internal Server Error: {expected_path}"
        assert secret not in str(payload)


def test_email_addresses_in_message_are_redacted():
    handler = GcpErrorReportingHandler("my-proj", async_send=False)
    payload = handler.build_payload(
        _make_record("Could not send invitation 7: {'person@example.com': (550, b'User unknown')}")
    )
    assert "person@example.com" not in payload["message"]
    assert "<redacted-email>" in payload["message"]


def test_emit_posts_to_gcp_error_reporting_endpoint():
    handler = GcpErrorReportingHandler("demo-project", async_send=False)
    mock_session = MagicMock()
    mock_session.post.return_value.status_code = 200
    handler._session = mock_session

    handler.emit(_make_record("Unhandled failure"))

    mock_session.post.assert_called_once()
    args, kwargs = mock_session.post.call_args
    assert (
        args[0]
        == "https://clouderrorreporting.googleapis.com/v1beta1/projects/demo-project/events:report"
    )
    assert kwargs["timeout"] == 5.0
    assert kwargs["json"]["serviceContext"] == {"service": "codechronicle"}


def test_empty_project_id_is_noop():
    handler = GcpErrorReportingHandler("", async_send=False)
    mock_session = MagicMock()
    handler._session = mock_session

    handler.emit(_make_record("ignored"))

    mock_session.post.assert_not_called()


def test_http_error_writes_to_stderr_and_does_not_raise(capsys):
    handler = GcpErrorReportingHandler("demo-project", async_send=False)
    mock_session = MagicMock()
    mock_session.post.return_value.status_code = 403
    handler._session = mock_session

    handler.emit(_make_record("Unhandled failure"))

    captured = capsys.readouterr()
    assert "HTTP 403" in captured.err
