"""Persist cards and their type-specific profiles in shared transactions."""

from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Cards
from .profiles import get_profile_definition, iter_profile_definitions


def _validate_profile_type(resource_type: str, profile_resource_type: str | None) -> None:
    """Ensure submitted profile values identify the resulting card type.

    Args:
        resource_type: Resulting resource type of the card being persisted.
        profile_resource_type: Resource type associated with the submitted
            profile values.

    Returns:
        None.

    Raises:
        ValidationError: If the card type is unsupported or the profile type
            does not match it.
    """
    get_profile_definition(resource_type)
    if profile_resource_type != resource_type:
        raise ValidationError({"resource_type": "Profile type must match the card resource type."})


def _remove_nonmatching_profiles(card: Cards, resource_type: str) -> None:
    """Delete every attached profile except the one registered for the type.

    Args:
        card: Persisted card whose stale profiles should be removed.
        resource_type: Resulting resource type whose profile must be retained.

    Returns:
        None.

    Raises:
        ValidationError: If the resource type has no registered profile.
    """
    expected = get_profile_definition(resource_type)
    for definition in iter_profile_definitions():
        if definition != expected:
            definition.model.objects.filter(card=card).delete()


def _save_profile(card: Cards, profile_data: dict[str, Any]) -> None:
    """Create or update the profile selected by the card's resource type.

    Args:
        card: Persisted parent card that selects the profile model.
        profile_data: Validated, model-ready field values for the matching
            profile.

    Returns:
        None.

    Raises:
        ValidationError: If the resource type is unsupported or the completed
            profile fails model validation.
    """
    definition = get_profile_definition(card.resource_type)
    profile = definition.model.objects.filter(card=card).first()
    # Create a new profile
    if profile is None:
        profile = definition.model(card=card, **profile_data)
    # Update the existing profile
    else:
        for field, value in profile_data.items():
            setattr(profile, field, value)
    profile.full_clean()
    profile.save()


@transaction.atomic
def create_card_with_profile(
    *,
    card_data: dict[str, Any],
    profile_data: dict[str, Any],
    profile_resource_type: str,
    owner: Any | None,
) -> Cards:
    """Create and validate a card and exactly one matching profile atomically.

    Args:
        card_data: Validated, model-ready values for the new card.
        profile_data: Validated, model-ready values for its matching profile.
        profile_resource_type: Resource type associated with ``profile_data``.
        owner: User to assign as the card owner, or ``None`` for no owner.

    Returns:
        The newly persisted card with its matching profile.

    Raises:
        ValidationError: If types do not match or card/profile model validation
            fails. The transaction rolls back all writes.
    """
    resource_type = card_data.get("resource_type")
    _validate_profile_type(resource_type, profile_resource_type)
    card = Cards(**card_data)
    if owner is not None:
        card.owner = owner
    card.full_clean()
    card.save()
    _save_profile(card, profile_data)
    return card


@transaction.atomic
def update_card_with_profile(
    *,
    card: Cards,
    card_data: dict[str, Any],
    profile_data: dict[str, Any] | None = None,
    profile_resource_type: str | None = None,
) -> Cards:
    """Update a card and update or replace its matching profile atomically.

    An unchanged-type update may omit profile data. A type change must provide
    values associated with the new type. The card owner is never reassigned.

    Args:
        card: Existing card instance to update.
        card_data: Validated, model-ready shared card field changes. Any
            submitted ``owner`` value is ignored.
        profile_data: Validated matching-profile changes, or ``None`` to leave
            the profile unchanged when the resource type is unchanged.
        profile_resource_type: Resource type associated with ``profile_data``,
            or ``None`` when no profile values were submitted.

    Returns:
        The updated card with its matching profile persisted.

    Raises:
        ValidationError: If the resource type is unsupported, replacement
            profile data is missing or mismatched, or model validation fails.
            The transaction rolls back all writes.
    """
    previous_type = Cards.objects.only("resource_type").get(pk=card.pk).resource_type
    for field, value in card_data.items():
        if field == "owner":
            continue
        setattr(card, field, value)
    resource_type = card.resource_type
    get_profile_definition(resource_type)
    changing_type = resource_type != previous_type

    if changing_type and profile_data is None:
        raise ValidationError({"resource_type": "A matching profile is required when changing resource type."})
    if profile_data is not None:
        _validate_profile_type(resource_type, profile_resource_type)

    card.full_clean()
    card.save()
    _remove_nonmatching_profiles(card, resource_type)
    if profile_data is not None:
        _save_profile(card, profile_data)
    return card
