"""Define the authoritative registry of card profile models and relations."""

from dataclasses import dataclass
from typing import Iterator

from django.core.exceptions import ValidationError

from .models import AgentProfile, Cards, MCPServerProfile, SkillProfile, TypeProfile


@dataclass(frozen=True)
class ProfileDefinition:
    """Describe the model relation used by one card resource type.

    Attributes:
        resource_type: Canonical ``Cards.ResourceType`` value represented by
            the profile.
        relation_name: Reverse one-to-one relation exposed on ``Cards``.
        model: Concrete ``TypeProfile`` model associated with the resource
            type.
    """

    resource_type: str
    relation_name: str
    model: type[TypeProfile]


_PROFILE_DEFINITIONS = {
    definition.resource_type: definition
    for definition in (
        ProfileDefinition(Cards.ResourceType.MCP_SERVER, "mcp_server_profile", MCPServerProfile),
        ProfileDefinition(Cards.ResourceType.AGENT, "agent_profile", AgentProfile),
        ProfileDefinition(Cards.ResourceType.SKILL, "skill_profile", SkillProfile),
    )
}


def get_profile_definition(resource_type: str) -> ProfileDefinition:
    """Return profile metadata for ``resource_type``.

    Args:
        resource_type: Canonical card resource type to resolve.

    Returns:
        The registered immutable profile definition.

    Raises:
        ValidationError: If the resource type has no registered profile.
    """
    try:
        return _PROFILE_DEFINITIONS[resource_type]
    except KeyError as error:
        raise ValidationError({"resource_type": f"Unsupported resource type: {resource_type}."}) from error


def get_profile_relation(resource_type: str) -> str:
    """Return the one-to-one relation name for ``resource_type``.

    Args:
        resource_type: Canonical card resource type to resolve.

    Returns:
        The reverse one-to-one relation name exposed on ``Cards``.

    Raises:
        ValidationError: If the resource type has no registered profile.
    """
    return get_profile_definition(resource_type).relation_name


def get_profile_model(resource_type: str) -> type[TypeProfile]:
    """Return the profile model for ``resource_type``.

    Args:
        resource_type: Canonical card resource type to resolve.

    Returns:
        The concrete ``TypeProfile`` model registered for the resource type.

    Raises:
        ValidationError: If the resource type has no registered profile.
    """
    return get_profile_definition(resource_type).model


def iter_profile_definitions() -> Iterator[ProfileDefinition]:
    """Iterate over registered definitions in resource-choice order.

    Returns:
        An iterator over every registered immutable profile definition.
    """
    return iter(_PROFILE_DEFINITIONS.values())


def iter_profile_relations() -> Iterator[str]:
    """Iterate over every registered one-to-one relation name.

    Returns:
        An iterator over reverse relation names exposed on ``Cards``.
    """
    return (definition.relation_name for definition in iter_profile_definitions())
