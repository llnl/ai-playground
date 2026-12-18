"""Declare resource-specific forms, presentation, and related controls."""

from dataclasses import dataclass
from typing import Any, Callable

from django.forms.formsets import BaseFormSet
from django.http import HttpRequest

from .forms import (
    PROFILE_FORMS,
    ProfileForm,
    ToolFormSet,
    tools_from_formset,
    tools_initial,
)
from .models import Cards, RegistrationDraft
from .registration_adapters import get_registration_adapter


@dataclass(frozen=True)
class ReviewGroup:
    """Describe one group in a resource profile's review summary."""

    label: str
    slug: str
    layout: str
    fields: tuple[str, ...]


@dataclass(frozen=True)
class RegistrationResourceDefinition:
    """Define all wizard behavior that varies by resource type.

    Attributes:
        resource_type: Canonical card resource type.
        profile_form_class: Form used to validate type-specific metadata.
        profile_prefix: Stable prefix used in submitted profile field names.
        details_template: Template partial used by the Details step.
        review_groups: Ordered profile groups displayed on Review.
        related_formset_class: Optional formset for related values such as tools.
        related_initial: Optional conversion from draft related data to form rows.
        related_serializer: Optional conversion from a validated formset to draft data.
    """

    resource_type: str
    profile_form_class: type[ProfileForm]
    profile_prefix: str
    details_template: str
    review_groups: tuple[ReviewGroup, ...]
    related_formset_class: type[BaseFormSet] | None = None
    related_initial: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None
    related_serializer: Callable[[BaseFormSet], dict[str, Any]] | None = None

    def build_profile_form(self, *, request: HttpRequest, draft: RegistrationDraft, bound: bool) -> ProfileForm:
        """Build the prefixed profile form from POST or saved draft values."""
        return self.profile_form_class(
            data=request.POST if bound else None,
            initial=draft.profile_data,
            prefix=self.profile_prefix,
        )

    def build_related_formset(
        self, *, request: HttpRequest, draft: RegistrationDraft, bound: bool
    ) -> BaseFormSet | None:
        """Build optional resource-specific related controls."""
        if self.related_formset_class is None:
            return None
        initial = self.related_initial(draft.related_data) if self.related_initial else []
        return self.related_formset_class(
            request.POST if bound else None,
            initial=initial,
            prefix="tools",
        )

    def serialize_related(self, formset: BaseFormSet | None) -> dict[str, Any]:
        """Convert a validated related formset into draft JSON values."""
        if formset is None or self.related_serializer is None:
            return {}
        return self.related_serializer(formset)

    def build_review_groups(self, draft: RegistrationDraft) -> list[dict[str, Any]]:
        """Build presentation-ready review groups from profile draft values."""
        profile_form = self.profile_form_class()
        groups = []
        for group in self.review_groups:
            items = []
            for name in group.fields:
                value = draft.profile_data.get(name)
                if value in (None, "", []):
                    continue
                field = profile_form.fields[name]
                items.append(
                    {
                        "name": name,
                        "label": field.label or name.replace("_", " ").title(),
                        "value": value,
                        "is_list": isinstance(value, list),
                        "is_prose": not isinstance(value, list) and field.widget.__class__.__name__ == "Textarea",
                    }
                )
            if items:
                groups.append({"label": group.label, "slug": group.slug, "layout": group.layout, "items": items})
        tools = draft.related_data.get("tools", [])
        if self.resource_type == Cards.ResourceType.MCP_SERVER and tools:
            groups.append({"label": "Tools", "slug": "tools", "layout": "tools", "tools": tools, "items": []})
        return groups


def _tool_initial(related_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Return MCP tool rows stored in a draft."""
    return tools_initial(related_data.get("tools", []))


def _serialize_tools(formset: BaseFormSet) -> dict[str, Any]:
    """Serialize a validated MCP tool formset for draft storage."""
    return {"tools": tools_from_formset(formset)}


RESOURCE_DEFINITIONS = {
    Cards.ResourceType.AGENT: RegistrationResourceDefinition(
        Cards.ResourceType.AGENT,
        PROFILE_FORMS[Cards.ResourceType.AGENT],
        get_registration_adapter(Cards.ResourceType.AGENT).profile_prefix,
        "cards/registration/details/agent.html",
        (
            ReviewGroup(
                "Overview", "overview", "overview", ("agent_type", "primary_model", "framework", "deployment_mode")
            ),
            ReviewGroup("Purpose & Interaction", "purpose", "standard", ("primary_purpose", "interface")),
            ReviewGroup("Capabilities", "capabilities", "panels", ("supported_tasks", "inputs", "outputs")),
            ReviewGroup("Integrations & Tool Dependencies", "integrations", "chips", ("tool_dependencies",)),
            ReviewGroup(
                "Autonomy & Governance",
                "governance",
                "standard",
                ("autonomy_level", "human_approval_requirements", "known_limitations"),
            ),
        ),
    ),
    Cards.ResourceType.MCP_SERVER: RegistrationResourceDefinition(
        Cards.ResourceType.MCP_SERVER,
        PROFILE_FORMS[Cards.ResourceType.MCP_SERVER],
        get_registration_adapter(Cards.ResourceType.MCP_SERVER).profile_prefix,
        "cards/registration/details/mcp_server.html",
        (
            ReviewGroup("Connection", "connection", "standard", ("endpoint_url", "installation_instructions")),
            ReviewGroup(
                "Implementation",
                "implementation",
                "overview",
                ("protocol_version", "transport", "deployment_mode", "authentication_method"),
            ),
            ReviewGroup(
                "Capabilities & Requirements",
                "capabilities",
                "panels",
                ("runtime_requirements", "capabilities", "required_permissions"),
            ),
        ),
        ToolFormSet,
        _tool_initial,
        _serialize_tools,
    ),
    Cards.ResourceType.SKILL: RegistrationResourceDefinition(
        Cards.ResourceType.SKILL,
        PROFILE_FORMS[Cards.ResourceType.SKILL],
        get_registration_adapter(Cards.ResourceType.SKILL).profile_prefix,
        "cards/registration/details/skill.html",
        (
            ReviewGroup("Overview", "overview", "overview", ("skill_format", "activation_method")),
            ReviewGroup("Purpose", "purpose", "standard", ("purpose",)),
            ReviewGroup(
                "Activation & Compatibility",
                "compatibility",
                "panels",
                ("trigger_phrases", "compatible_agents", "compatible_platforms", "required_context"),
            ),
            ReviewGroup("Inputs & Outputs", "io", "panels", ("inputs", "outputs")),
            ReviewGroup("Dependencies", "dependencies", "chips", ("dependencies",)),
            ReviewGroup("Constraints & Examples", "constraints", "panels", ("constraints", "examples")),
        ),
    ),
}


def get_registration_resource(resource_type: str) -> RegistrationResourceDefinition:
    """Return the wizard definition for a supported resource type."""
    return RESOURCE_DEFINITIONS[resource_type]
