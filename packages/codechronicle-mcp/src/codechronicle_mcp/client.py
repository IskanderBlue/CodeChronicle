"""Thin HTTP client for the CodeChronicle REST API."""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = "https://www.codechronicle.ca"
DEFAULT_TIMEOUT_SECONDS = 60.0


class CodeChronicleError(RuntimeError):
    """Raised when the CodeChronicle API returns an error or cannot be reached."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class CodeChronicleClient:
    """Minimal authenticated client wrapping CodeChronicle's four core endpoints."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        resolved_key = (
            api_key if api_key is not None else os.environ.get("CODECHRONICLE_API_KEY", "")
        )
        if not resolved_key.strip():
            raise CodeChronicleError(
                "CODECHRONICLE_API_KEY is required. Create a key at "
                "https://www.codechronicle.ca/settings/#api."
            )
        resolved_base = (
            base_url
            if base_url is not None
            else os.environ.get("CODECHRONICLE_BASE_URL", DEFAULT_BASE_URL)
        )
        self.api_key = resolved_key.strip()
        self.base_url = resolved_base.rstrip("/")
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url = f"{url}?{urlencode(clean)}"

        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "User-Agent": "codechronicle-mcp/0.1.0",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        req = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return dict(json.loads(raw))
        except HTTPError as exc:
            detail = exc.reason
            try:
                err_payload = json.loads(exc.read().decode("utf-8"))
                detail = err_payload.get("error") or err_payload.get("detail") or detail
            except (ValueError, UnicodeDecodeError):
                pass
            raise CodeChronicleError(
                f"CodeChronicle API error ({exc.code}): {detail}",
                status_code=exc.code,
            ) from exc
        except TimeoutError as exc:
            raise CodeChronicleError(
                f"CodeChronicle API request timed out after {self.timeout:.0f}s."
            ) from exc
        except URLError as exc:
            raise CodeChronicleError(
                f"Could not reach CodeChronicle API at {self.base_url}: {exc.reason}"
            ) from exc
        except OSError as exc:
            raise CodeChronicleError(
                f"Network error talking to CodeChronicle API at {self.base_url}: {exc}"
            ) from exc

    def search(
        self,
        query: str,
        *,
        on_date: str | None = None,
        province: str | None = None,
    ) -> dict[str, Any]:
        """Run ``POST /api/search``."""
        payload: dict[str, Any] = {"query": query}
        if on_date:
            payload["date"] = on_date
        if province:
            payload["province"] = province
        return self._request("POST", "/api/search", body=payload)

    def get_provision(
        self,
        edition: str,
        provision_id: str,
        *,
        division: str = "",
        on_date: str | None = None,
        version: int | None = None,
    ) -> dict[str, Any]:
        """Run ``GET /api/provision``."""
        params: dict[str, Any] = {
            "edition": edition,
            "id": provision_id,
            "division": division,
        }
        if on_date:
            params["on"] = on_date
        if version is not None:
            params["version"] = version
        return self._request("GET", "/api/provision", params=params)

    def compare_versions(
        self,
        a: str,
        b: str,
        *,
        force_redline: bool = False,
    ) -> dict[str, Any]:
        """Run ``GET /api/compare``."""
        params: dict[str, Any] = {"a": a, "b": b}
        if force_redline:
            params["force_redline"] = "true"
        return self._request("GET", "/api/compare", params=params)

    def check_permit(
        self,
        version_ref: str,
        *,
        permit_kind: str = "building",
        applied_on: str | None = None,
        issued_on: str | None = None,
        answers: dict[str, bool | None] | None = None,
        facts: str = "",
    ) -> dict[str, Any]:
        """Run ``POST /api/permit-check``."""
        payload: dict[str, Any] = {
            "version_ref": version_ref,
            "permit_kind": permit_kind,
        }
        if applied_on:
            payload["applied_on"] = applied_on
        if issued_on:
            payload["issued_on"] = issued_on
        if answers is not None:
            payload["answers"] = answers
        if facts:
            payload["facts"] = facts
        return self._request("POST", "/api/permit-check", body=payload)
