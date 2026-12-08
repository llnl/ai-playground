"""Centralize authorization policy for managing catalog cards."""

from typing import Any

from django.db.models import QuerySet

from .models import Cards


def can_manage_card(user: Any, card: Cards) -> bool:
    """Return whether a user may update or delete a card.

    Management access is granted to the card owner, a user whose non-empty
    email is listed as an ownership contact, or a staff/superuser account.

    Args:
        user: Django user or anonymous-user object requesting access.
        card: Card the user wants to update or delete.

    Returns:
        Whether the user is authenticated and satisfies a management rule.
    """
    if not user or not user.is_authenticated:
        return False
    return bool(
        user.is_staff
        or user.is_superuser
        or card.owner_id == user.pk
        or (bool(user.email) and user.email in card.contact_emails)
    )


def manageable_cards(queryset: QuerySet, user: Any) -> QuerySet:
    """Restrict a card queryset to records the user may update or delete.

    Nested ownership contacts are checked in Python because JSON containment
    support differs between supported databases. Staff and superusers retain
    the original queryset without forcing its evaluation.

    Args:
        queryset: Candidate cards, including any filters already applied.
        user: Django user or anonymous-user object requesting access.

    Returns:
        A queryset containing only cards allowed by :func:`can_manage_card`.
    """
    if not user or not user.is_authenticated:
        return queryset.none()
    if user.is_staff or user.is_superuser:
        return queryset
    allowed_ids = [card.pk for card in queryset if can_manage_card(user, card)]
    return queryset.filter(pk__in=allowed_ids)
