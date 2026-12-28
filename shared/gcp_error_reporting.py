"""Stdlib logging handler that reports ERROR+ events to GCP Error Reporting.

Uses the ``events:report`` REST endpoint via ``google-auth`` (already installed
for ``google-cloud-secret-manager``), so production needs no extra dependency,
no VM Ops Agent, and no Docker log-driver reconfiguration.  Reports are sent
on a small background thread pool so a stalled Google endpoint never blocks a
gunicorn worker, and failures are written to stderr rather than re-logged.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import google.auth
from google.auth.transport.requests import AuthorizedSession

_REPORT_URL_TEMPLATE = (
    "https://clouderrorreporting.googleapis.com/v1beta1/projects/{project_id}/events:report"
)
_CLOUD_PLATFORM_SCOPE = ("https://www.googleapis.com/auth/cloud-platform",)

# Mask secret tokens in URL paths and email addresses anywhere in the report
# (both ``httpRequest.url`` and ``message``, since Django writes the request
# path into ``Internal Server Error: <path>`` and SMTP exceptions embed
# recipient addresses).
_SENSITIVE_TEXT_PATTERNS = (
    (re.compile(r"(/team/join/)[^/\s'\"<>]+"), r"\1<redacted>"),
    (re.compile(r"(/accounts/confirm-email/)[^/\s'\"<>]+"), r"\1<redacted>"),
    (re.compile(r"(/accounts/password/reset/key/)[^/\s'\"<>]+"), r"\1<redacted>"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "<redacted-email>"),
)


def _sanitize_text(text: str) -> str:
    for pattern, replacement in _SENSITIVE_TEXT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class GcpErrorReportingHandler(logging.Handler):
    """Send ``ERROR`` and ``CRITICAL`` log records to GCP Error Reporting."""

    def __init__(
        self,
        project_id: str,
        *,
        service: str = "codechronicle",
        version: str = "",
        timeout: float = 5.0,
        async_send: bool = True,
        level: int = logging.ERROR,
    ) -> None:
        super().__init__(level=level)
        self.project_id = project_id.strip()
        self.service = service
        self.version = version
        self.timeout = timeout
        self.async_send = async_send
        self._session: Any = None
        self._session_lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = (
            ThreadPoolExecutor(max_workers=2, thread_name_prefix="gcp-err")
            if async_send
            else None
        )

    def _get_session(self) -> Any:
        if self._session is not None:
            return self._session
        with self._session_lock:
            if self._session is None:
                credentials, _ = google.auth.default(scopes=_CLOUD_PLATFORM_SCOPE)
                self._session = AuthorizedSession(credentials)
        return self._session

    def build_payload(self, record: logging.LogRecord) -> dict[str, Any]:
        """Build a PII-free ``ReportedErrorEvent`` payload for GCP."""
        service_context: dict[str, str] = {"service": self.service}
        if self.version:
            service_context["version"] = self.version

        message = _sanitize_text(self.format(record))
        context: dict[str, Any] = {}

        # GCP requires either a stack trace in ``message`` or ``reportLocation``.
        # Supplying ``reportLocation`` when there is no exc_info lets plain
        # ``logger.error(...)`` calls group cleanly alongside unhandled 500s.
        if not record.exc_info:
            context["reportLocation"] = {
                "filePath": record.pathname,
                "lineNumber": record.lineno,
                "functionName": record.funcName,
            }

        request = getattr(record, "request", None)
        if request is not None:
            http_context: dict[str, Any] = {}
            method = getattr(request, "method", None)
            if isinstance(method, str) and method:
                http_context["method"] = method
            # Path only — omit query strings and mask token segments so search
            # terms or invitation/auth tokens never leave the host.
            path = getattr(request, "path", None)
            if isinstance(path, str) and path:
                http_context["url"] = _sanitize_text(path)
            status_code = getattr(record, "status_code", None)
            if isinstance(status_code, int):
                http_context["responseStatusCode"] = status_code
            if http_context:
                context["httpRequest"] = http_context

        payload: dict[str, Any] = {
            "serviceContext": service_context,
            "message": message,
        }
        if context:
            payload["context"] = context
        return payload

    def _send_payload(self, payload: dict[str, Any]) -> None:
        url = _REPORT_URL_TEMPLATE.format(project_id=self.project_id)
        try:
            session = self._get_session()
            response = session.post(url, json=payload, timeout=self.timeout)
            if response.status_code >= 400:
                sys.stderr.write(
                    f"gcp_error_reporting: HTTP {response.status_code} reporting error\n"
                )
        except Exception as exc:  # pragma: no cover - defensive fallback
            sys.stderr.write(f"gcp_error_reporting: failed to report error: {exc}\n")

    def emit(self, record: logging.LogRecord) -> None:
        if not self.project_id or record.name == __name__:
            return
        try:
            payload = self.build_payload(record)
        except Exception:
            self.handleError(record)
            return

        if self._executor is not None:
            try:
                self._executor.submit(self._send_payload, payload)
            except RuntimeError:
                # Interpreter shutting down; drop silently.
                pass
        else:
            self._send_payload(payload)

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None
        super().close()
