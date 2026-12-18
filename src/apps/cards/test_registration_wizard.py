"""Tests for draft-backed card registration."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from PIL import Image

from . import registration_wizard
from .models import Cards, RegistrationDraft
from .registration_resources import get_registration_resource
from .registration_steps import STEP_HANDLERS, get_step_handler
from .registration_wizard import STEP_SLUGS, StaleDraftAction, get_draft, publish_draft


class RegistrationWizardTests(TestCase):
    """Verify draft lifecycle and prerequisite enforcement."""

    def setUp(self) -> None:
        """Authenticate a registration user."""
        self.user = get_user_model().objects.create_user("wizard", "wizard@example.org", "password")
        self.client.force_login(self.user)

    def draft_identity(self) -> dict[str, str]:
        """Return hidden identity values for the user's current draft."""
        draft = RegistrationDraft.objects.get(owner=self.user)
        return {"draft_id": str(draft.pk), "draft_revision": str(draft.revision)}

    def post_step(self, step: str, data: dict[str, str]):
        """Submit a wizard step against the current draft revision."""
        if not RegistrationDraft.objects.filter(owner=self.user).exists():
            self.client.get(reverse("cards:card_create"))
        return self.client.post(
            reverse("cards:registration_step", kwargs={"step": step}),
            {**data, **self.draft_identity()},
        )

    @staticmethod
    def png_upload(name: str = "logo.png") -> SimpleUploadedFile:
        """Return a valid in-memory PNG for wizard upload tests."""
        content = BytesIO()
        Image.new("RGB", (1, 1), color="blue").save(content, format="PNG")
        return SimpleUploadedFile(name, content.getvalue(), content_type="image/png")

    def test_basic_step_requires_explicit_resource_type(self) -> None:
        """Do not default the first step to a resource type."""
        response = self.client.get(reverse("cards:card_create"))
        self.assertNotContains(response, 'name="resource_type" checked')
        self.assertContains(response, "What are you registering?")
        self.assertContains(response, "resource-type-grid")
        self.assertContains(response, 'value="agent"')
        self.assertContains(response, 'value="mcp_server"')
        self.assertContains(response, 'value="skill"')
        self.assertContains(response, 'type="file"')
        self.assertNotContains(response, "Add an optional logo")
        self.assertContains(response, "Registration progress")

    def test_anonymous_entry_redirects_to_login(self) -> None:
        """Require authentication before loading a registration draft."""
        self.client.logout()
        create_url = reverse("cards:card_create")
        response = self.client.get(create_url)
        self.assertRedirects(
            response,
            f"{reverse('login')}?next={create_url}",
            fetch_redirect_response=False,
        )

    def test_resource_definitions_centralize_profile_presentation(self) -> None:
        """Declare each type's prefix, details partial, and review groups together."""
        expected = {
            Cards.ResourceType.AGENT: ("agent", "cards/registration/details/agent.html"),
            Cards.ResourceType.MCP_SERVER: ("mcp", "cards/registration/details/mcp_server.html"),
            Cards.ResourceType.SKILL: ("skill", "cards/registration/details/skill.html"),
        }
        for resource_type, (prefix, template) in expected.items():
            definition = get_registration_resource(resource_type)
            self.assertEqual(definition.profile_prefix, prefix)
            self.assertEqual(definition.details_template, template)
            self.assertTrue(definition.review_groups)

    def test_step_handlers_cover_every_non_review_step(self) -> None:
        """Resolve all persisted wizard sections without view condition chains."""
        self.assertEqual(set(STEP_HANDLERS), set(STEP_SLUGS) - {"review"})
        for step in STEP_SLUGS[:-1]:
            self.assertIsNotNone(get_step_handler(step))

    def test_direct_later_step_redirects_to_earliest_incomplete(self) -> None:
        """Prevent URL navigation from bypassing prerequisites."""
        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "ownership"}))
        self.assertRedirects(response, reverse("cards:registration_step", kwargs={"step": "basic"}))

    def test_basic_step_saves_draft_without_creating_card(self) -> None:
        """Persist validated section values only in the user draft."""
        response = self.post_step(
            "basic",
            {
                "name": "Draft Agent",
                "short_description": "A draft agent.",
                "long_description": "A detailed draft agent description.",
                "resource_type": Cards.ResourceType.AGENT,
            },
        )
        self.assertRedirects(response, reverse("cards:registration_step", kwargs={"step": "details"}))
        draft = RegistrationDraft.objects.get(owner=self.user)
        self.assertEqual(draft.basic_data["name"], "Draft Agent")
        self.assertIn("basic", draft.completed_steps)
        self.assertFalse(Cards.objects.exists())

    def test_basic_step_restores_saved_resource_type(self) -> None:
        """Select the persisted type when a user returns to Basic."""
        RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.SKILL,
            basic_data={
                "name": "Saved Skill",
                "short_description": "A saved draft skill.",
                "long_description": "A saved draft skill whose type should remain visibly selected.",
            },
            completed_steps=["basic"],
        )

        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "basic"}))

        self.assertContains(response, 'value="skill" id="id_resource_type_2" required checked')
        self.assertNotContains(response, 'value="agent" checked')
        self.assertNotContains(response, 'value="mcp_server" checked')

    def test_type_change_clears_incompatible_details_without_confirmation(self) -> None:
        """Accept reselection and require the new type's Details step again."""
        draft = RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.MCP_SERVER,
            basic_data={
                "name": "Typed Resource",
                "short_description": "Has saved MCP details.",
                "long_description": "A complete description for a destructive type-change test.",
            },
            profile_data={"endpoint_url": "https://example.org/mcp"},
            related_data={"tools": [{"name": "run", "description": "Run work"}]},
            completed_steps=["basic", "details"],
        )
        payload = {
            "draft_id": str(draft.pk),
            "draft_revision": str(draft.revision),
            "name": "Typed Resource",
            "short_description": "Has saved MCP details.",
            "long_description": "A complete description for a destructive type-change test.",
            "resource_type": Cards.ResourceType.AGENT,
        }

        response = self.client.post(
            reverse("cards:registration_step", kwargs={"step": "basic"}),
            payload,
        )

        self.assertRedirects(response, reverse("cards:registration_step", kwargs={"step": "details"}))
        draft.refresh_from_db()
        self.assertEqual(draft.resource_type, Cards.ResourceType.AGENT)
        self.assertEqual(draft.profile_data, {})
        self.assertEqual(draft.related_data, {})
        self.assertNotIn("details", draft.completed_steps)
        self.assertEqual(draft.revision, 1)

    def test_saved_logo_survives_basic_round_trip_and_missing_file_is_not_rendered(self) -> None:
        """Keep an existing upload and suppress a broken Review image if storage loses it."""
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            first = self.post_step(
                "basic",
                {
                    "name": "Logo Agent",
                    "short_description": "Has a saved logo.",
                    "long_description": "A complete description for the saved-logo round-trip test.",
                    "resource_type": Cards.ResourceType.AGENT,
                    "logo": self.png_upload(),
                },
            )
            self.assertEqual(first.status_code, 302)
            draft = RegistrationDraft.objects.get(owner=self.user)
            logo_name = draft.logo.name
            self.assertTrue(draft.has_logo_file)

            response = self.client.get(reverse("cards:registration_step", kwargs={"step": "basic"}))
            self.assertContains(response, "Current logo")
            self.assertContains(response, draft.logo.url)
            self.assertContains(response, 'name="clear_logo"')
            self.assertContains(response, 'class="outline-button outline-button--danger" data-remove-logo')
            self.assertContains(response, 'id="remove-logo-modal"')
            self.assertContains(response, "Are you sure you want to remove the saved logo?")
            second = self.post_step(
                "basic",
                {
                    "name": "Logo Agent",
                    "short_description": "Has a saved logo.",
                    "long_description": "A complete description for the saved-logo round-trip test.",
                    "resource_type": Cards.ResourceType.AGENT,
                },
            )
            self.assertEqual(second.status_code, 302)
            draft.refresh_from_db()
            self.assertEqual(draft.logo.name, logo_name)
            self.assertTrue(draft.has_logo_file)

            draft.completed_steps = ["basic", "details", "ownership", "version"]
            draft.profile_data = {"primary_purpose": "Test logo persistence"}
            draft.ownership_data = [
                {
                    "owner_name": "Wizard Team",
                    "owner_type": "team",
                    "contact_emails": ["wizard@example.org"],
                    "institutions": [],
                }
            ]
            draft.version_data = {"status": Cards.Status.ACTIVE}
            draft.discovery_data = {"domain": "Testing", "tags": []}
            draft.save()
            review = self.client.get(reverse("cards:registration_review"))
            self.assertContains(review, draft.logo.url)

            draft.logo.storage.delete(logo_name)
            review = self.client.get(reverse("cards:registration_review"))
            self.assertNotContains(review, draft.logo.url)

            created = self.client.post(
                reverse("cards:registration_review"),
                {
                    "confirm": "create",
                    "draft_id": draft.pk,
                    "draft_revision": draft.revision,
                },
            )
            card = Cards.objects.get(name="Logo Agent")
            self.assertRedirects(created, card.get_absolute_url())
            self.assertFalse(card.logo)

    def test_replacing_missing_logo_with_same_filename_keeps_replacement(self) -> None:
        """Do not let old-key cleanup delete a replacement that reuses its key."""
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            self.post_step(
                "basic",
                {
                    "name": "Replacement Agent",
                    "short_description": "Replaces a missing logo.",
                    "long_description": "A complete description for the same-name replacement test.",
                    "resource_type": Cards.ResourceType.AGENT,
                    "logo": self.png_upload("same.png"),
                },
            )
            draft = RegistrationDraft.objects.get(owner=self.user)
            original_name = draft.logo.name
            draft.logo.storage.delete(original_name)

            with self.captureOnCommitCallbacks(execute=True):
                response = self.post_step(
                    "basic",
                    {
                        "name": "Replacement Agent",
                        "short_description": "Replaces a missing logo.",
                        "long_description": "A complete description for the same-name replacement test.",
                        "resource_type": Cards.ResourceType.AGENT,
                        "logo": self.png_upload("same.png"),
                    },
                )

            self.assertEqual(response.status_code, 302)
            draft.refresh_from_db()
            self.assertEqual(draft.logo.name, original_name)
            self.assertTrue(draft.has_logo_file)

    def test_basic_can_clear_saved_logo(self) -> None:
        """Remove a saved draft logo and its storage object explicitly."""
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            self.post_step(
                "basic",
                {
                    "name": "Clear Logo Agent",
                    "short_description": "Has a removable logo.",
                    "long_description": "A complete description for the clear-logo behavior test.",
                    "resource_type": Cards.ResourceType.AGENT,
                    "logo": self.png_upload("clear.png"),
                },
            )
            draft = RegistrationDraft.objects.get(owner=self.user)
            logo_name = draft.logo.name
            storage = draft.logo.storage

            with self.captureOnCommitCallbacks(execute=True):
                response = self.post_step(
                    "basic",
                    {
                        "name": "Clear Logo Agent",
                        "short_description": "Has a removable logo.",
                        "long_description": "A complete description for the clear-logo behavior test.",
                        "resource_type": Cards.ResourceType.AGENT,
                        "clear_logo": "on",
                    },
                )

            self.assertEqual(response.status_code, 302)
            draft.refresh_from_db()
            self.assertFalse(draft.logo)
            self.assertFalse(storage.exists(logo_name))

    def test_skill_details_groups_shorter_list_fields_in_two_columns(self) -> None:
        """Use a compact grid for compatible skill metadata."""
        draft = RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.SKILL,
            completed_steps=["basic"],
        )
        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "details"}))
        self.assertContains(response, "skill-details-groups")
        self.assertContains(response, ">Overview</h3>")
        self.assertContains(response, ">Purpose</h3>")
        self.assertContains(response, "Activation &amp; Compatibility")
        self.assertContains(response, "Inputs &amp; Outputs")
        self.assertContains(response, ">Dependencies</h3>")
        self.assertContains(response, "Constraints &amp; Examples")
        draft.delete()

    def test_ownership_uses_styled_remove_owner_control(self) -> None:
        """Hide Django's raw delete checkbox behind the standard owner action."""
        RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.AGENT,
            completed_steps=["basic", "details"],
        )
        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "ownership"}))
        self.assertContains(response, 'class="outline-button outline-button--danger" data-remove-owner')
        self.assertContains(response, ">Remove owner</button>", count=2)
        self.assertNotContains(response, "−</span> Remove owner")
        self.assertContains(response, 'class="owner-delete-field"')

    def test_version_step_uses_examples_and_compact_grid(self) -> None:
        """Show legacy examples while pairing shorter version fields."""
        RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.AGENT,
            completed_steps=["basic", "details", "ownership"],
        )
        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "version"}))
        self.assertContains(response, "version-documentation-grid")
        self.assertContains(response, "Example: 1.4.2")
        self.assertContains(response, "Example: MIT or Apache-2.0")
        self.assertContains(response, "https://documentation.example.org/resource")
        self.assertContains(response, "https://git.example.org/project/repository")
        self.assertContains(response, "Discovery metadata")
        self.assertContains(response, "Example: Scientific computing")
        self.assertContains(response, 'data-repeatable="tags"')

    def test_review_uses_structured_summary_and_confirmation_panel(self) -> None:
        """Present a scannable review rather than unformatted draft dictionaries."""
        RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.AGENT,
            basic_data={
                "name": "Review Agent",
                "short_description": "A concise summary.",
                "long_description": "A complete description for review.",
            },
            profile_data={
                "primary_purpose": "Review registrations",
                "supported_tasks": ["Validate a draft", "Summarize metadata"],
            },
            ownership_data=[
                {
                    "owner_name": "Applied AI Team",
                    "owner_type": "team",
                    "contact_emails": ["ai@example.org"],
                    "institutions": ["Example Laboratory"],
                }
            ],
            version_data={
                "status": Cards.Status.ACTIVE,
                "version": "1.0",
                "documentation_url": "https://docs.example.org/review-agent",
                "repository_url": "https://git.example.org/review-agent",
            },
            discovery_data={"domain": "Scientific computing", "tags": ["review", "agent"]},
            completed_steps=["basic", "details", "ownership", "version"],
        )
        response = self.client.get(reverse("cards:registration_review"))
        self.assertContains(response, "wizard-review-layout")
        self.assertContains(response, "Ready to create?")
        self.assertContains(response, "Applied AI Team")
        self.assertContains(response, "Owner type")
        self.assertContains(response, "Emails")
        self.assertContains(response, "Institutions")
        self.assertContains(response, "wizard-review__contact-list", count=2)
        self.assertContains(response, "wizard-review__value-list")
        self.assertContains(response, "wizard-review__detail-groups")
        self.assertContains(response, "Purpose &amp; Interaction")
        self.assertContains(response, "Capabilities")
        self.assertContains(response, "wizard-review__group-item--supported_tasks")
        self.assertContains(response, "Validate a draft")
        self.assertContains(response, "Review registrations")
        self.assertContains(response, "Scientific computing")
        self.assertContains(response, "wizard-review__release-grid")
        self.assertContains(response, "Resource Links")
        self.assertContains(response, "wizard-review__discovery")
        self.assertContains(response, 'class="wizard-review__tag-label">Tags</span>')
        self.assertContains(response, 'target="_blank" rel="noopener noreferrer"', count=2)

    def test_backward_navigation_does_not_submit_or_validate_current_step(self) -> None:
        """Render earlier completed steps as direct links rather than submit controls."""
        RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.SKILL,
            completed_steps=["basic"],
        )
        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "details"}))
        basic_url = reverse("cards:registration_step", kwargs={"step": "basic"})
        self.assertContains(response, f'href="{basic_url}"')
        self.assertContains(response, 'aria-label="Go back to Basic Information"')
        self.assertInHTML(
            f'<a class="button-link button-link--secondary" data-discard-unsaved href="{basic_url}">← Back</a>',
            response.content.decode(),
        )
        self.assertContains(response, 'id="discard-navigation-modal"')
        self.assertContains(response, "data-confirm-discard-navigation")
        self.assertContains(response, "data-cancel-discard-navigation")
        self.assertContains(
            response,
            "Changes made since opening this page will not be saved. "
            "Previously saved details remain unless you choose a",
        )
        self.assertContains(response, "Do you want to go back?")
        self.assertInHTML(
            '<button class="button-link button-link--secondary" type="button" '
            "data-confirm-discard-navigation>Go back</button>",
            response.content.decode(),
        )
        self.assertNotContains(response, 'name="target_step" value="basic"')

    def test_invalid_step_marks_rendered_values_as_unsaved(self) -> None:
        """Warn on Back after validation redisplays values not stored in the draft."""
        draft = RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.AGENT,
            completed_steps=["basic"],
        )

        response = self.client.post(
            reverse("cards:registration_step", kwargs={"step": "details"}),
            {
                "draft_id": draft.pk,
                "draft_revision": draft.revision,
                "agent-primary_purpose": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-has-unsaved-submission="true"')
        self.assertContains(
            response,
            "Changes made since opening this page will not be saved. "
            "Previously saved details remain unless you choose a",
        )

    def test_agent_details_marks_primary_purpose_required(self) -> None:
        """Render the required marker through the shared field template."""
        RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.AGENT,
            completed_steps=["basic"],
        )
        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "details"}))
        self.assertContains(response, "Primary purpose")
        self.assertContains(response, 'class="required-marker"', count=1)
        self.assertContains(response, "agent-details-groups")
        self.assertContains(response, "Purpose &amp; Interaction")
        self.assertContains(response, "Capabilities")
        self.assertContains(response, "Integrations &amp; Tool Dependencies")
        self.assertContains(response, "Autonomy &amp; Governance")

    def test_mcp_details_highlights_alternative_connection_requirement(self) -> None:
        """Explain prominently that one of the two connection fields is required."""
        RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.MCP_SERVER,
            completed_steps=["basic"],
        )
        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "details"}))
        self.assertContains(response, "Connection information")
        self.assertContains(response, "Provide either an endpoint URL or installation")
        self.assertContains(response, "instructions.</strong> You may provide both.")
        self.assertContains(response, "&#9888;")
        self.assertContains(response, 'class="mcp-connection-box"')
        self.assertContains(response, 'class="mcp-connection-notice"')
        self.assertContains(response, "mcp-details-groups")
        self.assertContains(response, ">Connection</h3>")
        self.assertContains(response, ">Implementation</h3>")
        self.assertContains(response, "Capabilities &amp; Requirements")
        self.assertContains(response, 'id="mcp-tools-heading">Tools</h3>')
        self.assertContains(response, "Required when installation instructions are not provided.")
        self.assertContains(response, "Required when an endpoint URL is not provided.")
        self.assertContains(response, 'class="outline-button outline-button--danger" data-remove-tool')
        self.assertContains(response, ">Remove tool</button>", count=2)
        self.assertContains(response, 'class="owner-delete-field"')
        self.assertContains(response, 'id="remove-tool-modal"')
        self.assertNotContains(response, ">Delete</label>")

    def test_drafts_are_scoped_to_authenticated_users(self) -> None:
        """Keep one independent draft per authenticated owner."""
        RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            basic_data={"name": "Private draft"},
        )
        other = get_user_model().objects.create_user("other", "other@example.org", "password")
        self.client.force_login(other)
        response = self.client.get(reverse("cards:registration_step", kwargs={"step": "basic"}))
        self.assertNotContains(response, "Private draft")
        self.assertEqual(RegistrationDraft.objects.count(), 2)

    def test_agent_is_created_only_after_review_confirmation(self) -> None:
        """Defer all catalog writes until the final confirmation request."""

        def step_url(step: str) -> str:
            return reverse("cards:registration_step", kwargs={"step": step})

        self.post_step(
            "basic",
            {
                "name": "Review Agent",
                "short_description": "Waits for confirmation.",
                "long_description": "This agent is created only after the review step.",
                "resource_type": Cards.ResourceType.AGENT,
            },
        )
        self.post_step("details", {"agent-primary_purpose": "Test deferred creation"})
        self.post_step(
            "ownership",
            {
                "owners-TOTAL_FORMS": "1",
                "owners-INITIAL_FORMS": "0",
                "owners-MIN_NUM_FORMS": "1",
                "owners-MAX_NUM_FORMS": "1000",
                "owners-0-owner_name": "Wizard Team",
                "owners-0-owner_type": "team",
                "owners-0-contact_emails": "wizard@example.org",
                "owners-0-institutions": "Example Laboratory",
            },
        )
        response = self.post_step(
            "version",
            {"status": Cards.Status.ACTIVE, "domain": "Testing", "tags": "wizard"},
        )

        self.assertRedirects(response, reverse("cards:registration_review"))
        self.assertFalse(Cards.objects.exists())

        response = self.client.post(
            reverse("cards:registration_review"),
            {"confirm": "create", **self.draft_identity()},
        )
        card = Cards.objects.get(name="Review Agent")
        self.assertRedirects(response, card.get_absolute_url())
        self.assertTrue(card.has_type_profile())
        self.assertFalse(RegistrationDraft.objects.filter(owner=self.user).exists())

    def test_mcp_tools_and_repeatable_metadata_survive_complete_wizard(self) -> None:
        """Persist structured tools and line-based metadata at confirmation."""

        def step_url(step: str) -> str:
            return reverse("cards:registration_step", kwargs={"step": step})

        self.post_step(
            "basic",
            {
                "name": "Simulation MCP",
                "short_description": "Runs simulations.",
                "long_description": "Runs simulations from validated input files.",
                "resource_type": Cards.ResourceType.MCP_SERVER,
            },
        )
        response = self.post_step(
            "details",
            {
                "mcp-endpoint_url": "https://example.org/mcp",
                "tools-TOTAL_FORMS": "1",
                "tools-INITIAL_FORMS": "0",
                "tools-MIN_NUM_FORMS": "0",
                "tools-MAX_NUM_FORMS": "1000",
                "tools-0-name": "run_simulation",
                "tools-0-description": "Runs a simulation from an input file",
            },
        )
        self.assertRedirects(response, step_url("ownership"))
        self.post_step(
            "ownership",
            {
                "owners-TOTAL_FORMS": "1",
                "owners-INITIAL_FORMS": "0",
                "owners-MIN_NUM_FORMS": "1",
                "owners-MAX_NUM_FORMS": "1000",
                "owners-0-owner_name": "Applied AI Team",
                "owners-0-owner_type": "team",
                "owners-0-contact_emails": "ai@example.org\nlead@example.org",
                "owners-0-institutions": "Example Laboratory",
            },
        )
        self.post_step(
            "version",
            {"status": Cards.Status.ACTIVE, "domain": "Scientific computing", "tags": "simulation\nautomation"},
        )
        self.client.post(
            reverse("cards:registration_review"),
            {"confirm": "create", **self.draft_identity()},
        )
        card = Cards.objects.get(name="Simulation MCP")
        self.assertEqual(card.tags, ["simulation", "automation"])
        self.assertEqual(card.ownership_contacts[0]["contact_emails"], ["ai@example.org", "lead@example.org"])
        self.assertEqual(
            card.mcp_server_profile.tools,
            [{"name": "run_simulation", "description": "Runs a simulation from an input file"}],
        )

    def test_step_save_increments_revision_and_rejects_stale_submission(self) -> None:
        """Do not let an older browser tab overwrite a newer step save."""
        self.client.get(reverse("cards:card_create"))
        stale_identity = self.draft_identity()
        first = self.post_step(
            "basic",
            {
                "name": "Current name",
                "short_description": "The current description.",
                "long_description": "The current long description for this registration.",
                "resource_type": Cards.ResourceType.AGENT,
            },
        )
        self.assertEqual(first.status_code, 302)
        draft = RegistrationDraft.objects.get(owner=self.user)
        self.assertEqual(draft.revision, 1)

        stale = self.client.post(
            reverse("cards:registration_step", kwargs={"step": "basic"}),
            {
                **stale_identity,
                "name": "Stale name",
                "short_description": "A stale description.",
                "long_description": "A stale long description for this registration.",
                "resource_type": Cards.ResourceType.SKILL,
            },
        )
        self.assertEqual(stale.status_code, 409)
        draft.refresh_from_db()
        self.assertEqual(draft.basic_data["name"], "Current name")
        self.assertEqual(draft.resource_type, Cards.ResourceType.AGENT)
        self.assertEqual(draft.revision, 1)

    def test_invalid_stale_step_does_not_rebind_to_current_revision(self) -> None:
        """Reject stale input before validation can render it with a new token."""
        self.client.get(reverse("cards:card_create"))
        stale_identity = self.draft_identity()
        current = RegistrationDraft.objects.get(owner=self.user)
        current.revision += 1
        current.save(update_fields=["revision", "updated_at"])

        response = self.client.post(
            reverse("cards:registration_step", kwargs={"step": "basic"}),
            {**stale_identity, "name": "Invalid stale input"},
        )

        self.assertEqual(response.status_code, 409)
        current.refresh_from_db()
        self.assertEqual(current.basic_data, {})
        self.assertEqual(current.revision, 1)

    def test_expired_step_post_is_rejected_before_validation(self) -> None:
        """Do not render obsolete controls for an expired submitted snapshot."""
        draft = get_draft(self.user)
        RegistrationDraft.objects.filter(pk=draft.pk).update(expires_at="2000-01-01T00:00:00Z")

        response = self.client.post(
            reverse("cards:registration_step", kwargs={"step": "basic"}),
            {
                "draft_id": str(draft.pk),
                "draft_revision": str(draft.revision),
                "name": "Expired input",
            },
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(RegistrationDraft.objects.get(pk=draft.pk).basic_data, {})

    def test_stale_cancel_does_not_delete_replacement_draft(self) -> None:
        """Bind cancellation to the draft that rendered the Cancel control."""
        old = get_draft(self.user)
        stale_identity = {"draft_id": str(old.pk), "draft_revision": str(old.revision)}
        old.delete()
        replacement = get_draft(self.user)

        response = self.client.post(reverse("cards:registration_cancel"), stale_identity)

        self.assertEqual(response.status_code, 409)
        self.assertTrue(RegistrationDraft.objects.filter(pk=replacement.pk, owner=self.user).exists())

    def test_stale_review_does_not_publish_replacement_draft(self) -> None:
        """Never publish a replacement draft from an older Review page."""
        old = self.create_complete_agent_draft(name="Old review")
        stale_identity = {"draft_id": str(old.pk), "draft_revision": str(old.revision)}
        old.delete()
        replacement = self.create_complete_agent_draft(name="Replacement review")

        response = self.client.post(
            reverse("cards:registration_review"),
            {"confirm": "create", **stale_identity},
        )

        self.assertEqual(response.status_code, 409)
        self.assertFalse(Cards.objects.exists())
        self.assertTrue(RegistrationDraft.objects.filter(pk=replacement.pk).exists())

    def test_publication_rolls_back_when_draft_consumption_fails(self) -> None:
        """Keep draft and catalog writes consistent when consumption raises."""
        draft = self.create_complete_agent_draft(name="Rollback Agent")

        with patch.object(RegistrationDraft, "delete", side_effect=RuntimeError("delete failed")):
            with self.assertRaises(RuntimeError):
                publish_draft(
                    owner_id=self.user.pk,
                    draft_id=draft.pk,
                    expected_revision=draft.revision,
                )

        self.assertFalse(Cards.objects.exists())
        self.assertTrue(RegistrationDraft.objects.filter(pk=draft.pk).exists())

    def test_expired_review_post_does_not_publish(self) -> None:
        """Reject direct confirmation of a draft that expired after rendering."""
        draft = self.create_complete_agent_draft(name="Expired Agent")
        RegistrationDraft.objects.filter(pk=draft.pk).update(expires_at="2000-01-01T00:00:00Z")

        response = self.client.post(
            reverse("cards:registration_review"),
            {
                "confirm": "create",
                "draft_id": str(draft.pk),
                "draft_revision": str(draft.revision),
            },
        )

        self.assertEqual(response.status_code, 409)
        self.assertFalse(Cards.objects.exists())
        self.assertTrue(RegistrationDraft.objects.filter(pk=draft.pk).exists())

    def create_complete_agent_draft(self, *, name: str) -> RegistrationDraft:
        """Create a valid draft ready for atomic publication tests."""
        return RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.AGENT,
            basic_data={
                "name": name,
                "short_description": "A complete draft.",
                "long_description": "A complete draft used to test publication behavior.",
            },
            profile_data={"primary_purpose": "Test publication"},
            ownership_data=[
                {
                    "owner_name": "Wizard Team",
                    "owner_type": "team",
                    "contact_emails": ["wizard@example.org"],
                    "institutions": ["Example Laboratory"],
                }
            ],
            version_data={"status": Cards.Status.ACTIVE},
            discovery_data={"domain": "Testing", "tags": ["wizard"]},
            completed_steps=["basic", "details", "ownership", "version"],
        )


class RegistrationDraftConcurrencyTests(TransactionTestCase):
    """Exercise PostgreSQL draft locks through independent connections.

    ``TestCase`` wraps a test in a transaction that worker threads cannot
    share. ``TransactionTestCase`` lets each worker establish its own database
    connection and transaction, which is required to observe row locking,
    blocking, and lock compatibility rather than merely sequential behavior.
    """

    reset_sequences = True

    def setUp(self) -> None:
        """Create an owner and one publishable draft."""
        self.user = get_user_model().objects.create_user("concurrent", "concurrent@example.org", "password")
        self.draft = RegistrationDraft.objects.create(
            owner=self.user,
            expires_at="2099-01-01T00:00:00Z",
            resource_type=Cards.ResourceType.AGENT,
            basic_data={
                "name": "Concurrent Agent",
                "short_description": "Published once.",
                "long_description": "A complete draft used for a concurrent confirmation test.",
            },
            profile_data={"primary_purpose": "Test locking"},
            ownership_data=[
                {
                    "owner_name": "Concurrency Team",
                    "owner_type": "team",
                    "contact_emails": ["concurrent@example.org"],
                    "institutions": [],
                }
            ],
            version_data={"status": Cards.Status.ACTIVE},
            discovery_data={"domain": "Testing", "tags": []},
            completed_steps=["basic", "details", "ownership", "version"],
        )

    def test_concurrent_confirmation_creates_exactly_one_card(self) -> None:
        """Serialize competing confirmations and consume the draft once.

        The barrier releases two independent connections together. One request
        obtains the draft lock and publishes; after it deletes and commits, the
        waiting request finds no matching snapshot and reports it as stale.
        """
        barrier = Barrier(2)

        def confirm() -> str:
            close_old_connections()
            barrier.wait(timeout=10)
            try:
                publish_draft(
                    owner_id=self.user.pk,
                    draft_id=self.draft.pk,
                    expected_revision=self.draft.revision,
                )
            except StaleDraftAction:
                return "stale"
            finally:
                close_old_connections()
            return "created"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda _: confirm(), range(2)))

        self.assertCountEqual(outcomes, ["created", "stale"])
        self.assertEqual(Cards.objects.filter(name="Concurrent Agent").count(), 1)
        self.assertFalse(RegistrationDraft.objects.filter(pk=self.draft.pk).exists())

    def test_concurrent_first_open_returns_one_draft(self) -> None:
        """Serialize first visits when no draft row exists to lock.

        Both workers start after the existing fixture draft is removed. The
        owner-row lock in ``get_draft`` must make the second worker observe and
        return the row created by the first instead of violating the one-to-one
        owner constraint.
        """
        self.draft.delete()
        barrier = Barrier(2)

        def acquire() -> int:
            close_old_connections()
            user = get_user_model().objects.get(pk=self.user.pk)
            barrier.wait(timeout=10)
            try:
                return get_draft(user).pk
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            draft_ids = list(executor.map(lambda _: acquire(), range(2)))

        self.assertEqual(draft_ids[0], draft_ids[1])
        self.assertEqual(RegistrationDraft.objects.filter(owner=self.user).count(), 1)

    def test_open_during_publication_completes_without_deadlock(self) -> None:
        """Prove owner acquisition and publication use compatible lock modes.

        Publication is paused after obtaining the draft lock. The opener then
        obtains the owner's ``NO KEY UPDATE`` lock and blocks on that draft.
        Publication must still be able to create a card whose owner foreign key
        takes a key-share lock. If acquisition used a stronger owner lock, each
        transaction would wait for the other and this bounded test would fail.
        """
        publish_has_draft_lock = Event()
        open_has_owner_lock = Event()
        allow_publish = Event()
        original_create = registration_wizard.create_card_from_draft
        original_owner_lock = registration_wizard._lock_draft_owner

        def paused_create(draft: RegistrationDraft) -> Cards:
            publish_has_draft_lock.set()
            self.assertTrue(allow_publish.wait(timeout=10))
            return original_create(draft)

        def observed_owner_lock(user) -> None:
            original_owner_lock(user)
            open_has_owner_lock.set()

        def publish() -> int:
            close_old_connections()
            try:
                with patch.object(registration_wizard, "create_card_from_draft", side_effect=paused_create):
                    return publish_draft(
                        owner_id=self.user.pk,
                        draft_id=self.draft.pk,
                        expected_revision=self.draft.revision,
                    ).pk
            finally:
                close_old_connections()

        def open_draft() -> int:
            close_old_connections()
            try:
                user = get_user_model().objects.get(pk=self.user.pk)
                with patch.object(registration_wizard, "_lock_draft_owner", side_effect=observed_owner_lock):
                    return get_draft(user).pk
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            publish_future = executor.submit(publish)
            self.assertTrue(publish_has_draft_lock.wait(timeout=10))
            open_future = executor.submit(open_draft)
            owner_lock_acquired = open_has_owner_lock.wait(timeout=10)
            allow_publish.set()
            card_id = publish_future.result(timeout=10)
            replacement_id = open_future.result(timeout=10)

        self.assertTrue(owner_lock_acquired)
        self.assertTrue(Cards.objects.filter(pk=card_id).exists())
        self.assertNotEqual(replacement_id, self.draft.pk)
        self.assertTrue(RegistrationDraft.objects.filter(pk=replacement_id, owner=self.user).exists())
