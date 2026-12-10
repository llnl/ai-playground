"""Coordinate resource-specific forms for HTML card registration."""

from dataclasses import dataclass
from typing import Any, Protocol

from django.forms.formsets import BaseFormSet
from django.http import HttpRequest

from .forms import ProfileForm, ToolFormSet, tools_from_formset, tools_initial
from .models import Cards, MCPServerProfile
from .profiles import get_profile_definition


@dataclass
class RegistrationForms:
    """Hold optional related controls and template context."""

    related_form: BaseFormSet | None
    context: dict[str, Any]


class CardRegistrationAdapter(Protocol):
    """Define HTML form behavior for one card resource type."""

    profile_prefix: str

    def build_forms(self, *, request: HttpRequest, card: Cards | None) -> RegistrationForms:
        """Build optional related forms and context."""
        ...

    def is_valid(self, forms: RegistrationForms) -> bool:
        """Validate optional related controls."""
        ...

    def prepare_write_data(
        self, *, profile_form: ProfileForm, forms: RegistrationForms
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return profile fields and aggregate relationship values."""
        ...


class StandardRegistrationAdapter:
    """Handle types whose HTML contract contains only a profile form."""

    def __init__(self, profile_prefix: str) -> None:
        """Store the stable profile-form prefix."""
        self.profile_prefix = profile_prefix

    def build_forms(self, *, request: HttpRequest, card: Cards | None) -> RegistrationForms:
        """Return an empty related-form contribution."""
        return RegistrationForms(None, {})

    def is_valid(self, forms: RegistrationForms) -> bool:
        """Return true because no related controls exist."""
        return True

    def prepare_write_data(
        self, *, profile_form: ProfileForm, forms: RegistrationForms
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return cleaned profile values and empty related data."""
        return dict(profile_form.cleaned_data), {}


class MCPServerRegistrationAdapter(StandardRegistrationAdapter):
    """Manage structured MCP tool rows outside the profile form."""

    def build_forms(self, *, request: HttpRequest, card: Cards | None) -> RegistrationForms:
        """Build submitted or persisted MCP tool controls."""
        if request.method == "POST":
            formset = ToolFormSet(request.POST, prefix="tools")
        else:
            profile = card.get_profile() if card is not None else None
            initial = tools_initial(profile.tools) if isinstance(profile, MCPServerProfile) else []
            formset = ToolFormSet(initial=initial, prefix="tools")
        return RegistrationForms(formset, {"tool_formset": formset})

    def is_valid(self, forms: RegistrationForms) -> bool:
        """Validate every submitted tool row."""
        return forms.related_form is not None and forms.related_form.is_valid()

    def prepare_write_data(
        self, *, profile_form: ProfileForm, forms: RegistrationForms
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Attach normalized tools to profile values."""
        profile_data = dict(profile_form.cleaned_data)
        profile_data["tools"] = tools_from_formset(forms.related_form)
        return profile_data, {}


_REGISTRATION_ADAPTERS: dict[str, CardRegistrationAdapter] = {
    Cards.ResourceType.MCP_SERVER: MCPServerRegistrationAdapter("mcp"),
    Cards.ResourceType.AGENT: StandardRegistrationAdapter("agent"),
    Cards.ResourceType.SKILL: StandardRegistrationAdapter("skill"),
}


def get_registration_adapter(resource_type: str) -> CardRegistrationAdapter:
    """Return HTML registration behavior for a resource type."""
    get_profile_definition(resource_type)
    return _REGISTRATION_ADAPTERS[resource_type]


def iter_registration_adapters() -> tuple[tuple[str, CardRegistrationAdapter], ...]:
    """Return adapters in resource-choice order."""
    return tuple(_REGISTRATION_ADAPTERS.items())
