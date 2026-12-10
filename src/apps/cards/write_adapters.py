"""Dispatch validated card writes through resource persistence adapters."""

from typing import Any, Protocol

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Cards
from .profiles import get_profile_definition, get_profile_relation
from .services import create_card_with_profile, update_card_with_profile


class CardWriteAdapter(Protocol):
    """Define interface-neutral create and update orchestration."""

    def create(
        self,
        *,
        card_data: dict[str, Any],
        profiles: dict[str, dict],
        related_data: dict[str, Any],
        owner: Any | None,
    ) -> Cards:
        """Create a card aggregate from validated values."""
        ...

    def update(
        self,
        *,
        card: Cards,
        card_data: dict[str, Any],
        profiles: dict[str, dict],
        related_data: dict[str, Any],
    ) -> Cards:
        """Update a card aggregate from validated values."""
        ...


class StandardProfileWriteAdapter:
    """Persist ordinary cards with exactly one matching profile."""

    @transaction.atomic
    def create(
        self,
        *,
        card_data: dict[str, Any],
        profiles: dict[str, dict],
        related_data: dict[str, Any],
        owner: Any | None,
    ) -> Cards:
        """Create and return a standard card and profile atomically."""
        resource_type = card_data["resource_type"]
        relation = get_profile_relation(resource_type)
        if relation not in profiles:
            raise ValidationError({"resource_type": "Profile type must match the card resource type."})
        return create_card_with_profile(
            card_data=card_data,
            profile_data=profiles[relation],
            profile_resource_type=resource_type,
            owner=owner,
        )

    @transaction.atomic
    def update(
        self,
        *,
        card: Cards,
        card_data: dict[str, Any],
        profiles: dict[str, dict],
        related_data: dict[str, Any],
    ) -> Cards:
        """Update or replace a standard card profile atomically."""
        resource_type = card_data.get("resource_type", card.resource_type)
        relation = get_profile_relation(resource_type)
        profile_data = profiles.get(relation)
        return update_card_with_profile(
            card=card,
            card_data=card_data,
            profile_data=profile_data,
            profile_resource_type=resource_type if profile_data is not None else None,
        )


_STANDARD_ADAPTER = StandardProfileWriteAdapter()
_SPECIALIZED_CARD_WRITE_ADAPTERS: dict[str, CardWriteAdapter] = {}


def get_card_write_adapter(resource_type: str) -> CardWriteAdapter:
    """Return specialized behavior or the standard profile adapter.

    Args:
        resource_type: Canonical resulting card resource type.

    Returns:
        Registered specialized adapter, or the standard profile adapter.

    Raises:
        ValidationError: If the resource type has no registered profile.
    """
    get_profile_definition(resource_type)
    return _SPECIALIZED_CARD_WRITE_ADAPTERS.get(resource_type, _STANDARD_ADAPTER)
