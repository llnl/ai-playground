"""Implement section-specific registration wizard behavior."""

from dataclasses import dataclass
from typing import Any, Protocol

from django.db import transaction
from django.forms.formsets import BaseFormSet
from django.http import HttpRequest

from .forms import (
    OwnershipFormSet,
    RegistrationBasicForm,
    RegistrationVersionDocumentationForm,
    ownership_contacts_from_formset,
    ownership_initial,
)
from .models import RegistrationDraft
from .registration_resources import get_registration_resource


@dataclass
class StepControls:
    """Hold a step's primary control and optional related formset."""

    form: Any
    related_formset: BaseFormSet | None = None

    def is_valid(self) -> bool:
        """Validate both controls without short-circuiting error collection."""
        form_valid = self.form.is_valid()
        related_valid = self.related_formset is None or self.related_formset.is_valid()
        return form_valid and related_valid


class RegistrationStepHandler(Protocol):
    """Define form construction and draft persistence for one wizard step."""

    template_name: str

    def build_controls(self, *, request: HttpRequest, draft: RegistrationDraft, bound: bool) -> StepControls:
        """Build bound or initial controls for this step."""
        ...

    def save(self, *, draft: RegistrationDraft, controls: StepControls) -> None:
        """Persist validated controls into the draft instance in memory."""
        ...


class BasicStepHandler:
    """Manage shared identity metadata and resource-type selection."""

    template_name = "cards/registration/steps/basic.html"

    def build_controls(self, *, request: HttpRequest, draft: RegistrationDraft, bound: bool) -> StepControls:
        """Build Basic Information from POST or stored JSON values."""
        initial = {**draft.basic_data, "resource_type": draft.resource_type or None}
        return StepControls(
            RegistrationBasicForm(
                data=request.POST if bound else None,
                files=request.FILES if bound else None,
                initial=initial,
                has_saved_logo=draft.has_logo_file,
            )
        )

    def save(self, *, draft: RegistrationDraft, controls: StepControls) -> None:
        """Store basic values and invalidate incompatible type details."""
        old_type = draft.resource_type
        new_type = controls.form.cleaned_data["resource_type"]
        draft.basic_data = {
            key: value
            for key, value in controls.form.cleaned_data.items()
            if key not in {"resource_type", "logo", "clear_logo"}
        }
        self._apply_logo_changes(draft, controls.form.cleaned_data)
        if old_type and old_type != new_type:
            draft.profile_data = {}
            draft.related_data = {}
            draft.completed_steps = [slug for slug in draft.completed_steps if slug != "details"]
        draft.resource_type = new_type

    @staticmethod
    def _apply_logo_changes(draft: RegistrationDraft, cleaned_data: dict[str, Any]) -> None:
        """Keep, replace, or clear a draft logo and clean up superseded storage.

        A missing stored object is normalized to an empty field reference. When
        replacement or removal supersedes an existing object, deletion is
        deferred until the surrounding draft transaction commits. The callback
        preserves a replacement that reuses the same storage key.

        Args:
            draft: Locked registration draft being updated in memory.
            cleaned_data: Validated Basic form values containing ``logo`` and
                ``clear_logo`` controls.
        """
        old_logo_name = draft.logo.name if draft.logo else ""
        old_logo_storage = draft.logo.storage
        new_logo = cleaned_data.get("logo")
        clear_logo = cleaned_data.get("clear_logo")
        if old_logo_name and not draft.has_logo_file:
            draft.logo = ""
        if new_logo:
            draft.logo = new_logo
        elif clear_logo:
            draft.logo = ""
        if old_logo_name and (new_logo or clear_logo):
            transaction.on_commit(
                lambda: old_logo_storage.delete(old_logo_name) if old_logo_name != draft.logo.name else None,
                robust=True,
            )


class DetailsStepHandler:
    """Delegate type-specific profile behavior to a resource definition."""

    template_name = "cards/registration/steps/details.html"

    def build_controls(self, *, request: HttpRequest, draft: RegistrationDraft, bound: bool) -> StepControls:
        """Build the selected profile form and optional related formset."""
        resource = get_registration_resource(draft.resource_type)
        return StepControls(
            resource.build_profile_form(request=request, draft=draft, bound=bound),
            resource.build_related_formset(request=request, draft=draft, bound=bound),
        )

    def save(self, *, draft: RegistrationDraft, controls: StepControls) -> None:
        """Store validated profile and related values."""
        resource = get_registration_resource(draft.resource_type)
        draft.profile_data = dict(controls.form.cleaned_data)
        draft.related_data = resource.serialize_related(controls.related_formset)


class OwnershipStepHandler:
    """Manage the repeatable ownership contact section."""

    template_name = "cards/registration/steps/ownership.html"

    def build_controls(self, *, request: HttpRequest, draft: RegistrationDraft, bound: bool) -> StepControls:
        """Build ownership rows from POST or normalized draft contacts."""
        initial = ownership_initial(draft.ownership_data) or [{"owner_type": "team"}]
        return StepControls(OwnershipFormSet(request.POST if bound else None, initial=initial, prefix="owners"))

    def save(self, *, draft: RegistrationDraft, controls: StepControls) -> None:
        """Store normalized ownership contact objects."""
        draft.ownership_data = ownership_contacts_from_formset(controls.form)


class PublishingStepHandler:
    """Manage version, documentation, domain, and tag metadata."""

    template_name = "cards/registration/steps/publishing.html"

    def build_controls(self, *, request: HttpRequest, draft: RegistrationDraft, bound: bool) -> StepControls:
        """Build Publishing from POST or its two draft data sections."""
        return StepControls(
            RegistrationVersionDocumentationForm(
                data=request.POST if bound else None,
                initial={**draft.version_data, **draft.discovery_data},
            )
        )

    def save(self, *, draft: RegistrationDraft, controls: StepControls) -> None:
        """Split validated publishing values into version and discovery JSON."""
        draft.version_data = {
            key: value for key, value in controls.form.cleaned_data.items() if key not in {"domain", "tags"}
        }
        draft.discovery_data = {
            "domain": controls.form.cleaned_data["domain"],
            "tags": controls.form.cleaned_data["tags"],
        }


STEP_HANDLERS: dict[str, RegistrationStepHandler] = {
    "basic": BasicStepHandler(),
    "details": DetailsStepHandler(),
    "ownership": OwnershipStepHandler(),
    "version": PublishingStepHandler(),
}


def get_step_handler(step: str) -> RegistrationStepHandler:
    """Return behavior for a registered non-review wizard step."""
    return STEP_HANDLERS[step]
