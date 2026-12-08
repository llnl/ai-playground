"""Regression tests for card ownership and contact-based permissions."""

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from .authorization import can_manage_card, manageable_cards
from .models import AgentProfile, Cards


def ownership(email: str) -> list[dict]:
    """Return valid ownership metadata containing one contact email."""
    return [
        {
            "owner_name": "Applied AI Team",
            "owner_type": "team",
            "contact_emails": [email],
            "institutions": ["Example Laboratory"],
        }
    ]


class CardPermissionsTests(TestCase):
    """Exercise owner, contact, blank-email, and staff authorization."""

    def setUp(self) -> None:
        """Create representative users and an agent card."""
        users = get_user_model().objects
        self.owner = users.create_user(username="owner")
        self.user = users.create_user(username="proxy-user")
        self.contact = users.create_user(username="contact", email="contact@example.org")
        self.card = Cards.objects.create(
            owner=self.owner,
            name="Another user's card",
            short_description="A protected card.",
            long_description="Only its owner, contacts, or staff may change this card.",
            resource_type=Cards.ResourceType.AGENT,
            domain="Automation",
            ownership_contacts=ownership(self.contact.email),
        )
        AgentProfile.objects.create(card=self.card, primary_purpose="Test permission behavior")

    def test_blank_email_matches_only_owned_cards(self) -> None:
        """Never grant contact access to an account with a blank email."""
        owned = Cards.objects.create(
            owner=self.user,
            name="Owned card",
            short_description="Owned.",
            long_description="A card owned by the blank-email user.",
            resource_type=Cards.ResourceType.AGENT,
            domain="Automation",
            ownership_contacts=ownership("owner@example.org"),
        )
        AgentProfile.objects.create(card=owned, primary_purpose="Test ownership access")
        self.assertEqual(list(manageable_cards(Cards.objects.all(), self.user)), [owned])

    def test_nonempty_contact_matches_listed_card(self) -> None:
        """Grant management access to a listed ownership contact."""
        self.assertEqual(list(manageable_cards(Cards.objects.all(), self.contact)), [self.card])

    def test_shared_policy_covers_every_management_role(self) -> None:
        """Grant management through owner, contact, staff, and superuser roles."""
        staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        superuser = get_user_model().objects.create_user(username="superuser", is_superuser=True)
        for user in (self.owner, self.contact, staff, superuser):
            with self.subTest(user=user.username):
                self.assertTrue(can_manage_card(user, self.card))
        self.assertFalse(can_manage_card(self.user, self.card))

    def test_blank_email_cannot_update_or_delete_another_users_card(self) -> None:
        """Reject update and deletion routes for an unrelated blank-email user."""
        self.client.force_login(self.user)
        for route in ("cards:card_update", "cards:card_delete"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(route, args=[self.card.pk])).status_code, 404)

    def test_detail_controls_follow_management_permissions(self) -> None:
        """Keep detail-page controls consistent with server authorization."""
        update_url = reverse("cards:card_update", args=[self.card.pk])
        delete_trigger = f"document.getElementById('delete-card-{self.card.pk}').showModal()"
        content = render_to_string(
            "cards/detail.html",
            {"user": self.user, "card": self.card, "can_manage_card": can_manage_card(self.user, self.card)},
        )
        self.assertNotIn(update_url, content)
        self.assertNotIn(delete_trigger, content)
        for permitted_user in (self.owner, self.contact):
            with self.subTest(user=permitted_user.username):
                content = render_to_string(
                    "cards/detail.html",
                    {
                        "user": permitted_user,
                        "card": self.card,
                        "can_manage_card": can_manage_card(permitted_user, self.card),
                    },
                )
                self.assertIn(update_url, content)
                self.assertIn(delete_trigger, content)

    def test_staff_and_superusers_retain_access_without_email(self) -> None:
        """Preserve administrative access independently of ownership contacts."""
        for flag in ("is_staff", "is_superuser"):
            with self.subTest(flag=flag):
                setattr(self.user, flag, True)
                self.user.save(update_fields=[flag])
                self.client.force_login(self.user)
                for route in ("cards:card_update", "cards:card_delete"):
                    self.assertEqual(self.client.get(reverse(route, args=[self.card.pk])).status_code, 200)
                setattr(self.user, flag, False)
                self.user.save(update_fields=[flag])
