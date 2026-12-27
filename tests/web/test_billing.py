"""Stripe billing views and webhook integrity tests."""

from __future__ import annotations

from typing import Any

import pytest
import stripe
from django.test import Client
from django.urls import reverse
from djstripe.models import Customer, Subscription

from accounts.signals.stripe_handlers import handle_subscription_created
from core.models import Membership, Organization, User
from web.views.billing import _sync_customer_after_checkout, _use_stripe_key, billing_organization


def _make_org(
    name: str,
    *,
    with_customer: bool = False,
    active_sub: bool = False,
) -> Organization:
    org = Organization.objects.create(name=name, email=f"{name.lower()}@example.com")
    if with_customer or active_sub:
        customer = Customer.objects.create(
            id=f"cus_{org.pk}_{name.lower()}",
            livemode=False,
            subscriber=org,
            stripe_data={"id": f"cus_{org.pk}_{name.lower()}", "object": "customer"},
        )
        if active_sub:
            Subscription.objects.create(
                id=f"sub_{org.pk}_{name.lower()}",
                livemode=False,
                customer=customer,
                stripe_data={
                    "id": f"sub_{org.pk}_{name.lower()}",
                    "object": "subscription",
                    "status": "active",
                    "items": {"data": [{"quantity": 2}]},
                },
            )
    return org


class _FakeSubList:
    def __init__(self, items: list[dict[str, Any]] | None = None) -> None:
        self._items = items or []

    def auto_paging_iter(self):
        return iter(self._items)


class _FakeEvent:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data


@pytest.mark.django_db
class TestStripeSuccessOrgLinking:
    """stripe_success must link the Stripe customer to the org named in metadata."""

    def test_team_purchase_links_to_firm_org_not_existing_personal_org(
        self, monkeypatch
    ) -> None:
        buyer = User.objects.create_user(email="buyer@example.com", password="pw")
        personal_org = _make_org("Personal")
        Membership.objects.create(
            organization=personal_org, user=buyer, role=Membership.Role.ADMIN
        )
        firm_org = _make_org("Acme")
        Membership.objects.create(
            organization=firm_org, user=buyer, role=Membership.Role.ADMIN
        )

        stripe_customer_payload = {
            "id": "cus_firm_123",
            "object": "customer",
            "livemode": False,
            "metadata": {
                "django_organization_id": str(firm_org.id),
                "django_user_id": str(buyer.id),
            },
        }

        monkeypatch.setattr(
            "stripe.checkout.Session.retrieve",
            lambda _sid: type(
                "Session",
                (),
                {"client_reference_id": str(buyer.id), "customer": "cus_firm_123"},
            )(),
        )
        monkeypatch.setattr(
            "stripe.Customer.retrieve",
            lambda _cid: stripe_customer_payload,
        )
        monkeypatch.setattr(
            "djstripe.models.Customer.sync_from_stripe_data",
            lambda data: Customer.objects.get(id=data["id"]),
        )
        monkeypatch.setattr(
            "stripe.Subscription.list",
            lambda **_kwargs: _FakeSubList(),
        )

        client = Client()
        client.force_login(buyer)
        response = client.get(reverse("web:stripe_success") + "?session_id=cs_test_1")

        assert response.status_code == 200
        customer = Customer.objects.get(id="cus_firm_123")
        assert customer.subscriber == firm_org
        assert not personal_org.djstripe_customers.exists()

    def test_metadata_for_unadministered_org_does_not_mislink_to_personal_org(
        self, monkeypatch
    ) -> None:
        buyer = User.objects.create_user(email="buyer@example.com", password="pw")
        personal_org = _make_org("Personal")
        Membership.objects.create(
            organization=personal_org, user=buyer, role=Membership.Role.ADMIN
        )
        other_org = _make_org("OtherFirm")

        stripe_customer_payload = {
            "id": "cus_other_456",
            "object": "customer",
            "livemode": False,
            "metadata": {"django_organization_id": str(other_org.id)},
        }
        monkeypatch.setattr("stripe.Customer.retrieve", lambda _cid: stripe_customer_payload)
        monkeypatch.setattr(
            "djstripe.models.Customer.sync_from_stripe_data",
            lambda data: Customer.objects.get(id=data["id"]),
        )
        monkeypatch.setattr("stripe.Subscription.list", lambda **_kwargs: _FakeSubList())

        _sync_customer_after_checkout(buyer, "cus_other_456")

        customer = Customer.objects.get(id="cus_other_456")
        assert customer.subscriber is None

    def test_missing_metadata_falls_back_only_for_single_personal_org(
        self, monkeypatch
    ) -> None:
        buyer = User.objects.create_user(email="solo@example.com", password="pw")
        personal_org = _make_org("Solo")
        Membership.objects.create(
            organization=personal_org, user=buyer, role=Membership.Role.ADMIN
        )

        stripe_customer_payload = {
            "id": "cus_solo_789",
            "object": "customer",
            "livemode": False,
            "metadata": {},
        }
        monkeypatch.setattr("stripe.Customer.retrieve", lambda _cid: stripe_customer_payload)
        monkeypatch.setattr(
            "djstripe.models.Customer.sync_from_stripe_data",
            lambda data: Customer.objects.get(id=data["id"]),
        )
        monkeypatch.setattr("stripe.Subscription.list", lambda **_kwargs: _FakeSubList())

        _sync_customer_after_checkout(buyer, "cus_solo_789")

        customer = Customer.objects.get(id="cus_solo_789")
        assert customer.subscriber == personal_org


@pytest.mark.django_db
class TestStripeLiveModeSelection:
    """Stripe key and livemode must key off STRIPE_LIVE_MODE, not DEBUG."""

    def test_test_mode_with_debug_false_uses_test_key_and_livemode_false(
        self, monkeypatch, settings
    ) -> None:
        settings.DEBUG = False
        settings.STRIPE_LIVE_MODE = False
        settings.STRIPE_TEST_SECRET_KEY = "sk_test_expected"
        settings.STRIPE_LIVE_SECRET_KEY = "sk_live_forbidden"

        _use_stripe_key()
        assert stripe.api_key == "sk_test_expected"

        buyer = User.objects.create_user(email="staging@example.com", password="pw")
        org = _make_org("Staging")
        Membership.objects.create(organization=org, user=buyer, role=Membership.Role.ADMIN)

        monkeypatch.setattr(
            "stripe.Customer.retrieve",
            lambda _cid: {
                "id": "cus_staging",
                "object": "customer",
                "metadata": {"django_organization_id": str(org.id)},
            },
        )
        monkeypatch.setattr(
            "djstripe.models.Customer.sync_from_stripe_data",
            lambda data: Customer.objects.get(id=data["id"]),
        )
        monkeypatch.setattr("stripe.Subscription.list", lambda **_kwargs: _FakeSubList())

        _sync_customer_after_checkout(buyer, "cus_staging")

        customer = Customer.objects.get(id="cus_staging")
        assert customer.livemode is False

    def test_live_mode_with_debug_true_uses_live_key(self, settings) -> None:
        settings.DEBUG = True
        settings.STRIPE_LIVE_MODE = True
        settings.STRIPE_TEST_SECRET_KEY = "sk_test_unused"
        settings.STRIPE_LIVE_SECRET_KEY = "sk_live_expected"

        _use_stripe_key()
        assert stripe.api_key == "sk_live_expected"


@pytest.mark.django_db
class TestBillingPortalAndDuplicateCheckout:
    """Multi-org portal selection, StripeError handling, and duplicate-checkout guard."""

    def test_billing_organization_prefers_paid_firm_over_empty_older_personal_org(
        self,
    ) -> None:
        user = User.objects.create_user(email="admin@firm.ca", password="pw")
        empty_personal = _make_org("EmptyPersonal", with_customer=False)
        Membership.objects.create(
            organization=empty_personal, user=user, role=Membership.Role.ADMIN
        )
        paid_firm = _make_org("PaidFirm", active_sub=True)
        Membership.objects.create(
            organization=paid_firm, user=user, role=Membership.Role.ADMIN
        )

        assert billing_organization(user) == paid_firm

    def test_portal_opens_paid_firm_when_older_personal_org_has_no_customer(
        self, monkeypatch
    ) -> None:
        user = User.objects.create_user(email="admin@firm.ca", password="pw")
        empty_personal = _make_org("EmptyPersonal", with_customer=False)
        Membership.objects.create(
            organization=empty_personal, user=user, role=Membership.Role.ADMIN
        )
        paid_firm = _make_org("PaidFirm", active_sub=True)
        Membership.objects.create(
            organization=paid_firm, user=user, role=Membership.Role.ADMIN
        )

        captured: dict[str, Any] = {}

        def fake_portal_create(**kwargs):
            captured.update(kwargs)
            return type("Portal", (), {"url": "https://billing.stripe.test/session"})()

        monkeypatch.setattr("stripe.billing_portal.Session.create", fake_portal_create)

        client = Client()
        client.force_login(user)
        response = client.post(reverse("web:stripe_portal"))

        assert response.status_code == 302
        assert response["Location"] == "https://billing.stripe.test/session"
        paid_customer = paid_firm.djstripe_customers.first()
        assert paid_customer is not None
        assert captured["customer"] == paid_customer.id

    def test_portal_respects_explicit_organization_id_for_admin(
        self, monkeypatch
    ) -> None:
        user = User.objects.create_user(email="multi@firm.ca", password="pw")
        firm_a = _make_org("FirmA", active_sub=True)
        firm_b = _make_org("FirmB", with_customer=True)
        Membership.objects.create(
            organization=firm_a, user=user, role=Membership.Role.ADMIN
        )
        Membership.objects.create(
            organization=firm_b, user=user, role=Membership.Role.ADMIN
        )

        captured: dict[str, Any] = {}

        def fake_portal_create(**kwargs):
            captured.update(kwargs)
            return type("Portal", (), {"url": "https://billing.stripe.test/firm-b"})()

        monkeypatch.setattr("stripe.billing_portal.Session.create", fake_portal_create)

        client = Client()
        client.force_login(user)
        response = client.post(
            reverse("web:stripe_portal"), {"organization_id": str(firm_b.id)}
        )

        assert response.status_code == 302
        firm_b_customer = firm_b.djstripe_customers.first()
        assert firm_b_customer is not None
        assert captured["customer"] == firm_b_customer.id

    def test_portal_rejects_explicit_organization_id_for_non_admin(
        self, monkeypatch
    ) -> None:
        user = User.objects.create_user(email="member@firm.ca", password="pw")
        firm = _make_org("Firm", active_sub=True)
        Membership.objects.create(
            organization=firm, user=user, role=Membership.Role.MEMBER
        )

        called = False

        def fake_portal_create(**_kwargs):
            nonlocal called
            called = True
            return type("Portal", (), {"url": "https://billing.stripe.test/nope"})()

        monkeypatch.setattr("stripe.billing_portal.Session.create", fake_portal_create)

        client = Client()
        client.force_login(user)
        response = client.post(
            reverse("web:stripe_portal"), {"organization_id": str(firm.id)}
        )

        assert response.status_code == 302
        assert response["Location"] == reverse("web:pricing")
        assert not called

    def test_portal_handles_stripe_error_gracefully(self, monkeypatch) -> None:
        user = User.objects.create_user(email="admin@firm.ca", password="pw")
        firm = _make_org("Firm", active_sub=True)
        Membership.objects.create(
            organization=firm, user=user, role=Membership.Role.ADMIN
        )

        def fail_portal_create(**_kwargs):
            raise stripe.APIConnectionError("network down")

        monkeypatch.setattr("stripe.billing_portal.Session.create", fail_portal_create)

        client = Client()
        client.force_login(user)
        response = client.post(reverse("web:stripe_portal"))

        assert response.status_code == 302
        assert response["Location"] == reverse("web:user_settings") + "#account"

    def test_checkout_blocks_duplicate_active_subscription(
        self, monkeypatch, settings
    ) -> None:
        settings.STRIPE_PRO_PRICE_ID = "price_pro"
        user = User.objects.create_user(email="pro@example.com", password="pw")
        personal = _make_org("ProUser", active_sub=True)
        # Single seat so it is personal.
        sub = personal.active_subscription
        assert sub is not None
        sub.stripe_data = dict(sub.stripe_data, items={"data": [{"quantity": 1}]})
        sub.save(update_fields=["stripe_data"])
        Membership.objects.create(
            organization=personal, user=user, role=Membership.Role.ADMIN
        )

        called = False

        def fail_if_called(**_kwargs):
            nonlocal called
            called = True
            return type("S", (), {"url": "https://stripe.test/dup"})()

        monkeypatch.setattr("stripe.checkout.Session.create", fail_if_called)

        client = Client()
        client.force_login(user)
        response = client.post(reverse("web:create_checkout_session"))

        assert response.status_code == 302
        assert response["Location"] == reverse("web:user_settings") + "#account"
        assert not called


@pytest.mark.django_db
class TestStripeWebhookMetadataGuard:
    """Non-integer django_organization_id must return cleanly instead of raising ValueError."""

    def test_non_integer_organization_id_is_ignored_without_error(self) -> None:
        customer = Customer.objects.create(
            id="cus_bad_meta",
            livemode=False,
            stripe_data={
                "id": "cus_bad_meta",
                "object": "customer",
                "metadata": {"django_organization_id": "not-a-number"},
            },
        )
        handle_subscription_created(
            None, _FakeEvent({"object": {"customer": "cus_bad_meta"}})
        )
        customer.refresh_from_db()
        assert customer.subscriber is None
