"""Tests for ``manage.py set_site_domain``."""

from io import StringIO

import pytest
from django.contrib.sites.models import Site
from django.core.management import call_command
from django.core.management.base import CommandError


@pytest.mark.django_db
class TestSetSiteDomainCommand:
    def test_explicit_domain_and_name(self, settings) -> None:
        out = StringIO()
        call_command(
            "set_site_domain",
            "--domain",
            "app.codechronicle.ca",
            "--name",
            "CodeChronicle Prod",
            stdout=out,
        )
        site = Site.objects.get(pk=settings.SITE_ID)
        assert site.domain == "app.codechronicle.ca"
        assert site.name == "CodeChronicle Prod"
        assert "app.codechronicle.ca" in out.getvalue()

    def test_falls_back_to_first_non_wildcard_allowed_host(self, settings) -> None:
        settings.ALLOWED_HOSTS = ["*", "codechronicle.ca", "localhost"]
        out = StringIO()
        call_command("set_site_domain", stdout=out)

        site = Site.objects.get(pk=settings.SITE_ID)
        assert site.domain == "codechronicle.ca"
        assert site.name == "CodeChronicle"
        assert "codechronicle.ca" in out.getvalue()

    def test_rejects_wildcard_only_allowed_hosts(self, settings) -> None:
        settings.ALLOWED_HOSTS = ["*", "  "]
        with pytest.raises(CommandError, match="ALLOWED_HOSTS has no usable entry"):
            call_command("set_site_domain")
