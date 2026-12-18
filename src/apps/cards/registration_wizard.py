"""Coordinate draft-backed card registration independently from HTTP views."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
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


class StaleDraftAction(Exception):
    """Reject an action that no longer identifies a mutable draft snapshot.

    Views translate this domain exception to HTTP 409. It covers missing or
    replaced drafts, revision mismatches, and drafts that expired after a page
    was rendered. Treating those cases uniformly prevents an old browser tab
    from mutating whichever draft happens to be current for the same owner.
    """


def _lock_draft_owner(user: Any) -> None:
    """Lock an owner while resolving the owner's one-to-one draft.

    A draft row cannot be locked when it does not exist, so concurrent first
    visits instead serialize on the stable user row. PostgreSQL's ``no_key``
    lock mode still excludes another acquisition lock while allowing the key
    share lock used when publication creates a card referencing the owner.

    Args:
        user: Persisted authenticated user whose draft is being acquired.
    """
    user.__class__.objects.select_for_update(no_key=True).get(pk=user.pk)


@transaction.atomic
def get_draft(user: Any) -> RegistrationDraft:
    """Return the current registration draft for an authenticated user.

    Each user has at most one draft. The transaction locks the stable owner row
    before querying the draft, which serializes concurrent requests even when
    neither request has a draft row to lock yet. An existing draft is also
    locked before its expiry is evaluated. Expired drafts are replaced, and a
    new draft receives an expiry seven days from the current time.

    Args:
        user: Authenticated Django user who owns the draft.

    Returns:
        The user's unexpired draft or a newly created draft.
    """
    # Locking the owner serializes the no-draft case, where there is no draft
    # row available for ``select_for_update()`` yet.
    # ``no_key`` still serializes draft acquisition but permits the foreign-key
    # key-share lock taken when publication creates a card for this owner.
    _lock_draft_owner(user)
    draft = RegistrationDraft.objects.select_for_update().filter(owner=user).first()
    if draft is not None and draft.expires_at <= timezone.now():
        draft.delete()
        draft = None
    if draft is None:
        draft = RegistrationDraft.objects.create(owner=user, expires_at=timezone.now() + timedelta(days=7))
    return draft


def _locked_current_draft(*, owner_id: int, draft_id: int, expected_revision: int) -> RegistrationDraft:
    """Lock and return the exact unexpired draft snapshot named by a request.

    Args:
        owner_id: Authenticated owner that must own the row.
        draft_id: Primary key rendered into the submitting form.
        expected_revision: Revision rendered with ``draft_id``.

    Returns:
        The matching draft with a write lock held until the caller's enclosing
        transaction completes.

    Raises:
        StaleDraftAction: If the row is missing, belongs to another owner, has
            changed revision, or expired since the page was rendered.
    """
    draft = RegistrationDraft.objects.select_for_update().filter(owner_id=owner_id, pk=draft_id).first()
    if draft is None or draft.revision != expected_revision or draft.expires_at <= timezone.now():
        raise StaleDraftAction
    return draft


@transaction.atomic
def save_draft_step(
    *,
    owner_id: int,
    draft_id: int,
    expected_revision: int,
    step: str,
    save_controls: Any,
) -> RegistrationDraft:
    """Apply one validated step to its current draft revision atomically.

    Form validation occurs in the HTTP layer before this function is called.
    This transaction then reloads and locks the named snapshot, applies only
    the section-specific mutation, records completion, extends expiry, and
    advances the revision. Competing requests using the old revision fail
    rather than overwriting newer progress.

    Args:
        owner_id: Authenticated owner performing the save.
        draft_id: Draft primary key submitted by the form.
        expected_revision: Revision submitted by the form.
        step: Validated wizard step to mark complete.
        save_controls: Callback that copies cleaned controls onto the locked
            draft without saving it independently.

    Returns:
        The saved draft at its newly incremented revision.

    Raises:
        StaleDraftAction: If the submitted snapshot is no longer current.
    """
    draft = _locked_current_draft(
        owner_id=owner_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
    )
    save_controls(draft)
    mark_complete(draft, step)
    draft.revision += 1
    draft.save()
    return draft


@transaction.atomic
def discard_draft(*, owner_id: int, draft_id: int, expected_revision: int) -> None:
    """Delete only the exact draft revision displayed to the owner.

    Checking both primary key and revision prevents a Cancel button in an old
    tab from deleting a replacement draft or a draft changed by another tab.

    Args:
        owner_id: Authenticated owner requesting cancellation.
        draft_id: Draft primary key submitted by the Cancel form.
        expected_revision: Revision submitted by the Cancel form.

    Raises:
        StaleDraftAction: If the submitted snapshot is no longer current.
    """
    draft = _locked_current_draft(
        owner_id=owner_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
    )
    draft.delete()


@transaction.atomic
def publish_draft(*, owner_id: int, draft_id: int, expected_revision: int) -> Cards:
    """Publish and consume the exact reviewed draft in one transaction.

    The row lock serializes competing confirmations. Card/profile creation and
    draft deletion share this outer transaction, so a failure in either action
    rolls back both and never leaves a retryable draft for an already-created
    card. The shared write adapter may open nested atomic blocks; Django treats
    those as savepoints within this transaction.

    Args:
        owner_id: Authenticated owner confirming publication.
        draft_id: Draft primary key displayed on Review.
        expected_revision: Revision displayed on Review.

    Returns:
        The newly persisted card aggregate.

    Raises:
        StaleDraftAction: If the reviewed snapshot is no longer current.
        ValidationError: If final aggregate revalidation fails.
    """
    draft = _locked_current_draft(
        owner_id=owner_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
    )
    card = create_card_from_draft(draft)
    draft.delete()
    return card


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
        "logo": draft.logo if draft.has_logo_file else "",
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
