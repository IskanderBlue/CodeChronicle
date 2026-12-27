"""What ``settings.production`` decides at import, in a process of its own.

The suite runs on the development settings, and the production module reads its
environment once, so each case needs a new interpreter.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(secret_key: str, code: str = "") -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        # Empty rather than absent: ``load_dotenv`` fills in an absent name
        # from the developer's own ``.env``.
        "GCP_PROJECT_ID": "",
        "DJANGO_SECRET_KEY": "",
        "SECRET_KEY": secret_key,
        "DATABASE_URL": "postgresql://u:p@localhost/none",
    }
    return subprocess.run(
        [sys.executable, "-c", f"import code_chronicle.settings.production as s\n{code}"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )


@pytest.mark.parametrize("key", ["", "django-insecure-dev-key-change-in-production"])
def test_a_public_or_empty_secret_key_stops_the_start(key: str):
    result = _load(key)
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr


def test_a_real_key_starts_with_the_shared_login_counts():
    result = _load(
        "a-private-key",
        "print(s.ALLAUTH_TRUSTED_CLIENT_IP_HEADER, s.CACHES['default']['BACKEND'])",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "CF-Connecting-IP",
        "django.core.cache.backends.filebased.FileBasedCache",
    ]


def test_production_configures_csp_report_only_and_permissions_policy():
    result = _load(
        "a-private-key",
        "print(s.CONTENT_SECURITY_POLICY_REPORT_ONLY)\nprint(s.PERMISSIONS_POLICY)",
    )
    assert result.returncode == 0, result.stderr
    csp, permissions = result.stdout.strip().splitlines()
    assert "object-src 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert permissions == "camera=(), microphone=(), geolocation=()"
