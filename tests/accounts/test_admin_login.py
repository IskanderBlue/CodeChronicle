"""The admin login goes through allauth, which limits password attempts."""

import pytest
from django.test import Client
from django.urls import reverse

from core.models import User


@pytest.mark.django_db
class TestAdminLogin:
    def test_an_anonymous_visitor_goes_to_the_site_login(self) -> None:
        response = Client().get(reverse("admin:login"), {"next": "/admin/core/"})
        assert response.status_code == 302
        assert response["Location"] == "/accounts/login/?next=%2Fadmin%2Fcore%2F"

    def test_the_admin_form_does_not_accept_a_password(self) -> None:
        User.objects.create_superuser(email="boss@example.com", password="right-pw-9")
        client = Client()
        response = client.post(
            reverse("admin:login"),
            {"username": "boss@example.com", "password": "right-pw-9"},
        )
        assert response["Location"].startswith("/accounts/login/")
        assert "_auth_user_id" not in client.session

    def test_a_signed_in_reader_who_is_not_staff_is_refused(self) -> None:
        client = Client()
        client.force_login(User.objects.create_user(email="reader@example.com"))
        assert client.get(reverse("admin:login")).status_code == 403

    def test_a_signed_in_staff_account_opens_the_admin(self) -> None:
        client = Client()
        client.force_login(
            User.objects.create_superuser(email="boss@example.com", password="x")
        )
        assert client.get(reverse("admin:index")).status_code == 200
