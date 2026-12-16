"""Tests for draft-backed card registration."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Cards, RegistrationDraft
from .registration_resources import get_registration_resource
from .registration_steps import STEP_HANDLERS, get_step_handler
from .registration_wizard import STEP_SLUGS


class RegistrationWizardTests(TestCase):
    """Verify draft lifecycle and prerequisite enforcement."""

    def setUp(self) -> None:
        """Authenticate a registration user."""
        self.user = get_user_model().objects.create_user("wizard", "wizard@example.org", "password")
        self.client.force_login(self.user)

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
        response = self.client.post(
            reverse("cards:registration_step", kwargs={"step": "basic"}),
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
            f'<a class="button-link button-link--secondary" href="{basic_url}">← Back</a>',
            response.content.decode(),
        )
        self.assertNotContains(response, 'name="target_step" value="basic"')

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

        self.client.post(
            step_url("basic"),
            {
                "name": "Review Agent",
                "short_description": "Waits for confirmation.",
                "long_description": "This agent is created only after the review step.",
                "resource_type": Cards.ResourceType.AGENT,
            },
        )
        self.client.post(step_url("details"), {"agent-primary_purpose": "Test deferred creation"})
        self.client.post(
            step_url("ownership"),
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
        response = self.client.post(
            step_url("version"),
            {"status": Cards.Status.ACTIVE, "domain": "Testing", "tags": "wizard"},
        )

        self.assertRedirects(response, reverse("cards:registration_review"))
        self.assertFalse(Cards.objects.exists())

        response = self.client.post(reverse("cards:registration_review"), {"confirm": "create"})
        card = Cards.objects.get(name="Review Agent")
        self.assertRedirects(response, card.get_absolute_url())
        self.assertTrue(card.has_type_profile())
        self.assertFalse(RegistrationDraft.objects.filter(owner=self.user).exists())

    def test_mcp_tools_and_repeatable_metadata_survive_complete_wizard(self) -> None:
        """Persist structured tools and line-based metadata at confirmation."""

        def step_url(step: str) -> str:
            return reverse("cards:registration_step", kwargs={"step": step})

        self.client.post(
            step_url("basic"),
            {
                "name": "Simulation MCP",
                "short_description": "Runs simulations.",
                "long_description": "Runs simulations from validated input files.",
                "resource_type": Cards.ResourceType.MCP_SERVER,
            },
        )
        response = self.client.post(
            step_url("details"),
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
        self.client.post(
            step_url("ownership"),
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
        self.client.post(
            step_url("version"),
            {"status": Cards.Status.ACTIVE, "domain": "Scientific computing", "tags": "simulation\nautomation"},
        )
        self.client.post(reverse("cards:registration_review"), {"confirm": "create"})
        card = Cards.objects.get(name="Simulation MCP")
        self.assertEqual(card.tags, ["simulation", "automation"])
        self.assertEqual(card.ownership_contacts[0]["contact_emails"], ["ai@example.org", "lead@example.org"])
        self.assertEqual(
            card.mcp_server_profile.tools,
            [{"name": "run_simulation", "description": "Runs a simulation from an input file"}],
        )
