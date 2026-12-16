"""Coordinate draft-backed card registration independently from HTTP views."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.utils import timezone

from .forms import PROFILE_FORMS
from .models import Cards, RegistrationDraft
from .profiles import get_profile_relation
from .write_adapters import get_card_write_adapter


@dataclass(frozen=True)
class WizardStep:
    """Describe one stable wizard step."""

    slug: str
    label: str
    navigation_label: str


STEPS = (
    WizardStep("basic", "Basic Information", "Basic"),
    WizardStep("details", "Resource Details", "Details"),
    WizardStep("ownership", "Ownership & Contacts", "Ownership"),
    WizardStep("version", "Version, Documentation & Discovery", "Publishing"),
    WizardStep("review", "Review & Create", "Review"),
)
STEP_SLUGS = tuple(step.slug for step in STEPS)


def get_draft(user: Any) -> RegistrationDraft:
    """Return the current registration draft for an authenticated user.

    Each user has at most one draft. An expired draft is deleted before a
    replacement is created, and a new draft receives an expiry seven days from
    the current time.

    Args:
        user: Authenticated Django user who owns the draft.

    Returns:
        The user's unexpired draft or a newly created draft.
    """
    draft = RegistrationDraft.objects.filter(owner=user).first()
    if draft is not None and draft.expires_at <= timezone.now():
        draft.delete()
        draft = None
    if draft is None:
        draft = RegistrationDraft.objects.create(owner=user, expires_at=timezone.now() + timedelta(days=7))
    return draft


def touch_draft(draft: RegistrationDraft) -> None:
    """Extend a draft's expiry seven days in memory.

    The caller must save ``draft`` to persist the updated timestamp.

    Args:
        draft: Registration draft that received successful user activity.
    """
    draft.expires_at = timezone.now() + timedelta(days=7)


def mark_complete(draft: RegistrationDraft, step: str) -> None:
    """Mark one validated step complete and extend the draft expiry.

    Existing completed steps are preserved and ``step`` is added only once.
    This function mutates the draft in memory but does not save it.

    Args:
        draft: Draft whose validated progress should be updated.
        step: Known wizard-step slug that validated successfully.
    """
    if step not in draft.completed_steps:
        draft.completed_steps = [*draft.completed_steps, step]
    touch_draft(draft)


def earliest_incomplete_step(draft: RegistrationDraft) -> str:
    """Find the first required step not completed by a draft.

    Steps are checked in wizard order, excluding Review because it contains no
    independently persisted section. When every required section is complete,
    the review slug is returned.

    Args:
        draft: Draft whose completed-step list should be inspected.

    Returns:
        The earliest incomplete step slug, or ``"review"`` when complete.
    """
    for slug in STEP_SLUGS[:-1]:
        if slug not in draft.completed_steps:
            return slug
    return "review"


def can_visit(draft: RegistrationDraft, step: str) -> bool:
    """Check whether every prerequisite for a step is complete.

    Args:
        draft: Draft containing validated step progress.
        step: Known wizard-step slug the user wants to visit.

    Returns:
        ``True`` when every earlier step is complete; otherwise ``False``.

    Raises:
        ValueError: If ``step`` is not a registered wizard-step slug.
    """
    index = STEP_SLUGS.index(step)
    return all(slug in draft.completed_steps for slug in STEP_SLUGS[:index])


def step_navigation(draft: RegistrationDraft, current: str) -> list[dict[str, Any]]:
    """Build template navigation state for every wizard step.

    Args:
        draft: Draft used to determine which steps are available.
        current: Known slug for the page currently being rendered.

    Returns:
        Ordered dictionaries containing each step's slug, full and compact
        labels, current-state flag, availability, and past-step flag.

    Raises:
        ValueError: If ``current`` is not a registered wizard-step slug.
    """
    current_index = STEP_SLUGS.index(current)
    return [
        {
            "slug": step.slug,
            "label": step.label,
            "navigation_label": step.navigation_label,
            "current": step.slug == current,
            "available": can_visit(draft, step.slug),
            "past": STEP_SLUGS.index(step.slug) < current_index,
        }
        for step in STEPS
    ]


def create_card_from_draft(draft: RegistrationDraft) -> Cards:
    """Revalidate a complete draft and create its card aggregate.

    Type-specific profile values are validated again before the draft sections
    are translated into the interface-neutral write-adapter contract. The
    selected resource adapter performs the final card and profile write.

    Args:
        draft: Completed, user-owned registration draft to publish.

    Returns:
        The newly created card with its matching type profile.

    Raises:
        ValidationError: If required steps are incomplete, profile values no
            longer validate, or the adapter rejects the aggregate.
    """
    if earliest_incomplete_step(draft) != "review":
        raise ValidationError("Complete every registration step before creating the resource.")

    resource_type = draft.resource_type
    profile_form = PROFILE_FORMS[resource_type](data=draft.profile_data)
    if not profile_form.is_valid():
        raise ValidationError(profile_form.errors.as_json())

    card_data = {
        **draft.basic_data,
        **draft.version_data,
        **draft.discovery_data,
        "resource_type": resource_type,
        "ownership_contacts": draft.ownership_data,
        "logo": draft.logo if draft.logo else "",
    }
    profile_data = dict(profile_form.cleaned_data)
    profile_data.update(draft.related_data)
    adapter = get_card_write_adapter(resource_type)
    return adapter.create(
        card_data=card_data,
        profiles={get_profile_relation(resource_type): profile_data},
        related_data={},
        owner=draft.owner,
    )
