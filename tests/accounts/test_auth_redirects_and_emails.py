"""Tests for ?next= redirects across login/signup/confirmation and confirmation email copy."""

from __future__ import annotations

import re

import pytest
from allauth.account.models import EmailAddress
from django.core import mail
from django.test import Client, override_settings
from django.urls import reverse

from core.models import User


@pytest.mark.django_db
class TestAuthNextRedirects:
    def test_login_form_preserves_next_parameter(self, client: Client) -> None:
        user = User.objects.create_user(
            email="buyer@example.com", password="CorrectHorseBattery99!"
        )
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True
        )

        get_resp = client.get(f"{reverse('account_login')}?next=/pricing/")
        assert get_resp.status_code == 200
        assert 'name="next"' in get_resp.content.decode()
        assert 'value="/pricing/"' in get_resp.content.decode()

        post_resp = client.post(
            reverse("account_login"),
            {
                "login": "buyer@example.com",
                "password": "CorrectHorseBattery99!",
                "next": "/pricing/",
            },
        )
        assert post_resp.status_code == 302
        assert post_resp["Location"] == "/pricing/"

    @override_settings(ACCOUNT_EMAIL_VERIFICATION="optional")
    def test_signup_optional_verification_redirects_to_next(self, client: Client) -> None:
        get_resp = client.get(f"{reverse('account_signup')}?next=/pricing/")
        body = get_resp.content.decode()
        assert 'name="next"' in body
        assert 'value="/pricing/"' in body
        assert "/accounts/login/?next=%2Fpricing%2F" in body

        post_resp = client.post(
            reverse("account_signup"),
            {
                "email": "newbuyer@example.com",
                "password1": "CorrectHorseBattery99!",
                "password2": "CorrectHorseBattery99!",
                "terms_accepted": "on",
                "next": "/pricing/",
            },
        )
        assert post_resp.status_code == 302
        assert post_resp["Location"] == "/pricing/"

    @override_settings(ACCOUNT_EMAIL_VERIFICATION="mandatory")
    def test_signup_mandatory_verification_carries_next_through_confirm_to_login(
        self, client: Client
    ) -> None:
        mail.outbox.clear()
        post_resp = client.post(
            reverse("account_signup"),
            {
                "email": "confirmbuyer@example.com",
                "password1": "CorrectHorseBattery99!",
                "password2": "CorrectHorseBattery99!",
                "terms_accepted": "on",
                "next": "/pricing/",
            },
        )
        assert post_resp.status_code == 302
        confirm_emails = [
            m for m in mail.outbox if m.to == ["confirmbuyer@example.com"]
        ]
        assert len(confirm_emails) == 1

        confirm_match = re.search(
            r"(/accounts/confirm-email/[^\s]+)", str(confirm_emails[0].body)
        )
        assert confirm_match is not None
        confirm_path = confirm_match.group(1)

        confirm_resp = client.post(confirm_path)
        assert confirm_resp.status_code == 302
        assert confirm_resp["Location"] == "/accounts/login/?next=%2Fpricing%2F"

        login_get = client.get(confirm_resp["Location"])
        assert 'name="next"' in login_get.content.decode()
        assert 'value="/pricing/"' in login_get.content.decode()


@pytest.mark.django_db
class TestConfirmationEmailTemplates:
    @override_settings(ACCOUNT_EMAIL_VERIFICATION="mandatory")
    def test_signup_email_uses_signup_template(self, client: Client) -> None:
        mail.outbox.clear()
        client.post(
            reverse("account_signup"),
            {
                "email": "fresh@example.com",
                "password1": "CorrectHorseBattery99!",
                "password2": "CorrectHorseBattery99!",
                "terms_accepted": "on",
            },
        )
        confirm_emails = [m for m in mail.outbox if m.to == ["fresh@example.com"]]
        assert len(confirm_emails) == 1
        body = str(confirm_emails[0].body)
        assert "activate your CodeChronicle account" in body
        assert "Ontario Building Code 2006" in body

    def test_secondary_email_confirmation_does_not_name_primary_or_claim_activation(
        self, client: Client
    ) -> None:
        user = User.objects.create_user(
            email="primary@example.com", password="CorrectHorseBattery99!"
        )
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True
        )
        client.force_login(user)

        mail.outbox.clear()
        resp = client.post(
            reverse("account_email"),
            {"email": "secondary@example.com", "action_add": ""},
        )
        assert resp.status_code == 302
        assert len(mail.outbox) == 1
        assert mail.outbox[0].to == ["secondary@example.com"]
        body = mail.outbox[0].body
        assert "Confirm this email address for your CodeChronicle account." in body
        assert "primary@example.com" not in body
        assert "activate your CodeChronicle account" not in body
